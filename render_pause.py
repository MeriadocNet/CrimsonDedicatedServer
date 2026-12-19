"""One-shot D3D12 Present experiment. Only monitor samples enter this module."""
from dataclasses import dataclass
import json
from math import isfinite
import re
import time
import isolation


MIN_SAMPLES = 8
MIN_FLIPS = 2
SWITCH_SAMPLES = 2
MAX_SECONDS = 15


def presentation_report(directory, run_name, read_trace):
    """Recompute the observed outcome without opening a game or trusting a stale report."""
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}",run_name):
        raise ValueError("Invalid presentation run name")
    path = directory / (run_name + ".jsonl")
    isolation.check_entry(directory)
    isolation.check_entry(path)
    probe = PauseProbe()
    tag = terminal = requested = released = None
    stalled = 0
    code = None
    with path.open(encoding="utf-8") as log:
        for line in log:
            row = json.loads(line)
            identity = (row.get("run"),row.get("game_pid"),row.get("mode"),row.get("build"))
            if tag is None:
                tag = identity
            if (tag != identity or not isinstance(tag[0],str) or not re.fullmatch("[a-f0-9]{32}",tag[0])
                    or tag[0][:8] != run_name[-8:] or tag[2] not in ("render-pause","render-pause-project")
                    or tag[3] != "1.0.0.4090" or terminal):
                raise ValueError("Invalid or mixed presentation records")
            phase = row.get("phase")
            if phase == "monitoring":
                action = probe.observe(row)
                if action == "request":
                    requested = row["elapsed_s"]
                if action == "release":
                    released = row["elapsed_s"]
            elif phase in ("blocked","close_timeout","exited"):
                terminal = phase
                code = row.get("exit_code")
            elif phase != "closing":
                raise ValueError("Invalid presentation phase")
            if (phase in ("monitoring","closing") and requested is not None and row.get("field") == "field_bound"
                    and row.get("clock_delta_ms") == row.get("timer_deadline_delta_ms") == row.get("present_delta") == 0):
                stalled += 1
    status, events = read_trace(path.with_suffix(".render.log"))
    receipt = events.get("presentation_restored")
    confirmed = (status == "ok" and set(events) == {"presentation_waiting", "presentation_restored"}
                 and receipt is not None and 0 < receipt[1] <= 15100)
    observed = probe.summary()
    return dict(observed, file=path.name, phase=terminal, request_s=requested, release_s=released,
                stalled_samples=stalled, worker_confirmed=confirmed,
                passed=bool(confirmed and observed["passed"] and terminal=="exited" and type(code) is int and code==0))


def _positive(value):
    return type(value) is int and value > 0


def _world_error(row):
    if row.get("phase", "monitoring") != "monitoring":
        return "not_monitoring"
    if not _positive(row.get("sample")):
        return "missing_sample"
    if row.get("graphics") != "D3D12":
        return "device_changed"
    if not _positive(row.get("slots")):
        return "no_save"
    if row.get("loopback_verified") is not True or row.get("field") != "field_bound":
        return "world_lost"
    if row.get("field_paused") is not False:
        return "world_paused_or_unknown"
    if not _positive(row.get("clock_delta_ms")):
        return "clock_not_advancing"
    if not _positive(row.get("timer_deadline_delta_ms")):
        return "timer_not_advancing"
    # Monitor clears this field on any change in the actor/scene binding.
    if type(row.get("event_flip")) is not bool:
        return "binding_unconfirmed"
    return None


@dataclass
class _Window:
    samples: int = 0
    flips: int = 0
    clock_ms: int = 0
    timer_ms: int = 0
    presents: int = 0
    gpu_count: int = 0
    gpu_total: float = 0
    gpu_peak: float | None = None

    def add(self, row):
        # Exclude the incoming boundary delta from within-window totals.
        if self.samples:
            self.flips += row["event_flip"]
            self.clock_ms += row["clock_delta_ms"]
            self.timer_ms += row["timer_deadline_delta_ms"]
            self.presents += row["present_delta"]
        self.samples += 1
        gpu = row.get("gpu_percent")
        value = gpu.get("3d") if isinstance(gpu, dict) else None
        if type(value) in (int, float) and 0 <= value <= 100:
            self.gpu_count += 1
            self.gpu_total += value
            self.gpu_peak = value if self.gpu_peak is None else max(self.gpu_peak, value)

    @property
    def verified(self):
        return self.samples >= MIN_SAMPLES and self.flips >= MIN_FLIPS

    def summary(self):
        return dict(samples=self.samples, event_flips=self.flips, intervals=max(0, self.samples-1),
                    clock_ms=self.clock_ms if self.samples > 1 else None,
                    timer_deadline_ms=self.timer_ms if self.samples > 1 else None,
                    present_delta=self.presents if self.samples > 1 else None,
                    gpu3d_samples=self.gpu_count, gpu3d_peak_pct=self.gpu_peak,
                    gpu3d_mean_pct=self.gpu_total / self.gpu_count if self.gpu_count else None)


class PauseProbe:
    """Call once per monitor tick. The caller also releases on shutdown.

    The real-time deadline is checked on every call. Logged elapsed_s and a
    sample limit also bound replay. A missing observation never implies zero.
    """

    def __init__(self):
        self.requested = self.released = self.restored = False
        self._reason = "waiting_for_world"
        self._baseline = _Window()
        self._suppressed = _Window()
        self._last = self._last_elapsed = None
        self._start = self._start_elapsed = None
        self._ticks = 0

    def _release(self, reason):
        self.released = True
        self._reason = reason
        return "release"

    def observe(self, sample):
        if self.restored:
            return None
        index = sample.get("sample")
        elapsed = sample.get("elapsed_s")
        error = _world_error(sample)
        if "elapsed_s" in sample and (type(elapsed) not in (float, int) or not isfinite(elapsed) or elapsed < 0):
            error, elapsed = "invalid_timestamp", None
        gap = self._last is not None and index != self._last + 1
        if self._last_elapsed is not None and (elapsed is None or elapsed <= self._last_elapsed):
            gap = True
        self._last = index if _positive(index) else None
        self._last_elapsed = elapsed
        enabled, delta = sample.get("present_enabled"), sample.get("present_delta")
        presenting = enabled is True and _positive(delta)

        if not self.requested:
            if gap or error or not presenting:
                self._baseline = _Window()
            if error or not presenting:
                self._reason = error or "present_unconfirmed"
                return None
            self._baseline.add(sample)
            self._reason = "waiting_for_baseline"
            if not self._baseline.verified:
                return None
            self.requested = True
            self._start = time.monotonic()
            self._start_elapsed = elapsed
            self._reason = "switching"
            return "request"

        if gap:
            error = "sample_gap"
        if self.released:
            # A later recovery is worth reporting even when the experiment
            # already failed. It cannot erase the reason for that failure.
            if self._reason == "awaiting_restore" and error:
                self._reason = error
            if (sample.get("phase", "monitoring") == "monitoring"
                    and sample.get("graphics") == "D3D12" and presenting):
                self.restored = True
                if self._reason == "awaiting_restore":
                    self._reason = "verified"
            return None

        self._ticks += 1
        if error:
            return self._release(error)
        if (self._ticks >= MAX_SECONDS or time.monotonic() - self._start >= MAX_SECONDS or
                self._start_elapsed is not None and elapsed - self._start_elapsed >= MAX_SECONDS):
            return self._release("timeout")
        if self._ticks <= SWITCH_SAMPLES:
            return None
        if enabled is not False or type(delta) is not int or delta != 0:
            return self._release("present_not_suppressed")
        self._suppressed.add(sample)
        if self._suppressed.verified:
            return self._release("awaiting_restore")
        self._reason = "measuring"
        return None

    def summary(self):
        return dict(requested=self.requested, released=self.released, restored=self.restored,
                    passed=self._reason == "verified", reason=self._reason,
                    baseline=self._baseline.summary(), suppressed=self._suppressed.summary(),
                    gpu3d_samples=self._suppressed.gpu_count, gpu3d_peak_pct=self._suppressed.gpu_peak,
                    scope="D3D12 Present only. Rendering and GPU work may continue.")
