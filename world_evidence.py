"""Evidence from one Null run. Feed Monitor.sample() rows before shutdown."""
from dataclasses import dataclass


MIN_SAMPLES = 8  # Same field dwell as the host's auto-minimize check.
MIN_FLIPS = 2


@dataclass(frozen=True)
class _Motion:
    intervals: int = 0
    clock_ms: int = 0
    timer_ms: int = 0
    flips: int = 0

    @property
    def verified(self):
        return self.intervals >= MIN_SAMPLES - 1 and self.flips >= MIN_FLIPS

    @property
    def rank(self):
        # Keep a verified stretch even if a longer stretch has no event activity.
        return self.verified, self.intervals, self.flips


@dataclass(frozen=True)
class _NoUser:
    """Session activity only. A positive timer delta cannot establish a world."""

    last: int = 0
    samples: int = 0
    timer: tuple[int, int] | None = (0, 0)
    clock: tuple[int, int] | None = (0, 0)

    def extend(self, index, sample):
        if not self.samples or index != self.last + 1:
            return _NoUser(index, 1)  # Deltas at the boundary belong to the prior state.

        def add(previous, delta):
            # Report a whole-span total only with complete coverage of this series.
            if previous is None or type(delta) is not int:
                return None
            count, total = previous
            return count + (delta > 0), total + max(0, delta)

        return _NoUser(index, self.samples + 1,
                       add(self.timer, sample.get("timer_deadline_delta_ms")),
                       add(self.clock, sample.get("clock_delta_ms")))

    def summary(self):
        timer, timer_ms = self.timer if self.samples > 1 and self.timer else (None, None)
        clock, clock_ms = self.clock if self.samples > 1 and self.clock else (None, None)
        return dict(longest_samples=self.samples,
                    timer_positive_intervals=timer, timer_positive_ms=timer_ms,
                    clock_positive_intervals=clock, clock_positive_ms=clock_ms)


class WorldEvidence:
    """Record the strongest continuous evidence, never sum across transitions.

    Only Monitor's D3D12 path reads the swap chain. Even a measured zero
    conflicts with a Null-only run. An absent counter stays unknown. PDH 3D
    readings cover all Null samples and cannot establish device or world state.
    """

    def __init__(self):
        self._conflict = False
        self._presents = None
        self._gpu_samples = 0
        self._gpu_peak = None
        self._longest = 0
        self._best = _Motion()
        self._no_user = self._longest_no_user = _NoUser()
        self._reset()

    def _reset(self):
        self._last = None
        self._bound = 0
        self._motion = _Motion()

    def observe(self, sample):
        if sample.get("phase", "monitoring") != "monitoring":
            self._no_user = _NoUser()
            self._reset()
            return

        api = sample.get("graphics")
        present = sample.get("present_delta")
        if api in ("D3D12", "Vulkan") or present is not None or sample.get("present_enabled") is not None:
            self._conflict = True
        if type(present) is int and present >= 0:
            self._presents = (self._presents or 0) + present

        gpu = sample.get("gpu_percent")
        value = gpu.get("3d") if isinstance(gpu, dict) else None
        if api == "Null" and type(value) in (int, float) and 0 <= value <= 100:
            self._gpu_samples += 1
            self._gpu_peak = value if self._gpu_peak is None else max(self._gpu_peak, value)

        index = sample.get("sample")
        linked = (api == "Null" and sample.get("loopback_verified") is True
                  and type(index) is int and index >= 1)
        native = sample.get("native")
        if (linked and sample.get("field") == "no_user" and isinstance(native, dict)
                and native.get("session") is True and native.get("user") is False):
            self._no_user = self._no_user.extend(index, sample)
            if self._no_user.samples > self._longest_no_user.samples:
                self._longest_no_user = self._no_user
        else:
            self._no_user = _NoUser()

        # Project 4090 may bind an intermediate field for over 15 seconds.
        # Current project samples explicitly confirm final loading and physics.
        # Earlier histories and the independent profile have no such reading.
        if (not linked or sample.get("field") != "field_bound" or sample.get("field_paused") is not False
                or sample.get("project_scene_ready", True) is not True):
            self._reset()
            return

        # Monitor only reports a boolean flip across two readings of the
        # same session, user, actor, field, scene and level. Skip boundary deltas.
        flip = sample.get("event_flip")
        if self._last is None or index != self._last + 1 or type(flip) is not bool:
            self._reset()
        self._last = index
        self._bound += 1
        self._longest = max(self._longest, self._bound)

        clock = sample.get("clock_delta_ms")
        timer = sample.get("timer_deadline_delta_ms")
        if (self._bound == 1 or type(clock) is not int or clock <= 0
                or type(timer) is not int or timer <= 0):
            self._motion = _Motion()
            return
        old = self._motion
        self._motion = _Motion(old.intervals + 1, old.clock_ms + clock,
                               old.timer_ms + timer, old.flips + flip)
        if self._motion.rank > self._best.rank:
            self._best = self._motion

    @property
    def live(self):
        """Current segment only. Revoke immediately on pause, gap or transition."""
        return not self._conflict and self._bound >= MIN_SAMPLES and self._motion.verified

    def summary(self):
        best = self._best
        return dict(loaded=not self._conflict and self._longest >= MIN_SAMPLES,
                    advancing=not self._conflict and best.verified,
                    longest_bound_samples=self._longest, moving_intervals=best.intervals,
                    clock_ms=best.clock_ms if best.intervals else None,
                    timer_deadline_ms=best.timer_ms if best.intervals else None,
                    event_flips=best.flips if best.intervals else None,
                    renderer_conflict=self._conflict, present_delta=self._presents,
                    gpu3d_samples=self._gpu_samples, gpu3d_peak_pct=self._gpu_peak,
                    no_user=self._longest_no_user.summary())
