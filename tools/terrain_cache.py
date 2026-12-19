"""Local 4090 D3D12 terrain precomputation for the locked project save.

Run as a standalone command. A private launch writes only to Pending until
the launcher has confirmed a clean exit and an unchanged save checkpoint.
The old CDphys01 format does not identify a save. Only use install() with a
known source version, never infer that version from the tile coordinates.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import threading
import uuid

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import isolation
import server
import server_save
from monitor import graphics
from world import field_state, memory_reader


MAGIC = b"CDphys01"
CONFIG = struct.pack("<IfI", 65, 0.5, 64)
POINTS = 65 * 65
WIDTHS = (4, 1, 4, 4)
SIZE = len(MAGIC) + 8 + len(CONFIG) + POINTS * sum(WIDTHS) + 32
GRID_TILES = 25
TILES = 100  # One private load can visit several independent grids.


def validate(payload: bytes) -> tuple[int, int]:
    """Check a complete CDphys01 record, including the four contiguous lanes."""
    if (type(payload) is not bytes or len(payload) != SIZE or payload[:8] != MAGIC
            or payload[16:28] != CONFIG or hashlib.sha256(payload[:-32]).digest() != payload[-32:]):
        raise ValueError("Invalid 4090 terrain record")
    if not all(math.isfinite(h) for h, in struct.iter_unpack("<f", memoryview(payload)[28:28 + 4 * POINTS])):
        raise ValueError("Non-finite terrain height")
    return struct.unpack_from("<ii", payload, 8)


def _name(payload):
    x, z = validate(payload)
    return f"{x}_{z}.phys"


def _directory(path, *, create=False):
    root = isolation.ROOT
    if (isolation.BUILD != "1.0.0.4090" or isolation.DATA != root / "ServerData"
            or root.resolve(strict=True) != root or ".." in path.relative_to(isolation.DATA).parts):
        raise ValueError("Unexpected project layout")
    isolation.check_entry(root)
    if create:
        isolation.ensure_directory(path)
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        isolation.check_entry(current)
        if not current.is_dir() or current.resolve(strict=True) != current:
            raise ValueError("Unexpected cache directory")
    return path


def _read(path, limit):
    isolation.check_entry(path)
    before = path.lstat()
    if not path.is_file() or before.st_size > limit:
        raise ValueError("Invalid local file")
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("Changed local file")
        data = stream.read(limit + 1)
    isolation.check_entry(path)
    after = path.lstat()
    if (len(data) != before.st_size or not os.path.samestat(before, after)
            or after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns):
        raise ValueError("Unstable local file")
    return data


def _record(name):
    data = json.loads(_read(_directory(isolation.DATA / "Runtime") / name, 262144))
    if not isinstance(data, dict):
        raise ValueError("Invalid launcher record")
    return data


def _version(*stages):
    row = _record("save-checkpoint.json")
    value = row.get("version")
    if (row.get("stage") not in stages or type(row.get("slots")) is not int or row["slots"] < 1
            or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)):
        raise ValueError("A matching project save checkpoint is required")
    return value


def _put(directory, payload):
    target = directory / _name(payload)
    if os.path.lexists(target):
        if _read(target, SIZE) != payload:
            raise ValueError("Conflicting local terrain records")
        return False
    temporary = directory / (uuid.uuid4().hex + ".tmp")
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if _read(temporary, SIZE) != payload:
            raise ValueError("Unstable local terrain record")
        temporary.rename(target)  # Windows rename rejects an existing destination.
    finally:
        temporary.unlink(missing_ok=True)
    return True


def _destination(version):
    return _directory(isolation.DATA / "TerrainCache" / "4090" / version, create=True)


def install(payload: bytes, version: str) -> bool:
    """Install an operator-verified old record. Return False for an identical copy."""
    validate(payload)
    try:
        with server_save.owner():
            current = _version("after_exit", "manual")
            if version != current:
                raise ValueError("Mismatched project checkpoint")
            return _put(_destination(current), payload)
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("Terrain import failed. Check the save version and cache integrity.") from None


def _pending(version, run, *, create=False):
    if not isinstance(run, str) or not re.fullmatch("[0-9a-f]{32}", run):
        raise ValueError("Invalid private run")
    return _directory(isolation.DATA / "TerrainCache" / "Pending" / "4090" / version / run, create=create)


def _require_absent(pid):
    # Enumerate only. Never open a process or issue a shutdown request.
    from winhost import entries
    saw_self = False
    for proc in entries(False):
        if proc.pid == pid or proc.exe.casefold() == isolation.EXE.name.casefold():
            raise RuntimeError("A game or the original process is still present")
        saw_self |= proc.pid == os.getpid()
    if not saw_self:
        raise RuntimeError("Incomplete process list")


def _confirm_timeout(status, pid, version):
    if (type(pid) is not int or not 0 < pid <= 0xFFFFFFFF or type(status.get("game_pid")) is not int
            or status["game_pid"] != pid or status.get("phase") != "close_timeout"
            or status.get("game_exit_confirmed") is not False or "exit_code" in status):
        raise ValueError("Mismatched private timeout")
    _require_absent(pid)
    # Do not create a new backup to fill in missing evidence. Compare the
    # previously saved tree with the project tree under its exclusive lock.
    current = server_save._snapshot(isolation.SAVE)
    backup = server_save._snapshot(isolation.DATA / "SaveBackups" / version)
    if (current[0] != version or not current[1] or backup[:2] != current[:2]
            or server_save._snapshot(isolation.SAVE) != current):
        raise ValueError("Unstable or changed project save")
    _require_absent(pid)


def publish_pending(*, expected_run=None, confirmed_timeout=None) -> int:
    """Check an exited run, or a specifically confirmed timeout with matching local backups."""
    try:
        with server_save.owner() as owner:
            stages = ("after_exit",) if confirmed_timeout is None else ("after_exit", "before_start")
            version = _version(*stages)
            status = _record("status.json")
            run = status.get("run")
            if (status.get("mode") != "private" or status.get("requested_renderer") != "default"
                    or status.get("project_save_locked") is not True or status.get("build") != isolation.BUILD
                    or expected_run is not None and run != expected_run):
                raise ValueError("Unconfirmed private launch")
            if confirmed_timeout is None and (status.get("phase") != "exited"
                    or type(status.get("exit_code")) is not int or status["exit_code"] != 0):
                raise ValueError("Unconfirmed private exit")
            source = _pending(version, run)
            if confirmed_timeout is not None:
                _confirm_timeout(status, confirmed_timeout, version)
                # A timeout leaves the launcher at before_start. Only after
                # matching the pre-existing backup and the absent process
                # can we finish the missing save check under this same lock.
                if _record("save-checkpoint.json").get("stage") == "before_start":
                    verified = server.checkpoint(owner, "after_exit", require_slots=True)
                    if verified["version"] != version or _version("after_exit") != version:
                        raise ValueError("Save changed after the private launch")
            batch = {}
            for path in source.iterdir():
                if len(batch) >= TILES or path.suffix != ".phys":
                    raise ValueError("Unexpected pending contents")
                data = _read(path, SIZE)
                if _name(data) != path.name:
                    raise ValueError("Misnamed pending record")
                batch[path.name] = data
            if not batch:
                raise ValueError("No captured terrain")
            destination = _destination(version)
            for name, payload in batch.items():
                if os.path.lexists(destination / name) and _read(destination / name, SIZE) != payload:
                    raise ValueError("Conflicting terrain")
            for payload in batch.values():
                _put(destination, payload)
            return len(batch)
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("Pending terrain retained. Check the private exit, save version and local records.") from None


def _block(read, address, length):
    if address < 0x10000 or address + length > 2**47 or not 0 < length <= 0x8000:
        raise OSError("Invalid read range")
    data = read(address, length)
    if len(data) != length:
        raise OSError("Incomplete read")
    return data


def _grid(base, read):
    number = memory_reader(read)
    field = field_state(base, read)
    if field not in ("transition", "field_bound") or graphics(base, read) != "D3D12":
        return None
    load = number(number(base + 0x70AA608) + 0x80)
    phase = number(load + 0x254, 1)
    if not phase or _block(read, base + 0x6FC1D98, 12) != CONFIG:
        return None
    root = number(base + 0x6FC1D90)
    table = number(root)
    if number(table + 0x238) != base + 0x403EAB0 or number(table + 0x230) != base + 0x403EAA0:
        return None
    physics = number(root + 0x2B8)
    terrain = number(root + 0xFD0)
    if (not 0x10000 <= physics < 2**47 or physics % 8 or number(terrain + 8) != root
            or number(terrain + 0x100, 4) != 1):
        return None
    level = number(number(terrain + 0xF8))
    if number(level + 4, 4) != GRID_TILES:
        return None
    entries = number(level + 8)
    pointers = struct.unpack(f"<{GRID_TILES}Q", _block(read, entries, GRID_TILES * 8))
    return (root, terrain, level, physics, load), field, phase, entries, pointers


def _geometry(current, physics, read):
    number = memory_reader(read)
    state = number(current, 4)
    flag = number(current + 4, 1)
    if state not in (5, 6, 7) or flag == 3:
        return None
    obj, binding = number(current + 0x10), number(current + 0x18)
    if not obj or not binding or number(obj + 0x10) != physics:
        return None
    tag = _block(read, current + 0x20, 8)
    if _block(read, obj + 0x30, 8) != tag or _block(read, obj + 0x38, 4) != struct.pack("<f", 32.0):
        return None
    buffers = number(obj + 0x28)
    if not buffers:
        return None
    return state, flag, obj, binding, tag, buffers


def _lanes(buffers, read):
    # Each descriptor has a 16-byte stride. Ignore its uninitialized tail
    # both when validating the length and when comparing the two snapshots.
    descriptors = tuple(struct.iter_unpack("<QI4x", _block(read, buffers + 24, 64)))
    chunks = []
    ranges = []
    for (ptr, size), width in zip(descriptors, WIDTHS, strict=True):
        end = ptr + POINTS * width
        if (size != POINTS or ptr % width
                or any(ptr < hi and lo < end for lo, hi in ranges)):
            raise OSError("Invalid terrain channel")
        ranges.append((ptr, end))
        chunks.append(_block(read, ptr, POINTS * width))
    return descriptors, b"".join(chunks)


def _capture(base, read, seen):
    """Read the bound geometry itself, including after phase 25 has been reached."""
    grid = _grid(base, read)
    if grid is None:
        return None
    identity, _, _, _, pointers = grid
    physics = identity[3]
    for current in pointers:
        if not current:
            continue
        try:
            geometry = _geometry(current, physics, read)
            if geometry is None:
                continue
            tag, buffers = geometry[-2:]
            if (identity, tag) in seen:
                continue
            first = _lanes(buffers, read)
            if (_geometry(current, physics, read) != geometry or _lanes(buffers, read) != first
                    or _geometry(current, physics, read) != geometry or _grid(base, read) != grid):
                return None
            body = MAGIC + tag + CONFIG + first[1]
            return identity, tag, body + hashlib.sha256(body).digest()
        except OSError:
            continue  # One unavailable tile must not prevent checking the others.
    return None


class _Collector:
    def __init__(self, folder):
        self.folder = folder
        self.done = threading.Event()
        self.active = threading.Event()
        self.thread = None
        self.failed = False

    def observe(self, game, row):
        # Arm at the title to catch a short first transition between the
        # launcher's one-second samples. _grid still rejects no_actor.
        eligible = (row.get("graphics") == "D3D12" and row.get("loopback_verified") is True
                    and row.get("field") in ("no_actor", "transition", "field_bound"))
        if eligible:
            self.active.set()
        else:
            self.active.clear()
        if self.thread is None and eligible:
            self.thread = threading.Thread(target=self._sample, args=(game,), daemon=True)
            self.thread.start()

    def _sample(self, game):
        seen = set()
        try:
            base = game.image_base()
            while len(seen) < TILES and not self.done.is_set():
                if not self.active.is_set():
                    self.done.wait(0.012)
                    continue
                try:
                    result = _capture(base, game.read, seen)
                except OSError:
                    result = None
                if result is None or not self.active.is_set() or self.done.is_set():
                    self.done.wait(0.012)
                    continue
                identity, tag, data = result
                # A second grid can follow the first within the same launch.
                # Reused coordinates must still agree byte for byte.
                _put(self.folder, data)
                seen.add((identity, tag))
        except Exception:
            self.failed = True  # No path, identity or position in the thread log.

    def close(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join()


def run(seconds=90):
    """Use the launcher's existing game handle and stop sampling before it closes."""
    if type(seconds) is not int or seconds < 0:
        raise ValueError("Use a nonnegative duration")
    supervise, monitor = server.supervise, server.Monitor
    session = None

    def watch(game, mode, duration, log, run_id, renderer, save, **kwargs):
        nonlocal session
        if mode != "private" or renderer != "default" or save != isolation.SAVE or session is not None:
            raise RuntimeError("Unexpected launcher session")
        version = _version("before_start")
        pending = _pending(version, run_id, create=True)
        if any(pending.iterdir()):
            raise RuntimeError("Reused capture session")
        marker = pending / ".collecting"
        marker.touch(exist_ok=False)
        collector = _Collector(pending)
        session = run_id

        class Probe(monitor):
            def sample(self, **options):
                row = super().sample(**options)
                collector.observe(self.game, row)
                return row

        server.Monitor = Probe
        try:
            code = supervise(game, mode, duration, log, run_id, renderer, save, **kwargs)
        finally:
            server.Monitor = monitor
            collector.close()
            if not collector.failed:
                marker.unlink()
        if collector.failed:
            raise RuntimeError("Local terrain capture failed")
        return code

    server.supervise = watch
    try:
        code = server.launch("private", seconds)
    finally:
        server.supervise = supervise
    if code or session is None:
        raise RuntimeError("Private launch did not finish normally")
    return publish_pending(expected_run=session)


def main():
    cli = argparse.ArgumentParser(description="Prepare local 4090 terrain from the project private host.")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--seconds", type=int, default=90, help="Private D3D12 launch duration")
    mode.add_argument("--publish-pending", action="store_true", help="Recheck the last private exit without launching")
    cli.add_argument("--confirmed-timeout", type=int, metavar="PID",
                     help="With --publish-pending only. Verify a timed-out process is gone and the save matches its backup")
    args = cli.parse_args()
    if args.confirmed_timeout is not None and not args.publish_pending:
        cli.error("--confirmed-timeout requires --publish-pending")
    try:
        count = (publish_pending(confirmed_timeout=args.confirmed_timeout)
                 if args.publish_pending else run(args.seconds))
    except (OSError, RuntimeError, ValueError):
        print("Terrain cache not published. Check the private launch and unchanged project checkpoint.", file=sys.stderr)
        return 1
    print(f"Local terrain records verified: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
