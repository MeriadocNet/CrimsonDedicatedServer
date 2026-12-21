"""Stop-save verification with synthetic data only. Never launches the game."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import struct
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import isolation
import server_save as saves
from tools import deploy_world4090 as worlds

_REAL_MONOTONIC = time.monotonic
_REAL_FILE_TIME = saves._stop_file_time


def tile(x, z, fill=0):
    raw = struct.pack("<8siiIfI", b"CDphys01", x, z, 65, .5, 64)
    raw += bytes([fill]) * (65 * 65 * 13)
    return raw + hashlib.sha256(raw).digest()


@unittest.skipUnless(os.name == "nt", "Windows lifetime and file-share locks")
class StopCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.data = self.root / "ServerData"
        self.save = self.root / worlds._SAVE
        self.slot = self.save / "123/slot0"
        self.cache = self.root / worlds._TERRAIN
        self.enterContext(patch.multiple(isolation, ROOT=self.root, DATA=self.data,
                                         PROFILE=self.data / "Profile", SAVE=self.save))
        self.stamp = 1_700_000_000_000_000_000
        self.clock = 0
        self.enterContext(patch.object(saves, "_stop_file_time", side_effect=lambda _: self.stamp))
        self.enterContext(patch.object(saves.time, "monotonic", side_effect=lambda: self.clock))
        self.pair(b"old")
        self.lock = self.enterContext(ExitStack())
        self.owner = self.lock.enter_context(saves.owner())
        self.initial = self.owner.checkpoint()
        self.terrain = self.cache / self.initial["version"]
        self.terrain.mkdir(parents=True)
        for x in range(10):
            for z in range(5):
                (self.terrain / f"{x}_{z}.phys").write_bytes(tile(x,z))
        self.stamp += 1_000_000_000
        self.exit = Mock(return_value=True)

    def change(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(self.stamp, self.stamp))

    def pair(self, prefix, *, slot=None):
        for name in ("save.save", "lobby.save"):
            self.change((slot or self.slot) / name, prefix + name.encode())

    def start(self):
        self.baseline = saves.stop_snapshot(terrain=self.terrain)
        self.stamp += 1_000_000_000

    def confirm(self, seconds=1):
        self.clock += seconds
        return saves.confirm_stop_save(self.baseline, on_verified=self.exit)

    def test_stop_command_through_supervisor_and_offline_restart(self):
        # Real request and receipt files, Windows locks, backups, terrain and
        # restart verification. Only the game's process and telemetry are fakes.
        import io
        import json
        import uuid
        from concurrent.futures import ThreadPoolExecutor
        import server

        self.enterContext(patch.object(saves.time, "monotonic", _REAL_MONOTONIC))
        self.enterContext(patch.object(saves, "_stop_file_time", _REAL_FILE_TIME))
        self.enterContext(patch.multiple(server, RUNTIME=self.root, STATUS=self.root/"status.json",
                                         CONTROL=self.root/"control.json"))
        self.enterContext(patch.dict(os.environ, CRIMSON_HOST_STEPS="0"))
        self.enterContext(patch.object(server, "GpuSampler")).return_value.sample.return_value = None
        probe = self.enterContext(patch.object(server, "RenderProbe"))
        probe.return_value.summary.return_value = {"passed": True}
        probe.return_value.world = None
        monitor = self.enterContext(patch.object(server, "Monitor")).return_value
        monitor.sample.side_effect = lambda **_: dict(
            native={"status": "running"}, graphics="Null", field="field_bound", sample=1,
            loopback_verified=True, clock_delta_ms=1000, timer_deadline_delta_ms=1000, present_delta=None)
        rid = uuid.uuid4().hex
        game = Mock(pid=1122, stop_run=rid, stop_terrain=self.terrain,
                    project_null=True, scene_readers=False, mesh_tick=True)
        game.presentation.return_value = "private_desktop"
        game.world_save_sent.return_value = True
        listener = Mock()
        listener.snapshot.return_value = {"online": 0}
        ended = requested = False
        started = time.monotonic()
        def request(run):
            nonlocal requested
            self.assertEqual(run, rid)
            listener.close.assert_called_once()
            requested = True
            (self.slot / "save.save").write_bytes(b"saved")
        def poll(ms=0):
            if ended:
                return 0
            if time.monotonic() - started > 10:
                raise AssertionError("Timed out waiting for simulated stop")
            if ms:
                time.sleep(min(ms, 50)/1000)
                if requested and (self.slot / "lobby.save").read_bytes() != b"lobby":
                    game.finish_saved_world.assert_not_called()
                    (self.slot / "lobby.save").write_bytes(b"lobby")
            return None
        def finish(run):
            nonlocal ended
            self.assertEqual(run, rid)
            self.assertTrue(requested)
            self.assertEqual((self.slot / "lobby.save").read_bytes(), b"lobby")
            saved = worlds._world(self.root)[1]
            self.assertEqual(saved["tiles"], 50)
            self.assertEqual(saves._snapshot(self.data / "SaveBackups" / saved["version"])[0], saved["version"])
            ended = True
            return True
        def operator():
            while not server.read_json(server.STATUS).get("save_stop"):
                if time.monotonic()-started > 4:
                    raise AssertionError("Missing stop capability")
                time.sleep(.01)
            return server.command("stop")
        game.poll.side_effect = poll
        game.request_world_save.side_effect = request
        game.finish_saved_world.side_effect = finish
        log = io.StringIO()
        log.name = str(self.root / "sample.jsonl")
        with ThreadPoolExecutor(max_workers=1) as worker:
            receipt = worker.submit(operator)
            try:
                self.assertEqual(server.supervise(game, "headless", 0, log, rid, "null",
                                                  isolation.SAVE, coop=listener), 0)
            finally:
                if not ended:
                    server.write_json(server.STATUS, {"run": "failed"})
            self.assertEqual(receipt.result(5), 0)
        self.assertEqual(json.loads(server.STATUS.read_text())["stop_result"], "saved")
        self.assertFalse(list(self.data.glob(".save-request-*")))
        game.request_close.assert_not_called()
        game.finish_saved_world.assert_called_once_with(rid)
        self.lock.close()
        self.assertNotEqual(worlds.verify_world(self.root)["version"], self.initial["version"])

    def test_saved_pair_held_until_verified_callback_and_restart(self):
        # A prior in-game autosave has already changed the version at stop time.
        self.pair(b"auto")
        self.start()
        self.pair(b"final")
        def verified():
            for name in ("save.save", "lobby.save"):
                with self.assertRaises(PermissionError):
                    (self.slot / name).open("r+b").close()
            current = worlds._world(self.root)[1]
            self.assertEqual(current["tiles"], 50)
            backup = self.data / "SaveBackups" / current["version"]
            self.assertEqual(saves._snapshot(backup)[:2], (current["version"], 1))
        self.exit.side_effect = verified
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm(.1))
        result = self.confirm()
        self.exit.assert_called_once_with()
        self.assertEqual((result["slots"], result["tiles"]), (1,50))
        self.assertNotEqual(result["version"], self.initial["version"])
        self.assertEqual(worlds._inventory(self.cache / result["version"], "tiles"),
                         worlds._inventory(self.terrain, "tiles"))
        with self.assertRaises(RuntimeError):
            self.confirm()
        self.exit.assert_called_once()
        self.lock.close()
        self.assertEqual(worlds.verify_world(self.root)["version"], result["version"])
        self.pair(b"lock released")

    def test_unrelated_data_stale_or_split_pair_cannot_trigger(self):
        second = self.slot.parent / "slot1"
        self.pair(b"old",slot=second)
        self.start()
        self.assertIsNone(self.confirm())
        self.pair(b"old")  # timestamp only
        self.change(self.save / "initialize_input.save", b"settings")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        self.change(self.slot / "save.save", b"new")
        self.change(second / "lobby.save", b"new")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        self.change(second / "lobby.save", b"oldlobby.save")
        self.change(self.slot / "lobby.save", b"")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        self.stamp -= 3_000_000_000
        self.pair(b"copied-old")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        self.exit.assert_not_called()

    def test_rotated_slot_needs_stability_after_last_change_and_closed_writer(self):
        self.start()
        new = self.slot.parent / "slot101"
        self.pair(b"new",slot=new)
        self.assertIsNone(self.confirm())
        with (new / "save.save").open("r+b"):
            self.assertIsNone(self.confirm())
            self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        self.pair(b"latest",slot=new)
        self.assertIsNone(self.confirm())
        self.exit.assert_not_called()
        self.assertEqual(self.confirm()["slots"], 2)

    def test_unsafe_paths_and_copy_errors_never_confirm(self):
        self.start()
        self.pair(b"new")
        outside = self.root / "outside"
        outside.hardlink_to(self.slot / "lobby.save")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        outside.unlink()
        unexpected = self.slot / "still-writing.tmp"
        unexpected.write_bytes(b"x")
        self.assertIsNone(self.confirm())
        self.assertIsNone(self.confirm())
        unexpected.unlink()
        self.assertIsNone(self.confirm())
        with patch.object(isolation, "_copy_save", side_effect=OSError("private")), self.assertRaises(RuntimeError) as err:
            self.confirm()
        self.assertNotIn("private", str(err.exception))
        self.exit.assert_not_called()

    def test_wrong_source_conflict_and_changed_cache_do_not_overwrite(self):
        wrong = self.cache / ("c"*64)
        shutil.copytree(self.terrain,wrong)
        with self.assertRaises(RuntimeError):
            saves.stop_snapshot(terrain=wrong)
        with self.assertRaises(RuntimeError):
            saves.stop_snapshot(terrain=self.terrain / ".." / self.terrain.name)
        self.start()
        self.pair(b"final")
        self.assertIsNone(self.confirm())
        conflict = self.cache / saves._snapshot(self.save)[0]
        conflict.mkdir()
        (conflict / "0_0.phys").write_bytes(b"preserve")
        with self.assertRaises(RuntimeError):
            self.confirm()
        self.assertEqual((conflict / "0_0.phys").read_bytes(), b"preserve")
        (self.terrain / "0_0.phys").write_bytes(tile(0,0,1))
        with self.assertRaises(RuntimeError):
            self.confirm()
        (self.terrain / "0_0.phys").unlink()
        with self.assertRaises(RuntimeError):
            saves.stop_snapshot(terrain=self.terrain)
        self.exit.assert_not_called()

    def test_reverify_after_terrain_copy_and_callback_failure(self):
        self.start()
        self.pair(b"final")
        self.assertIsNone(self.confirm())
        original = saves._install_stop_tiles
        def changed(*args):
            original(*args)
            self.pair(b"changed")
        with patch.object(saves, "_install_stop_tiles", side_effect=changed):
            self.assertIsNone(self.confirm())
        self.exit.assert_not_called()
        self.assertIsNone(self.confirm())
        self.exit.return_value = False
        with self.assertRaises(RuntimeError):
            self.confirm()
        self.exit.assert_called_once()
        self.pair(b"released")

    def test_reacquired_lock_cannot_confirm_old_baseline(self):
        self.start()
        self.pair(b"final")
        self.assertIsNone(self.confirm())
        self.lock.close()
        with self.assertRaises(RuntimeError):
            saves.stop_snapshot(terrain=self.terrain)
        with saves.owner(), self.assertRaises(RuntimeError):
            self.confirm()
        self.exit.assert_not_called()

    def test_callback_exception_releases_both_handles_and_prevents_replay(self):
        self.start()
        self.pair(b"new")
        self.assertIsNone(self.confirm())
        self.exit.side_effect = RuntimeError("unconfirmed")
        with self.assertRaises(RuntimeError):
            self.confirm()
        with self.assertRaises(RuntimeError):
            self.confirm()
        self.exit.assert_called_once_with()
        self.pair(b"unlocked")

    def test_corrupt_checkpoint_does_not_dispatch_callback(self):
        self.start()
        self.pair(b"new")
        self.assertIsNone(self.confirm())
        real = self.owner.checkpoint
        def corrupt_backup():
            result = real()
            target = self.data / "SaveBackups" / result["version"]
            (target / "123/slot0/save.save").write_bytes(b"damaged")
            return result
        with patch.object(self.owner, "checkpoint", side_effect=corrupt_backup), self.assertRaises(RuntimeError):
            self.confirm()
        self.exit.assert_not_called()
        self.assertEqual((self.slot / "save.save").read_bytes(), b"newsave.save")
