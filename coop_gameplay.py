"""Temporary, per-installation CDMP 0.5.115 files for the 4090 launchers.

The caller owns game launch, Steam authorization, profile selection and exit.
Use a dedicated game directory. A file-based ASI loader is directory scoped,
so a second launch from the same directory must not overlap this context.
"""
from contextlib import contextmanager
import ctypes
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import stat
import time

import host_log


def configuration(*, host: bool, endpoint: str, room: str, nickname: str,
                  null_host: bool = False) -> bytes:
    """Public host/guest presets, with a private relay and no diagnostics uploads."""
    if type(host) is not bool:
        raise ValueError("Expected a host or guest role.")
    if not isinstance(endpoint, str) or not re.fullmatch(r"[0-9.]+:[0-9]{1,5}", endpoint):
        raise ValueError("Expected relay IPv4:port.")
    ip, port = endpoint.split(":")
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        raise ValueError("Invalid IPv4 relay address.") from None
    if (address.is_unspecified or address.is_multicast or ip == "255.255.255.255"
            or not 1 <= int(port) <= 65535):
        raise ValueError("Invalid relay endpoint.")
    if not isinstance(room, str) or not room.isascii() or not re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{16}", room.upper()):
        raise ValueError("Expected a 16-character Crockford room code.")
    if (not isinstance(nickname, str) or nickname.strip() != nickname
            or not re.fullmatch(r"[\w -]{1,20}", nickname)):
        raise ValueError("Invalid player name.")

    # The upstream kit/public templates enable live co-op observation. The
    # separate disk recorder, diagnostics, voice and public listing stay off.
    special = """enemies_target_copy=1
enemy_auto=1
copy_attack_slots=2
time_sync=1
suppress=dry""" if host else """enemies_target_copy=0
guest_loot=0
copy_attack_slots=0
time_sync=2
suppress=1
suppress_radius_m=150
suppress_off_m=250
suppress_respawn_grace_s=60
suppress_restore=1
suppress_wait_fight_s=60
suppress_node_events=0"""
    # The project Null renderer owns UI time scaling even in an empty world.
    # Do not let the connection-dependent CDMP handler compete for it.
    if host and null_host:
        special += "\nno_menu_pause=0"
    ini = f"""[general]
player_name={nickname}
startup_delay_ms=0
[net]
enabled=1
transport=relay
role={"host" if host else "guest"}
send_rate_hz=20
debug_no_timeout=0
[relay]
server={ip}:{int(port)}
room={room.upper()}
public=0
[overlay]
enabled=0
self_marker=0
language=en
[sniffer]
enabled=1
record=0
[coop]
enabled=1
delay_ms=300
delay_floor_ms=200
save_backup=0
offset_m=0
equip=1
horse=1
damage=0
minimap_icon=0x126
map_pin=1
guest_hits=1
guest_hit_stagger=1
player_hit_react=1
player_hit_lethal=1
{special}
[dev]
rope_bend=1
rope_piece_lookup=1
enemy_relay={int(host)}
[voice]
enabled=0
[report]
live_log=0
capture=0
freeze_watch=0
[update]
auto=0
"""
    # The mod uses the Windows Unicode INI API.
    return b"\xff\xfe" + ini.replace("\n", "\r\n").encode("utf-16-le")


def _checked(path: Path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or (not directory and info.st_nlink != 1)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RuntimeError(f"Unexpected link or entry type: {path.name}")
    return info.st_dev, info.st_ino


def _directory(path):
    path = Path(path).absolute()
    if ".." in path.parts or path.drive.startswith("\\\\"):
        raise ValueError("Use a local directory without parent traversal.")
    for part in (*reversed(path.parents), path):
        _checked(part, directory=True)
    return path


def _kit(kit):
    manifest = kit / "manifest.sha256"
    _checked(manifest)
    expected = {}
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})  ([A-Za-z0-9_.-]+)", line)
        if not match or match[2].lower() in expected:
            raise RuntimeError("Invalid or duplicate CDMP manifest entry.")
        expected[match[2].lower()] = match[1].lower()
    files = {}
    for name in ("cdmp.asi", "winmm.dll"):
        path = kit / name
        _checked(path)
        data = path.read_bytes()
        if not data or hashlib.sha256(data).hexdigest() != expected.get(name):
            raise RuntimeError(f"CDMP manifest mismatch: {name}")
        files[name] = data
    return files


def _create(path):
    """Create exclusively with a private ACL before writing any room material."""
    if os.name != "nt":
        return os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb")
    import msvcrt
    from ctypes import wintypes as w

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = ctypes.WinDLL("advapi32", use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(w.LPVOID), w.LPVOID]
    convert.restype = w.BOOL
    create = kernel.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(SecurityAttributes),
                       w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    kernel.LocalFree.argtypes = [w.LPVOID]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    sd = w.LPVOID()
    if not convert("D:P(A;;FA;;;OW)(A;;FA;;;SY)", 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        sa = SecurityAttributes(ctypes.sizeof(SecurityAttributes), sd, False)
        handle = create(str(path), 0x40000000, 0, ctypes.byref(sa), 1, 0x80, None)  # CREATE_NEW
        if handle == w.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(sd)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "wb")


def _game_running(folder):
    """Only compare executable paths of running game instances, never their data."""
    if os.name != "nt":
        return False
    from ctypes import wintypes as w
    from winhost import entries

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    for process in entries(False):
        if process.exe.lower() != "crimsondesert.exe":
            continue
        handle = kernel.OpenProcess(0x1000, False, process.pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            if ctypes.get_last_error() == 87:  # already exited
                continue
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = w.DWORD(len(path))
            if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            if Path(path.value).parent.samefile(folder):
                return True
        finally:
            kernel.CloseHandle(handle)
    return False


class Lease:
    def __init__(self):
        self._game = None

    def watch(self, game):
        """Optional extra guard for the exact game handle owned by the launcher."""
        if self._game is not None or not callable(getattr(game, "poll", None)):
            raise ValueError("Expected a single game process with poll().")
        self._game = game

    def busy(self, folder):
        return (self._game is not None and self._game.poll() is None) or _game_running(folder)


def _cleanup(folder, identity, created, lease):
    if not created:
        return
    try:
        if (_checked(_directory(folder), directory=True) != identity or lease.busy(folder)):
            host_log.warning("Game may still be active. Staged files retained until exit.")
            return
    except Exception:
        host_log.warning("Cannot confirm game exit or folder identity. Staged files retained.")
        return
    for path, (file_id, expected) in reversed(created.items()):
        # Image sections can still be held briefly after the game handle signals.
        for delay in (0, .1, .2, .4, .8, 1.0, 1.5):
            try:
                if delay:
                    time.sleep(delay)
                    if _checked(_directory(folder),directory=True) != identity or lease.busy(folder):
                        host_log.warning("Cleanup interrupted. Remaining staged files retained.")
                        return
                if _checked(path) != file_id or hashlib.sha256(path.read_bytes()).digest() != expected:
                    host_log.warning(f"Retaining changed file {path.name}.")
                    break
                path.unlink()
                break
            except FileNotFoundError:
                break
            except (OSError, RuntimeError) as error:
                if getattr(error, "winerror", None) in (5, 32, 33) and delay < 1.5:
                    continue
                host_log.warning(f"Unable to safely remove {path.name}. File retained.")
                break


@contextmanager
def stage(bin_dir: Path, kit: Path, *, host: bool, endpoint: str, room: str, nickname: str,
          host_plugin: bytes | None = None):
    """Temporarily add only verified missing files. Caller must wait for normal exit."""
    folder = _directory(bin_dir)
    ini = configuration(host=host, endpoint=endpoint, room=room, nickname=nickname,
                        null_host=host and (folder / "CrimsonRender.asi").is_file())
    identity = _checked(folder, directory=True)
    files = _kit(_directory(kit))
    if host_plugin is not None:
        if not host or not host_plugin:
            raise ValueError("A host plugin is only valid for the supervised host.")
        if os.path.lexists(folder/"CrimsonWorld.asi") or os.path.lexists(folder/"CrimsonCoop.asi"):
            raise FileExistsError("A co-op plugin already exists in the project game directory.")
        files["CrimsonWorld.asi"] = host_plugin
    for name in ("cdmp.ini", "cdmp.asi", "cdmp.user.ini"):
        if os.path.lexists(folder / name):
            raise FileExistsError(f"Existing {name} will not be replaced.")
    loader = folder / "winmm.dll"
    if os.path.lexists(loader):
        _checked(loader)
        if loader.read_bytes() != files["winmm.dll"]:
            raise RuntimeError("Existing winmm.dll differs from the verified loader.")
        del files["winmm.dll"]
    with _temporary(folder, identity, {"cdmp.ini": ini, **files}) as lease:
        yield lease


def portable_renderer():
    """A deployed host has one clean executable tree and no build workspace."""
    import isolation
    kit = isolation.ROOT / "coop/RenderKit"
    if not os.path.lexists(kit):
        return None
    _directory(kit)
    _checked(kit / "renderer.sha256")
    digest = (kit / "renderer.sha256").read_text(encoding="ascii").strip().lower()
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise RuntimeError("Invalid renderer receipt")
    folder = _directory(isolation.EXE.parent)
    _directory(folder / "d3d12")
    expected = isolation._mod_manifest()
    # Refuse unknown game code, proxy DLLs, and stale plug-ins at preflight.
    for directory in (folder, folder / "d3d12"):
        for path in directory.iterdir():
            if path == folder / "d3d12":
                continue
            _checked(path)
            if path.suffix.lower() in {".log", ".txt"}:
                continue
            want = expected.pop(path.relative_to(folder), None)
            if not want:
                raise RuntimeError(f"Unexpected file in game binaries: {path.name}")
            with path.open("rb") as src:
                if hashlib.file_digest(src, "sha256").hexdigest() != want:
                    raise RuntimeError(f"4090 game file mismatch: {path.name}")
    if expected:
        raise RuntimeError(f"Missing 4090 file: {next(iter(expected))}")
    host = _directory(isolation.ROOT / "coop/HostKit")
    files = {}
    for path, want in ((host/"winmm.dll", isolation.LOADER_SHA), (kit/"CrimsonRender.asi", digest)):
        _checked(path)
        data = path.read_bytes()
        if not data or hashlib.sha256(data).hexdigest() != want:
            raise RuntimeError(f"Deployment file mismatch: {path.name}")
        files[path.name] = data
    return files


@contextmanager
def stage_project_null():
    """Only two verified renderer files, only in the regular project Client."""
    import isolation
    files = portable_renderer()
    if files is None:
        isolation.check_mod()
        isolation.verify_build(isolation.EXE)
    folder = _directory(isolation.ROOT / "Client/bin64")
    if folder != isolation.EXE.parent or isolation.MOD_EXE.parent == folder:
        raise RuntimeError("Unexpected project client layout")
    if any(p.suffix.lower() == ".asi" or p.name.lower() in
           {"winmm.dll","dinput8.dll","cdmp.ini","cdmp.user.ini"} for p in folder.iterdir()):
        raise RuntimeError("The project client already has a staged loader or plugin.")
    if files is not None:
        with _temporary(folder, _checked(folder,directory=True), files) as lease:
            yield lease
        return
    staging = isolation.MOD_EXE.parent
    artifact = isolation.ROOT / ".work/mod-build/Release/CrimsonRender.asi"
    files = {}
    for name, digest in (("winmm.dll",isolation.LOADER_SHA),
                         ("CrimsonRender.asi",hashlib.sha256(artifact.read_bytes()).hexdigest())):
        _checked(staging / name)
        data = (staging / name).read_bytes()
        if not data or hashlib.sha256(data).hexdigest()!=digest:
            raise RuntimeError("Unexpected renderer or loader")
        files[name] = data
    with _temporary(folder, _checked(folder,directory=True), files) as lease:
        yield lease


@contextmanager
def _temporary(folder, identity, files):
    if _game_running(folder):
        raise RuntimeError("A game already runs from this directory.")

    lease = Lease()
    created = {}
    try:
        for name, content in files.items():
            path = folder / name
            digest = hashlib.sha256(content).digest()
            with _create(path) as out:
                info = os.fstat(out.fileno())
                created[path] = ((info.st_dev, info.st_ino), digest)
                out.write(content)
            if _checked(path) != created[path][0] or hashlib.sha256(path.read_bytes()).digest() != digest:
                raise RuntimeError(f"Staging verification failed for {name}.")
        yield lease
    finally:
        _cleanup(folder, identity, created, lease)
