"""Sample only the game child. Liveness, field binding and admission are distinct."""
from hashlib import blake2b
from math import floor, isfinite
from secrets import token_bytes
from struct import iter_unpack, unpack_from
from typing import NamedTuple
from uuid import uuid4

from coop_host_sample import host_sample
from server_native import SERVER_NET_SLOT, snapshot
from world import field_state, memory_reader, read_flag


_DEVICE_SLOT = 0x6FC35B8
_NULL_TABLE = 0x62AADC8
_NULL_METHODS = {
    b"CDNULL01": ((0x140, 0x3D1AB20),),
    b"CDNULL02": ((0x140, 0x3D1AB20), (0x168, 0x3D1B0E0)),
    b"CDNULL03": ((0x140, 0x3D1AB20), (0x168, 0x3D1B0E0), (0x148, 0x3D1AC30)),
}


def _present(base, number, device, observe):
    """Read the primary D3D12 swap chain while its identity remains stable."""
    try:
        if not 1 <= number(device + 0x340, 4) <= 64:
            return
        chains = number(device + 0x338)
        swap = number(chains)
        if (number(swap) != base + 0x6314950 or number(swap + 0x40) != device
                or number(swap + 0x48, 4) != 0):
            return
        dxgi = number(swap + 0xA8)
        if not 0x10000 <= dxgi < 2**47:
            return
        enabled = read_flag(number, swap + 0x81)
        # 0x3DB8C4B increments this after 0x4324390 returns from Present.
        # It counts completed calls even when the window is occluded.
        count = number(swap + 0x68)
        if (number(base + _DEVICE_SLOT) == device and number(device + 0x338) == chains
                and number(chains) == swap and number(swap + 0xA8) == dxgi):
            observe((device, swap, dxgi), count, enabled)
    except OSError:
        return


def _null_layout_copy(base, device, table, read, number):
    """Match exactly the 4090 Null device methods replaced by this adapter version."""
    original = base + _NULL_TABLE
    size = 0x418
    try:
        if not 0x10000 + 16 <= table <= 2**47 - size or number(device + 0x10, 1) != 1:
            return False
        copy = read(table - 16, 16 + size)
        methods = _NULL_METHODS.get(bytes(copy[:8]))
        if len(copy) != 16 + size or not methods:
            return False
        # Include the RTTI pointer immediately preceding both method tables.
        normalized = bytearray(copy[8:])
        stock = read(original - 8, 8 + size)
        if len(stock) != len(normalized):
            return False
        originals = {base + rva for _, rva in methods}
        replacements = set()
        for offset, rva in methods:
            slot = 8 + offset
            method = unpack_from("<Q", normalized, slot)[0]
            if (unpack_from("<Q", stock, slot)[0] != base + rva
                    or method in originals or method in replacements
                    or device <= method <= device + 0x58
                    or base + _DEVICE_SLOT <= method < base + _DEVICE_SLOT + 8
                    or table - 16 <= method < table + size or original - 8 <= method < original + size):
                return False
            replacements.add(method)
            normalized[slot:slot + 8] = stock[slot:slot + 8]
        if normalized != stock:
            return False
        for method in replacements:
            number(method, 1)  # Check readability without invoking the method.
        return (number(device + 0x58, 1) == 1 and number(device + 0x10, 1) == 1
                and number(device) == table and number(base + _DEVICE_SLOT) == device)
    except OSError:
        # Unknown tables are optional evidence. A failed check stays unknown.
        return False


def graphics(base, read, observe=None):
    """Check the device object, not just the requested backend setting."""
    number = memory_reader(read)
    try:
        device = number(base + _DEVICE_SLOT)
        if not device:
            return "uninitialized"
        table = number(device)
        api = number(device + 0x58, 1)
        backend = {(1, _NULL_TABLE): "Null", (2, 0x63144F0): "D3D12",
                   (3, 0x6314D30): "Vulkan"}.get((api, table - base), "unknown")
        if backend == "unknown" and api == 1 and _null_layout_copy(base, device, table, read, number):
            return "Null"
        if backend == "D3D12" and observe is not None:
            _present(base, number, device, observe)
        return backend
    except OSError:
        return "unreadable"


def _clock_reading(base, read):
    # The game's Timer thread services a real-time heap and a scaled-time
    # heap. Only the latter is relevant for detecting a paused host.
    buf = read(base + 0x6FC1970, 0x58)
    if len(buf) != 0x58:
        raise OSError("short clock read")
    accumulated, origin, wall = unpack_from("<QQ8xQ", buf, 0x38)
    counters = origin, accumulated, wall
    if buf[1] != 1:
        return None, "not_ready", counters
    if not origin:
        return None, "no_origin", counters
    return (origin, accumulated // 1000, wall), "first_sample", counters


def clock(base, read):
    return _clock_reading(base, read)[0]


class _FrameRefs(NamedTuple):
    """Private, transient references used only to reject changes during a read."""
    world: int
    manager: int | None = None
    typed: bool | None = None
    actor: int | None = None
    owner: int | None = None
    linked: int | None = None
    frame: int | None = None

    @property
    def manager_link(self):
        return self.linked == self.manager if self.linked is not None else None


def _frame_refs(base, read):
    number = memory_reader(read)

    def pointer(address):
        try:
            value = number(address)
            if not value or 0x10000 <= value < 2**47:
                return value
        except OSError:
            pass
        return None

    world = pointer(base + 0x70AA5B0)
    if not world:
        return None if world is None else _FrameRefs(0)
    manager = pointer(world + 0x30)
    table = pointer(manager) if manager else manager
    typed = table == base + 0x5BA22C0 if table is not None else None
    if not typed:
        return _FrameRefs(world, manager, typed)
    actor = pointer(manager + 0x50)
    owner = pointer(world + 0x20)
    linked = pointer(owner + 0x1150) if owner else owner
    frame = pointer(world + 8) if linked == manager else None
    return _FrameRefs(world, manager, typed, actor, owner, linked, frame)


def _frame_durations(refs, read):
    # The three floating-point values are one snapshot in seconds. They may
    # change between frames; the owning references must remain identical.
    if not refs or not refs.manager_link or refs.actor is None or not refs.frame or refs.frame + 0x78 > 2**47:
        return None
    try:
        raw = read(refs.frame + 0x6C, 12)
    except OSError:
        return None
    if len(raw) != 12:
        return None
    seconds = unpack_from("<fff", raw)
    if all(isfinite(value) and 0 <= value <= 15 for value in seconds):
        return tuple(round(value * 1000, 4) for value in seconds)
    return None


def _character_scene(base, actor, number):
    """Return transient references only when both components point back to this actor."""
    def reference(address):
        value = number(address)
        if not 0x10000 <= value < 2**47:
            raise OSError("invalid reference")
        return value

    try:
        table = reference(actor + 0x68)
        controller = reference(table + 0x40)
        if number(controller) != base + 0x5BA18A8 or number(controller + 8) != actor:
            return None
        slot = reference(controller + 0xB8)
        scene = reference(slot)
        if number(scene + 8) != actor:
            return None
        character = number(scene + 0x130)
        if character and not 0x10000 <= character < 2**47:
            return None
        return table, controller, slot, scene, character
    except OSError:
        return None


def _actor_progress(base, refs, read):
    """Observe the typed client actor even before a character scene is available."""
    actor = refs.actor
    if not actor or not refs.typed or not refs.manager_link:
        return {}
    number = memory_reader(read)
    try:
        if number(actor) != base + 0x5B74540:
            return {}
        scene = _character_scene(base, actor, number)
        flags = dict(actor_data_loaded=read_flag(number, actor + 0xCE),
                     actor_creation_queued=read_flag(number, actor + 0xCB),
                     actor_creation_done=read_flag(number, actor + 0xCC))
        try:
            flags["client_actor_ready"] = number(actor + 0x5E, 2) == 0x10
        except OSError:
            pass
        if scene and _character_scene(base, actor, number) == scene:
            flags["character_scene_present"] = bool(scene[-1])
        return flags if number(actor) == base + 0x5B74540 else {}
    except OSError:
        return {}


def _mesh_progress(base, refs, read, backend, field, binding, character_present):
    """Compare a bounded sample of the 4090 mesh queues on either renderer.

    Prefer the first pending queue to an empty one. The registry is shared,
    so neither a job nor an empty queue establishes character or world state.
    """
    number = memory_reader(read)
    observed = []

    def probe(address, size=8):
        # Bound the total even if every component has a separate empty queue.
        if len(observed) >= 320:
            raise OSError("mesh probe budget exhausted")
        value = number(address, size)
        if size == 8 and value and (value % 8 or not 0x10000 <= value < 2**47):
            raise OSError("invalid mesh reference")
        observed.append((address, size, value))
        return value

    def reference(address):
        value = probe(address)
        if not value:
            raise OSError("missing mesh reference")
        return value

    def confirmed(status, depth, **phases):
        # Validate the same actor, backend and field, even when there is no
        # job to inspect. Keep the transient identity out of the result.
        current_binding = None

        def observe(identity, phase, paused):
            nonlocal current_binding
            current_binding = identity

        if (any(number(a, n) != value for a, n, value in reversed(observed))
                or _frame_refs(base, read) != refs or graphics(base, read) != backend
                or field_state(base, read, observe) != field or current_binding != binding):
            return {}
        return dict(mesh_queue_status=status, mesh_queue_depth=depth, **phases)

    def pending_job(job, depth):
        if not job:
            return confirmed("pending", depth)
        cut, shrink = probe(job + 0x30), probe(job + 0x38)
        if not cut and not shrink:
            return confirmed("pending", depth)
        if ((cut and probe(cut) != base + 0x60FE608)
                or (shrink and probe(shrink) != base + 0x60FE5D0)
                or probe(job + 0x54, 1) not in (0, 1)):
            return {}
        trim = probe(job + 0x50, 4)
        cutting = probe(cut + 0x38, 1) if cut else None
        shrinking = probe(shrink + 0x38, 1) if shrink else None
        if trim > 4 or any(p is not None and p > 5 for p in (cutting, shrinking)):
            return {}
        return confirmed("typed" if cut and shrink else "pending", depth,
                         mesh_trim_state=trim, mesh_cut_phase=cutting, mesh_shrink_phase=shrinking)

    try:
        actor = refs.actor
        scene = _character_scene(base, actor, probe)
        if (not scene or bool(scene[-1]) != character_present or probe(actor) != base + 0x5B74540
                or probe(actor + 0xCE, 1) != 1):
            return {}
        hub = reference(base + 0x70AAAE8)
        registry = reference(hub)
        if (probe(registry) != base + 0x60FB138
                or reference(registry + 0x40010) != reference(base + _DEVICE_SLOT)):
            return {}
        bucket = reference(registry + 0x401C0)
        size = probe(bucket + 0x34, 4)
        if not 0 < size < 20000:
            return {}
        units = reference(bucket + 0x48)
        saw_empty = False
        for i in range(min(size, 12)):
            entry = probe(units + i * 8)
            unit = probe(entry + 8) if entry else 0
            if not unit or probe(unit) != base + 0x5B6E190:
                continue
            count = probe(unit + 0x208, 4)
            if not 0 < count < 96:
                continue
            components = reference(unit + 0x200)
            for j in range(count):
                component = probe(components + j * 8)
                if not component or probe(component) != base + 0x60FA4D0:
                    continue
                item = probe(component + 0xD8)
                queue = probe(item + 0x88) if item else 0
                if not queue:
                    continue
                depth = probe(queue + 0x10, 4)
                capacity = probe(queue + 0x14, 4)
                if not depth <= capacity <= 65535:
                    return {}
                head = probe(queue + 8, 4)
                probe(queue + 12, 4)  # Also reject a racing tail with unchanged depth.
                if not depth:
                    saw_empty = True
                    continue
                entries = reference(queue + 0x20)
                return pending_job(probe(entries + 24 * (head % capacity) + 16), depth)
        if saw_empty:
            return confirmed("empty", 0)
    except OSError:
        pass
    return {}


def _terrain_block(read, address, size):
    if address % 8 or address < 0x10000 or address + size > 2**47:
        raise OSError("invalid terrain range")
    data = read(address, size)
    if len(data) != size:
        raise OSError("short terrain read")
    return data


def _terrain_progress(base, refs, read):
    """Read the 4090 phase-12 target without retaining its position or tile references."""
    number = memory_reader(read)
    observed = []
    unknown = (None, None)

    def probe(address, size=8):
        value = number(address, size)
        observed.append((address, size, value))
        return value

    def pointer(address):
        value = probe(address)
        if value % 8 or not 0x10000 <= value < 2**47:
            raise OSError("invalid terrain reference")
        return value

    def block(address, size):
        return _terrain_block(read, address, size)

    try:
        ui = pointer(base + 0x70AA608)
        load = pointer(ui + 0x80)
        # The first word is a marker observed during this phase, not a method table.
        if (probe(load + 0x254, 1) != 12 or probe(load) != base + 0x6ED23D8
                or pointer(load + 0x1B0) != refs.manager or probe(refs.actor) != base + 0x5B74540
                or probe(refs.actor + 0xCE, 1) != 1):
            return unknown
        scene = _character_scene(base, refs.actor, probe)
        if not scene or not scene[-1]:
            return unknown
        root = pointer(pointer(load + 0x190) + 8)
        table = pointer(root)
        if (root != probe(base + 0x6FC1D90) or not 0x57F0000 < table - base < 0x6ED0000
                or probe(table + 0x230) != base + 0x403EAA0 or probe(table + 0x238) != base + 0x403EAB0):
            return unknown
        terrain = pointer(root + 0xFD0)
        depth = probe(terrain + 0x100, 4)
        if probe(terrain + 8) != root or not 1 <= depth < 64:
            return unknown
        slot = pointer(pointer(terrain + 0xF8) + (depth - 1) * 8)
        count = probe(slot + 4, 4)
        if count > 64:
            return unknown
        state = None
        if count:
            position = block(load + 0x248, 12)
            x, y, z = unpack_from("<fff", position)
            if not all(isfinite(v) and -2**36 <= v < 2**36 for v in (x, y, z)):
                return unknown
            target = floor(x / 32), floor(z / 32)
            entries = pointer(slot + 8)
            tiles = block(entries, count * 8)
            match = None
            for item, in iter_unpack("<Q", tiles):
                if not item:
                    continue
                data = block(item, 0x28)
                if unpack_from("<ii", data, 0x20) == target:
                    if match is not None or data[0] > 7:
                        return unknown
                    match, state = item, data[0]
            if match is not None:
                again = block(match, 0x28)
                if again[0] != state or unpack_from("<ii", again, 0x20) != target:
                    return unknown
            if block(entries, count * 8) != tiles or block(load + 0x248, 12) != position:
                return unknown
        if (any(number(a, n) != value for a, n, value in reversed(observed))
                or _frame_refs(base, read) != refs or field_state(base, read) != "transition"):
            return unknown
        return state, count
    except OSError:
        return unknown


def _project_terrain_count(base, read, binding):
    """Confirm the final project Null grid against the same live field twice."""
    number = memory_reader(read)

    def pointer(address):
        value = number(address)
        if value % 8 or not 0x10000 <= value < 2**47:
            raise OSError("invalid project terrain reference")
        return value

    def snapshot_grid():
        ui = pointer(base + 0x70AA608)
        load = pointer(ui + 0x80)
        # Earlier phases can already have a stable field. The ancillary flag
        # at +0x18 varies independently and does not identify the final scene.
        if number(load + 0x254, 1) != 25 or number(load) != base + 0x6ED23D8:
            return None
        root = pointer(base + 0x6FC1D90)
        table = pointer(root)
        if (number(table + 0x230) != base + 0x403EAA0 or number(table + 0x238) != base + 0x403EAB0
                or unpack_from("<IfI", _terrain_block(read, base + 0x6FC1D98, 12)) != (65, 0.5, 64)):
            return None
        physics = pointer(root + 0x2B8)
        terrain = pointer(root + 0xFD0)
        if number(terrain + 8) != root or number(terrain + 0x100, 4) != 1:
            return None
        levels = pointer(terrain + 0xF8)
        level = pointer(levels)
        if number(level + 4, 4) != 25:
            return None
        entries = pointer(level + 8)
        cells = unpack_from("<25Q", _terrain_block(read, entries, 25 * 8))
        valid = {}
        for cell in cells:
            if not cell:
                continue
            state, flag, obj, attached, tag = unpack_from("<IB11xQQ8s", _terrain_block(read, cell, 0x28))
            if state != 7 or flag == 3 or not obj or not attached:
                continue
            # Match the geometry identity used by tools/terrain_cache.py.
            owner, buffers, key, width = unpack_from("<Q16xQ8sf", _terrain_block(read, obj + 0x10, 0x2C))
            if owner == physics and buffers and key == tag and width == 32.0:
                valid[tag] = (cell, obj, attached, buffers)
        return (ui, load, root, table, physics, terrain, levels, level, entries, cells, valid)

    current = None

    def confirm(identity, phase, paused):
        nonlocal current
        current = identity

    try:
        first = snapshot_grid()
        if (first is None or snapshot_grid() != first or graphics(base, read) != "Null"
                or field_state(base, read, confirm) != "field_bound" or current != binding):
            return None
        return len(first[-1])
    except OSError:
        return None


def timer_deadline(base, read):
    def u64(at):
        return int.from_bytes(read(at, 8), "little")

    try:
        server = u64(base + SERVER_NET_SLOT)
        if not server:
            return None
        heap = u64(server + 0x68)
        if not heap:
            return None
        data, count = unpack_from("<QI", read(heap, 12))
        if data and count:
            return u64(data)
    except OSError:
        pass
    return None


class Monitor:
    def __init__(self, game):
        self.game = game
        self.last = {}
        self.active = {}
        self.streak = 0
        self.sample_id = 0
        self.previous_clock = None
        self._clock_counters = None
        self._frame_cache = None
        self.deadline = None
        self._present_sample = self._event_sample = None
        self._binding_key = token_bytes(32)
        self._coop = None
        self._mesh_binding = None
        self._mesh_remaining = 0

    def sample(self, *, include_coop=False):
        g = self.game
        self.sample_id += 1
        present = event = None
        present_enabled = field_paused = None
        cpu_frame_clock = None
        refs = durations = None
        progress = {}
        binding = fingerprint = None

        def observe_present(identity, count, enabled):
            nonlocal present, present_enabled
            present = identity, count
            present_enabled = enabled

        def observe_field(identity, phase, paused):
            nonlocal event, field_paused, binding, fingerprint
            binding = identity
            # Compare the complete binding across samples without retaining addresses.
            fingerprint = blake2b(repr(identity).encode("ascii"), key=self._binding_key).digest()
            if phase is not None:
                event = fingerprint, phase
            field_paused = paused

        try:
            base = g.image_base()
            native = snapshot(base, g.read, g.tids())
            field = field_state(base, g.read, observe_field)
            backend = graphics(base, g.read, observe_present)
            if backend in ("Null", "D3D12"):
                refs = _frame_refs(base, g.read)
            now, clock_status, counters = _clock_reading(base, g.read)
            if refs is not None:
                durations = _frame_durations(refs, g.read)
                progress = _actor_progress(base, refs, g.read)
                if refs != _frame_refs(base, g.read):
                    refs = durations = None
                    progress = {}
            deadline = timer_deadline(base, g.read) if native["status"] == "running" else None
            if backend == "Null":
                # The selector is evidence of the requested source, not of a running game clock.
                use_render_delta = read_flag(memory_reader(g.read), base + 0x7003CE8)
                if use_render_delta is not None:
                    cpu_frame_clock = not use_render_delta
        except OSError:
            native, field, backend = {"status": "unreadable"}, "unknown", "unknown"
            now = deadline = None
            refs = durations = None
            progress = {}
            counters = None
            clock_status = "unreadable"
            present = event = present_enabled = field_paused = None
        mesh = {"mesh_queue_status": "not_sampled"}
        scene_job_count = None
        if backend in ("Null", "D3D12"):
            # Standalone snapshot. A zero count does not establish readiness.
            try:
                scene_job_count = memory_reader(g.read)(base + 0x6FC1B48, 4)
            except OSError:
                pass
        # Capture a short comparison window on each confirmed field binding.
        # No continuous registry scans, no cached queue values after it ends.
        key = (backend, fingerprint) if field == "field_bound" and fingerprint is not None else None
        if self._mesh_binding != key:
            self._mesh_binding = key
            self._mesh_remaining = 3 if key else 0
        character = progress.get("character_scene_present")
        terrain_state = terrain_count = None
        if (backend in ("Null", "D3D12") and progress.get("actor_data_loaded") is True
                and character is not None and (field == "transition" or self._mesh_remaining)):
            if field == "field_bound":
                self._mesh_remaining -= 1
            mesh = _mesh_progress(base, refs, g.read, backend, field, binding, character)
            if field == "transition" and character:
                terrain_state, terrain_count = _terrain_progress(base, refs, g.read)
        present_delta = event_flip = None
        last = self._present_sample
        if present and last and present[0] == last[0] and present[1] >= last[1]:
            present_delta = present[1] - last[1]
        last = self._event_sample
        if event and last and event[0] == last[0]:
            # An even number of flips can also leave the sampled bit unchanged.
            event_flip = event[1] != last[1]
        self._present_sample, self._event_sample = present, event
        # Observe changes during startup without treating unready counters as elapsed time.
        previous = self._clock_counters
        self._clock_counters = counters
        changes = tuple(a != b for a, b in zip(previous, counters)) if (
            previous is not None and counters is not None) else (None, None, None)
        prev = self.previous_clock
        dt = wall_dt = timer_dt = None
        if now and prev:
            if now[0] != prev[0]:
                clock_status = "origin_changed"
            elif now[1] < prev[1]:
                clock_status = "accumulated_reset"
            elif now[2] < prev[2]:
                clock_status = "wall_reset"
            else:
                dt, wall_dt = now[1] - prev[1], now[2] - prev[2]
                clock_status = "advancing" if dt else "stalled"
        if deadline and self.deadline:
            timer_dt = deadline - self.deadline
        self.previous_clock, self.deadline = now, deadline
        # The separate client frame cache can move before the game clock is
        # marked ready. Never feed this diagnostic into the simulation deltas.
        cache_delta = current_cache = None
        if durations is not None and counters and counters[0]:
            cache_ms = counters[0] + counters[1] // 1000
            if cache_ms < 2**64:
                key = blake2b(repr((backend, refs)).encode("ascii"), key=self._binding_key).digest()
                if self._frame_cache and self._frame_cache[0] == key:
                    difference = cache_ms - self._frame_cache[1]
                    if 0 <= difference <= 15000:
                        cache_delta = difference
                current_cache = key, cache_ms
        self._frame_cache = current_cache
        threads = native.get("threads", {})
        current = {}
        deltas = {}
        for group, tids in threads.items():
            for tid in tids:
                cycles = g.cycles(tid)
                if cycles is None:
                    continue
                key = group, tid
                current[key] = cycles
                diff = cycles - self.last.get(key, cycles)
                if diff >= 0:
                    deltas[group] = deltas.get(group, 0) + diff
                if diff > 0:
                    self.active[key] = self.sample_id
        self.active = {k: i for k, i in self.active.items()
                       if k in current and self.sample_id - i < 10}
        self.last = current
        linked = (native["status"] == "running" and native.get("client_running")
                  and native.get("session") and all(
                      any((group, t) in self.active for t in members)
                      for group, members in threads.items()))
        self.streak = self.streak + 1 if linked else 0
        # Optional diagnostics never participate in loopback or world readiness.
        gui = getattr(g, "gui_metrics", None)
        try:
            metrics = gui() if callable(gui) else None
        except OSError:
            metrics = None
        if not isinstance(metrics, dict):
            metrics = {}
        result = dict(sample=self.sample_id, native=native, field=field,
                    present_delta=present_delta, present_enabled=present_enabled,
                    field_paused=field_paused, event_flip=event_flip,
                    cycle_delta=deltas, graphics=backend, clock_delta_ms=dt,
                    cpu_frame_clock=cpu_frame_clock, clock_status=clock_status,
                    clock_origin_present=bool(counters[0]) if counters is not None else None,
                    clock_origin_changed=changes[0], clock_accumulated_changed=changes[1],
                    clock_wall_changed=changes[2],
                    world_system=bool(refs.world) if refs is not None else None,
                    actor_manager=refs.typed if refs is not None else None,
                    controlled_actor=bool(refs.actor) if refs and refs.actor is not None else None,
                    manager_link=refs.manager_link if refs is not None else None,
                    actor_data_loaded=progress.get("actor_data_loaded"),
                    actor_creation_queued=progress.get("actor_creation_queued"),
                    actor_creation_done=progress.get("actor_creation_done"),
                    client_actor_ready=progress.get("client_actor_ready"),
                    character_scene_present=progress.get("character_scene_present"),
                    scene_job_count=scene_job_count,
                    terrain_target_state=terrain_state,
                    terrain_tile_count=terrain_count,
                    mesh_queue_status=mesh.get("mesh_queue_status", "unavailable"),
                    mesh_queue_depth=mesh.get("mesh_queue_depth"),
                    mesh_trim_state=mesh.get("mesh_trim_state"),
                    mesh_cut_phase=mesh.get("mesh_cut_phase"),
                    mesh_shrink_phase=mesh.get("mesh_shrink_phase"),
                    update_frame_ms=durations[0] if durations else None,
                    alternate_frame_ms=durations[1] if durations else None,
                    raw_frame_ms=durations[2] if durations else None,
                    frame_cache_delta_ms=cache_delta,
                    gui_cycle_delta=metrics.get("gui_cycle_delta"),
                    window_minimized=metrics.get("window_minimized"),
                    window_hung=metrics.get("window_hung"),
                    window_width=metrics.get("window_width"), window_height=metrics.get("window_height"),
                    frame_wall_delta_ms=wall_dt, timer_deadline_delta_ms=timer_dt,
                    loopback_verified=self.streak >= 3, accepting_guests=False)
        if getattr(g, "project_null", False) is True and getattr(g, "mesh_tick", False) is True:
            count = None
            if backend == "Null" and field == "field_bound" and binding is not None:
                count = _project_terrain_count(base, g.read, binding)
            result["terrain_bound_count"] = count
            result["project_scene_ready"] = count == 25
        pilot = None
        if include_coop and field == "field_bound" and binding is not None:
            pilot = host_sample(base, g.read, binding, field_paused)
        if pilot is None:
            self._coop = None
        else:
            if self._coop is None or self._coop[0] != fingerprint:
                self._coop = fingerprint, uuid4().hex
            result["coop_host"] = pilot
            result["coop_instance"] = self._coop[1]
        return result
