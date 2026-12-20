"""Aggregate a single 4090 Null trial without reading any other host files.

safe to inline: standard library only, no command-line processing or printing.
Only the current suffix counts. Monitor emits a boolean event_flip only when
the consecutive session/user/actor/field/scene/level bindings match. Its
absence breaks the suffix; the next baseline contributes no interval.

verified requires 120 seconds of final-world motion plus *current* admission
or full occupancy. Existing JSONL snapshots usually omit CanInvite and Utc.
admitted_s counts only explicit historical admission/full observations, not
an inference from the present. No result proves an actual remote connection.
"""
from datetime import datetime
import json
from pathlib import Path
import re
import stat


def _trial_number(value):
    return type(value) in (float, int) and 0 <= value < 10**13


def _trial_positive(value):
    return type(value) is int and 0 < value < 2**64


def _trial_admission(net):
    limit, online, synced = (net.get(k) for k in ("Capacity", "Online", "SyncedGuests"))
    if not (net.get("State") in ("waiting", "active", "lobby")
            and net.get("HostState") == "field_bound"
            and all(net.get(k) is True for k in ("HostReady", "HostRunning", "PlayerSaves", "HideHost", "OpenJoin"))
            and type(limit) is int and 2 <= limit <= 16
            and all(type(n) is int and 0 <= n <= limit for n in (online, synced))):
        return False, False
    # The same player may have both a TCP seat and a confirmed game link.
    full = max(online, synced) == limit
    return (not full and net.get("CanInvite") is True,
            full and net.get("CanInvite", False) is False)


def _trial_live(net, now, run, pid, server):
    try:
        stamp = datetime.fromisoformat(net["Utc"])
        return (stamp.tzinfo is not None and abs(now - stamp.timestamp()) < 6
                and net.get("State") in ("waiting", "active", "lobby")
                and net.get("WorldRun") == run
                and _trial_positive(net.get("HostPid")) and net["HostPid"] == pid
                and _trial_positive(net.get("Pid")) and net["Pid"] == server)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def summarize_trial(history: Path, net: dict, now: float) -> dict:
    """Never return identifiers, paths, raw state, coordinates or exception text."""
    result = dict(valid=False, active=False, verified=False, loaded=False, can_invite=False,
                  full=False, steady_s=0, admitted_s=0, clock_ms=0, timer_ms=0,
                  events=0, tiles=0, samples=0)
    if not isinstance(net, dict) or not _trial_number(now):
        return result
    run = pid = server = admitted = None
    last_index = last_at = last_elapsed = None
    bound = samples = clock = timer = events = tiles = 0
    steady = 0
    loaded = conflict = ended = False
    try:
        path = Path(history)
        entry = path.lstat()
        if (path.suffix.lower() != ".jsonl" or not stat.S_ISREG(entry.st_mode)
                or entry.st_nlink != 1 or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return result
        with path.open("rb") as stream:
            while line := stream.readline(262145):
                if len(line) > 262144 or not line.endswith(b"\n"):
                    return result
                row = json.loads(line)
                if not isinstance(row, dict):
                    return result
                if run is None:
                    run, pid = row.get("run"), row.get("game_pid")
                if not (isinstance(run, str) and re.fullmatch("[a-f0-9]{32}", run)
                        and row.get("run") == run and _trial_positive(row.get("game_pid"))
                        and row["game_pid"] == pid):
                    return result
                phase = row.get("phase")
                if phase in ("closing", "close_timeout", "exited", "blocked"):
                    ended = True
                    continue
                if ended or phase != "monitoring":
                    return result
                index, at, elapsed = (row.get(k) for k in ("sample", "time", "elapsed_s"))
                if not (_trial_positive(index) and _trial_number(at) and _trial_number(elapsed)
                        and at > elapsed):
                    return result
                coop = row.get("coop")
                if not isinstance(coop, dict):
                    coop = {}
                listener = coop.get("Pid")
                flip = row.get("event_flip")
                adjacent = (last_index is not None and index == last_index + 1 and type(flip) is bool
                            and 0 < elapsed - last_elapsed < 6 and 0 < at - last_at < 6)
                conflict |= (row.get("graphics") in ("D3D12", "Vulkan")
                             or row.get("present_delta") is not None or row.get("present_enabled") is not None)
                count = row.get("terrain_bound_count")
                tiles = count if type(count) is int and 0 <= count <= 25 else 0
                final = (not conflict and row.get("mode") == "headless" and row.get("build") == "1.0.0.4090"
                         and row.get("requested_renderer") == "null" and row.get("graphics") == "Null"
                         and row.get("field") == "field_bound" and row.get("field_paused") is False
                         and tiles == 25 and _trial_positive(row.get("slots"))
                         and all(row.get(k) is True for k in ("project_client", "project_save_locked",
                                                              "loopback_verified", "project_scene_ready")))
                bound = (bound + 1 if adjacent else 1) if final else 0
                loaded |= bound >= 8  # Same field dwell as WorldEvidence.
                delta, deadline = row.get("clock_delta_ms"), row.get("timer_deadline_delta_ms")
                moving = (final and row.get("null_world_verified") is True
                          and row.get("cpu_frame_clock") is True and row.get("clock_status") == "advancing"
                          and _trial_positive(delta) and _trial_positive(deadline) and _trial_positive(listener))
                if not moving or not adjacent or listener != server:
                    samples = clock = timer = events = 0
                    admitted = None
                if moving:
                    if samples:
                        clock += delta
                        timer += deadline
                        events += flip
                    else:
                        steady = elapsed
                    samples += 1
                    if any(_trial_admission(coop)):
                        if admitted is None:
                            admitted = elapsed
                    else:
                        admitted = None
                last_index, last_at, last_elapsed, server = index, at, elapsed, listener
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        return result
    if run is None:
        return result
    result.update(valid=True, loaded=loaded and not conflict)
    if ended or last_index is None:
        return result
    active = (abs(now - last_at) < 6 and _trial_positive(server)
              and _trial_live(net, now, run, pid, server))
    invite, full = _trial_admission(net) if active else (False, False)
    # elapsed_s is the supervisor's monotonic clock, rounded to centiseconds.
    duration = round(last_elapsed - steady, 6) if samples else 0
    result.update(active=active, can_invite=invite, full=full, steady_s=duration,
                  admitted_s=round(last_elapsed - admitted, 6) if admitted is not None else 0,
                  samples=samples, tiles=tiles, clock_ms=clock, timer_ms=timer, events=events,
                  verified=(active and (invite or full) and result["loaded"]
                            and samples >= 8 and events >= 2 and duration >= 120))
    return result
