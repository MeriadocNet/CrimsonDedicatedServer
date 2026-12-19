"""Single launcher ownership and local checkpoints of the project's 4090 save tree."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

import isolation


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


class _Owner:
    def __init__(self, lock, data):
        self._lock = lock
        self._data = data
        self._null = False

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
        """Call only before launching or after the game has fully exited."""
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
            return _checkpoint(source, data / "SaveBackups")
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
        yield _Owner(lock, data)
