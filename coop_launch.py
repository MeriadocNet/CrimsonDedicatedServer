"""Own one co-op listener and, optionally, one supervised local game."""
import json
from contextlib import closing, contextmanager
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
from queue import Queue, Empty
import shutil
import stat
import subprocess
import threading
import sys
import time
import uuid

import host_log
import isolation


STARTUP_SECONDS = 30
HEARTBEAT_SECONDS = 12


def _check_file(path, root):
    current = root
    for name in path.relative_to(root).parts:
        current /= name
        isolation.check_entry(current)
    if not path.is_file():
        raise RuntimeError(f"Expected a regular file at {path}")


def _steam_command(root, action, nogui):
    # The interactive console goes directly to PowerShell and SteamCMD.
    # Never redirect, collect, or parse credential prompts or account data.
    script = root / "coop/steam/Start-Coop.ps1"
    _check_file(script, root)
    pwsh = shutil.which("pwsh.exe")
    if not pwsh:
        raise RuntimeError("PowerShell 7.3+ (pwsh.exe) is required for SteamCMD.")
    command = [pwsh, "-NoProfile", "-File", str(script), "-Action", action]
    if nogui:
        command.append("-NoGui")
    return command


def query_steam(root, *, check_only=False, nogui=False):
    action = "Check" if check_only else "Query"
    host_log.info("Checking SteamCMD files." if check_only else "Starting SteamCMD application query.")
    command = _steam_command(root, action, nogui)
    result = subprocess.run(command, cwd=root)
    if result.returncode:
        raise RuntimeError(f"SteamCMD {action} failed ({result.returncode}). No service or game started.")


@contextmanager
def steam_session(root, *, nogui=False):
    """Keep the configured SteamCMD process attached to this run only."""
    if not (root / "ServerData/SteamCMD/startup.json").is_file():
        # Retain the original interactive terminal for unconfigured installations.
        query_steam(root, nogui=nogui)
        yield None
        return
    runtime = root / "ServerData/Runtime"
    isolation.ensure_directory(runtime)
    session = uuid.uuid4().hex
    ready = runtime / f"steam-{session}.ready"
    stop = runtime / f"steam-{session}.stop"
    if any(os.path.lexists(p) for p in (ready, stop)):
        raise RuntimeError("Unexpected SteamCMD session files.")
    command = _steam_command(root, "Hold", nogui)
    command.extend(["-SessionId", session, "-ParentId", str(os.getpid())])
    host_log.info("Starting project SteamCMD. It will stay running with this host.")
    process = subprocess.Popen(command, cwd=root,
                               creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        deadline = time.monotonic() + 360
        while True:
            if process.poll() is not None:
                raise RuntimeError("SteamCMD stopped before the application query completed.")
            if ready.exists():
                _check_file(ready, root)
                if ready.stat().st_size > 12 or ready.read_bytes() != str(process.pid).encode("ascii"):
                    raise RuntimeError("Invalid SteamCMD readiness signal.")
                if process.poll() is not None:
                    raise RuntimeError("SteamCMD stopped during startup.")
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("SteamCMD readiness timed out.")
            time.sleep(0.2)
        host_log.info("SteamCMD is running. The game still checks Steam authorization.")
        yield process
    finally:
        if process.poll() is None:
            stop.touch(exist_ok=False)
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            host_log.warning("SteamCMD helper has not finished. Its stop request is still active.")
        else:
            for path in (ready, stop):
                path.unlink(missing_ok=True)


def check_world(world, *, project_client=False):
    if world == "off":
        return
    from winhost import check_processes

    check_processes()
    if world == "headless":
        from coop_gameplay import portable_renderer
        if not project_client or portable_renderer() is None:
            isolation.check_mod()
            isolation.verify_build(isolation.MOD_EXE)
    else:
        isolation.verify_build()
    for directory in reversed(isolation.SAVE.parents):
        if directory.is_relative_to(isolation.ROOT):
            isolation.check_entry(directory)
    isolation.safe_tree(isolation.SAVE)
    if not any(p.stat().st_size and (p.parent / "lobby.save").is_file()
               for p in isolation.SAVE.glob("*/slot*/save.save")):
        raise RuntimeError("A project save is required for the selected world mode.")
    host_log.info(f"Verified build {isolation.BUILD}, project saves and {world} prerequisites.")


class Listener:
    """Only trust fresh heartbeats from the server process we started."""

    def __init__(self, exe: Path, runtime: Path, world: str, *, players=False, hide_host=False):
        self.relay = None
        self.hide_host = hide_host
        self.null_stage = None
        self.run = uuid.uuid4().hex
        self.world_run = self.run if world != "off" else None
        self.stop_file = runtime / f"coop-{self.run}.stop"
        self.status = exe.parent / "status.json"
        if os.path.lexists(self.stop_file):
            raise FileExistsError(self.stop_file)
        args = [str(exe), "--stop-file", str(self.stop_file)]
        if self.world_run is not None:
            args.extend(["--world-run", self.world_run])
        if players:
            args.extend(["--players", "4090"])
        self.room_key = os.urandom(32) if players and self.world_run else None
        if self.room_key is not None:
            args.append("--room-stdin")
        if hide_host:
            args.append("--hide-host")
        self.last = None
        self.last_seen = None
        self.link_warning = False
        self.created_stop = False
        self.started = time.time_ns()
        # Only Python handles Ctrl+C. The listener receives an explicit stop
        # request even if cancellation occurs while the game is still starting.
        self.process = subprocess.Popen(
            args, cwd=exe.parent, stdin=subprocess.PIPE if self.room_key is not None else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        if self.room_key is not None:
            # One per-run key for the listener and UDP relay. Never put it
            # in a command line, environment variable, status file or log.
            try:
                stream = self.process.stdin
                stream.write(self.room_key)
                if sys.stdin and sys.stdin.isatty():
                    stream.flush()
                    def commands():
                        try:
                            for line in sys.stdin:
                                if self.process.poll() is not None:
                                    break
                                stream.write(line.strip().encode("utf-8") + b"\n")
                                stream.flush()
                        except (OSError, ValueError):
                            pass
                        finally:
                            stream.close()
                    threading.Thread(target=commands,daemon=True).start()
                else:
                    stream.close()
            except OSError:
                stream.close()
                self.process.wait(timeout=10)
                raise RuntimeError("The listener did not accept the room configuration.") from None

    def snapshot(self):
        if getattr(self, "steam", None) is not None and self.steam.poll() is not None:
            raise host_log.RuntimeFailure("SteamCMD stopped unexpectedly during the server session.")
        if self.relay is not None and self.relay.poll() is not None:
            raise host_log.RuntimeFailure("Gameplay relay stopped unexpectedly.")
        code = self.process.poll()
        if code is not None:
            failure = host_log.RuntimeFailure if self.last_seen is not None else RuntimeError
            raise failure(f"CoopServer PID {self.process.pid} exited unexpectedly (code {code}).")
        try:
            # The server replaces this file every 500 ms. A handle to the old
            # directory entry can briefly report zero links during replacement.
            # Skip such a sample without trusting its data or renewing its age.
            info = self.status.lstat()
            if (not stat.S_ISREG(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise RuntimeError("Unsafe CoopServer status file.")
            if info.st_nlink != 1:
                if not self.link_warning:
                    host_log.warning("Skipping unsettled status file. Waiting for a single-link heartbeat.")
                    self.link_warning = True
                raise PermissionError("Unstable status entry")
            if info.st_size > 65536:
                raise RuntimeError("Oversize CoopServer status.")
            if info.st_mtime_ns >= self.started and info.st_mtime_ns != self.last_seen:
                with self.status.open("rb") as source:
                    opened = os.fstat(source.fileno())
                    if opened.st_nlink != 1 or not os.path.samestat(info, opened):
                        raise PermissionError("Status changed while opening")
                    data = source.read(65537)
                if len(data) > 65536:
                    raise RuntimeError("Oversize CoopServer status.")
                record = json.loads(data.decode("utf-8-sig"))
                if (isinstance(record, dict) and type(record.get("Pid")) is int and record["Pid"] == self.process.pid
                        and record.get("WorldRun") == self.world_run and record.get("State") != "stopped"):
                    self.last_seen = info.st_mtime_ns
                    self.link_warning = False
                    self.last = {key: record[key] for key in ("Pid", "Port", "Capacity", "Online", "InWorld", "HostReady", "HostRunning",
                                                            "PlayerSaves","HideHost","SyncedGuests","PlayerLink","OpenJoin")
                                 if type(record.get(key)) in (int, bool)}
                    for key in ("HostState", "State", "BindAddress"):
                        if isinstance(record.get(key), str):
                            self.last[key] = record[key][:80]
        except (FileNotFoundError, PermissionError, ValueError):
            # A startup or replacement in progress is retried up to the deadline.
            pass
        if self.last_seen is not None and time.time_ns() - self.last_seen > HEARTBEAT_SECONDS * 10**9:
            raise host_log.RuntimeFailure("CoopServer heartbeat expired.")
        return self.last

    def wait_ready(self):
        host_log.info(f"Waiting for CoopServer PID {self.process.pid} to publish its first heartbeat.")
        deadline = time.monotonic() + STARTUP_SECONDS
        while time.monotonic() < deadline:
            state = self.snapshot()
            if state is not None:
                host_log.info(f"CoopServer ready. PID {self.process.pid}, run {self.run}, port {state.get('Port')}.")
                return
            time.sleep(0.1)
        raise RuntimeError("No matching CoopServer startup heartbeat. Game was not started.")

    def close(self):
        if self.process.poll() is not None:
            return
        host_log.info("Requesting a normal CoopServer shutdown.")
        try:
            with self.stop_file.open("x"):
                self.created_stop = True
            self.process.wait(timeout=8)
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            if self.process.poll() is None:
                # The fallback is restricted to our own listener, never Steam or the game.
                host_log.error("Listener did not shut down normally. Ending the owned CoopServer child.")
                self.process.terminate()
                self.process.wait(timeout=5)
            raise
        finally:
            if self.created_stop and self.process.poll() is not None:
                self.stop_file.unlink(missing_ok=True)
        if self.process.returncode:
            raise host_log.RuntimeFailure(f"CoopServer returned {self.process.returncode} during shutdown.")
        host_log.info("CoopServer stopped.")


def room_code(key, run):
    tag = hmac.digest(key,("CrimsonCoop/room/4090/" + run).encode("ascii"),"sha256")
    return "".join("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[b & 31] for b in tag[:16])


def verify_gameplay(root, *, hidden=False):
    import coop_gameplay
    kit = root / ("coop/HostKit" if hidden else "coop/GameKit")
    coop_gameplay._kit(coop_gameplay._directory(kit))
    relay = root / "Client/Coop/Server/CoopRelay.exe"
    receipt = root / "coop/Relay/relay.sha256"
    for path in (relay,receipt):
        _check_file(path,root)
    if receipt.read_text(encoding="ascii").strip() != hashlib.sha256(relay.read_bytes()).hexdigest():
        raise RuntimeError("Gameplay relay verification failed.")
    plugin = root / "Client/Coop/Server/CrimsonWorld.asi"
    digest = root / "coop/Native/world.sha256"
    for path in (plugin,digest):
        _check_file(path,root)
    data = plugin.read_bytes()
    if not data or digest.read_text(encoding="ascii").strip().lower()!=hashlib.sha256(data).hexdigest():
        raise RuntimeError("World state plugin verification failed.")
    return kit, relay, data


def listen_ipv4(address, port):
    """Wildcard is a listener setting only, never a transport destination."""
    try:
        ip = ipaddress.IPv4Address(address) if isinstance(address, str) else None
    except ipaddress.AddressValueError:
        ip = None
    if (ip is None or (not ip.is_unspecified and not 1 <= ip.packed[0] <= 223)
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("Specify a local IPv4 or 0.0.0.0 (all IPv4 interfaces), and a separate port 1-65535.")
    return str(ip), port


@contextmanager
def private_relay(exe, address, port, code):
    ip, port = listen_ipv4(address, port)
    child = subprocess.Popen([str(exe),"--bind",str(ip),"--port",str(port)],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,cwd=exe.parent,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        ready = Queue()
        threading.Thread(target=lambda: ready.put(child.stdout.readline(64)),daemon=True).start()
        child.stdin.write(code.encode("ascii")+b"\n")
        child.stdin.flush()
        try:
            line = ready.get(timeout=8)
        except Empty:
            raise RuntimeError("Gameplay relay did not report readiness within eight seconds.") from None
        if line.strip() != b"READY" or child.poll() is not None:
            try:
                reason = child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                raise RuntimeError("Unexpected gameplay relay startup response.") from None
            detail = {1: "Check the IPv4 address and port.", 2: "Room setup failed.",
                      3: "Check UDP availability and the selected IPv4 address.",
                      4: "Internal relay or pipe error."}.get(reason, "Unexpected shutdown.")
            raise RuntimeError(f"Gameplay relay exited at startup ({reason}). {detail}")
        host_log.info(f"Private gameplay relay listening on UDP {ip}:{port}.")
        yield child
    finally:
        try:
            child.stdin.close()
        except BrokenPipeError:
            pass
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.terminate()
            child.wait(5)
        child.stdout.close()


def launch_players(root, listener, world, launch):
    import coop_gameplay
    kit, relay, host_plugin = verify_gameplay(root, hidden=listener.hide_host)
    code = room_code(listener.room_key,listener.world_run)
    ip, port = listen_ipv4(listener.last["BindAddress"], listener.last["Port"])
    local_target = "127.0.0.1" if ip == "0.0.0.0" else ip
    with private_relay(relay, ip, port, code) as child:
        listener.relay = child
        def stage(directory):
            return coop_gameplay.stage(directory,kit,host=True,endpoint=f"{local_target}:{port}",
                                       room=code,nickname="Server" if listener.hide_host else "Host",
                                       host_plugin=host_plugin)
        if world == "headless":
            # Prepare and verify the pristine renderer tree before adding any
            # temporary multiplayer files. Retain them until the game exits.
            listener.null_stage = stage
            try:
                options = {"project_client":True} if listener.project_client else {}
                return launch(world,0,"null",coop=listener,**options)
            finally:
                listener.null_stage = None
        with stage(root/"Client/bin64"):
            return launch(world,0,"default",coop=listener)


def run(world, launch, *, root=isolation.ROOT, check_only=False, nogui=False, players=False, hide_host=False,
        project_client=False):
    if world not in ("headless", "private", "host", "off"):
        raise ValueError("Unknown world mode")
    if nogui and world == "host":
        raise ValueError("The interactive host cannot run with -nogui.")
    if hide_host and (not players or world == "off"):
        raise ValueError("--hide-host requires --players with a game world.")
    if project_client and (not players or world != "headless"):
        raise ValueError("--project-client requires --world headless --players")
    hide_host = hide_host or (players and world == "headless")
    exe = root / "Client/Coop/Server/CoopServer.exe"
    runtime = root / "ServerData/Runtime"
    _check_file(exe, root)
    try:
        # Check Steam Desktop, competing game instances and world files before
        # prompting for SteamCMD credentials. Game() checks again at launch.
        if project_client:
            check_world(world, project_client=True)
            isolation.verify_build(isolation.EXE)
        else:
            check_world(world)
        if players and world != "off":
            verify_gameplay(root, hidden=hide_host)
        if check_only:
            query_steam(root, check_only=True, nogui=nogui)
            host_log.info("Co-op preflight passed. No login, listener or game launch. Ownership is checked at game launch.")
            return 0
        isolation.ensure_directory(runtime)
        with steam_session(root, nogui=nogui) as steam, closing(
                Listener(exe, runtime, world, players=players, hide_host=hide_host)) as listener:
            listener.steam = steam
            listener.project_client = project_client
            listener.wait_ready()
            if players and not listener.last.get("PlayerSaves"):
                raise RuntimeError("The deployed listener does not support player saves.")
            if hide_host and listener.last.get("HideHost") is not True:
                raise RuntimeError("The deployed listener did not confirm hidden host mode.")
            if world == "off":
                host_log.info("Network only. No game world. Press Ctrl+C to stop.")
                while listener.process.poll() is None:
                    listener.snapshot()
                    time.sleep(0.5)
                host_log.error(f"CoopServer exited unexpectedly (code {listener.process.returncode}).")
                return listener.process.returncode
            if players:
                return launch_players(root,listener,world,launch)
            renderer = "null" if world == "headless" else "default"
            return launch(world, 0, renderer, coop=listener)
    except KeyboardInterrupt:
        host_log.info("Co-op startup or network session canceled.")
        return 130
