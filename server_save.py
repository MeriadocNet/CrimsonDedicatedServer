"""Single launcher ownership and local checkpoints of the project's 4090 save tree."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

import isolation
from tools import deploy_world4090 as worlds


def _layout():
    root = isolation.ROOT
    data = root / "ServerData"
    profile = data / "Profile"
    source = profile / "AppData/Local/Pearl Abyss/CD/save"
    if (data, profile, source) != (isolation.DATA, isolation.PROFILE, isolation.SAVE):
        raise RuntimeError("Unexpected project layout")
    isolation.check_entry(root)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise RuntimeError("Invalid project root")
    return data, source


def _directory(path):
    """Check each ancestor before descending. Never create a missing save tree."""
    current = isolation.ROOT
    for part in path.relative_to(current).parts:
        current /= part
        isolation.check_entry(current)
        if not current.is_dir() or current.resolve(strict=True) != current:
            raise RuntimeError("Unexpected project directory")


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns


def _snapshot(root):
    """Fingerprint regular files, relative names, empty dirs and file chronology.

    Directory times and file identities are checked for stability but do not
    enter the version, as each independent copy has a new identity.
    """
    _directory(root)
    tree = hashlib.sha256()
    stamps, files = {}, set()

    def visit(path):
        isolation.check_entry(path)
        before = path.lstat()
        relative = path.relative_to(root)
        name = relative.as_posix().encode("utf-8")
        tree.update(len(name).to_bytes(4, "little") + name)
        stamps[relative] = _stamp(before)
        if stat.S_ISDIR(before.st_mode):
            tree.update(b"D")
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                visit(child)
        elif stat.S_ISREG(before.st_mode):
            with path.open("rb") as stream:
                if _stamp(os.fstat(stream.fileno())) != stamps[relative]:
                    raise RuntimeError("File changed before reading")
                digest = hashlib.file_digest(stream, "sha256").digest()
            tree.update(b"F" + before.st_mtime_ns.to_bytes(16, "little", signed=True) + digest)
            if before.st_size:
                files.add(relative)
        else:
            raise RuntimeError("Non-file save entry")
        if _stamp(path.lstat()) != stamps[relative]:
            raise RuntimeError("Save changed during checkpoint")

    visit(root)
    slots = sum(1 for f in files if len(f.parts) == 3 and f.name.lower() == "save.save"
                and re.fullmatch(r"slot[0-9]+", f.parent.name, re.I)
                and f.with_name("lobby.save") in files)
    return tree.hexdigest(), slots, stamps


def _checkpoint(source, backups):
    version, slots, stamps = _snapshot(source)
    if not slots:
        return dict(version=None, slots=0, created=False)
    isolation.ensure_directory(backups)
    target = backups / version
    created = not os.path.lexists(target)
    stage = None
    try:
        if created:
            stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=backups))
            _directory(stage)
            isolation._copy_save(source, stage)
        # Check an existing version just as strictly as a newly made copy.
        # Never repair a damaged backup in place or silently replace it.
        if (_snapshot(stage or target)[:2] != (version, slots)
                or _snapshot(source) != (version, slots, stamps)):
            raise RuntimeError("Unstable source or damaged backup")
        if created:
            _directory(stage)
            # Same volume, Windows rename refuses an existing destination.
            stage.rename(target)
            stage = None
    finally:
        if stage is not None:
            _directory(stage)
            if stage.parent == backups and stage.name.startswith(".pending-"):
                isolation.safe_tree(stage)
                shutil.rmtree(stage)
    return dict(version=version, slots=slots, created=created)


# A stop save is a distinct operation from the offline checkpoint command.
# Only the launcher thread holding this project's lifetime lock may confirm it.
_current = ContextVar("server_save_owner", default=None)


@dataclass(repr=False)
class _StopBaseline:
    owner: object
    terrain: Path
    tiles: str
    pairs: dict
    started_ns: int
    candidate: str | None = None
    since: float = 0.0
    consumed: bool = False


def _stop_owner():
    holder = _current.get()
    if holder is None or holder._null or holder._lock.closed:
        raise RuntimeError("A locked project world is required")
    data, _ = _layout()
    lock = data / "server-save.lock"
    _directory(data)
    isolation.check_entry(lock)
    if data != holder._data or not os.path.samestat(lock.stat(), os.fstat(holder._lock.fileno())):
        raise RuntimeError("Server save lock changed")
    return holder


def _stop_inventory():
    # Reuse the deployment limits, path whitelist, numeric account/slot rules
    # and pair validation. Incomplete saves must not create a new checkpoint.
    entries = worlds._inventory(isolation.SAVE, "save")
    version, slots = worlds._version(entries)
    pairs = {}
    for name, (stamp, payload) in entries.items():
        if name.lower().endswith(("/save.save", "/lobby.save")):
            slot, leaf = name.rsplit("/", 1)
            pairs.setdefault(slot, {})[leaf.lower()] = stamp, hashlib.sha256(payload).digest()
    return version, slots, pairs


def _stop_tiles(terrain):
    entries = worlds._inventory(terrain, "tiles")
    if len(entries) != 50:
        raise RuntimeError("Incomplete startup terrain")
    return entries


def _stop_file_time(data):
    # NTFS timestamps can lag the high-resolution wall clock by a tick.
    # Compare the new pair with a fresh file on the same volume. The marker
    # lives outside the world inventory and is deleted on close.
    with tempfile.TemporaryFile(dir=data, prefix=".save-request-") as marker:
        stat = os.fstat(marker.fileno())
        if stat.st_dev != isolation.SAVE.stat().st_dev or stat.st_mtime_ns <= 0:
            raise RuntimeError("Unexpected host volume or file clock")
        return stat.st_mtime_ns


def stop_snapshot(*, terrain):
    """Capture the pre-request slots and the exact cache used to start the host."""
    try:
        holder = _stop_owner()
        terrain = Path(terrain)
        version, _, pairs = _stop_inventory()
        expected = holder._startup_version or version
        if terrain != isolation.ROOT / worlds._TERRAIN / expected:
            raise RuntimeError("Wrong startup terrain")
        tiles = worlds._terrain_digest(_stop_tiles(terrain))
        return _StopBaseline(holder, terrain, tiles, pairs, _stop_file_time(holder._data))
    except (OSError, RuntimeError, TypeError, ValueError):
        raise RuntimeError("Cannot capture the locked world or its startup terrain.") from None


def _fresh_slots(baseline, pairs):
    if not baseline.pairs.keys() <= pairs.keys():
        return []
    fresh = []
    for slot, files in pairs.items():
        old = baseline.pairs.get(slot, {})
        if old and all(files[k][1] == old[k][1] for k in files):
            continue  # Duplicate content, including timestamp-only writes.
        # A rotating save may create an additional slot. Account changes,
        # mixed old/new pairs, and files predating this request are unsafe.
        if any(stamp < baseline.started_ns or (k in old and
               (stamp <= old[k][0] or digest == old[k][1]))
               for k, (stamp, digest) in files.items()):
            return []
        fresh.append(Path(slot).relative_to("save"))
    return fresh


@contextmanager
def _hold_pairs(source, slots):
    # Deny writes and replacement for the duration of the final reread and
    # callback. An existing writer prevents acquisition without blocking.
    import ctypes
    from ctypes import wintypes as w
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE
    api.CloseHandle.argtypes = (w.HANDLE,)
    api.CloseHandle.restype = w.BOOL
    with ExitStack() as stack:
        for relative in slots:
            _directory(source / relative)
            for leaf in ("save.save", "lobby.save"):
                file = source / relative / leaf
                isolation.check_entry(file)
                # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, OPEN_REPARSE_POINT
                handle = create(str(file), 0x80000000, 1, None, 3, 0x00200000, None)
                if handle == w.HANDLE(-1).value:
                    yield False
                    return
                stack.callback(api.CloseHandle, handle)
        yield True


def _install_stop_tiles(baseline, version):
    tiles = _stop_tiles(baseline.terrain)
    if worlds._terrain_digest(tiles) != baseline.tiles:
        raise RuntimeError("Startup terrain changed")
    parent = baseline.terrain.parent
    target = parent / version
    if not os.path.lexists(target):
        with tempfile.TemporaryDirectory(prefix=".stop-", dir=parent) as folder:
            stage = Path(folder)
            _directory(stage)
            for name, (stamp, data) in tiles.items():
                out = stage / Path(name).name
                with out.open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.utime(out, ns=(stamp, stamp))
            if _stop_tiles(stage) != tiles:
                raise RuntimeError("Terrain copy did not verify")
            stage.rename(target)  # On Windows an existing cache is never replaced.
    if worlds._terrain_digest(_stop_tiles(target)) != baseline.tiles:
        raise RuntimeError("Conflicting terrain cache")


def confirm_stop_save(baseline, *, on_verified=None):
    """Poll after a native save request. None means keep the original game running.

    A stable pair must also survive an independent read of the backup and
    collision cache. No save paths, account names or data leave this function.
    """
    try:
        if (not isinstance(baseline, _StopBaseline) or baseline.consumed
                or baseline.owner is not _stop_owner()):
            raise RuntimeError("Mismatched host run")
        try:
            version, slots, pairs = _stop_inventory()
            fresh = _fresh_slots(baseline, pairs)
            if not fresh:
                baseline.candidate = None
                return None
            with _hold_pairs(isolation.SAVE, fresh) as held:
                if not held:
                    baseline.candidate = None
                    return None
        except (OSError, RuntimeError, ValueError):
            baseline.candidate = None
            return None
        now = time.monotonic()
        if baseline.candidate != version:
            baseline.candidate, baseline.since = version, now
            return None
        if now - baseline.since < 0.5:
            return None
        result = baseline.owner.checkpoint()
        backup = isolation.DATA / "SaveBackups" / version
        if (result["version"] != version or result["slots"] != slots or
                _snapshot(backup)[:2] != (version, slots)):
            raise RuntimeError("Stop checkpoint did not verify")
        _install_stop_tiles(baseline, version)
        with _hold_pairs(isolation.SAVE, fresh) as held:
            if not held or _stop_inventory() != (version, slots, pairs):
                baseline.candidate = None
                return None
            if on_verified is not None:
                baseline.consumed = True
                if on_verified() is False:
                    raise RuntimeError("Child exit not confirmed")
        return dict(result, tiles=50)
    except (OSError, RuntimeError, TypeError, ValueError):
        raise RuntimeError("Cannot confirm the stop backup or terrain. Keep the game running.") from None


class _Owner:
    def __init__(self, lock, data):
        self._lock = lock
        self._data = data
        self._null = False
        self._startup_version = None

    def prepare_null(self):
        """Seed a persistent, independent world once, while holding the save lock."""
        if self._lock.closed or self._null:
            raise RuntimeError("An active, unused save owner is required")
        data, source = _layout()
        if data != self._data:
            raise RuntimeError("Project changed")
        isolation.check_mod()
        isolation.verify_build(isolation.MOD_EXE)
        base = data / "NullHost"
        profile = base / "Profile"
        relative = source.relative_to(isolation.PROFILE)
        target = profile / relative
        isolation.ensure_directory(base)
        if not os.path.lexists(profile):
            snapshot = self.checkpoint()
            if not snapshot["slots"]:
                raise RuntimeError("Cannot seed an empty server world")
            # Never repair or overwrite a previous installation. Only a fully
            # verified directory can become the persistent profile.
            staging = Path(tempfile.mkdtemp(prefix=".seed-", dir=base))
            isolation.ensure_directory(staging / relative)
            isolation._copy_save(data / "SaveBackups" / snapshot["version"], staging / relative)
            if _snapshot(staging / relative)[:2] != (snapshot["version"], snapshot["slots"]):
                raise RuntimeError("Null world seed changed while copying")
            staging.rename(profile)
        _directory(target)
        if not _snapshot(target)[1]:
            raise RuntimeError("Existing NullHost has no complete slots. Restore its backup first.")
        env = isolation.profile_environment(profile)
        isolation._check_shell(isolation.MOD_EXE, env, "null-host")
        self._null = True
        return env, target

    def checkpoint(self):
        """For offline checkpoints or a verified, quiescent stop-save interval."""
        if self._lock.closed:
            raise RuntimeError("Server save ownership has ended")
        try:
            data, source = _layout()
            if data != self._data:
                raise RuntimeError("Project changed")
            _directory(data)
            lock = Path(self._lock.name)
            isolation.check_entry(lock)
            if not os.path.samestat(lock.stat(), os.fstat(self._lock.fileno())):
                raise RuntimeError("Unexpected lock identity")
            if self._null:
                base = data / "NullHost"
                return _checkpoint(base / "Profile" / source.relative_to(isolation.PROFILE),
                                   base / "SaveBackups")
            result = _checkpoint(source, data / "SaveBackups")
            if self._startup_version is None:
                self._startup_version = result["version"]
            return result
        except (OSError, RuntimeError, ValueError):
            # Filesystem errors can contain private account paths.
            raise RuntimeError("Server save checkpoint failed. Check storage, links and save stability.") from None


@contextmanager
def owner():
    """Hold a non-blocking Windows byte-range lock across the entire game run."""
    import msvcrt

    try:
        data, _ = _layout()
        isolation.ensure_directory(data)
        path = data / "server-save.lock"
        if os.path.lexists(path):
            isolation.check_entry(path)
        lock = path.open("a+b")
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("Cannot open the server save lock. Check the project layout.") from None
    # Closing the handle releases the Windows lock even on exceptions or a
    # crashed launcher. The persistent, empty file is never a stale lock.
    with lock:
        try:
            isolation.check_entry(path)
            if not path.is_file() or not os.path.samestat(path.stat(), os.fstat(lock.fileno())):
                raise RuntimeError("Unexpected lock entry")
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except (OSError, RuntimeError):
            raise RuntimeError("Server save is already in use or cannot be locked.") from None
        holder = _Owner(lock, data)
        token = _current.set(holder)
        try:
            yield holder
        finally:
            _current.reset(token)
