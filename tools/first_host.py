"""First-run host setup. No save files or account identifiers ship with the kit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

import deploy
from tools import deploy_world4090 as world


def check_dlc(source, *, full=False):
    """Check the licensed Steam installation without copying any game resources."""
    deploy.isolation.verify_build(source / "bin64/CrimsonDesert.exe")
    folder = source / "dlc/dlc_01"
    if not folder.is_dir():
        raise ValueError("Missing dlc_01. Install it through Steam, or use Launch.cmd with a base-game save.")
    entries = json.loads(deploy.plain(deploy.ROOT / "tools/dlc-4090.json").read_bytes())
    if len(entries) != 120:
        raise ValueError("Incomplete 4090 DLC manifest.")
    checked = set()
    for rel, (size, digest) in entries.items():
        if not re.fullmatch(r"(?:[0-9]{4}|meta)/[0-9]+\.[a-z]+", rel) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid 4090 DLC manifest.")
        path = folder / rel
        if path.parent not in checked:
            deploy.directory(path.parent)
            checked.add(path.parent)
        if not path.is_file() or deploy.plain(path).stat().st_size != size:
            raise ValueError(f"Missing or incomplete DLC file: {rel}. Verify the 4090 installation in Steam.")
        if (full or rel.startswith("meta/")) and deploy.sha(path) != digest:
            raise ValueError(f"DLC checksum mismatch: {rel}. Verify the 4090 installation in Steam.")
    print("DLC 4090 verified:", len(entries), "files,", "all SHA-256" if full else "sizes and metadata SHA-256",
          flush=True)


def seed(root, slot, account, *, dlc=False):
    if not re.fullmatch(r"[1-9][0-9]{0,9}", account):
        raise ValueError("Sign into Steam on this desktop first.")
    slot = world._directory(slot)
    pair = []
    for name in ("save.save", "lobby.save"):
        path = slot / name
        if not 0 < world._stat(path).st_size <= 16 << 20:
            raise ValueError("Invalid slot file size")
        pair.append(path.read_bytes())
    save, lobby = pair
    body = struct.pack("<5sII", b"CDST1", len(save), len(lobby)) + save + lobby
    template = body + hashlib.sha256(body).digest()
    with world._locked(root, create=True) as data, tempfile.TemporaryDirectory(dir=data) as tmp:
        target = root / world._SAVE
        if os.path.lexists(target) and any(world._directory(target).iterdir()):
            raise RuntimeError("Existing world preserved. Use a fresh host folder.")
        starter = data / "Starter/4090/slot102.cds"
        world._directory(starter.parent, create=True)
        if os.path.lexists(starter):
            raise RuntimeError("Existing starter preserved.")
        stage = Path(tmp)
        dest = stage / "save" / account / "slot102"
        dest.mkdir(parents=True)
        for file, payload in zip(("save.save", "lobby.save"), pair):
            (dest / file).write_bytes(payload)
        tiles = world._inventory(root / ("Terrain-NewWorld" if dlc else "Terrain"), "tiles")
        if len(tiles) != 50:
            raise ValueError("Incomplete terrain set")
        (stage / "tiles").mkdir()
        for key, (_, payload) in tiles.items():
            (stage / key).write_bytes(payload)
        entries = world._inventory(stage/"save", "save") | world._inventory(stage/"tiles", "tiles")
        summary = world._summary(entries)
        staged = stage / "starter"
        staged.write_bytes(template)
        staged.rename(starter)
        try:
            world._install(root, stage, entries, summary)
        except BaseException:
            starter.rename(staged)
            raise
    return world.verify_world(root)


def run(*, dlc=False, check_only=False):
    import winreg
    root = deploy.ROOT
    deploy.manifest(root)
    deploy.offline()
    def action(*args):
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(root/"deploy.py"), *args], cwd=root, check=True)
    if dlc or check_only:
        source = deploy.find_game(None, True)
        check_dlc(source, full=check_only)
        if check_only:
            print("Offline check complete. No world or server started.")
            return
    if not (deploy.SERVER / "private/server.pfx").exists() or not deploy.SOURCE.exists():
        action("install", "--no-initial-world", *(("--game", str(source)) if dlc else ()))
    if dlc:
        if deploy.find_game(None, False) != source:
            raise RuntimeError("The configured Steam game folder changed during setup.")
        deploy.link_resources(source, deploy.CLIENT, ["dlc"], create=True)
        if not (deploy.CLIENT / "dlc/dlc_01").samefile(source / "dlc/dlc_01"):
            raise RuntimeError("DLC link target does not match the Steam installation.")
        print("Using installed DLC. Steam and the game will check the license.", flush=True)
    target = root / world._SAVE
    if not os.path.lexists(target) or not any(world._directory(target).iterdir()):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account = str(winreg.QueryValueEx(key, "ActiveUser")[0])
        print("Use a dedicated 4090 free-roam save, outside the prologue and in the covered area.")
        print("New players will receive a copy including equipment and progress. Do not use personal saves.")
        slot = Path(input("Drop the slot folder containing save.save and lobby.save here: ").strip().strip('"')).resolve(strict=True)
        if input("Use and share this template? Type YES: ").strip() != "YES":
            return
        seed(root, slot, account, dlc=dlc)
    starter = root / "ServerData/Starter/4090/slot102.cds"
    world._stat(starter)
    result = subprocess.check_output([str(deploy.SERVER/"CoopServer.exe"), "--init"], cwd=deploy.SERVER)
    match = re.search(rb"Host certificate SHA256 ([0-9A-F]{64})", result)
    if not match:
        raise RuntimeError("Could not verify host identity")
    trust = root / (match[1].decode("ascii") + ".sha256")
    digest = hashlib.sha256(starter.read_bytes()).hexdigest().upper()
    if not os.path.lexists(trust):
        with trust.open("x", encoding="ascii") as output:
            output.write(digest)
    world._stat(trust)
    if trust.read_text("ascii").strip() != digest:
        raise RuntimeError("Starter digest changed; old trust file preserved.")
    print("Share only the starter verification file:", trust.name, flush=True)
    action("start")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dlc", action="store_true", help="Prepare or start a world using the local dlc_01.")
    mode.add_argument("--check-dlc", action="store_true", help="Verify all DLC hashes offline without starting.")
    args = parser.parse_args()
    try:
        run(dlc=args.dlc, check_only=args.check_dlc)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Host setup stopped: {exc}")
