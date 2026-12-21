"""Crimson Desert native host experiments for Windows x64 (4090)."""
import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import uuid

import coop_launch
import host_log
import isolation
import server_save
from gpu_usage import GpuSampler
from monitor import Monitor
from render_pause import presentation_report
from world_evidence import WorldEvidence


RUNTIME = isolation.DATA / "Runtime"
STATUS = RUNTIME / "status.json"
CONTROL = RUNTIME / "request.json"
PRIVATE_MODES = {"probe", "headless", "private"}
TRIAL_RENDERERS = {"inspect": ("D3D12", 2, "inspect_only"), "null": ("Null", 1, "null_requested")}


class ShutdownTimeout(host_log.RuntimeFailure):
    """The game has already been asked to close. Do not repeat the request."""


def write_json(path, value):
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path):
    try:
        isolation.check_entry(path)
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _await_stop(run, request_id):
    """Report what the host actually did, never infer success from a posted request."""
    deadline = time.monotonic() + 50
    last_step = None
    while time.monotonic() < deadline:
        state = read_json(STATUS)
        if state.get("run") != run:
            break
        if state.get("stop_id") == request_id:
            step = state.get("stop_result")
            if step == "failed":
                host_log.error("Stop failed. No saved shutdown was confirmed. Check Start.cmd before retrying.")
                return 1
            if state.get("phase") == "exited":
                if step == "saved" and state.get("exit_code") == 0:
                    host_log.info("World saved and backed up. The supervised host game has exited.")
                    return 0
                break
            if step != last_step and step in ("draining", "requested", "verifying"):
                host_log.info({"draining":"Closing the multiplayer listener.",
                               "requested":"Waiting for the game to accept the save request.",
                               "verifying":"Checking new save files, backup and terrain."}[step])
                last_step = step
        time.sleep(0.2)
    host_log.error("Shutdown was not confirmed. Check the running host before restarting.")
    return 1


def command(name):
    isolation.ensure_directory(RUNTIME)
    state = read_json(STATUS)
    if not state:
        raise RuntimeError("No recorded host run")
    live = state["phase"] in ("monitoring", "closing") and abs(time.time() - state["time"]) < 6
    if name == "status":
        public = {k: v for k, v in state.items() if k not in ("coop_host", "coop_instance")}
        print(json.dumps(dict(public, heartbeat_current=live), indent=2))
        return 0 if live else 1
    if not live:
        raise RuntimeError("There is no fresh host heartbeat")
    if state["mode"] in PRIVATE_MODES and name != "stop":
        raise RuntimeError("Cannot move a private desktop window into this desktop")
    if name == "stop" and state.get("save_stop") and state["phase"] == "closing" and state.get("stop_id"):
        return _await_stop(state["run"], state["stop_id"])
    request_id = uuid.uuid4().hex
    write_json(CONTROL, {"run": state["run"], "command": name, "id": request_id})
    host_log.info(f"Requested {name} for game PID {state['game_pid']}")
    if name == "stop" and state.get("save_stop") and state["phase"] == "monitoring":
        return _await_stop(state["run"], request_id)
    return 0


def slots(save=isolation.SAVE):
    # Do not include names, account IDs or file contents in the report.
    return sum(1 for p in save.glob("*/slot*/save.save")
               if p.stat().st_size and (p.parent / "lobby.save").is_file())


def checkpoint(owner, stage, *, require_slots=False):
    """Keep save identifiers and backup metadata local to the operator."""
    result = owner.checkpoint()
    if require_slots and not result["slots"]:
        raise RuntimeError("No complete server save slots. Previous backups retained.")
    record = {**result, "stage": stage, "time": time.time()}
    write_json(RUNTIME / "save-checkpoint.json", record)
    return record


def save_status():
    """Do not infer a world or native actors from a connected CD/2 client."""
    net = read_json(isolation.ROOT / "Client/Coop/Server/status.json")
    game = read_json(STATUS)
    now = time.time()
    try:
        fresh = (net["State"] in ("waiting", "lobby", "active")
                 and abs(now - datetime.fromisoformat(net["Utc"]).timestamp()) < 6)
    except (KeyError, ValueError, TypeError, OverflowError):
        fresh = False
    same_run = (fresh and bool(net.get("WorldRun")) and net["WorldRun"] == game.get("run")
                and game.get("phase") == "monitoring" and abs(now - game.get("time", 0)) < 6)
    null_host = (game.get("mode") == "headless" and game.get("requested_renderer") == "null"
                 and game.get("graphics") == "Null" and game.get("null_world_verified") is True
                 and game.get("build") == isolation.BUILD and game.get("slots", 0) > 0)
    project_host = same_run and (game.get("mode") in ("host", "private") or null_host)
    loaded = (project_host and game.get("project_save_locked") is True
              and game.get("loopback_verified") is True
              and game.get("field") == "field_bound" and net.get("HostReady") is True)
    native = loaded and net.get("NativeGuestJoinSupported") is True
    actor_count = net.get("NativeRemoteActors")
    limit, confirmed = net.get("Capacity"), net.get("SyncedGuests")
    capacity = limit if fresh and type(limit) is int and 2 <= limit <= 16 else None
    bind, port = net.get("BindAddress"), net.get("Port")
    try:
        address = ipaddress.IPv4Address(bind) if fresh and isinstance(bind, str) else None
    except ValueError:
        address = None
    endpoint_known = address is not None and type(port) is int and 0 < port <= 65535
    all_ipv4 = bool(endpoint_known and address.is_unspecified)
    remote_bind = all_ipv4 or bool(endpoint_known and 1 <= address.packed[0] <= 223 and
                                   not address.is_loopback and not address.is_link_local)
    can_invite = (loaded and net.get("HostRunning") is True and net.get("PlayerSaves") is True
                  and net.get("HideHost") is True and net.get("CanInvite") is True)
    return {
        "checkpoint": read_json(RUNTIME / "save-checkpoint.json") or None,
        "listener_live": fresh,
        "listen_endpoint": f"{address}:{port}" if endpoint_known else None,
        "all_ipv4": all_ipv4,
        "open_join": fresh and net.get("OpenJoin") is True,
        "remote_bind": remote_bind,
        "can_invite": can_invite,
        "player_saves_enabled": fresh and net.get("PlayerSaves") is True,
        "hidden_host": fresh and net.get("HideHost") is True,
        "null_world_live": loaded and null_host,
        "lobby_connections": net.get("Online") if fresh else None,
        "player_capacity": capacity,
        "synced_guests": (confirmed if capacity and loaded and net.get("HostRunning") is True
                          and type(confirmed) is int and 0 <= confirmed <= capacity else None),
        "clients_reporting_local_world": net.get("InWorld") if fresh else None,
        "host_mode": game.get("mode") if same_run else ("off" if fresh and not net.get("WorldRun") else None),
        "project_host_active": project_host,
        "project_field_loaded": loaded,
        "project_field_running": loaded and net.get("HostRunning") is True,
        "world_access": net.get("WorldAccess", "unavailable") if fresh else "offline",
        "native_guest_join_supported": native,
        "native_remote_actors": (actor_count if native and type(actor_count) is int
                                 and 0 <= actor_count <= 16 else None),
    }


# Field names mirror mod/null_worker.inl. The two first-use receipts carry a
# thread count, not a running total. Only the last destructor logs totals.
SHADER_WORKERS = 128
SHADER_RECEIPTS = {
    "shader_workers": ("published", "capacity"),
    "shader_root_request": ("request", "assigned_threads"),
    "shader_resource_request": ("request", "assigned_threads"),
    "shader_workers_released": ("root_requests", "resource_requests"),
    "shader_roots_loaded": ("loaded", "root_requests"),
    "shader_readers": ("calls", "resource_requests"),
    "shader_reader_null": ("failures", "calls"),
    "shader_interface_null": ("failures", "calls"),
    "shader_read_false": ("failures", "calls"),
    "shader_loader_view": ("installed", "device_null"),
    "cache_restored": ("restored", "device_null"),
    "worker_restored": ("restored", "device_null"),
    "render_passes": ("techniques", "groups"),
    "pass_objects": ("attached", "total"),
    "permutation_cache": ("invalid", "checked"),
    "indirect_draw_stride": ("kind", "bytes"),
    "parameter_restore": ("restored", "invalid"),
    "permutation_snapshot": ("descriptors", "copied"),
    "default_variants": ("queued", "remaining"),
    "draw_layout_adapter": ("installed", "version"),
    "null_cpu_write": ("bytes", "access"),
    "null_constant_size": ("old_bytes", "new_bytes"),
    "null_upload_adapter": ("installed", "version"),
    "null_upload_batch": ("before", "after"),
    "null_staging_batch": ("before", "after"),
    "null_staging_pool": ("enabled", "budget_bytes"),
    "null_frame_time": ("previous", "use_render_delta"),
    "null_clock_early": ("previous", "use_render_delta"),
    "null_request_released": ("previous", "requested"),
    "null_pso_warmup": ("previous", "enabled"),
    "mesh_tick_timer": ("installed", "reserved"),
    "mesh_original_sections": ("fallback", "sections"),
    "mesh_wait_collected": ("cuts", "shrinks"),
    "mesh_wait_notified": ("delivered", "collected"),
    "mesh_wait_released": ("released", "delivered"),
    "mesh_wait_blocked": ("reason", "delivered"),
    "mesh_wait_resumed": ("reason", "delivered"),
    "mesh_tick_end": ("released", "delivered"),
    "terrain_begin": ("streaming", "async"),
    "terrain_stream": ("updates", "pending"),
    "terrain_geometry_installed": ("installed", "reserved"),
    "terrain_cache_missing": ("reason", "installed"),
    "terrain_geometry_failed": ("reason", "installed"),
    # Earlier standalone trials stepped individual mesh tasks.
    "mesh_tick_begin": ("cut_phase", "shrink_phase"),
    "mesh_tick_cut": ("result", "advanced"),
    "mesh_tick_shrink": ("result", "advanced"),
    "mesh_tick_changed": ("phase", "reserved"),
    "mesh_tick_unavailable": ("phase", "reserved"),
    "null_scene_async": ("previous", "enabled"),
    "shader_after_release": ("samples", "compiler_present"),
    "shader_pool_activity": ("pool_present", "assignment_changed"),
    "shader_pool_reads": ("stable", "unstable"),
    "shader_pool_slots": ("last_nonempty", "peak_nonempty"),
    "shader_pool_generations": ("contexts", "arrays"),
    "shader_pool_edges": ("assignment_edges", "occupancy_edges"),
    "scene_readers_prepared": ("created", "expected"),
    "scene_readers_requested": ("expected", "reserved"),
    "scene_readers_published": ("installed", "expected"),
    "scene_readers_failed": ("reason", "handed_off"),
    "scene_reader_cleanup_failed": ("failures", "attempts"),
    "scene_reader_reads": ("successful_roots", "successful_resources"),
    "scene_reader_calls": ("calls", "failures"),
    "scene_reader_retired": ("released", "expected"),
    "null_title_timer": ("window_found", "scheduled"),
    "null_title_begin": ("title_state", "pending_event"),
    "null_title_tick": ("updated", "reserved"),
    "null_title_continue": ("title_state", "requested"),
    "null_title_end": ("ticks", "reserved"),
    "null_frame_retired": ("copies", "staging_mib"),
    "null_upload_stopped": ("queue_offset", "reserved"),
    "null_upload_start_failed": ("timeout", "device_changed"),
    "null_batches": ("upload","staging"),
    "null_pending": ("upload","staging"),
}
# Repeated receipts keep the latest values for display. The mesh verifier
# additionally checks the order and cumulative totals of every batch.
DIAGNOSTIC_EVENTS = {"render_passes", "permutation_cache", "indirect_draw_stride",
                     "parameter_restore", "permutation_snapshot", "default_variants",
                     "draw_layout_adapter", "null_cpu_write", "null_constant_size",
                     "null_upload_adapter", "null_upload_batch", "null_staging_batch",
                     "null_upload_stopped", "null_staging_pool", "null_frame_retired", "null_frame_time",
                     "null_batches","null_pending","shader_after_release","shader_pool_activity",
                     "shader_pool_reads","shader_pool_slots","shader_pool_generations","shader_pool_edges",
                     "scene_reader_calls","scene_reader_reads","scene_reader_retired",
                     "mesh_tick_begin","mesh_tick_cut","mesh_tick_shrink",
                     "mesh_original_sections","mesh_wait_collected","mesh_wait_notified",
                     "mesh_wait_released","mesh_wait_blocked","mesh_wait_resumed",
                     "terrain_stream","terrain_geometry_installed"}
ONE_SHOT_EVENTS = (SHADER_RECEIPTS.keys() - DIAGNOSTIC_EVENTS) | {
    "inspect_only", "null_requested", "null_option_found", "null_option_previous_value",
    "device_verified", "shader_target", "pipeline_target", "sampler_ready", "end", "bootstrap_end",
}


def shader_receipts(events):
    """Keep available evidence on failed runs. An absent receipt is not a zero."""
    result = {}
    for name, (first, second) in SHADER_RECEIPTS.items():
        row = events.get(name)
        result[name] = {"ms": row[0], first: row[1], second: row[2]} if row else None
    released = result["shader_workers_released"]
    if released:
        # This event fires only on destructor #128, even if publication failed.
        released["destroyed"] = SHADER_WORKERS
    return result


def scene_reader_failures(events, *, requested=False):
    """A fresh set of CPU readers and a loaded world are independent outcomes."""
    if "scene_readers_failed" in events:
        yield "scene_readers_failed"
    if "scene_reader_cleanup_failed" in events:
        yield "scene_reader_cleanup_failed"
    if "scene_readers_requested" not in events:
        if requested:
            yield "missing_scene_readers_requested"
        return
    previous = events["scene_readers_requested"][0]
    for name in ("scene_readers_prepared", "scene_readers_published"):
        record = events.get(name)
        if not record or record[0] < previous or record[1:] != (SHADER_WORKERS, SHADER_WORKERS):
            yield "incomplete_" + name
        else:
            previous = record[0]
    activity = events.get("scene_reader_calls")
    if (not activity or "scene_readers_published" not in events
            or activity[0] < events["scene_readers_published"][0]):
        yield "missing_scene_reader_activity"
    elif activity[2]:
        yield "scene_reader_errors"
    elif not activity[1]:
        yield "scene_readers_unused"
    else:
        reads = events.get("scene_reader_reads")
        if not reads or reads[0] < previous or not 0 < sum(reads[1:]) <= activity[1]:
            yield "scene_reader_no_verified_reads"
    slots = events.get("shader_pool_slots")
    if not slots or slots[0] < previous or slots[2] != SHADER_WORKERS:
        yield "scene_reader_pool_unobserved"


def null_shader_failures(events):
    passes = events.get("pass_objects")
    if passes and (not passes[1] or passes[1] != passes[2]):
        yield "incomplete_pass_objects"
    view = events.get("shader_loader_view")
    if view:
        if view[1:] != (1, 1):
            yield "invalid_shader_loader_view"
        for key in ("cache", "worker"):
            restored = events.get(key + "_restored")
            # Older loader-only traces installed at cache_loading and did
            # not redirect the worker. Leave the absent receipt as null.
            if key == "worker" and not restored and "cache_loading" in events and not passes:
                continue
            if not restored or restored[1:] != (1, 1) or restored[0] < view[0]:
                yield key + "_not_restored"
    workers = events.get("shader_workers")
    if not workers or workers[1:] != (SHADER_WORKERS, SHADER_WORKERS) or "metadata_unavailable" in events:
        yield "missing_null_shader_workers"
    released = events.get("shader_workers_released")
    readers = events.get("shader_readers")
    # Older builds omitted these counters. A 0/0 pair means unused, not
    # verified. readResource has no independent total in the worker trace.
    for name, total in (("shader_reader_null", released[2] if released else None),
                        ("shader_interface_null", readers[1] if readers else None),
                        ("shader_read_false", None)):
        receipt = events.get(name)
        if receipt:
            if receipt[1]:
                yield name
            if total is not None and receipt[2] != total:
                yield "inconsistent_" + name
    if not released:
        yield "missing_shader_workers_released"
        return
    _, root_count, resource_count = released
    for name, total in (("shader_root_request", root_count), ("shader_resource_request", resource_count)):
        first = events.get(name)
        if (total > 0) != bool(first) or first and (first[1] != 1 or not 1 <= first[2] <= SHADER_WORKERS):
            yield "inconsistent_" + name
    roots = events.get("shader_roots_loaded")
    if not roots or not root_count or roots[1:] != (root_count, root_count):
        yield "incomplete_shader_roots"
    # getCompilerInterface calls are not successful reads or necessarily 1:1
    # with resources. Only the resource request totals must agree.
    if not readers or readers[2] != resource_count:
        yield "missing_or_inconsistent_shader_readers"


class _MeshReceipts:
    """Check cumulative receipts in file order, including equal timestamps."""

    def __init__(self):
        self.installed = self.ended = self.blocked = self.invalid = False
        self.batches = self.cuts = self.shrinks = self.sections = self.fallback = 0
        self.stage = None
        self.last_ms = 0

    def observe(self, name, ms, a, b):
        if self.invalid:
            return
        if self.ended or ms < self.last_ms or max(a, b) > 0xFFFFFFFF:
            self.invalid = True
            return
        self.last_ms = ms
        total = self.cuts + self.shrinks
        if name == "mesh_tick_timer":
            self.installed = (a, b) == (1, 0)
        elif not self.installed:
            self.invalid = True
        elif name == "mesh_original_sections":
            self.invalid = (self.stage is not None or a < self.fallback or b < self.sections
                            or a - self.fallback > b - self.sections)
            self.fallback, self.sections = a, b
            self.stage = "collected"
        elif name == "mesh_wait_collected":
            # A cut and a shrink can arrive separately or belong to different jobs.
            self.invalid = self.stage != "collected" or a < self.cuts or b < self.shrinks or a + b <= total
            self.cuts, self.shrinks = a, b
            self.stage = "notified"
        elif name == "mesh_wait_notified":
            self.invalid = self.stage != "notified" or not a == b == total
            self.stage = "released"
        elif name == "mesh_wait_released":
            self.invalid = self.stage != "released" or not a == b == total
            self.stage = None
            self.batches += int(not self.invalid)
        elif name in ("mesh_wait_blocked", "mesh_wait_resumed"):
            blocking = name == "mesh_wait_blocked"
            self.invalid = (self.stage is not None or b != total or bool(a) != blocking
                            or (not blocking and not self.blocked))
            self.blocked = blocking
        elif name == "mesh_tick_end":
            self.invalid = self.stage is not None or not a == b == total
            self.ended = True

    def failures(self, *, live):
        # A loaded field may need no mesh work. The timer must still be
        # installed and any observed batch must reach its matching release.
        if not self.installed:
            yield "missing_mesh_tick_timer"
        if self.invalid:
            yield "inconsistent_mesh_receipts"
        elif self.stage is not None:
            yield "incomplete_mesh_batch"
        if self.blocked:
            yield "mesh_wait_blocked"
        if live and self.ended:
            yield "mesh_tick_stopped"


def read_render_trace(path, *, mesh=None):
    """Read this launch's ASI receipts during operation or after exit."""
    events = {}
    status = "ok"
    try:
        isolation.check_entry(path)
        with path.open("rb") as stream:
            for line in stream:
                row = re.fullmatch(rb"([0-9]{1,20}) ms +([a-z_]+) +([0-9]{1,10}) +([0-9]{1,10})\r?\n?", line)
                if not row:
                    status = "malformed"
                    continue
                name = row[2].decode("ascii")
                if name in events and name in ONE_SHOT_EVENTS:
                    status = "ambiguous"
                    continue  # Preserve the first receipt, especially the first resource request.
                record = (int(row[1]), int(row[3]), int(row[4]))
                if mesh is not None and name.startswith("mesh_"):
                    mesh.observe(name, *record)
                events.pop(name, None)  # Keep last_event in file order on repeated samples.
                events[name] = record
    except FileNotFoundError:
        status = "missing"
    except (OSError, RuntimeError):
        status = "unreadable"
    return status, events


def verified_null_cpu(receipts, sample):
    """The monitor's observation must agree with both plugin initialization receipts."""
    return (sample.get("cpu_frame_clock") is True and sample.get("clock_status") == "advancing"
            and sample.get("graphics") == "Null" and (sample.get("clock_delta_ms") or 0) > 0
            and (sample.get("timer_deadline_delta_ms") or 0) > 0
            and (receipts.get("null_frame_time") or {}).get("use_render_delta") == 0
            and (receipts.get("null_upload_adapter") or {}).get("installed") == 1
            and not receipts.get("null_upload_stopped") and not receipts.get("null_upload_start_failed"))


class RenderProbe:
    """Keep plugin receipts distinct from independent pre-shutdown observations."""
    def __init__(self, renderer, *, null_idle=False, scene_readers=False, mesh_tick=False):
        self.backend, self.api, self.mode_event = TRIAL_RENDERERS[renderer]
        self.backends = Counter()
        self.field_samples = self.matched_field_samples = 0
        self.streak = self.longest = 0
        self.world = WorldEvidence() if renderer == "null" else None
        self.null_idle = null_idle
        self.scene_readers = scene_readers
        self.mesh_tick = mesh_tick
        self.idle_failures = []

    def check_idle(self, sample):
        """Latch the first offending sample, even when it initiates shutdown."""
        if self.null_idle and not self.idle_failures:
            if sample.get("graphics") in ("D3D12", "Vulkan"):
                self.idle_failures.append("idle_renderer_conflict")
            if sample.get("native", {}).get("user") is True:
                self.idle_failures.append("idle_user_present")
            if sample.get("slots", 0) > 0:
                self.idle_failures.append("idle_save_present")
        return self.idle_failures

    def observe(self, sample):
        if self.world:
            self.world.observe(sample)
        self.backends[sample["graphics"]] += 1
        matched = sample["graphics"] == self.backend and sample["loopback_verified"]
        self.streak = self.streak + 1 if matched else 0
        self.longest = max(self.longest, self.streak)
        if sample["field"] == "field_bound":
            self.field_samples += 1
            self.matched_field_samples += int(matched)

    def summary(self, path, exit_code, require_world=False):
        mesh = _MeshReceipts() if self.mesh_tick else None
        status, events = read_render_trace(path, mesh=mesh)
        modes = [k for k in events if k in ("inspect_only", "null_requested")]
        option = events.get("null_option_found")
        previous = events.get("null_option_previous_value")
        device = events.get("device_verified")
        target = events.get("pipeline_target")
        sampler = events.get("sampler_ready")
        # Older Null builds wrote "end" when the startup thread returned.
        # Workers can still log requests and destructor totals afterwards.
        bootstrap = events.get("bootstrap_end")
        trace_end = events.get("end")
        if self.backend == "Null" and not bootstrap:
            bootstrap, trace_end = trace_end, None
        last = next((name for name in reversed(events) if name not in ("end", "bootstrap_end")), None)
        # The plugin's compare-exchange writes 1 only when the old value was 0.
        enabled = previous is not None and previous[1:] == (0, 0)
        mode_ok = modes == [self.mode_event]
        found = option is not None and 4 <= option[1] <= 512
        verified = device is not None and device[1:] == (self.api, 1)
        failures = self.idle_failures.copy()
        if exit_code is not None and exit_code != 0:
            failures.append("abnormal_exit")
        if status != "ok":
            failures.append("trace_" + status)
        if not mode_ok:
            failures.append("plugin_mode")
        if not found or option[2] != 0:
            failures.append("null_option")
        if self.backend == "Null" and not enabled:
            failures.append("null_not_enabled")
        if self.backend == "Null" and (not sampler or sampler[1:] != (13, 64)
                                       or "sampler_unavailable" in events):
            failures.append("missing_null_samplers")
        if self.backend == "Null" and (not target or target[1:] != (1, 1)
                                       or "pipeline_unavailable" in events):
            failures.append("missing_null_pipeline_target")
        if self.backend == "Null":
            failures.extend(null_shader_failures(events))
            failures.extend(scene_reader_failures(events, requested=self.scene_readers))
            if mesh is not None:
                failures.extend(mesh.failures(live=exit_code is None))
                failures.extend(k for k in ("terrain_cache_missing", "terrain_geometry_failed") if k in events)
        if self.backend == "D3D12" and previous is not None:
            failures.append("unexpected_option_write")
        if not verified:
            failures.append("device_not_verified")
        if self.longest < 3:
            failures.append("insufficient_matching_loopback")
        world = self.world.summary() if self.world else None
        if self.null_idle and not self.idle_failures:
            empty = world["no_user"]
            if world["renderer_conflict"]:
                failures.append("idle_renderer_conflict")
            if empty["longest_samples"] < 3 or (empty["timer_positive_intervals"] or 0) < 2:
                failures.append("insufficient_no_user_activity")
        if require_world:
            if not world or not world["loaded"]:
                failures.append("world_not_loaded")
            elif not world["advancing"]:
                failures.append("world_not_advancing")
            if world and world["renderer_conflict"]:
                failures.append("renderer_conflict")
        return dict(passed=not failures, failures=failures, expected_backend=self.backend,
                    world=world, require_world=require_world, null_idle=self.null_idle,
                    mesh_tick=self.mesh_tick, mesh_batches=mesh.batches if mesh is not None else None,
                    trace_status=status, last_event=last, last_event_ms=events[last][0] if last else None,
                    bootstrap_end_ms=bootstrap[0] if bootstrap else None,
                    trace_end_ms=trace_end[0] if trace_end else None,
                    **shader_receipts(events),
                    plugin_mode_matched=mode_ok, option_found=found,
                    option_initial=option[2] if option else None, null_enabled=enabled,
                    device_created_raw=events["device_created"][1:] if "device_created" in events else None,
                    device_verified_api=device[1] if device else None,
                    device_matches_settings=device[2] == 1 if device else None,
                    device_verified=verified,
                    initial_shader_target=events["shader_target"][1:] if "shader_target" in events else None,
                    pipeline_target=target[1:] if target else None,
                    sampler_ready=sampler[1:] if sampler else None,
                    sampler_unavailable="sampler_unavailable" in events,
                    backend_samples=dict(self.backends), longest_matching_loopback=self.longest,
                    field_bound_samples=self.field_samples, matching_field_bound_samples=self.matched_field_samples)


def render_report(directory, mode="probe", *, run_name=None):
    """Show a named run or the latest terminal result, including blocked launches."""
    if run_name is not None and not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}", run_name):
        raise ValueError("Expected the run filename without .jsonl")
    isolation.check_entry(directory)
    results = {}
    for path in sorted(directory.glob("*.jsonl"), reverse=True):
        if len(results) == len(TRIAL_RENDERERS):
            break
        if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.jsonl", path.name):
            continue
        if run_name is not None and path.stem != run_name:
            continue
        isolation.check_entry(path)
        with path.open(encoding="utf-8") as stream:
            first = stream.readline()
            if not first.endswith("\n"):
                continue
            row = json.loads(first)
            renderer = row.get("requested_renderer")
            if row.get("mode") != mode or renderer not in TRIAL_RENDERERS or renderer in results:
                continue
            run = row["run"]
            if path.stem.split("-")[-1] != run[:8]:
                raise ValueError(f"Unexpected run identifier in {path.name}")
            null_idle = row.get("null_idle", False)  # Older probes were always timed.
            if type(null_idle) is not bool or null_idle and (mode != "probe" or renderer != "null"):
                raise ValueError(f"Invalid idle mode in {path.name}")
            scene_readers = row.get("scene_readers", False)
            if type(scene_readers) is not bool or scene_readers and (
                    mode != "headless" or renderer != "null" or row.get("project_client") is not True):
                raise ValueError(f"Invalid scene reader mode in {path.name}")
            project = row.get("project_client", False)
            mesh_recorded = "mesh_tick" in row  # Legacy trials predate the completion adapter.
            mesh_tick = row.get("mesh_tick", False)
            if (type(project) is not bool or type(mesh_tick) is not bool
                    or project and (mode != "headless" or renderer != "null")
                    or mesh_recorded and mesh_tick != (project and not scene_readers)):
                raise ValueError(f"Invalid mesh mode in {path.name}")
            probe = RenderProbe(renderer, null_idle=null_idle, scene_readers=scene_readers, mesh_tick=mesh_tick)
            while True:
                if (row.get("run") != run or row.get("mode") != mode or row.get("requested_renderer") != renderer
                        or row.get("null_idle", False) is not null_idle
                        or row.get("project_client", False) is not project
                        or ("mesh_tick" in row) != mesh_recorded or row.get("mesh_tick", False) is not mesh_tick
                        or row.get("scene_readers", False) is not scene_readers):
                    raise ValueError(f"Mixed trial records in {path.name}")
                if row["phase"] in ("monitoring", "closing"):
                    probe.check_idle(row)
                if row["phase"] == "monitoring":
                    probe.observe(row)
                elif row["phase"] == "blocked":
                    if row.get("reason") not in ("startup_dialog", "activation_dialog") or row.get("display") != row["reason"]:
                        raise ValueError(f"Unknown blocked state in {path.name}")
                    # This is terminal for the supervisor. No successful launch,
                    # exit code or world observations can be inferred from it.
                    results[renderer] = dict(
                        file=path.name, elapsed_s=row["elapsed_s"], exit_code_hex=None,
                        passed=False, phase="blocked", failures=[row["reason"]],
                        expected_backend=probe.backend, require_world=mode == "headless",
                        null_idle=null_idle, mesh_tick=mesh_tick, world=None)
                    break
                elif row["phase"] == "close_timeout":
                    # Keep the pre-close world evidence. The last observation
                    # says nothing about how the game eventually exited.
                    summary = probe.summary(path.with_suffix(".render.log"), None, mode == "headless")
                    summary["failures"].append("close_timeout")
                    summary["passed"] = False
                    results[renderer] = dict(file=path.name, elapsed_s=row["elapsed_s"], exit_code_hex=None,
                                             phase="close_timeout", **summary)
                    break
                elif row["phase"] == "exited":
                    code = row["exit_code"]
                    results[renderer] = dict(
                        file=path.name, elapsed_s=row["elapsed_s"], exit_code_hex=f"0x{code & 0xffffffff:08X}",
                        **probe.summary(path.with_suffix(".render.log"), code, mode == "headless"))
                    break
                line = stream.readline()
                if not line.endswith("\n"):
                    break
                row = json.loads(line)
    return results


class _TitleTrial:
    """Single-launch watchdog for an explicitly requested project Null title test."""

    def __init__(self, game, run, initial, trace, started):
        from tools.world_watch import Evidence
        self.evidence = Evidence()
        self.game, self.initial, self.trace, self.started = game, initial, trace, started
        self.previous = self.since = self.key = self.first_post = None
        self.requested = self.cancelled = False
        self.result = dict(run=run, game_pid=game.pid, finished=False, reason="monitoring",
                           close_posted=False, close_wait_s=None, timed_out=False, forced=False,
                           world_seen=False, load_starts=None, load_ends=None,
                           exit_confirmed=False, exit_code=None, save_checked=False,
                           slots_before=initial["slots"], slots_after=None,
                           save_unchanged=None, staging_clean=None)

    def publish(self):
        write_json(RUNTIME / "title-trial.json", dict(self.result, time=time.time()))

    @staticmethod
    def load_counts(path, root):
        """Reject partial events and mismatched slot pairs. Retain only counts."""
        from tools.world_watch import _read
        raw = _read(path, root, 8 << 20)
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if "\x00" in text or "\ufeff" in text or "(12/12)" not in text:
            return None
        pending = None
        starts = ends = 0
        for event in re.finditer(r"\[(Start|End) Load SaveSlot([0-9]{1,10})\]", text):
            if event[1] == "Start" and pending is None:
                pending = event[2]
                starts += 1
            elif event[1] == "End" and pending == event[2]:
                pending = None
                ends += 1
            else:
                return None
        if text.count("Load SaveSlot") != starts + ends:
            return None
        return starts, ends

    @staticmethod
    def render_events(path, root):
        from tools.world_watch import _safe
        _safe(path, root)
        if path.stat().st_size > 2 << 20:
            return None
        status, events = read_render_trace(path)
        return events if status == "ok" else None

    def evidence_key(self, sample, *, fresh=False):
        from tools import world_watch as watch
        root = isolation.ROOT
        pid = self.result["game_pid"]
        if fresh:
            self.evidence = watch.Evidence()
        logs = isolation.LOCAL / "Pearl Abyss/log"
        try:
            watch._safe(logs, root, True)
            fmt = f"Launcher_%Y_%m_%d_%H_%M_%S_{pid}.log"
            log = watch._unique(logs, f"Launcher_*_{pid}.log", fmt, self.started, time.time())
            if not log or datetime.strptime(log.name, fmt).timestamp() < int(self.started) - 1:
                return None
            loads = self.evidence.read("loads", log, root, self.load_counts)
            events = self.evidence.read("render", self.trace, root, self.render_events)
        except (OSError, ValueError, OverflowError):
            return None
        if events and any(k.startswith(("mesh_wait_", "terrain_")) for k in events):
            self.result["world_seen"] = True
        if not loads or not events or "null_requested" not in events or events.get("device_verified", ())[1:] != (1, 1):
            return None
        starts, ends = loads
        self.result.update(load_starts=starts, load_ends=ends)
        # A single unmatched start can justify a normal close after a long stall.
        # Never escalate while that read is pending or if markers are ambiguous.
        if starts != ends and (sample["field"], starts, ends) != ("no_actor", 1, 0):
            return None
        return sample["field"], starts, ends, events.get("null_title_continue")

    def observe(self, sample, now, *, fresh=False):
        """Require uninterrupted matching evidence, including during WM_CLOSE."""
        result = self.result
        if (sample["field"] in ("no_field", "transition", "field_bound", "unknown_actor",
                               "unknown_components", "unknown_field", "unknown_owner")
                or any(sample.get(k) for k in ("controlled_actor", "actor_creation_queued",
                       "actor_data_loaded", "character_scene_present", "client_actor_ready",
                       "mesh_queue_depth", "terrain_tile_count", "terrain_bound_count",
                       "project_scene_ready", "null_world_verified"))):
            result["world_seen"] = True
        valid = (sample["field"] in ("no_user", "no_actor") and sample["graphics"] == "Null"
                 and sample.get("loopback_verified") is True and sample.get("display") == "private_desktop"
                 and sample.get("slots") == result["slots_before"] and self.game.pid == result["game_pid"])
        key = self.evidence_key(sample, fresh=fresh) if valid and not result["world_seen"] else None
        if result["world_seen"]:
            key = None
            result["reason"] = "world_progress"
        if (not key or key != self.key or self.previous is None or not 0 <= now - self.previous <= 4):
            self.since = now
            if self.requested:
                self.cancelled = True
                if not result["world_seen"]:
                    result["reason"] = "evidence_changed"
        self.key, self.previous = key, now
        return bool(key and not self.cancelled and now - self.since >= 85)

    def request(self):
        self.requested = True
        self.result["reason"] = "title_stalled"
        self.publish()
        host_log.warning("Title test stalled for 85 seconds. Requesting a normal shutdown.")

    def posted(self):
        if self.first_post is None:
            self.first_post = time.monotonic()
            self.result["close_posted"] = True
            self.publish()

    def timeout(self, monitor):
        """Check the live world and both logs again immediately before escalation."""
        result = self.result
        if self.first_post is None or time.monotonic() - self.first_post < 60:
            result["reason"] = "close_unconfirmed"
            return False
        result["timed_out"] = True
        if self.cancelled or not self.requested or self.game.poll() is not None:
            return False
        sample = monitor.sample(include_coop=False)
        sample.update(display=self.game.presentation(), slots=slots(isolation.SAVE))
        if not self.observe(sample, time.monotonic(), fresh=True):
            return False
        if result["load_starts"] != result["load_ends"]:
            result["reason"] = "load_pending"
            return False
        result["forced"] = self.game.end_stalled_title() is True
        result["reason"] = "title_timeout" if result["forced"] else "child_unconfirmed"
        self.publish()
        return result["forced"]

    def finish(self):
        """Runs after both file leases unwind but before closing the child handle."""
        result = self.result
        if self.first_post is not None:
            result["close_wait_s"] = round(time.monotonic() - self.first_post, 2)
        try:
            code = self.game.poll()
            result.update(exit_confirmed=code is not None, exit_code=code)
            if code is not None:
                # Do not create/replace any backup or change save-checkpoint on abnormal exit.
                version, count, _ = server_save._snapshot(isolation.SAVE)
                result.update(save_checked=True, slots_after=count,
                              save_unchanged=(version, count) == (self.initial["version"], self.initial["slots"]))
                if result["reason"] == "monitoring":
                    result["reason"] = "exited"
        except (RuntimeError, OSError):
            host_log.warning("Title trial could not verify the exit or save.")
        try:
            folder = isolation.EXE.parent
            isolation.check_entry(folder)
            result["staging_clean"] = not any(p.suffix.lower() == ".asi" or p.name.lower() in
                    {"winmm.dll", "dinput8.dll", "cdmp.ini", "cdmp.user.ini"} for p in folder.iterdir())
        except (RuntimeError, OSError):
            host_log.warning("Title trial could not verify staged files.")
        result["finished"] = True
        self.publish()


def _save_and_finish(game, run, notify):
    """Save via the local game. A timed out save must never fall through to a kill."""
    if game.stop_run != run or not game.stop_terrain:
        raise RuntimeError("This launch has no verified terrain source.")
    baseline = server_save.stop_snapshot(terrain=game.stop_terrain)
    game.request_world_save(run)
    notify("requested")
    deadline = time.monotonic() + 8
    while not game.world_save_sent(run):
        if time.monotonic() >= deadline or game.poll(100) is not None:
            raise RuntimeError("The game did not acknowledge the autosave request.")
    host_log.info("Autosave dispatched. Waiting for a fresh save and lobby pair.")
    notify("verifying")
    deadline = time.monotonic() + 18
    while game.poll() is None:
        result = server_save.confirm_stop_save(baseline, on_verified=lambda: game.finish_saved_world(run))
        if result is not None:
            if game.poll() != 0:
                raise RuntimeError("Saved host exit not confirmed.")
            host_log.info(f"New world checkpoint verified. Slots={result['slots']} Tiles={result['tiles']}. "
                          "Ended the supervised game after saving.")
            return result
        if time.monotonic() >= deadline:
            break
        game.poll(150)
    raise RuntimeError("No verified fresh save pair. The existing backups have been retained.")


def supervise(game, mode, seconds, log, run, renderer, save, *, null_idle=False, coop=None, title_trial=None):
    headless = mode == "headless"
    if headless and renderer != "null" or not headless and renderer != "default" and mode != "probe":
        raise ValueError("Invalid renderer for this mode")
    if null_idle and (mode, renderer, seconds) != ("probe", "null", 0):
        raise ValueError("Continuous idle operation requires an untimed Null probe")
    scene_readers = headless and getattr(game, "scene_readers", False) is True
    mesh_tick = headless and getattr(game, "mesh_tick", False) is True
    trial = (RenderProbe(renderer, null_idle=null_idle, scene_readers=scene_readers, mesh_tick=mesh_tick)
             if renderer != "default" else None)
    monitor = Monitor(game)
    start = time.monotonic()
    last_request = last_info = close_at = None
    verified = parked = stop = False
    listener_failed = False
    private = mode in PRIVATE_MODES
    world_wait = host_log.WorldWait() if mode in ("headless", "host", "private") else None
    streak = 0
    title_streak = attempts = 0
    seen_actor = False
    close_warned = False
    last = {}
    meta = {"run": run, "mode": mode, "game_pid": game.pid, "build": isolation.BUILD,
            "requested_renderer": renderer, "null_idle": null_idle}
    if headless:
        meta["project_client"] = getattr(game, "project_null", False) is True
        meta["scene_readers"] = scene_readers
        meta["mesh_tick"] = mesh_tick
    persistent_null = headless and callable(getattr(coop,"null_stage",None))
    can_save_stop = (persistent_null and title_trial is None and save == isolation.SAVE
                     and meta["project_client"] and getattr(game, "stop_run", None) == run)
    listener_closed = False
    progress = None
    if persistent_null and os.environ.get("CRIMSON_HOST_STEPS") == "1":
        from tools.world_watch import HostProgress
        from tools.host_console import Banner
        progress = HostProgress(isolation.ROOT, banner=Banner())
    if mode in ("host", "private") or persistent_null:
        meta["project_save_locked"] = True  # These launches are scoped by server_save.owner().
    gpu = GpuSampler(game.pid)
    null_seen = False

    def interrupt(*_):
        nonlocal stop
        stop = True

    def emit(phase, *, pilot=None, instance=None, **details):
        state = dict(meta, phase=phase, time=time.time(),
                     elapsed_s=round(time.monotonic() - start, 2), **details)
        log.write(json.dumps(state, separators=(",", ":")) + "\n")
        log.flush()
        if phase == "monitoring" and coop is not None and pilot is not None and instance is not None:
            state["coop_host"] = pilot
            state["coop_instance"] = instance
        write_json(STATUS, state)

    old = signal.signal(signal.SIGINT, interrupt)
    try:
        while game.poll() is None:
            now = time.monotonic()
            display = game.presentation() if private else None
            if coop is not None and mode == "host" and any(cls == "DenuvoWindowClass" for _, cls in game.windows()):
                display = "startup_dialog"
            if display == "startup_dialog":
                emit("blocked", display=display, reason=display)
                raise RuntimeError("Official startup dialog detected. Cause unknown. Stopped without retrying. "
                                   "Check the game window for an error code.")
            req = read_json(CONTROL)
            if req.get("run") == run and req.get("id") != last_request:
                last_request = req["id"]
                cmd = req.get("command")
                if cmd == "stop":
                    stop = True
                elif cmd in ("minimize", "restore") and not private:
                    parked = True  # manual override
                    game.presentation(cmd == "minimize")
            if coop is not None and not stop and not listener_closed:
                try:
                    meta["coop"] = coop.snapshot()
                except (OSError, RuntimeError) as exc:
                    host_log.error(f"Co-op listener failure: {exc}")
                    meta["coop"] = {"failed": True}
                    listener_failed = stop = True
            last = monitor.sample(include_coop=coop is not None)
            # Live co-op data must not enter history, last_sample or terminal reports.
            pilot = last.pop("coop_host", None)
            instance = last.pop("coop_instance", None)
            last["display"] = display if private else game.presentation()
            if last["display"] == "official_dialog" and (last_info is None or last_info[3] != last["display"]):
                host_log.warning("Official startup dialog open. Please check the game window.")
            last["slots"] = slots(save)
            last["gpu_percent"] = gpu.sample()
            null_seen |= last["graphics"] == "Null"
            verified |= last["loopback_verified"]
            field = last["field"]
            if can_save_stop and field == "field_bound":
                meta["save_stop"] = True
            if world_wait and not stop and close_at is None:
                world_wait.observe(field, now)
            streak = streak + 1 if field == "field_bound" and last["loopback_verified"] else 0
            if (mode == "host" and not parked and not stop and close_at is None
                    and streak >= 8 and last["display"] == "window"):
                game.presentation(True)
                parked = True
            mesh = None
            if headless and last.get("mesh_queue_depth") is not None:
                mesh = (last["mesh_queue_depth"], last.get("mesh_trim_state"),
                        last.get("mesh_cut_phase"), last.get("mesh_shrink_phase"))
            terrain = last.get("terrain_tile_count"), last.get("terrain_target_state")
            bound = last.get("terrain_bound_count")
            info = (last["native"]["status"], last["graphics"], field, last["display"],
                    last["loopback_verified"], last.get("clock_status"), last.get("cpu_frame_clock"), mesh, terrain, bound)
            if progress is None and (info != last_info or last["sample"] % 15 == 0):
                host_log.info(f"{now-start:6.1f}s  {info[0]}  {info[1]}  {field}  {info[3]}  "
                              f"loopback={info[4]}  clock_ms={last['clock_delta_ms']}  "
                              f"timer_ms={last['timer_deadline_delta_ms']}  "
                              f"present={last['present_delta']}  3d={(last['gpu_percent'] or {}).get('3d')}"
                              + (f"  clock={info[5]}  cpu_source={info[6]}" if headless else "")
                              + (f"  mesh_queue={mesh[0]}  trim={mesh[1]}  cut={mesh[2]}  shrink={mesh[3]}"
                                 if mesh else "")
                              + (f"  terrain_tiles={terrain[0]}  target_state={terrain[1]}"
                                 if terrain[0] is not None else "")
                              + (f"  physics_tiles={bound}/25" if bound is not None else ""))
            last_info = info
            if null_idle and trial.check_idle(last):
                last["idle_failures"] = trial.idle_failures
                if close_at is None:
                    host_log.warning(f"Stopping Null idle probe: {', '.join(trial.idle_failures)}")
                stop = True
            if title_trial is not None:
                stalled = title_trial.observe(last, now)
                if stalled and not stop and close_at is None and not (seconds and now - start >= seconds):
                    title_trial.request()
                    stop = True
            if stop and close_at is None and can_save_stop and (seen_actor or field in ("field_bound","transition")):
                meta["stop_id"] = last_request or uuid.uuid4().hex
                def notify(step):
                    meta["stop_result"] = step
                    emit("closing", **last)
                try:
                    if (field != "field_bound" or last["graphics"] != "Null" or not last["loopback_verified"]
                            or last["display"] != "private_desktop"):
                        raise RuntimeError("The world is still loading or changing scenes.")
                    if progress is not None:
                        progress.close()
                        progress = None
                    notify("draining")
                    if not listener_closed:
                        coop.close()
                        listener_closed = True
                        meta["coop"] = {"stopped": True}
                    host_log.info("Requesting a game autosave before shutdown.")
                    _save_and_finish(game, run, notify)
                    meta["stop_result"] = "saved"
                    close_at = now
                    break
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    game.cancel_world_save()
                    meta["stop_result"] = "failed"
                    host_log.error(f"Save and stop failed: {exc} No unverified termination. "
                                   "Keep this window open and retry Stop.cmd.")
                    stop = False
                    emit("monitoring", **last)
                    game.poll(500)
                    continue
            if stop or seconds and now - start >= seconds:
                if close_at is None:
                    close_at = now
                    if progress is not None:
                        progress.close()
                    host_log.info("Requesting a normal game shutdown.")
                if not close_warned and now - close_at >= 10 and mode in ("host", "private"):
                    close_warned = True
                    if mode == "host":
                        if last["display"] == "minimized":
                            game.presentation(False)
                        host_log.warning("Waiting for game shutdown. Check the game window for an exit prompt.")
                    else:
                        host_log.warning(f"Waiting for private game PID {game.pid}. The game may require "
                                         "an exit confirmation. No input or forced shutdown will be sent.")
                automatic = title_trial is not None and title_trial.requested
                timeout_start = title_trial.first_post if automatic and title_trial.first_post is not None else close_at
                if now - timeout_start > 60:
                    if automatic and title_trial.timeout(monitor):
                        host_log.warning("Title-only trial timed out. Waiting for the original child to exit.")
                        if game.poll(10000) is not None:
                            break
                        emit("close_timeout", game_exit_confirmed=False, **last)
                        raise ShutdownTimeout("Title trial child exit could not be confirmed.")
                    emit("close_timeout", game_exit_confirmed=False, **last)
                    raise ShutdownTimeout(f"Game PID {game.pid} did not close. No forced termination.")
                # Do not keep posting WM_CLOSE on top of a possible confirmation dialog.
                if not close_warned and (now - close_at) % 5 < 1.1:
                    posted = game.request_close()
                    if automatic and posted is True:
                        title_trial.posted()
            if trial and close_at is None:
                trial.observe(last)
            if (headless or mode == "private") and close_at is None and not stop:
                seen_actor |= field in ("field_bound", "transition")
                backend = "Null" if headless else "D3D12"
                title = (not seen_actor and last["graphics"] == backend and last["loopback_verified"]
                         and field == "no_actor" and last["display"] == "private_desktop"
                         and last["slots"] and (last["clock_delta_ms"] or 0) > 0)
                title_streak = title_streak + 1 if title else 0
                if title_streak in (4, 12, 20) and attempts < 3:
                    attempts += 1
                    last["continue_posted"] = game.continue_world()
                    if progress is None or not last["continue_posted"]:
                        output = host_log.info if last["continue_posted"] else host_log.warning
                        output(f"Continue request {attempts}, posted={last['continue_posted']}")
                if mode == "private" and attempts == 3 and title_streak == 30:
                    host_log.warning("Still at the title screen. Stop and use --world host for manual Continue.")
            if trial and trial.world:
                last["world"] = trial.world.summary()
                if persistent_null:
                    live = close_at is None and last["slots"] and trial.world.live
                    receipts = trial.summary(Path(log.name).with_suffix(".render.log"), None, True) if live else {}
                    last["null_world_verified"] = bool(receipts.get("passed") and verified_null_cpu(receipts,last))
            emit("closing" if close_at is not None else "monitoring", pilot=pilot, instance=instance, **last)
            if progress is not None and close_at is None:
                progress.poll(host_log.info, host_log.warning)
            game.poll(1000)
        exit_code = game.poll()
        code_hex = f"0x{exit_code & 0xffffffff:08X}"
        result = {}
        if trial:
            result["render_probe"] = trial.summary(Path(log.name).with_suffix(".render.log"), exit_code, headless)
        emit("exited", exit_code=exit_code, exit_code_hex=code_hex, loopback_seen=verified,
             null_seen=null_seen, accepting_guests=False, last_sample=last, **result)
        unexpected = exit_code != 0 or (private and close_at is None and not stop)
        reason = "Game exited unexpectedly" if unexpected else "Game exited"
        output = host_log.error if unexpected else host_log.info
        output(f"{reason} with code {exit_code} ({code_hex}). Loopback observed: {verified}")
        if trial:
            probe = result["render_probe"]
            if probe["passed"]:
                host_log.info("Render probe passed.")
            else:
                host_log.warning("Render probe failed checks: " + ", ".join(probe["failures"]))
            return int(listener_failed or not result["render_probe"]["passed"])
        return int(listener_failed or exit_code != 0 or (mode == "probe" and not verified)
                   or (mode == "private" and unexpected))
    finally:
        if progress is not None:
            progress.close()
        gpu.close()
        signal.signal(signal.SIGINT, old)


def launch(mode, seconds, renderer="default", *, coop=None, project_client=False, release_selection=False, early_cpu=False,
           scene_readers=False, mesh_tick=False):
    headless = mode == "headless"
    trial = renderer != "default"
    null_idle = (mode, renderer, seconds) == ("probe", "null", 0)
    if mode == "probe" and not null_idle and not 15 <= seconds <= 3600:
        raise ValueError("Probe duration must be 15 to 3600 seconds, or 0 for Null idle operation")
    if headless and renderer != "null" or trial and (mode not in ("probe", "headless") or renderer not in TRIAL_RENDERERS):
        raise ValueError("Renderer trials require probe --renderer inspect or null")
    if project_client and (not headless or (coop is not None and not callable(getattr(coop,"null_stage",None)))):
        raise ValueError("The project Null experiment requires a headless game run")
    if (release_selection or early_cpu or scene_readers or mesh_tick) and (not project_client or coop is not None):
        raise ValueError("Renderer experiments require standalone project diagnostics")
    if mesh_tick and scene_readers:
        raise ValueError("Test mesh updates and secondary shader readers in separate runs")
    # The legacy --mesh-tick option is redundant on project launches. Compute
    # the effective setting here for both standalone and persistent hosts.
    mesh_tick = project_client and not scene_readers
    if not trial or project_client or (headless and callable(getattr(coop,"null_stage",None))):
        from winhost import check_processes
        check_processes()
        with server_save.owner() as owner:
            return _launch_game(mode, seconds, renderer, coop, null_idle, owner,
                                project_client=project_client, release_selection=release_selection, early_cpu=early_cpu,
                                scene_readers=scene_readers, mesh_tick=mesh_tick)
    return _launch_game(mode, seconds, renderer, coop, null_idle, None)


def _launch_game(mode, seconds, renderer, coop, null_idle, owner, *, project_client=False, release_selection=False,
                 early_cpu=False, scene_readers=False, mesh_tick=False):
    from winhost import Game
    headless = mode == "headless"
    trial = renderer != "default"
    isolation.ensure_directory(RUNTIME)
    run = coop.run if coop is not None else uuid.uuid4().hex
    persistent_null = headless and owner is not None and coop is not None
    if project_client:
        env, save = isolation.prepare(), isolation.SAVE
        env["CRIMSON_NULL_PROJECT_EXE"] = str(isolation.EXE)
        env["CRIMSON_NULL_NO_PSO_WARMUP"] = "1"
        env["CRIMSON_NULL_TITLE_TICK"] = "1"
        if mesh_tick:
            env["CRIMSON_NULL_MESH_TICK"] = "1"
            host_log.info("Null mesh completion adapter enabled. Waiting for its timer receipt.")
        if scene_readers:
            env["CRIMSON_NULL_SCENE_READERS"] = "1"
            host_log.info("Testing 128 additional CPU shader readers after startup.")
        if early_cpu:
            env["CRIMSON_NULL_EARLY_CPU"] = "1"
        if release_selection:
            env["CRIMSON_NULL_ONCE"] = "1"
    elif persistent_null:
        env, save = owner.prepare_null()
    elif headless:
        env, save = isolation.prepare_world(run)
    else:
        env = isolation.prepare(trial=trial)
        save = (isolation.TRIAL_PROFILE / "AppData/Local/Pearl Abyss/CD/save") if trial else isolation.SAVE
    path = RUNTIME / f"{time.strftime('%Y%m%d-%H%M%S')}-{run[:8]}.jsonl"
    if trial:
        trace = path.with_suffix(".render.log")
        # The plugin uses CREATE_NEW. An existing file could otherwise be
        # mistaken for this child's receipt if the plugin never loaded.
        if os.path.lexists(trace):
            raise FileExistsError(f"Render trace already exists: {trace}")
        env.update(CRIMSON_RENDER=renderer, CRIMSON_RENDER_LOG=str(trace))
    if trial and not headless and slots(save):
        raise RuntimeError("RenderTrial contains game slots. Refusing to use them in a renderer test.")
    if renderer == "null":
        source = "project Client" if project_client else "isolated ModClient"
        host_log.info(f"Experimental Null backend on 4090 {source}. Startup may stall or crash.")
    if null_idle:
        host_log.info("Continuous empty-profile probe. Use python server.py stop for a normal shutdown.")
    host_log.info(f"Server saves: {save}\nLog: {path}")
    if mode in ("host", "private") and not slots(save):
        raise RuntimeError("No project save. Use setup to start a new game first.")
    if mode == "host":
        host_log.info("Select Continue (E) at the title screen. The host will minimize after 8 field samples.")
    if mode == "private":
        host_log.info("Private desktop with D3D12. Uses the GPU and the project save. Waiting for the title screen.")
    if owner is not None:
        initial = checkpoint(owner, "before_start", require_slots=mode in ("host", "private") or headless)
        host_log.info(f"Server save locked. Slots={initial['slots']}. Native guest join unavailable.")
        if project_client and mesh_tick:
            env.pop("CRIMSON_NULL_TERRAIN", None)
            if "version" in initial:
                cache = isolation.ROOT / "ServerData" / "TerrainCache" / "4090" / initial["version"]
                if cache.is_dir():
                    env["CRIMSON_NULL_TERRAIN"] = str(cache)
                    host_log.info("Local physics cache found for this project save.")
    if coop is not None:
        coop.snapshot()  # The listener may have exited during profile staging.
        if (mode in ("host","private") or persistent_null) and getattr(coop,"relay",None) is not None:
            env.update(CRIMSON_WORLD_ROLE="host", CRIMSON_WORLD_RUN=run)
            if getattr(coop, "hide_host", False) is True:
                env["CRIMSON_HIDE_HOST"] = "1"
                info = getattr(coop, "last", None)
                seats = info.get("Capacity", 16) if isinstance(info, dict) else 16
                if type(seats) is not int or not 2 <= seats <= 16:
                    raise RuntimeError("Invalid dedicated player limit.")
                env.update(CRIMSON_MESH="3", CRIMSON_SEATS=str(seats))
                host_log.info(f"Dedicated room for {seats} players. Hidden host has a separate slot.")
    # The file lease must check the still-open process handle before Game.close().
    with ExitStack() as handles, path.open("x", encoding="utf-8") as log, ExitStack() as files:
        leases = []
        if project_client:
            from coop_gameplay import stage_project_null
            leases.append(files.enter_context(stage_project_null()))
        if persistent_null:
            binary = isolation.EXE if project_client else isolation.MOD_EXE
            leases.append(files.enter_context(coop.null_stage(binary.parent)))
        title_test = (os.environ.get("CRIMSON_NULL_TITLE_TRIAL") == "1" and persistent_null
                      and project_client and renderer == "null" and isolation.BUILD == "1.0.0.4090"
                      and callable(getattr(coop, "null_stage", None)) and save == isolation.SAVE
                      and bool(re.fullmatch(r"[a-f0-9]{32}", run)))
        env.pop("CRIMSON_NULL_TITLE_TRIAL", None)
        started = time.time()
        game = Game(env, interactive=mode not in PRIVATE_MODES, trial=trial and not project_client,
                    **({"title_trial": True} if title_test else {}))
        handles.callback(game.close)
        game.project_null = project_client
        game.stop_terrain = (Path(env["CRIMSON_NULL_TERRAIN"])
                             if persistent_null and env.get("CRIMSON_NULL_TERRAIN") else None)
        game.scene_readers = scene_readers
        game.mesh_tick = mesh_tick
        timed_out = False
        try:
            for lease in leases:
                lease.watch(game)
            options = {}
            if title_test:
                title_trial = _TitleTrial(game, run, initial, trace, started)
                handles.callback(title_trial.finish)
                title_trial.publish()
                options["title_trial"] = title_trial
            endpoint = "Separate co-op listener active." if coop is not None else "No remote player endpoint."
            host_log.info(f"Game PID {game.pid}. {endpoint}")
            return supervise(game, mode, seconds, log, run, renderer, save, null_idle=null_idle, coop=coop, **options)
        except ShutdownTimeout:
            timed_out = True
            raise
        finally:
            code = game.poll()
            if code is None:
                if not timed_out:
                    game.request_close()
                code = game.poll(10000)
                if code is None:
                    host_log.error(f"Game PID {game.pid} is still running")
            if owner is not None and code == 0:
                try:
                    final = checkpoint(owner, "after_exit", require_slots=bool(initial["slots"]))
                    changed = final["version"] != initial["version"]
                    host_log.info(f"Server save checked after exit. Slots={final['slots']} Changed={changed}")
                except (OSError, RuntimeError) as exc:
                    raise host_log.RuntimeFailure("Server save check after exit failed. Previous backups retained.") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__,
        epilog="Use python server.py -nogui [--check-only] for console-only co-op with a private Null world.")
    commands = parser.add_subparsers(dest="cmd", required=True)
    coop = commands.add_parser("coop", help="Query SteamCMD and supervise the multiplayer listener and game together")
    coop.add_argument("--world", choices=("headless", "private", "host", "off"), default="headless",
                      help="Null trial (default), private or interactive D3D12 host, or network only")
    coop.add_argument("--check-only", action="store_true", help="Check prerequisites without Steam login or launching")
    coop.add_argument("--players", action="store_true",
                      help="4090 co-op with separate encrypted player saves on the server")
    coop.add_argument("--hide-host", action="store_true",
                      help="Hide the dedicated host character. Automatic for --players --world headless.")
    coop.add_argument("--project-client", action="store_true",
                      help="Use the regular project Client and project save for a 4090 Null player host")
    coop.add_argument("-nogui", "--nogui", action="store_true",
                      help="Stay in the current terminal. Compatible with --world headless, private or off.")
    commands.add_parser("check", help="Verify the build and child process save path without starting the game")
    commands.add_parser("save-backup", help="Back up project progress locally while the game is closed")
    commands.add_parser("save-status", help="Show the local backup, lobby, project field and native guest status")
    render = commands.add_parser("render-report", help="Recheck recorded renderer trials offline")
    world = commands.add_parser("headless-report", help="Review a Null world trial or blocked launch offline")
    for report in (render, world):
        report.add_argument("--run", help="Exact runtime filename without .jsonl (default: latest exit or block)")
    headless = commands.add_parser("headless", help="Run Null on a fresh copy of the project save, on a private desktop")
    headless.add_argument("--seconds", type=int, default=180, help="0 for continuous operation, default 180s")
    headless.add_argument("--project-client", action="store_true",
                          help="Run the verified 4090 Client with its locked project save and temporary Null adapter")
    headless.add_argument("--release-selection", action="store_true",
                          help="Project diagnostic only. Release our startup selection after Null device creation")
    headless.add_argument("--early-cpu", action="store_true",
                          help="Project diagnostic only. Select the game's CPU clock immediately after Null device creation")
    headless.add_argument("--scene-readers", action="store_true",
                          help="Project diagnostic only. Restore CPU shader workers in a verified empty pool after startup")
    headless.add_argument("--mesh-tick", action="store_true",
                          help="Compatibility option. Mesh completion is automatic on --project-client except with --scene-readers")
    presentation = commands.add_parser("render-pause-report", help="Review a recorded D3D12 presentation experiment offline")
    presentation.add_argument("--run", required=True, help="Exact runtime filename without .jsonl")
    setup = commands.add_parser("setup", help="Open the isolated profile for interactive new game / settings")
    setup.add_argument("--steamcmd", action="store_true", help="Keep project SteamCMD active during this visible run")
    commands.add_parser("host", help="Select Continue in the game, minimize after detecting a field")
    probe = commands.add_parser("probe", help="Test the embedded loopback on an unseen desktop")
    probe.add_argument("--seconds", type=int, default=120,
                       help="15 to 3600 seconds, or 0 with --renderer null for continuous no-user operation")
    probe.add_argument("--renderer", choices=["default", "inspect", "null"], default="default",
                       help="inspect/null use a staged mod copy and an empty profile")
    for cmd in ("status", "minimize", "restore", "stop"):
        commands.add_parser(cmd)
    argv = sys.argv[1:]
    if argv and argv[0] in ("-nogui", "--nogui"):
        argv = ["coop", *argv]
    args = parser.parse_args(argv)
    try:
        if args.cmd == "coop":
            if args.nogui and args.world == "host":
                coop.error("-nogui cannot be combined with --world host. Choose headless, private or off.")
            options = {"players":True} if args.players else {}
            if args.hide_host:
                options["hide_host"] = True
            if args.project_client:
                options["project_client"] = True
            return coop_launch.run(args.world, launch, check_only=args.check_only, nogui=args.nogui, **options)
        if args.cmd == "headless-report":
            result = render_report(RUNTIME, mode="headless", run_name=args.run).get("null")
            print(json.dumps(result, indent=2))
            return 0 if result and result["passed"] else 1
        if args.cmd == "headless":
            if args.seconds < 0:
                parser.error("--seconds cannot be negative")
            if args.project_client or args.release_selection or args.early_cpu or args.scene_readers or args.mesh_tick:
                return launch("headless",args.seconds,"null",project_client=args.project_client,
                              release_selection=args.release_selection,early_cpu=args.early_cpu,
                              scene_readers=args.scene_readers, mesh_tick=args.mesh_tick)
            return launch("headless", args.seconds, "null")
        if args.cmd == "render-pause-report":
            report = presentation_report(RUNTIME,args.run,read_render_trace)
            print(json.dumps(report, indent=2))
            return 0 if report["passed"] else 1
        if args.cmd == "render-report":
            results = render_report(RUNTIME, run_name=args.run)
            print(json.dumps(results, indent=2))
            return 0 if results else 1
        if args.cmd == "save-status":
            print(json.dumps(save_status(), indent=2))
            return 0
        if args.cmd == "save-backup":
            from winhost import check_processes
            check_processes(require_steam=False)
            isolation.ensure_directory(RUNTIME)
            with server_save.owner() as owner:
                record = checkpoint(owner, "manual")
            print(json.dumps(record, indent=2))
            return 0 if record["slots"] else 1
        if args.cmd == "check":
            isolation.prepare()
            host_log.info(f"Verified build {isolation.BUILD}\nSave path: {isolation.SAVE}\nProject slots: {slots()}")
            return 0
        if args.cmd == "setup" and args.steamcmd:
            from winhost import check_processes
            check_processes()
            isolation.verify_build()
            with coop_launch.steam_session(isolation.ROOT):
                return launch("setup", 0)
        if args.cmd in ("setup", "host", "probe"):
            if (args.cmd == "probe" and not 15 <= args.seconds <= 3600
                    and not (args.renderer == "null" and args.seconds == 0)):
                parser.error("--seconds must be between 15 and 3600, or 0 with --renderer null")
            return launch(args.cmd, getattr(args, "seconds", 0), getattr(args, "renderer", "default"))
        return command(args.cmd)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        starting = args.cmd in ("coop", "headless", "host", "probe", "setup")
        if starting and not isinstance(exc, host_log.RuntimeFailure):
            host_log.critical(exc)
        else:
            host_log.error(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
