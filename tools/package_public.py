"""Build a public 4090 host kit with terrain only, without login data."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import isolation
import coop_launch
from tools import deploy_world4090 as worlds


NAME = "CrimsonHost4090"
WATCH = "World-Watch.cmd"
RUNTIMES = {
    "python": ("https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
               "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"),
    "pwsh": ("https://github.com/PowerShell/PowerShell/releases/download/v7.7.1/PowerShell-7.7.1-win-x64.zip",
             "8f4c3878c8da9a5a599c23294fd585ab3c4269a4ec140cf18b7904cdca132a48"),
}
COMMANDS = {
    "Deploy": "install", "Start": "start", "Check": "check", "Status": "status", "Stop": "stop",
    "Configure-Steam": "login", "Configure-Network": "network",
    "Import-World": "import", "Export-World": "export",
    "Shader-Status": "shaders", "Shader-Test": "shader-test",
}
SCRIPTS = ("coop_gameplay coop_host_sample coop_launch gpu_usage host_log isolation monitor render_pause "
           "server_native server_save server winhost world world_evidence").split()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def get_runtime(url, expected):
    cache = ROOT / ".work/host-deploy-runtime"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / url.rsplit("/", 1)[1]
    if not path.exists():
        with urllib.request.urlopen(url, timeout=150) as response:
            data = response.read(180 << 20)
        if digest(data) != expected:
            raise ValueError("Downloaded runtime checksum mismatch")
        with path.open("xb") as target:
            target.write(data)
    if digest(path.read_bytes()) != expected:
        raise ValueError(f"Unexpected runtime SHA-256 for {path.name}")
    return zipfile.ZipFile(path)


def command(name):
    # Use the script's own location. No changes to system PATH or execution policy.
    steps = 'set "CRIMSON_HOST_STEPS=1"\n' if name == "start" else ""
    pause = 'if not "%result%"=="0" ' if name == "stop" else ""
    return (f"""@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
{steps}"%~dp0runtime\\python\\python.exe" -X utf8 -B -u "%~dp0deploy.py" {name} %*
set "result=%errorlevel%"
popd
{pause}if "%~1"=="" if not defined CD4090_BATCH pause
exit /b %result%
""").replace("\n", "\r\n").encode("ascii")


def watch_script() -> bytes:
    """Build a single batch/Python file for the embedded interpreter."""
    path = ROOT / "tools/world_watch.py"
    coop_launch._check_file(path, ROOT)
    source = path.read_text(encoding="utf-8-sig")
    if not source.strip():
        raise ValueError("Missing world watcher source")
    compile(source, path.name, "exec", dont_inherit=True)
    # Python -x skips exactly one line. cmd must leave on that same line,
    # even when Python cannot start. Bare exit /b preserves its exit code.
    entry = r'@"%~dp0runtime\python\python.exe" -X utf8 -B -u -x "%~f0" %* & @exit /b'
    return (entry + "\n" + source).replace("\n", "\r\n").encode("utf-8")


def publish_watch(dest, data, script=WATCH):
    checksum = digest(data)
    for name, payload in ((script, data), (script + ".sha256", f"{checksum}  {script}\n".encode("ascii"))):
        tmp = dest / (uuid.uuid4().hex + ".tmp")
        try:
            with tmp.open("xb") as stream:
                stream.write(payload)
            tmp.replace(dest / name)
        finally:
            tmp.unlink(missing_ok=True)
    print(dest / script, len(data), checksum)


def resources():
    files = {}
    for line in (ROOT / "tools/stock-4090.sha256").read_text("ascii").splitlines():
        checksum, rel = line.split("  ")
        rel = rel.replace("\\", "/")
        if rel.startswith("bin64/"):
            continue
        if not re.fullmatch(r"(?:\d{4}|meta)/[\w.-]+", rel) or not re.fullmatch("[0-9A-Fa-f]{64}", checksum):
            raise ValueError("Unexpected 4090 game manifest")
        # Game paths are used solely for sizes. No game data enters the ZIP.
        path = ROOT / "Client" / rel
        isolation.check_entry(path)
        files[rel] = (path.stat().st_size, checksum.lower())
    if len(files) != 238:
        raise ValueError("Incomplete resource manifest")
    return files


def world_files():
    """Only project collision samples, launchers and checksum metadata go into the kit."""
    for folder in ("Terrain", "Terrain-NewWorld"):
        terrain = worlds._inventory(ROOT / folder, "tiles")
        if len(terrain) != 50:
            raise ValueError(f"Incomplete collision set: {folder}")
        for name, (_, payload) in terrain.items():
            yield folder + "/" + name.split("/")[1], payload
    for name, flags in (("Launch.cmd", b""), ("Start-NewWorld.cmd", b" --dlc"),
                        ("Check-DLC.cmd", b" --check-dlc")):
        yield name, command("start").replace(b'deploy.py" start', b'first_host.py"' + flags)
    for src, dest in (("tools/first_host.py", "first_host.py"), ("tools/dlc-4090.json", "tools/dlc-4090.json"),
                      ("README.md", "README.md"), ("CHANGELOG.md", "CHANGELOG.md")):
        path = ROOT / src
        coop_launch._check_file(path, ROOT)
        yield dest, path.read_bytes()


def build(target, *, verified_null=False):
    coop_launch.verify_gameplay(ROOT, hidden=True)
    files = {}
    names = set()
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
        def put(name, data):
            if (name.casefold() in names or name.startswith("/") or ":" in name or "\\" in name
                    or ".." in PurePosixPath(name).parts):
                raise ValueError(f"Unexpected package path: {name}")
            names.add(name.casefold())
            z.writestr(f"{NAME}/{name}", data)
            files[name] = digest(data)

        def add(relative, dest=None):
            path = ROOT / relative
            coop_launch._check_file(path, ROOT)
            put(dest or relative, path.read_bytes())

        for script in SCRIPTS:
            add(script + ".py")
        for name, payload in world_files():
            put(name, payload)
        add("tools/camp-rules.example.json", "camp-rules.example.json")
        add("tools/deploy4090.py", "deploy.py")
        add("tools/deploy_world4090.py")
        add("tools/shader_status.py")
        add("tools/world_watch.py")
        add("tools/verify_title_trial.py")
        add("tools/host_console.py")
        add(".work/ShaderTest.exe", "tools/ShaderTest.exe")
        add("tools/shader_test.cpp", "Source/tools/shader_test.cpp")
        put("tools/__init__.py", b"")
        add("tools/client-4090.sha256")

        add("tools/Update-SteamCMD.cmd", "Update-SteamCMD.cmd")
        watcher = watch_script()
        put(WATCH, watcher)
        put("World-Check.cmd", watcher.replace(b'"%~f0" %*', b'"%~f0" --sshd-status --check-save %*', 1))
        launcher = ROOT / "tools/Test-Null.cmd"
        coop_launch._check_file(launcher, ROOT)
        put("Test-Null.cmd", launcher.read_text("ascii").replace("\n", "\r\n").encode("ascii"))
        for name, action in COMMANDS.items():
            put(name + ".cmd", command(action))
        for name in ("CoopServer.exe", "CoopRelay.exe", "CrimsonWorld.asi", "NOTICES.txt",
                     "BouncyCastle-LICENSE.md", "CDMP-THIRD-PARTY-NOTICES.txt", "COPYING-CDMP.txt",
                     "CoopRelay-BUILD.md", "CoopRelay-source.zip"):
            add("Client/Coop/Server/" + name)
        for name in ("cdmp.asi", "winmm.dll", "manifest.sha256", "LICENSE", "CREDITS.md",
                     "PRIVACY.md", "THIRD-PARTY-NOTICES.txt"):
            add("coop/HostKit/" + name)
        for name in ("steam/Start-Coop.ps1", "steam/SavedLogin.ps1", "steam/SteamConsole.cs",
                     "Native/world.sha256", "Relay/relay.sha256"):
            add("coop/" + name)
        if verified_null:
            # Keep this tested release separate from the local ModClient install.
            artifact = ROOT / ".work/title-release/Release/CrimsonRender.asi"
            coop_launch._check_file(artifact, ROOT)
            renderer = artifact.read_bytes()
            expected = "28d8c4404e703c2ea5968b697320e9840cc2a8ee63296c996db89232b309a373"
            if digest(renderer) != expected:
                raise ValueError("Unexpected 4090 Null release binary")
            put("coop/RenderKit/CrimsonRender.asi", renderer)
            put("coop/RenderKit/renderer.sha256", (expected + "\r\n").encode("ascii"))
        else:
            add(".work/mod-build/Release/CrimsonRender.asi", "coop/RenderKit/CrimsonRender.asi")
            add(".work/mod-installed.sha256", "coop/RenderKit/renderer.sha256")
        add("ServerData/ModClient/Ultimate-ASI-Loader-LICENSE.txt", "coop/HostKit/Loader-LICENSE.txt")
        add("coop/HostKit/build.ps1", "Source/coop/HostKit/build.ps1")
        for name in ("prepare.py", "combat.py", "relay8.py", "puppets.py", "mesh.h", "mesh_loop.inl",
                     "exploration.h", "party_model.inl", "host_world.inl", "puppet_disconnect.inl", "puppet_slots.inl", "test_mesh.cpp",
                     "test_puppets.cpp", "test_puppets.py", "CMakeLists.txt"):
            add("coop/HostKit/multi/" + name, "Source/coop/HostKit/multi/" + name)
        add("vendor/CDMP-0.5.115-source.zip", "Source/CDMP-0.5.115-source.zip")
        for path in (ROOT / "coop/Native").iterdir():
            if path.suffix in (".cpp", ".h", ".inl") or path.name == "CMakeLists.txt":
                add("coop/Native/" + path.name, "Source/coop/Native/" + path.name)
        for name in ("LICENSE", "CREDITS.md", "THIRD-PARTY-NOTICES.txt"):
            add("coop/GameKit/" + name, "Source/coop/GameKit/" + name)
        for key, (url, expected) in RUNTIMES.items():
            with get_runtime(url, expected) as runtime:
                for item in runtime.infolist():
                    if item.is_dir():
                        continue
                    data = runtime.read(item)
                    if item.filename == "python314._pth":
                        data += b"\r\n..\\..\r\n"
                    put(f"runtime/{key}/{item.filename}", data)
        put("kit.json", json.dumps(dict(build=isolation.BUILD, resources=resources(), files=files),
                                   indent=2, sort_keys=True).encode("ascii"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch-only", action="store_true",
                        help="Publish the standalone World-Watch.cmd and checksum without building a host kit.")
    parser.add_argument("--check-save-only", action="store_true",
                        help="Publish a separate read-only World-Check.cmd for already deployed hosts.")
    parser.add_argument("--verified-null", action="store_true",
                        help="Build a separate host kit with the pinned 4090 Null renderer.")
    args = parser.parse_args(argv)
    dest = ROOT / "dist/Host"
    dest.mkdir(parents=True, exist_ok=True)
    isolation.check_entry(dest)
    if args.check_save_only:
        data = watch_script().replace(b'"%~f0" %*', b'"%~f0" --sshd-status --check-save %*', 1)
        publish_watch(dest, data, "World-Check.cmd")
        return
    if args.watch_only:
        publish_watch(dest, watch_script())
        return
    final = dest / ("CrimsonDedicatedServer-4090.zip")
    tmp = dest / (uuid.uuid4().hex + ".zip")
    try:
        if args.verified_null:
            build(tmp, verified_null=True)
        else:
            build(tmp)
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None:
                raise ValueError("ZIP integrity check failed")
            watcher = z.read(f"{NAME}/{WATCH}")
        with tmp.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        tmp.replace(final)
        final.with_suffix(".zip.sha256").write_text(f"{checksum}  {final.name}\n", "ascii")
        print(final, final.stat().st_size, checksum)
        publish_watch(dest, watcher)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
