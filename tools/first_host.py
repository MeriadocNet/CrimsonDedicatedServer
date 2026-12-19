"""First-run host setup. No save files or account identifiers ship with the kit."""
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

import deploy
from tools import deploy_world4090 as world


def seed(root, slot, account):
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
        tiles = world._inventory(root / "Terrain", "tiles")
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


def run():
    import winreg
    root = deploy.ROOT
    deploy.manifest(root)
    deploy.offline()
    def action(*args):
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(root/"deploy.py"), *args], cwd=root, check=True)
    if not (deploy.SERVER / "private/server.pfx").exists() or not deploy.SOURCE.exists():
        action("install", "--no-initial-world")
    target = root / world._SAVE
    if not os.path.lexists(target) or not any(world._directory(target).iterdir()):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account = str(winreg.QueryValueEx(key, "ActiveUser")[0])
        print("Use a dedicated 4090 free-roam save, outside the prologue and in the covered area.")
        print("New players will receive a copy including equipment and progress. Do not use personal saves.")
        slot = Path(input("Drop the slot folder containing save.save and lobby.save here: ").strip().strip('"')).resolve(strict=True)
        if input("Use and share this template? Type YES: ").strip() != "YES":
            return
        seed(root, slot, account)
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
    run()
