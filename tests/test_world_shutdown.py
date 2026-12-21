"""Offline tests for Stop.cmd, no actual game process is opened or terminated."""
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
import uuid
from unittest.mock import Mock,patch,call
import isolation
import server
import server_save
import winhost


@unittest.skipUnless(os.name == "nt", "Windows server")
class WorldStopTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(server, RUNTIME=self.root, STATUS=self.root/"status.json",
                                         CONTROL=self.root/"control.json"))
        self.run=uuid.uuid4().hex
        self.game=Mock(pid=1122, stop_run=self.run, stop_terrain=self.root/"tiles",
                       project_null=True, scene_readers=False, mesh_tick=True)
        self.game.presentation.return_value="private_desktop"
        self.game.world_save_sent.return_value=True
        self.game.poll.return_value=None
        self.listener=Mock()
        self.sequence=[]
        self.listener.close.side_effect=lambda:self.sequence.append("drain")
        def start():
            self.sequence.append("sent")
        self.game.request_world_save.side_effect=lambda run:start()
        def finish(run):
            self.assertEqual(run,self.run)
            self.sequence.append("end")
            self.game.poll.return_value=0
            return True
        self.game.finish_saved_world.side_effect=finish
        self.baseline=self.enterContext(patch.object(server_save,"stop_snapshot"))
        self.confirm=self.enterContext(patch.object(server_save,"confirm_stop_save"))
        self.baseline.side_effect=lambda **kw:self.sequence.append("start") or "baseline"
        def verified(initial,*,on_verified):
            self.assertEqual(initial,"baseline")
            self.sequence.append("verify")
            self.assertIs(on_verified(),True)
            return {"slots":2,"tiles":50}
        self.confirm.side_effect=verified
        for name in ("info","warning","error"):
            self.enterContext(patch.object(server.host_log,name))
        self.enterContext(patch.dict(os.environ,CRIMSON_HOST_STEPS="0"))
        self.enterContext(patch.object(server,"slots",return_value=2))
        gpu=self.enterContext(patch.object(server,"GpuSampler"))
        gpu.return_value.sample.return_value=None
        trial=self.enterContext(patch.object(server,"RenderProbe"))
        trial.return_value.summary.return_value={"passed":True}
        self.monitor=self.enterContext(patch.object(server,"Monitor")).return_value
        self.monitor.sample.side_effect=lambda **_:dict(
            native={"status":"running"},graphics="Null",field="field_bound",sample=1,
            loopback_verified=True,clock_delta_ms=1000,timer_deadline_delta_ms=1000,present_delta=None)
        self.request={"command":"stop","run":self.run,"id":"r1"}
        server.write_json(server.CONTROL,self.request)
        self.log=io.StringIO()
        self.log.name=str(self.root/"state.jsonl")

    def supervise(self):
        return server.supervise(self.game,"headless",0,self.log,self.run,"null",isolation.SAVE,coop=self.listener)

    def test_stop_order_and_operator_receipt(self):
        self.assertEqual(self.supervise(),0)
        self.assertEqual(self.sequence,["drain","start","sent","verify","end"])
        lines=list(map(json.loads,self.log.getvalue().splitlines()))
        self.assertEqual([s["stop_result"] for s in lines],["draining","requested","verifying","saved"])
        self.assertEqual(server._await_stop(self.run,"r1"),0)
        self.game.request_close.assert_not_called()
        self.game.finish_saved_world.assert_called_once_with(self.run)

    def test_failed_save_does_not_close_game_or_destroy_supervisor(self):
        verify=self.confirm.side_effect
        def fail_first(*a,**kw):
            self.confirm.side_effect=verify
            raise RuntimeError("no write")
        self.confirm.side_effect=fail_first
        def retry(ms=0):
            if ms==500:
                self.assertEqual(server._await_stop(self.run,"r1"),1)
                self.game.finish_saved_world.assert_not_called()
                server.write_json(server.CONTROL,dict(self.request,id="r2"))
            return self.game.poll.return_value
        self.game.poll.side_effect=retry
        self.assertEqual(self.supervise(),0)
        self.listener.close.assert_called_once()
        self.game.cancel_world_save.assert_called_once()
        self.game.request_close.assert_not_called()
        self.assertEqual(server._await_stop(self.run,"r2"),0)

    def test_unacknowledged_request_is_never_enough(self):
        self.game.world_save_sent.return_value=False
        with patch.object(server.time,"monotonic",side_effect=[0,9]), self.assertRaises(RuntimeError):
            server._save_and_finish(self.game,self.run,Mock())
        self.confirm.assert_not_called()
        self.game.finish_saved_world.assert_not_called()

    def test_no_new_save_never_ends_child(self):
        self.confirm.side_effect=None
        self.confirm.return_value=None
        with patch.object(server.time,"monotonic",side_effect=[0,1,20]), self.assertRaises(RuntimeError):
            server._save_and_finish(self.game,self.run,Mock())
        self.game.finish_saved_world.assert_not_called()

    def test_mismatched_run_does_not_post(self):
        with self.assertRaises(RuntimeError):
            server._save_and_finish(self.game,uuid.uuid4().hex,Mock())
        self.game.request_world_save.assert_not_called()

    def test_events_are_per_run_and_end_uses_original_handle_only(self):
        def mock_process(*args):
            args[-1]._obj.pid=1122
            args[-1]._obj.process=105
            args[-1]._obj.thread=106
            return True
        env=dict(CRIMSON_NULL_TITLE_TICK="1",CRIMSON_NULL_PROJECT_EXE=str(winhost.EXE),CRIMSON_RENDER="null",
                 CRIMSON_WORLD_ROLE="host",CRIMSON_HIDE_HOST="1",CRIMSON_WORLD_RUN=self.run,CRIMSON_MESH="3")
        closer=winhost.handle_close
        self.enterContext(patch.object(winhost,"check_processes"))
        self.enterContext(patch.object(winhost,"create_desktop",return_value=104))
        self.enterContext(patch.object(winhost,"desktop_close"))
        self.enterContext(patch.object(winhost,"create_process",side_effect=mock_process))
        self.enterContext(patch.object(winhost,"handle_close",side_effect=lambda h:None if h in (105,106) else closer(h)))
        end=self.enterContext(patch.object(winhost,"terminate_process",return_value=True))
        game=winhost.Game(env)
        self.addCleanup(game.close)
        game.project_null=True
        game.poll=Mock(return_value=None)
        game.presentation=Mock(return_value="private_desktop")
        pid=self.enterContext(patch.object(winhost,"process_id",return_value=1122))
        def image(h,flags,path,size):
            path.value=str(winhost.EXE)
            return True
        self.enterContext(patch.object(winhost,"process_image",side_effect=image))
        with self.assertRaises(RuntimeError):
            game.finish_saved_world(self.run)
        game.request_world_save(self.run)
        self.assertEqual(winhost.wait_for(game._save_events["Save"],0),0)
        self.assertFalse(game.world_save_sent(self.run))
        self.assertTrue(winhost.set_event(game._save_events["Sent"]))
        self.assertTrue(game.world_save_sent(self.run))
        pid.return_value=1123
        with self.assertRaises(RuntimeError):
            game.finish_saved_world(self.run)
        pid.return_value=1122
        game.handle=109
        with self.assertRaises(RuntimeError):
            game.finish_saved_world(self.run)
        game.handle=105
        end.assert_not_called()
        game.poll.side_effect=[None,None,0]
        self.assertTrue(game.finish_saved_world(self.run))
        end.assert_called_once_with(105,0)
        with self.assertRaises(RuntimeError):
            game.finish_saved_world(self.run)
