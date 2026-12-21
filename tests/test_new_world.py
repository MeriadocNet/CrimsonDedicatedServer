"""Offline coverage for both launch paths. No game, network or real saves."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import coop_gameplay
from tools import deploy4090 as deploy, deploy_world4090 as worlds, package_public

with patch.dict(sys.modules, {"deploy": deploy}):
    from tools import first_host


class NewWorldTests(unittest.TestCase):
    def test_entry_points(self):
        files = dict(package_public.world_files())
        for name, switch in (("Launch.cmd", ""), ("Start-NewWorld.cmd", " --dlc"),
                             ("Check-DLC.cmd", " --check-dlc")):
            self.assertIn('first_host.py"' + switch + ' %*', files[name].decode("ascii"))
        self.assertEqual(len(json.loads(files["tools/dlc-4090.json"])), 120)
        self.assertFalse(any(k.endswith((".save", ".cds", ".paz", ".pamt")) for k in files))

    def test_title_timer_has_one_owner(self):
        for host in (True, False):
            for null_host in (True, False):
                ini = coop_gameplay.configuration(host=host, null_host=null_host,
                    endpoint="127.0.0.1:31337", room="0"*16, nickname="Server").decode("utf-16")
                self.assertEqual(ini.count("no_menu_pause=0"), int(host and null_host))

    def test_seed_and_preserve_world(self):
        for dlc, terrain, center in ((False, "Terrain", "-330_-136.phys"),
                                     (True, "Terrain-NewWorld", "-257_-102.phys")):
            with self.subTest(dlc=dlc), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                slot = root / "slot100"
                slot.mkdir()
                for name in ("save.save", "lobby.save"):
                    (slot / name).write_bytes(b"synthetic " + name.encode())
                shutil.copytree(ROOT/terrain, root/terrain)
                result = first_host.seed(root, slot, "1", dlc=dlc)
                self.assertEqual((result["slots"], result["tiles"]), (1, 50))
                self.assertTrue((root / worlds._TERRAIN / result["version"] / center).is_file())
                with self.assertRaisesRegex(RuntimeError, "Existing world preserved"):
                    first_host.seed(root, slot, "1", dlc=not dlc)
                self.assertEqual(worlds.verify_world(root), result)

    @unittest.skipUnless(sys.platform == "win32", "Windows host startup")
    def test_check_only_and_missing_dlc_never_start(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(deploy, "offline"), \
                patch.object(deploy, "manifest"), patch.object(deploy, "find_game", return_value=Path(tmp)), \
                patch.object(deploy.isolation, "verify_build"), patch.object(deploy, "link_resources") as link, \
                patch.object(first_host.subprocess, "run") as action:
            with self.assertRaisesRegex(ValueError, "Missing dlc_01"):
                first_host.run(dlc=True)
            with patch.object(first_host, "check_dlc") as check:
                first_host.run(check_only=True)
                check.assert_called_once_with(Path(tmp), full=True)
            action.assert_not_called()
            link.assert_not_called()


if __name__ == "__main__":
    unittest.main()
