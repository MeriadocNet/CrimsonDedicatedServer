"""Build-specific, process-local save routing for Crimson Desert on Windows."""
import ctypes as c
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parent
EXE = ROOT / "Client" / "bin64" / "CrimsonDesert.exe"
DATA = ROOT / "ServerData"
PROFILE = DATA / "Profile"
TRIAL_PROFILE = DATA / "RenderTrial" / "Profile"
MOD_EXE = DATA / "ModClient" / "bin64" / "CrimsonDesert.exe"
LOCAL = PROFILE / "AppData" / "Local"
SAVE = LOCAL / "Pearl Abyss" / "CD" / "save"
BUILD = "1.0.0.4090"
SHA = "0b51531ccd56e3699c6aee3101171ca3379a506ed5857308c35d35fb7859fe1e"
LOADER_SHA = "031a3e5576d91dce1e438d36b9a3d462c7334ab4791990a8ff1e3ddc0e132daf"


def verify_build(exe=EXE):
    if sys.platform != "win32" or c.sizeof(c.c_void_p) != 8:
        raise RuntimeError("Windows x64 Python required")
    with exe.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != SHA:
        raise RuntimeError(f"Unrecognized game build ({digest}). Refusing to launch.")


def check_entry(path):
    info = path.lstat()
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError(f"Unexpected reparse point: {path}")
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise RuntimeError(f"Unexpected linked file: {path}")


def safe_tree(root):
    # Check the directory itself before opening any children, including junctions.
    check_entry(root)
    if root.is_dir():
        for child in root.iterdir():
            safe_tree(child)


def ensure_directory(path):
    parent = ROOT
    for part in path.relative_to(ROOT).parts:
        parent /= part
        parent.mkdir(exist_ok=True)
        check_entry(parent)
        if parent.resolve(strict=True) != parent:
            raise RuntimeError(f"Path leaves project directory: {parent}")


def profile_environment(profile=PROFILE):
    local = profile / "AppData" / "Local"
    save = local / "Pearl Abyss" / "CD" / "save"
    if len(str(save).encode("utf-8")) > 155:
        raise RuntimeError("Project path too long for the game's path buffers")
    env = os.environ.copy()
    for key, directory in {
        "USERPROFILE": profile, "LOCALAPPDATA": local,
        "APPDATA": profile / "AppData" / "Roaming", "TEMP": profile.parent / "Temp",
        "TMP": profile.parent / "Temp",
    }.items():
        ensure_directory(directory)
        env[key] = str(directory)
    ensure_directory(save)
    # Only the game tree may contain saves. Windows creates junctions in
    # unrelated caches (e.g. Microsoft/Windows/INetCache) on first launch.
    safe_tree(local / "Pearl Abyss")
    env.update(SteamAppId="3321460", SteamGameId="3321460")
    env.pop("CRIMSON_RENDER", None)
    env.pop("CRIMSON_RENDER_LOG", None)
    for name in ("CRIMSON_WORLD_ROLE", "CRIMSON_WORLD_RUN", "CRIMSON_HIDE_HOST", "CRIMSON_MESH", "CRIMSON_SEATS",
                 "CRIMSON_PLAYER_ENDPOINT", "CRIMSON_JOIN_MODE", "CRIMSON_JOIN_APPROVED",
                 "CRIMSON_PLAYER_ADDRESS", "CRIMSON_PLAYER_NAME", "CRIMSON_SERVER_PIN",
                 "CRIMSON_NULL_PROJECT_EXE", "CRIMSON_NULL_ONCE", "CRIMSON_NULL_EARLY_CPU",
                 "CRIMSON_NULL_NO_PSO_WARMUP", "CRIMSON_NULL_TITLE_TICK", "CRIMSON_NULL_SYNC_SCENE",
                 "CRIMSON_NULL_SCENE_READERS", "CRIMSON_NULL_MESH_TICK"):
        env.pop(name, None)
    return env


def verify_shell(profile=PROFILE):
    local = profile / "AppData" / "Local"
    save = local / "Pearl Abyss" / "CD" / "save"
    # 4090: SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, SHGFP_TYPE_CURRENT, ...)
    # at RVA 0x1631D43. SHGFP_TYPE_DEFAULT can return the actual profile instead.
    buf = c.create_unicode_buffer(260)
    shell = c.WinDLL("shell32")
    if shell.SHGetFolderPathW(None, 0x1C, None, 0, buf) != 0 or Path(buf.value) != local:
        raise RuntimeError("Shell did not route CSIDL_LOCAL_APPDATA into ServerData")
    guid = c.create_string_buffer(uuid.UUID("f1b32785-6fba-4fcf-9d55-7b8e7f157091").bytes_le)
    value = c.c_wchar_p()
    if shell.SHGetKnownFolderPath(guid, 0, None, c.byref(value)) != 0:
        raise RuntimeError("Could not verify FOLDERID_LocalAppData")
    try:
        if Path(value.value) != local or Path(os.environ["LOCALAPPDATA"]) != local:
            raise RuntimeError("Inconsistent shell profile")
    finally:
        c.windll.ole32.CoTaskMemFree(value)
    if save.resolve(strict=True) != save:
        raise RuntimeError("Unexpected save directory resolution")


def _mod_manifest():
    path = ROOT / "tools/client-4090.sha256"
    check_entry(path)
    expected = {}
    for line in path.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ((?:d3d12/)?[\w.-]+\.(?:dll|exe))", line, re.I)
        if not match or Path(match[2]) in expected:
            raise RuntimeError("Malformed 4090 manifest")
        expected[Path(match[2])] = match[1].lower()
    if (len(expected) != 51 or expected.get(Path("CrimsonDesert.exe")) != SHA
            or Path("winmm.dll") in expected):
        raise RuntimeError("Unrecognized 4090 manifest")
    return expected


def _check_resources(stage):
    source = ROOT / "Client"
    check_entry(source)
    resources = {}
    for path in source.iterdir():
        if re.fullmatch(r"[0-9]{4}|meta", path.name, re.I):
            check_entry(path)
            if not path.is_dir():
                raise RuntimeError(f"Invalid game resource directory: {path}")
            resources[path.name.lower()] = path
    if not {"0000", "meta"} <= resources.keys():
        raise RuntimeError("Missing game resource directories")
    for path in stage.iterdir():
        name = path.name.lower()
        if name in ("bin64", "ultimate-asi-loader-license.txt"):
            check_entry(path)
            if path.is_dir() != (name == "bin64"):
                raise RuntimeError(f"Unexpected staging entry: {path}")
            continue
        original = resources.pop(name, None)
        # Python 3.11 has no Path.is_junction(). Check the direct mount target
        # without traversing any resource tree or accepting an indirect link.
        if (original is None or path.lstat().st_reparse_tag != stat.IO_REPARSE_TAG_MOUNT_POINT
                or Path(os.readlink(path).removeprefix("\\\\?\\")) != original):
            raise RuntimeError(f"Unexpected resource entry or junction: {path}")
    if resources:
        raise RuntimeError(f"Missing resource junctions: {sorted(resources)}")


def check_mod():
    """Revalidate the staged code and resource links before every trial."""
    directory = MOD_EXE.parent
    build = ROOT / ".work/mod-build/Release"
    for path in (directory.parent.parent, directory.parent, directory, ROOT / "tools",
                 build.parent.parent, build.parent, build):
        check_entry(path)
    _check_resources(directory.parent)
    expected = _mod_manifest()
    expected[Path("winmm.dll")] = LOADER_SHA
    artifact = build / "CrimsonRender.asi"
    check_entry(artifact)
    with artifact.open("rb") as stream:
        expected[Path(artifact.name)] = hashlib.file_digest(stream, "sha256").hexdigest()
    receipt = ROOT / ".work/mod-installed.sha256"
    if os.path.lexists(receipt):
        check_entry(receipt)
        if receipt.read_text(encoding="ascii").strip().lower() != expected[Path(artifact.name)]:
            raise RuntimeError("Render build does not match its installation receipt")
    for folder in (directory, directory / "d3d12"):
        check_entry(folder)
        for path in folder.iterdir():
            check_entry(path)
            rel = path.relative_to(directory)
            if path.is_dir() and rel == Path("d3d12"):
                continue
            if path.is_file() and path.suffix.lower() in (".txt", ".log"):
                continue
            if not path.is_file() or rel not in expected:
                raise RuntimeError(f"Unexpected entry in executable directory: {path}")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected.pop(rel):
                    raise RuntimeError(f"Unexpected SHA-256 in test copy: {path}")
    if expected:
        raise RuntimeError(f"Missing files in test copy: {', '.join(map(str, expected))}")


def _check_shell(exe, env, *args):
    # Use a fresh process. Shell folder paths can be cached before main().
    subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), *args],
                   cwd=exe.parent, env=env, check=True, timeout=15)


def prepare(trial=False):
    exe = MOD_EXE if trial else EXE
    if trial:
        check_mod()
    verify_build(exe)
    env = profile_environment(TRIAL_PROFILE if trial else PROFILE)
    _check_shell(exe, env, "trial" if trial else "host")
    return env


def _world_profile(run):
    if not isinstance(run, str) or not re.fullmatch("[0-9a-f]{32}", run):
        raise ValueError("Expected a hexadecimal world run identifier")
    return DATA / "WorldTrial" / run[:8] / "Profile"


def _copy_save(source, dest):
    """Copy only regular files and directories, preserving save chronology."""
    check_entry(source)
    check_entry(dest)
    for item in source.iterdir():
        check_entry(item)
        target = dest / item.name
        if len(str(target).encode("utf-16-le")) >= 2 * 260:
            raise RuntimeError("World trial file exceeds the Windows path limit")
        if item.is_dir():
            target.mkdir()
            _copy_save(item, target)
        elif item.is_file():
            info = item.stat()
            with item.open("rb") as original, target.open("xb") as copy:
                shutil.copyfileobj(original, copy)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        else:
            raise RuntimeError("Unexpected project save entry")


def prepare_world(run):
    """Stage one disposable copy of the project's saves for a Mod world test."""
    profile = _world_profile(run)
    relative = Path("AppData/Local/Pearl Abyss/CD/save")
    save = profile / relative
    if DATA != ROOT / "ServerData" or PROFILE != DATA / "Profile" or SAVE != PROFILE / relative:
        raise RuntimeError("Unexpected project save path")
    if len(str(save).encode("utf-8")) > 155:
        raise RuntimeError("Project path too long for the game's path buffers")
    check_mod()
    verify_build(MOD_EXE)

    # Check existing ancestors without creating a missing source or following
    # a junction into a personal profile. Inspect the whole save before copying.
    parent = ROOT
    for part in SAVE.relative_to(ROOT).parts:
        parent /= part
        check_entry(parent)
        if not parent.is_dir() or parent.resolve(strict=True) != parent:
            raise RuntimeError("Invalid project save directory")
    safe_tree(SAVE)
    if not any(p.is_file() and p.stat().st_size and (p.parent / "lobby.save").is_file()
               for p in SAVE.glob("*/slot*/save.save")):
        raise RuntimeError("No project save available for the world trial")

    ensure_directory(profile.parent.parent)
    profile.parent.mkdir()  # Reserve this run exclusively, including on prefix collisions.
    env = profile_environment(profile)
    _check_shell(MOD_EXE, env, "world", run)
    _copy_save(SAVE, save)
    safe_tree(save)
    return env, save


if __name__ == "__main__":
    if sys.argv[1:] == ["null-host"]:
        verify_shell(DATA / "NullHost" / "Profile")
    elif len(sys.argv) == 3 and sys.argv[1] == "world":
        verify_shell(_world_profile(sys.argv[2]))
    else:
        verify_shell(TRIAL_PROFILE if sys.argv[1:] == ["trial"] else PROFILE)
