"""Private offline project-world transfer using only the Python standard library.

The ZIP is not encrypted. Keep it private and only import trusted exports.
The slot tree, including its numeric account directory, must round-trip exactly
because the 4090 terrain directory is keyed by server_save._snapshot.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
import zipfile


_SAVE = Path("ServerData/Profile/AppData/Local/Pearl Abyss/CD/save")
_TERRAIN = Path("ServerData/TerrainCache/4090")
_PREFS = {"save/initialize_input.save", "save/user_engine_option_save.xml"}
_ACCOUNT = r"save/[0-9]{1,20}"
_SLOT = _ACCOUNT + r"/slot[0-9]{1,10}"
_POINTS = 65 * 65
_PHYS_SIZE = 28 + 13 * _POINTS + 32
_FILE_LIMIT = 16 << 20
_TOTAL_LIMIT = 64 << 20
_MAX_ENTRIES = 4096
_MANIFEST_LIMIT = 1 << 20
_FORMAT = "CDWorld4090-1"
# Only the verified pre-run checkpoint and its exact two-scene terrain set
# may enter the private host distribution. Never bundle a live campaign.
INITIAL_FILE = "InitialWorld/World4090.zip"
INITIAL = dict(version="9717d1e87c4c9157cb2bad896f8f6f9a3673d1ae26d9d8125ec60240b58bf22c",
               slots=3, tiles=50)
TERRAIN_SHA256 = "74e679a3ad2dabd246926f91935390b3537f62fef9e20fe5bd5e353f352afc1a"


def _require(ok):
    if not ok:
        raise ValueError("Invalid or conflicting world data")


def _stat(path, *, directory=False):
    info = path.lstat()
    _require(not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))
    _require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info


def _directory(path, create=False):
    _require(path.is_absolute() and ".." not in path.parts)
    for current in (*reversed(path.parents), path):
        if create and not os.path.lexists(current):
            current.mkdir()
        _stat(current, directory=True)
    _require(path.resolve(strict=True) == path)
    return path


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def _locked(root, *, create=False):
    # Same byte-range lock as server_save.owner, without rebinding isolation.ROOT
    # in a process that may be deploying to a different project directory.
    data = _directory(root / "ServerData", create=create)
    lock = data / "server-save.lock"
    if os.path.lexists(lock):
        _stat(lock)
    with lock.open("a+b") as stream:
        _require(os.path.samestat(_stat(lock), os.fstat(stream.fileno())))
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield data


def _kind(name):
    """Recognize the exact allowed paths before opening files or creating names."""
    _require(type(name) is str and 0 < len(name) <= 96 and name.isascii())
    if name == "save" or re.fullmatch(_ACCOUNT, name) or re.fullmatch(_SLOT, name, re.I):
        return "directory"
    if name in _PREFS or re.fullmatch(_SLOT + r"/(?:save|lobby)\.save", name, re.I):
        return "file"
    if re.fullmatch(r"tiles/-?[0-9]{1,10}_-?[0-9]{1,10}\.phys", name):
        return "tile"
    raise ValueError("Unexpected world entry")


def _tile(name, data):
    _require(len(data) == _PHYS_SIZE and hashlib.sha256(data[:-32]).digest() == data[-32:])
    magic, x, z, side, step, units = struct.unpack_from("<8siiIfI", data)
    _require((magic, side, step, units) == (b"CDphys01", 65, 0.5, 64) and name == f"tiles/{x}_{z}.phys")
    heights = memoryview(data)[28:28 + 4 * _POINTS]
    _require(all(math.isfinite(h) for h, in struct.iter_unpack("<f", heights)))


def _inventory(folder, prefix):
    """Read only accepted files with bounded totals. None represents a directory."""
    result = {}
    total = 0

    def visit(path, name):
        nonlocal total
        kind = _kind(name)
        _require(len(result) < _MAX_ENTRIES)
        if kind == "directory":
            before = _stat(path, directory=True)
            result[name] = (before.st_mtime_ns, None)
            for child in path.iterdir():
                visit(child, name + "/" + child.name)
            _require(_stamp(before) == _stamp(_stat(path, directory=True)))
            return
        before = _stat(path)
        total += before.st_size
        _require(total <= _TOTAL_LIMIT and before.st_size <= _FILE_LIMIT)
        if kind == "tile":
            _require(before.st_size == _PHYS_SIZE)
        with path.open("rb") as stream:
            _require(_stamp(before) == _stamp(os.fstat(stream.fileno())))
            data = stream.read(before.st_size + 1)
        _require(len(data) == before.st_size and _stamp(_stat(path)) == _stamp(before))
        if kind == "tile":
            _tile(name, data)
        result[name] = (before.st_mtime_ns, data)

    _directory(folder)
    if prefix == "save":
        visit(folder, prefix)
    else:
        before = _stat(folder, directory=True)
        for child in folder.iterdir():
            visit(child, "tiles/" + child.name)
        _require(_stamp(before) == _stamp(_stat(folder, directory=True)))
    return result


def _version(entries):
    # Reproduce server_save._snapshot's pre-order walk, including "." and
    # empty directories. ZIP timestamps are too coarse to reproduce its hash.
    tree = hashlib.sha256()
    accounts, slots = set(), {}
    _require("save" in entries)
    for name in sorted(entries, key=lambda item: item.split("/")):
        if name.startswith("tiles/"):
            continue
        stamp, data = entries[name]
        relative = name.removeprefix("save/") if name != "save" else "."
        raw = relative.encode("utf-8")
        tree.update(len(raw).to_bytes(4, "little") + raw)
        if data is None:
            tree.update(b"D")
        else:
            tree.update(b"F" + stamp.to_bytes(16, "little", signed=True) + hashlib.sha256(data).digest())
        if name == "save" or name in _PREFS:
            continue
        parent, leaf = name.rsplit("/", 1)
        _require(parent in entries and entries[parent][1] is None)
        if parent == "save":
            accounts.add(name)
        elif data is None:
            slots[name] = set()
        else:
            _require(parent in slots and data)
            slots[parent].add(leaf.lower())
    _require(len(accounts) == 1 and len({int(name.rsplit("/", 1)[1][4:]) for name in slots}) == len(slots))
    _require(all(not pair or pair == {"save.save", "lobby.save"} for pair in slots.values()))
    count = sum(bool(pair) for pair in slots.values())
    _require(count > 0)
    return tree.hexdigest(), count


def _summary(entries):
    _require(len(entries) <= _MAX_ENTRIES and len({n.casefold() for n in entries}) == len(entries))
    _require(sum(len(data) for _, data in entries.values() if data is not None) <= _TOTAL_LIMIT)
    version, slots = _version(entries)
    tiles = sum(name.startswith("tiles/") for name in entries)
    _require(tiles > 0)
    summary = dict(version=version, slots=slots, tiles=tiles)
    if version == INITIAL["version"]:
        # A valid tile checksum on its own cannot detect missing/replaced cells.
        # _tile has already checked that each payload matches its file name.
        _require(summary == INITIAL and _terrain_digest(entries) == TERRAIN_SHA256)
    return summary


def _terrain_digest(entries):
    tree = hashlib.sha256()
    for name, (_, payload) in sorted(entries.items()):
        if name.startswith("tiles/"):
            tree.update(hashlib.sha256(payload).digest())
    return tree.hexdigest()


def _world(root):
    save = _inventory(root / _SAVE, "save")
    version, _ = _version(save)
    entries = save | _inventory(root / _TERRAIN / version, "tiles")
    return entries, _summary(entries)


def _manifest(entries, version):
    records = []
    for name, (stamp, data) in sorted(entries.items()):
        length = -1 if data is None else len(data)
        digest = "" if data is None else hashlib.sha256(data).hexdigest()
        records.append([name, stamp, length, digest])
    return json.dumps([_FORMAT, version, records], separators=(",", ":")).encode("ascii")


def _write_archive(path, entries, version):
    # Opaque, numbered members keep account and tile names out of the file
    # listing. The private manifest supplies the strictly checked layout.
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as package:
        package.writestr(zipfile.ZipInfo("world.json"), _manifest(entries, version))
        for index, (_, (_, data)) in enumerate(sorted(entries.items())):
            if data is not None:
                package.writestr(zipfile.ZipInfo(f"block-{index:04d}"), data)


def _read_archive(path):
    before = _stat(path)
    _require(0 < before.st_size <= _TOTAL_LIMIT + 2 * _MANIFEST_LIMIT)
    with path.open("rb") as source, zipfile.ZipFile(source) as package:
        _require(_stamp(before) == _stamp(os.fstat(source.fileno())))
        items = package.infolist()
        _require(1 < len(items) <= _MAX_ENTRIES + 1 and not package.comment)
        names = set()
        for info in items:
            _require(info.filename == info.orig_filename and info.filename not in names)
            _require(info.filename == "world.json" or re.fullmatch(r"block-[0-9]{4}", info.filename))
            _require(info.compress_type == zipfile.ZIP_STORED and info.compress_size == info.file_size
                     and not info.flag_bits and not info.extra and not info.comment and not info.is_dir())
            _require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG)
                     and not info.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY))
            names.add(info.filename)
        _require(items[0].filename == "world.json" and items[0].file_size <= _MANIFEST_LIMIT)
        manifest = package.read(items[0])
        fmt, version, records = json.loads(manifest.decode("ascii"))
        _require(fmt == _FORMAT and type(version) is str and re.fullmatch("[0-9a-f]{64}", version))
        _require(type(records) is list and 0 < len(records) <= _MAX_ENTRIES)
        entries = {}
        names.remove("world.json")
        total = 0
        for index, row in enumerate(records):
            _require(type(row) is list and len(row) == 4)
            name, stamp, size, digest = row
            kind = _kind(name)
            _require(name not in entries and type(stamp) is int and 0 <= stamp < 2**63 and type(size) is int)
            if kind == "directory":
                _require(size == -1 and digest == "")
                data = None
            else:
                block = f"block-{index:04d}"
                total += size
                _require(0 <= size <= _FILE_LIMIT and total <= _TOTAL_LIMIT and block in names)
                _require(package.getinfo(block).file_size == size)
                data = package.read(block)
                _require(len(data) == size and hashlib.sha256(data).hexdigest() == digest)
                names.remove(block)
                if kind == "tile":
                    _tile(name, data)
            entries[name] = stamp, data
        summary = _summary(entries)
        _require(not names and summary["version"] == version and _manifest(entries, version) == manifest)
    _require(_stamp(_stat(path)) == _stamp(before))
    return entries, summary


def _materialize(stage, entries):
    (stage / "tiles").mkdir()
    for name in sorted(entries):
        path = stage / name
        _, data = entries[name]
        if data is None:
            path.mkdir()
        else:
            with path.open("xb") as stream:
                stream.write(data)
    # Creating a child changes its parent's mtime. Restore directories last.
    for name in sorted(entries, reverse=True):
        path = stage / name
        stamp, data = entries[name]
        os.utime(path, ns=(stamp, stamp))
        _require(_stat(path, directory=data is None).st_mtime_ns == stamp)
    _require(_inventory(stage / "save", "save") | _inventory(stage / "tiles", "tiles") == entries)


def _install(root, stage, entries, summary):
    changes = []
    # Check both destinations before committing either. Publish the save last.
    for key, target in (("tiles", root / _TERRAIN / summary["version"]), ("save", root / _SAVE)):
        _directory(target.parent, create=True)
        exists = os.path.lexists(target)
        if exists and any(_directory(target).iterdir()):
            old = _inventory(target, key)
            if key == "save":
                _require(_version(old)[0] == summary["version"])
            else:
                _require({n: value[1] for n, value in old.items()} ==
                         {n: value[1] for n, value in entries.items() if n.startswith("tiles/")})
            continue
        changes.append((stage / key, target, exists))
    moved = []
    try:
        for source, target, empty in changes:
            _directory(target.parent)
            if empty:
                _directory(target).rmdir()  # Fails if a file has appeared since validation.
            try:
                _require(not os.path.lexists(target))
                source.rename(target)
            except BaseException:
                if empty and not os.path.lexists(target):
                    target.mkdir()
                raise
            moved.append((source, target, empty))
        _require(_world(root)[1] == summary)
    except BaseException:
        # Never remove or roll back a directory that existed before import.
        for source, target, empty in reversed(moved):
            if (_inventory(target, source.name) ==
                    {n: v for n, v in entries.items() if n.split("/")[0] == source.name}):
                target.rename(source)
                if empty:
                    target.mkdir()
        raise


def _paths(root, archive):
    root, archive = Path(root).absolute(), Path(archive).absolute()
    _require(archive.suffix.lower() == ".zip" and ":" not in archive.name
             and not archive.is_relative_to(root / _SAVE) and not archive.is_relative_to(root / _TERRAIN))
    _directory(archive.parent)
    return root, archive


_ERRORS = (OSError, RuntimeError, ValueError, TypeError, OverflowError, KeyError, IndexError,
           struct.error, zipfile.BadZipFile, zipfile.LargeZipFile)


def initial_payload(root: Path) -> bytes:
    """Rebuild the bundled starter only from the pinned server backup."""
    try:
        root = Path(root).absolute()
        backup = root / "ServerData/SaveBackups" / INITIAL["version"]
        terrain = root / _TERRAIN / INITIAL["version"]
        with _locked(root) as data, tempfile.TemporaryDirectory(dir=data, prefix=".initial-") as temp:
            entries = _inventory(backup, "save") | _inventory(terrain, "tiles")
            _require(_summary(entries) == INITIAL)
            archive = Path(temp) / "initial.zip"
            _write_archive(archive, entries, INITIAL["version"])
            _require(_read_archive(archive) == (entries, INITIAL))
            _require(entries == (_inventory(backup, "save") | _inventory(terrain, "tiles")))
            return archive.read_bytes()
    except _ERRORS:
        raise RuntimeError("Cannot package the approved 4090 checkpoint and matching terrain.") from None


def install_initial(root: Path) -> tuple[dict, bool]:
    """Install once under the server save lock. Existing progress always wins."""
    try:
        root = Path(root).absolute()
        _directory((root / INITIAL_FILE).parent)
        entries, summary = _read_archive(root / INITIAL_FILE)
        _require(summary == INITIAL)
        with _locked(root, create=True) as data:
            target = root / _SAVE
            existing = os.path.lexists(target) and any(_directory(target).iterdir())
            if existing:
                current = _inventory(target, "save")
                version, _ = _version(current)
                # Never switch a progressed world back to the initial checkpoint.
                # If its own terrain is missing, report it and leave it intact.
                if version != summary["version"]:
                    return _world(root)[1], False
            with tempfile.TemporaryDirectory(dir=data, prefix=".initial-") as temp:
                stage = _directory(Path(temp))
                _materialize(stage, entries)
                _install(root, stage, entries, summary)
            return summary, not existing
    except _ERRORS:
        raise RuntimeError("Cannot install the initial world. Verify the kit, existing save and matching terrain. "
                           "Do not replace existing progress.") from None


def verify_world(root: Path) -> dict:
    """Validate a closed project's save and the cache matching its actual digest."""
    try:
        root = Path(root).absolute()
        with _locked(root):
            entries, summary = _world(root)
            _require(_world(root)[0] == entries)
            return summary
    except _ERRORS:
        raise RuntimeError("Cannot verify the offline 4090 save and matching terrain cache.") from None


def export_world(root: Path, archive: Path) -> dict:
    """Create a private ZIP without replacing any previous export."""
    try:
        root, archive = _paths(root, archive)
        _require(not os.path.lexists(archive))
        with _locked(root), tempfile.TemporaryDirectory(dir=archive.parent, prefix=".world-") as temp:
            entries, summary = _world(root)
            staged = Path(temp) / "world.zip"
            _write_archive(staged, entries, summary["version"])
            _require(_read_archive(staged) == (entries, summary) and _world(root)[0] == entries)
            _require(not os.path.lexists(archive))
            if os.name == "nt":
                staged.rename(archive)
            else:
                os.link(staged, archive)
            return summary
    except _ERRORS:
        raise RuntimeError("Cannot export the 4090 world. Check the offline save, cache and new archive path.") from None


def import_world(root: Path, archive: Path) -> dict:
    """Install an exact offline copy in an empty or matching deployment."""
    try:
        root, archive = _paths(root, archive)
        entries, summary = _read_archive(archive)
        with _locked(root, create=True) as data, tempfile.TemporaryDirectory(dir=data, prefix=".world-") as temp:
            stage = _directory(Path(temp))
            _materialize(stage, entries)
            _install(root, stage, entries, summary)
            return summary
    except _ERRORS:
        raise RuntimeError("Cannot import this world. Check the private archive, existing save and filesystem.") from None


def main():
    parser = argparse.ArgumentParser(description="Offline 4090 world migration. Keep the unencrypted ZIP private.")
    parser.add_argument("action", choices=("export", "import", "verify"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if (args.action == "verify") != (args.archive is None):
        parser.error("Use --archive only for export and import")
    try:
        if args.action == "verify":
            result = verify_world(args.root)
        else:
            transfer = export_world if args.action == "export" else import_world
            result = transfer(args.root, args.archive)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
