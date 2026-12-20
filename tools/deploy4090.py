"""Installer for an extracted CrimsonHost4090 kit. Never starts a game during install."""
import argparse
import ctypes
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid

import coop_gameplay
import coop_launch
import isolation
from tools import deploy_world4090 as worlds


ROOT = isolation.ROOT
CLIENT = ROOT / "Client"
SERVER = CLIENT / "Coop/Server"
DATA = ROOT / "ServerData"
SOURCE = DATA / "game-source.json"
SETTINGS = SERVER / "server.json"
PWSH = ROOT / "runtime/pwsh/pwsh.exe"
STEAM = ROOT / "coop/steam/Start-Coop.ps1"
LOGIN = DATA / "SteamCMD/startup.json"
HOST = ["-nogui", "--world", "headless", "--players", "--project-client"]


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def plain(path, directory=False):
    isolation.check_entry(path)
    need(path.is_dir() if directory else path.is_file(), f"Unexpected file type: {path.name}")
    return path


def directory(path):
    need(path.is_absolute() and not path.drive.startswith("\\\\") and ".." not in path.parts,
         "Use a local Windows drive with a short absolute path.")
    for parent in (*reversed(path.parents), path):
        plain(parent, True)
    return path


def sha(path):
    with plain(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(root):
    entries = json.loads(plain(root / "kit.json").read_bytes())
    need(entries["build"] == isolation.BUILD, "Unexpected deployment version.")
    if "initial_world" in entries:
        need(entries["initial_world"] == worlds.INITIAL and worlds.INITIAL_FILE in entries["files"],
             "Initial world manifest mismatch.")
    checked = {root}
    for rel, digest in entries["files"].items():
        path = root / rel
        need(path.is_relative_to(root) and ".." not in path.parts and ":" not in rel,
             "Invalid kit path.")
        if path.parent not in checked:
            directory(path.parent)
            checked.add(path.parent)
        need(sha(path) == digest, f"Damaged deployment file: {rel}. Extract a fresh kit.")
    return entries["resources"]


def atom_json(path, obj):
    if os.path.lexists(path):
        plain(path)
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8") as out:
        json.dump(obj, out, indent=2)
        out.write("\n")
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def game_root(value):
    folder = Path(os.path.abspath(str(value).strip().strip('"')))
    if folder.name.casefold() == "crimsondesert.exe":
        folder = folder.parent
    if folder.name.casefold() == "bin64":
        folder = folder.parent
    return directory(folder)


def find_game(given, interactive):
    if SOURCE.exists():
        source = game_root(json.loads(plain(SOURCE).read_bytes())["game"])
        need(not given or source == game_root(given),
             "This kit is already linked to another game. Extract a fresh copy to change it.")
        return source
    if given:
        return game_root(given)
    if (CLIENT / "bin64/CrimsonDesert.exe").is_file():
        return game_root(CLIENT)
    import winreg
    options = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as steam:
            options.append(Path(winreg.QueryValueEx(steam, "SteamPath")[0]) / "steamapps/common/Crimson Desert")
    except OSError:
        pass
    options += [ROOT.parent / "Client", ROOT.parent / "Crimson Desert"]
    for option in options:
        if (option / "bin64/CrimsonDesert.exe").is_file():
            print(f"Found game at {option}")
            if not interactive or input("Use it? [Y/n] ").strip().lower() in ("", "y", "yes"):
                return game_root(option)
    need(interactive, "Supply --game with the local 4090 game folder.")
    return game_root(input("Drag the game folder here or paste its path, then press Enter: "))


def validate_source(source, resources, full=False):
    directory(source / "bin64/d3d12")
    isolation.verify_build(source / "bin64/CrimsonDesert.exe")
    groups = sorted({Path(rel).parts[0] for rel in resources})
    need({"0000", "meta"}.issubset(groups), "Missing game resource manifest.")
    for group in groups:
        directory(source / group)
    for rel, (size, digest) in resources.items():
        path = plain(source / rel)
        need(path.stat().st_size == size, f"Unexpected 4090 resource size: {rel}")
        if full or rel.startswith("meta/"):
            need(sha(path) == digest, f"4090 resource mismatch: {rel}")
    return groups


def copy_bin(source, destination, entries):
    if os.path.lexists(destination):
        directory(destination)
        return
    # Publish once, only after hashing all stock binaries. No client mods or logs.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".copy-") as temp:
        ready = Path(temp) / "bin64"
        for rel, digest in entries.items():
            out = ready / rel
            out.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(plain(source / rel), out)
            need(sha(out) == digest, f"Stock binary mismatch: {rel}")
        # Newly copied executables can be held briefly by the Windows file
        # scanner. Keep the staged directory private until the rename succeeds.
        for attempt in range(11):
            need(not os.path.lexists(destination), "Another installation created bin64 during staging.")
            try:
                ready.rename(destination)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 10:
                    raise
                time.sleep(min(0.1 * 2**attempt, 1.0))


def same_junction(path, target):
    info = path.lstat()
    return (getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT
            and Path(os.readlink(path).removeprefix("\\\\?\\")) == target
            and path.resolve(strict=True) == target)


def link_resources(source, dest, groups, *, create):
    if source == dest:
        return
    import _winapi
    made = []
    try:
        for name in groups:
            original, link = source / name, dest / name
            if create and not os.path.lexists(link):
                _winapi.CreateJunction(str(original), str(link))
                made.append((link, original))
            need(same_junction(link, original), f"Resource path already occupied or changed: {name}")
    except BaseException:
        for path, target in reversed(made):
            if same_junction(path, target):
                path.rmdir()  # This exact new junction only. Never recurse through it.
        raise


def endpoint(address, port):
    try:
        return coop_launch.listen_ipv4(address, port)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None


def local_ipv4():
    try:
        rows = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    ips = {ipaddress.IPv4Address(sa[0]) for *_, sa in rows}
    return [str(ip) for ip in sorted(ips)
            if 1 <= ip.packed[0] <= 223 and not ip.is_loopback and not ip.is_link_local]


def auto_bind(interactive):
    addresses = local_ipv4()
    if len(addresses) == 1:
        chosen = addresses[0]
        if not interactive:
            return chosen
        return input(f"Bind IPv4 [{chosen}] (0.0.0.0 for all, 127.0.0.1 for local only): ").strip() or chosen
    if interactive:
        print("Local IPv4 options:", ", ".join(addresses) or "No address detected")
        chosen = input("Enter adapter IPv4 (0.0.0.0 for all, 127.0.0.1 for local only): ").strip()
        if chosen:
            return chosen
    raise RuntimeError("Supply --bind with the VPS adapter IPv4 or --bind 0.0.0.0 for all IPv4 interfaces.")


def network(args, *, write):
    cfg = {"BindAddress": "127.0.0.1", "Port": 31337, "Capacity": 16, "OpenJoin": True}
    if os.path.lexists(SETTINGS):
        cfg = json.loads(plain(SETTINGS).read_bytes())
    address, port = cfg["BindAddress"], cfg["Port"]
    if write:
        cfg.setdefault("OpenJoin", True)
        if getattr(args, "open_join", None) is not None:
            cfg["OpenJoin"] = args.open_join
        if args.capacity is not None:
            cfg["Capacity"] = args.capacity
        elif args.interactive:
            cfg["Capacity"] = int(input(f"Real players (2-16) [{cfg['Capacity']}]: ").strip() or cfg["Capacity"])
        if args.bind == "auto":
            address = auto_bind(args.interactive)
        elif args.bind is not None:
            address = args.bind
        elif args.interactive:
            print("Local addresses:", ", ".join(local_ipv4()), "  0.0.0.0 = all IPv4, 127.0.0.1 = local only")
            address = input(f"Bind IPv4 [{address}]: ").strip() or address
        if args.interactive and args.port is None:
            port = int(input(f"TCP and UDP port [{port}]: ").strip() or port)
        port = args.port if args.port is not None else port
    ip, port = endpoint(address, port)
    need(type(cfg.get("Capacity")) is int and 2 <= cfg["Capacity"] <= 16, "Player count must be 2-16.")
    need(type(cfg.get("OpenJoin", False)) is bool, "OpenJoin must be true or false.")
    # Never listen, send traffic, or change the firewall during configuration.
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        for sock in tcp, udp:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((ip, port))
    if write:
        cfg.update(BindAddress=ip, Port=port)
        atom_json(SETTINGS, cfg)
    print(f"TCP + UDP {ip}:{port} | {cfg['Capacity']} guest slots" + (" (local only)" if ip.startswith("127.") else ""))
    if cfg.get("OpenJoin"):
        print("OpenJoin enabled. Anyone who can reach this host can request a seat without a player key file.")
    else:
        print("OpenJoin disabled. Run Configure-Network.cmd --open-join to enable address-only joins.")
    if ip.startswith("127."):
        print("[WARNING] Remote joins disabled. Run Configure-Network.cmd with a reachable adapter IPv4.")
    else:
        if ip == "0.0.0.0":
            print("All IPv4 interfaces selected. Players must use the server DNS name or a reachable IPv4.")
        print(f"Allow trusted players through TCP and UDP {port} in host/cloud firewalls. "
              "Check NAT and DNS separately. External reachability has not been tested.")


def runtime():
    need(os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8, "Windows x64 required.")
    need(len(str(isolation.SAVE).encode("utf-8")) <= 155, "Extract to a short path such as D:\\CD4090.")
    system = Path(os.environ["SystemRoot"]) / "System32"
    files = ("mfplat.dll", "d3d11.dll", "d3d12.dll", "dxgi.dll", "d3dcompiler_47.dll",
             "gdiplus.dll", "xinput1_4.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
    missing = [name for name in files if not (system/name).is_file()]
    if not (system.parent / "SysWOW64/kernel32.dll").is_file():
        missing.append("WoW64")
    need(not missing, "Missing Windows components: " + ", ".join(missing) + ". See README.md.")
    need(hasattr(ctypes.windll.kernel32, "CreatePseudoConsole"), "Windows ConPTY is unavailable.")
    os.environ["PATH"] = str(PWSH.parent) + os.pathsep + os.environ["PATH"]
    os.environ["POWERSHELL_TELEMETRY_OPTOUT"] = "1"
    os.environ["POWERSHELL_UPDATECHECK"] = "Off"


def steam(action):
    subprocess.run([str(PWSH), "-NoLogo", "-NoProfile", "-File", str(STEAM),
                    "-Action", action, "-NoGui"], cwd=ROOT, check=True)


def prepare_steamcmd():
    """Finish the first download outside the supervised game login timeout."""
    tool = DATA / "SteamCMD/Tool"
    if all((tool / name).is_file() for name in ("steamcmd.exe", "steamclient.dll")):
        steam("Prepare")
        return
    print("First SteamCMD installation. Waiting for the Valve updater...", flush=True)
    script = plain(ROOT / "Update-SteamCMD.cmd")
    shell = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
    result = subprocess.run([str(shell), "/d", "/c", script.name], cwd=ROOT,
                            env=dict(os.environ, CD4090_BATCH="1"))
    need(result.returncode == 0, "SteamCMD update failed. Check the updater output and rerun Deploy.cmd.")


def run_host(*options):
    return subprocess.run([sys.executable, "-B", "-u", str(ROOT / "server.py"), *options], cwd=ROOT).returncode


def offline():
    from winhost import check_processes, entries
    check_processes(require_steam=False)
    need(not any(p.exe.casefold() in ("coopserver.exe", "cooprelay.exe") for p in entries(False)),
         "Stop the co-op services before deployment or reconfiguration.")


def prepare_world(args):
    if args.action == "install":
        if args.world:
            worlds.import_world(ROOT, args.world)
        elif not args.no_initial_world and (ROOT / worlds.INITIAL_FILE).is_file():
            _, installed = worlds.install_initial(ROOT)
            print("Installed the bundled 4090 world." if installed else "Preserved the existing world.")
    present = os.path.lexists(isolation.SAVE) and any(directory(isolation.SAVE).iterdir())
    if present:
        info = worlds.verify_world(ROOT)
        print(f"World verified. Slots={info['slots']} Terrain={info['tiles']}")
    return present


def prepare(args):
    directory(ROOT)
    runtime()
    offline()
    print("Checking package integrity and stock 4090 files...", flush=True)
    resources = manifest(ROOT)
    source = find_game(args.game, args.interactive)
    need(source == CLIENT or not (source.is_relative_to(ROOT) or ROOT.is_relative_to(source)),
         "Keep the extracted server folder outside the game installation.")
    groups = validate_source(source, resources, args.full)
    if args.action == "install" and args.bind is None and not os.path.lexists(SETTINGS):
        args.bind = "auto"
    directory(SERVER)
    if os.path.lexists(DATA):
        directory(DATA)
    if args.action == "install":
        isolation.ensure_directory(DATA)
        copy_bin(source/"bin64", CLIENT/"bin64", isolation._mod_manifest())
    else:
        need(SOURCE.is_file(), "Run Deploy.cmd first.")
    need(coop_gameplay.portable_renderer() is not None, "Missing portable Null renderer.")
    coop_launch.verify_gameplay(ROOT, hidden=True)
    link_resources(source, CLIENT, groups, create=args.action == "install")
    if args.action == "install" and not SOURCE.exists():
        atom_json(SOURCE, {"game": str(source)})
    network(args, write=args.action in ("install", "network"))
    if args.action == "network":
        return 0
    has_world = prepare_world(args)
    if args.action == "install":
        if not args.stage_only:
            prepare_steamcmd()
            subprocess.run([str(SERVER/"CoopServer.exe"), "--init"], cwd=SERVER, check=True)
            print("Keep the server's private folder on this host. Never distribute it to players.")
        print("Files staged." if args.stage_only else "Deployment complete. No game or server started.")
        if not has_world:
            print("World pending. Use Launch.cmd to choose a private 4090 slot.")
        if not args.stage_only and not LOGIN.is_file():
            print("Start.cmd will prompt for local SteamCMD configuration on first interactive use.")
        return 0
    if args.action == "verify":
        isolation.prepare()  # Exercise the shell-folder probe without starting a game.
        print("Offline game, kit and profile checks passed.")
        if not has_world:
            print("World pending. No save or terrain verification was performed.")
        return 0
    need(has_world, "No server world. Import a private world with its matching 4090 terrain cache first.")
    isolation.prepare()
    directory(SERVER/"private")
    plain(SERVER/"private"/"server.pfx")
    if args.action == "start" and not os.path.lexists(LOGIN) and sys.stdin.isatty():
        print("First launch. Configure the licensed SteamCMD login for this Windows account.")
        steam("Configure")
    need(LOGIN.is_file(), "Run Configure-Steam.cmd as the Windows account that will host the game.")
    from winhost import check_processes
    check_processes()
    if args.action == "check":
        return run_host(*HOST, "--check-only")
    if getattr(args, "verbose", False):
        os.environ.pop("CRIMSON_HOST_STEPS", None)
    return run_host(*HOST)


def main(argv=None):
    cli = argparse.ArgumentParser(description="Crimson 4090 local Windows host deployment")
    actions = cli.add_subparsers(dest="action", required=True)
    for name in ("install", "verify", "network", "check", "start"):
        p = actions.add_parser(name)
        if name == "start":
            p.add_argument("--verbose", action="store_true", help="Print the original periodic diagnostics.")
        if name in ("install", "network"):
            p.add_argument("--bind", help="Local IPv4, 0.0.0.0 for all IPv4 interfaces, or auto.")
            p.add_argument("--port", type=int)
            p.add_argument("--capacity", type=int, choices=range(2, 17))
            p.add_argument("--open-join", action=argparse.BooleanOptionalAction, default=None,
                           help="Allow players to join with an address and port. Enabled on fresh deployments.")
            p.add_argument("--non-interactive", action="store_true")
        if name == "install":
            p.add_argument("--game")
            selection = p.add_mutually_exclusive_group()
            selection.add_argument("--world", type=Path, help="Use your private world ZIP instead of the starter.")
            selection.add_argument("--no-initial-world", action="store_true", help="Leave an empty host for later import.")
            p.add_argument("--stage-only", action="store_true",
                           help="No SteamCMD preparation, key generation or external programs")
        p.add_argument("--full", action="store_true", help="Hash all game resources, including large PAZ files")
    for name in ("status", "stop", "login", "export", "import", "shaders", "shader-test"):
        p = actions.add_parser(name)
        if name in ("export", "import"):
            p.add_argument("archive", nargs="?")
    args = cli.parse_args(argv)
    if args.action == "shader-test":
        manifest(ROOT)
        directory(CLIENT / "bin64")
        return subprocess.run([str(ROOT / "tools/ShaderTest.exe")], cwd=ROOT, timeout=60).returncode
    if args.action == "shaders":
        from tools import shader_status
        return shader_status.main()
    if args.action in ("stop", "status"):
        return run_host("stop" if args.action == "stop" else "save-status")
    if args.action == "login":
        runtime()
        offline()
        manifest(ROOT)
        steam("Configure")
        return 0
    if args.action in ("export", "import"):
        offline()
        path = Path((args.archive or input("Private world ZIP path: ")).strip().strip('"'))
        result = (worlds.import_world if args.action == "import" else worlds.export_world)(ROOT, path)
        print(f"World {args.action} completed. Slots={result['slots']} Terrain={result['tiles']}")
        return 0
    args.game = getattr(args, "game", None)
    args.interactive = sys.stdin.isatty() and not getattr(args, "non_interactive", True)
    return prepare(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, KeyError, EOFError, subprocess.SubprocessError) as exc:
        from tools.host_console import write_line
        write_line(sys.stderr, "ERROR", f"[ERROR] {exc}")
        sys.exit(1)
