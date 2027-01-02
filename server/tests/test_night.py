"""Overnight queue: pausing now, stop and start times, the countdown, keeping awake and the races around them.

`act` and `set_execution_state` are always replaced here, so no test can sleep or shut down the computer.
"""
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
from fastapi.testclient import TestClient

from server import jobs, night
from server.app import create_app
from server.tests.test_api import LOCAL, ApiCase
from server.tests.test_resume import ResumeEngine, video_bytes

ALL = night.ES_CONTINUOUS | night.ES_SYSTEM_REQUIRED
RELEASE = night.ES_CONTINUOUS


def setUpModule():
    """A video upload imports roop.utilities, which starts torch and the graphics card. Two of its helpers are
    all this file needs, so they are stood in for the length of this file."""
    stub = types.ModuleType("roop.utilities")
    stub.detect_fps = lambda path: cv2.VideoCapture(path).get(cv2.CAP_PROP_FPS)
    stub.is_animated_webp = lambda path: False
    original = sys.modules.get("roop.utilities")
    sys.modules["roop.utilities"] = stub

    def restore():
        if original is None:
            sys.modules.pop("roop.utilities", None)
        else:
            sys.modules["roop.utilities"] = original
    unittest.addModuleCleanup(restore)


class HeldStop(ResumeEngine):
    """Checkpoints videos at frame 3 and 6, and can take its time to stop while `gate` is cleared."""
    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()

    def cancel(self):
        self.gate.wait(5)
        super().cancel()


class NightCase(ApiCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.act = self.patch(night, "act")
        self.keep = self.patch(night, "set_execution_state")
        self.patch(night, "WINDOWS", True)
        self.patch(night, "COUNTDOWN", 0.2)
        self.video_data = video_bytes()
        self.open(HeldStop())
        self.source = self.upload("sources").json()[0]["id"]

    def tearDown(self):
        self.engine.release.set()
        self.close()
        self.dir.cleanup()

    def patch(self, owner, name, value=mock.DEFAULT):
        patcher = mock.patch.object(owner, name, value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def open(self, engine):
        self.engine = engine
        self.client = TestClient(create_app(engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        deadline = time.monotonic() + 5
        while engine.state == "starting" and time.monotonic() < deadline:
            time.sleep(0.01)

    def close(self):
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def photo(self):
        return self.upload("targets", "photo.png").json()[0]["id"]

    def clip(self):
        return self.client.post("/api/targets", files=[("files", ("clip.avi", self.video_data))]).json()[0]["id"]

    def job(self, target):
        response = self.client.post("/api/jobs", json={"source_ids": [self.source], "targets": [{"target_id": target}]})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def queue(self, **body):
        response = self.client.put("/api/queue", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def night_put(self, **body):
        return self.client.put("/api/night", json=body)

    def night_info(self):
        return self.client.get("/api/night").json()

    def job_now(self, job_id):
        return self.client.get(f"/api/jobs/{job_id}").json()

    def job_in(self, job_id, state="done"):
        return self.when(lambda: (info := self.job_now(job_id))["state"] == state and info)

    def when(self, check, seconds=5):
        """Waits until `check()` is true, and gives back what it gave."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.01)
        self.fail("it did not happen in time")


class PausingNowTest(NightCase):
    def test_a_clip_stops_at_its_checkpoint_and_goes_on_from_it(self):
        self.engine.release.clear()
        clip, photo = self.clip(), self.photo()
        first = self.job(clip)
        self.assertTrue(self.engine.entered.wait(3))
        second = self.job(photo)
        self.queue(paused=True, now=True)
        stopped = self.when(lambda: (info := self.job_now(first["id"]))["message"] == "Paused" and info)
        self.assertEqual((stopped["state"], stopped["done"], stopped["kept"]), ("queued", 3, 3))
        self.assertEqual(self.client.get("/api/queue").json(), {"paused": True, "order": [first["id"], second["id"]]})
        self.assertEqual([stem for stem, _ in self.engine.starts], [clip])
        self.engine.entered.clear()
        self.queue(paused=False)
        self.assertTrue(self.engine.entered.wait(3), "it should go on, from frame 3")
        self.engine.release.set()
        self.assertEqual(self.job_in(first["id"])["kept"], 9)
        self.assertEqual(self.job_in(second["id"])["state"], "done")
        self.assertEqual(self.engine.starts, [(clip, 0), (clip, 3), (photo, 0)])

    def test_a_photo_starts_again_and_is_saved_once(self):
        self.engine.release.clear()
        photo = self.photo()
        job = self.job(photo)
        self.assertTrue(self.engine.entered.wait(3))
        self.queue(paused=True, now=True)
        waiting = self.when(lambda: (info := self.job_now(job["id"]))["message"] == "Paused" and info)
        self.assertEqual((waiting["state"], waiting["done"], waiting["kept"]), ("queued", 0, 0))
        self.assertFalse((Path(self.dir.name) / "jobs" / job["id"]).exists())
        self.engine.release.set()
        self.queue(paused=False)
        self.assertEqual(len(self.job_in(job["id"])["results"]), 1)
        self.assertEqual(len(self.client.get("/api/results").json()), 1)
        self.assertEqual(self.engine.starts, [(photo, 0), (photo, 0)])

    def test_a_paused_clip_can_be_moved_and_then_stopped(self):
        self.engine.release.clear()
        clip, photo = self.clip(), self.photo()
        first = self.job(clip)
        self.assertTrue(self.engine.entered.wait(3))
        second = self.job(photo)
        self.queue(paused=True, now=True)
        self.when(lambda: self.job_now(first["id"])["message"] == "Paused")
        order = [second["id"], first["id"]]
        self.assertEqual(self.client.put("/api/jobs/order", json={"ids": order}).json()["order"], order)
        self.engine.entered.clear()
        self.queue(paused=False)
        self.assertTrue(self.engine.entered.wait(3))
        self.engine.release.set()
        self.job_in(first["id"])
        self.assertEqual(self.engine.starts[1], (photo, 0), "the photo moved in front of the clip")

    def test_a_paused_clip_can_be_cancelled(self):
        self.engine.release.clear()
        job = self.job(self.clip())
        self.assertTrue(self.engine.entered.wait(3))
        self.queue(paused=True, now=True)
        self.when(lambda: self.job_now(job["id"])["message"] == "Paused")
        response = self.client.post(f"/api/jobs/{job['id']}/cancel")
        # A stopped clip that kept frames has its partial video put together in the background. Until that
        # is done it says so and cannot be resumed; then it is plain "Stopped" again (or says why not).
        self.assertEqual((response.json()["state"], response.json()["message"]), ("cancelled", "Putting the partial video together"))
        self.assertEqual((response.json()["kept"], response.json()["can_resume"]), (3, False))
        settled = self.when(lambda: (info := self.job_now(job["id"]))["message"] != "Putting the partial video together" and info, 30)
        self.assertEqual((settled["state"], settled["can_resume"], settled["kept"]), ("cancelled", True, 3))
        self.assertTrue(settled["message"].startswith("Stopped"), settled["message"])
        self.assertEqual(self.client.get("/api/queue").json()["order"], [])

    def test_pausing_twice_stops_the_clip_once(self):
        self.engine.release.clear()
        job = self.job(self.clip())
        self.assertTrue(self.engine.entered.wait(3))
        self.queue(paused=True, now=True)
        self.queue(paused=True, now=True)
        self.when(lambda: self.job_now(job["id"])["message"] == "Paused")
        self.assertEqual(self.client.get("/api/queue").json(), {"paused": True, "order": [job["id"]]})
        self.assertEqual(len(self.engine.starts), 1)

    def test_going_on_while_the_clip_is_still_stopping(self):
        self.engine.release.clear()
        clip = self.clip()
        job = self.job(clip)
        self.assertTrue(self.engine.entered.wait(3))
        self.engine.gate.clear()      # the engine takes its time to stop
        pausing = threading.Thread(target=self.queue, kwargs={"paused": True, "now": True})
        pausing.start()
        self.when(lambda: self.client.get("/api/queue").json()["paused"])
        self.queue(paused=False)
        self.engine.entered.clear()
        self.engine.gate.set()
        pausing.join(5)
        self.assertTrue(self.engine.entered.wait(3), "it goes on from frame 3, once it has stopped")
        self.engine.release.set()
        self.assertEqual(self.job_in(job["id"])["kept"], 9)
        self.assertEqual(self.engine.starts, [(clip, 0), (clip, 3)])

    def test_a_pause_that_comes_as_a_photo_finishes_is_too_late(self):
        saving, go_on = threading.Event(), threading.Event()
        save = jobs.save_result

        def slowly(*args, **kwargs):
            saving.set()
            go_on.wait(5)
            return save(*args, **kwargs)
        with mock.patch.object(jobs, "save_result", slowly):
            first = self.job(self.photo())
            second = self.job(self.photo())
            self.assertTrue(saving.wait(3))
            self.queue(paused=True, now=True)
            go_on.set()
            done = self.job_in(first["id"])
        self.assertEqual(len(done["results"]), 1)
        self.assertEqual(self.client.get("/api/queue").json(), {"paused": True, "order": [second["id"]]})
        self.assertEqual(self.job_now(second["id"])["state"], "queued")
        self.assertEqual(len(self.client.get("/api/results").json()), 1)

    def test_a_restart_keeps_the_stopped_clip(self):
        self.engine.release.clear()
        job = self.job(self.clip())
        self.assertTrue(self.engine.entered.wait(3))
        self.queue(paused=True, now=True)
        self.when(lambda: self.job_now(job["id"])["message"] == "Paused")
        self.close()
        self.open(HeldStop())
        restored = self.job_now(job["id"])
        self.assertEqual((restored["state"], restored["message"], restored["kept"]), ("cancelled", "Stopped", 3))
        self.assertTrue(restored["can_resume"])
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/resume").status_code, 202)
        self.assertEqual(self.job_in(job["id"])["kept"], 9)


class OvernightTest(NightCase):
    def test_after_the_queue_is_empty_the_computer_sleeps_once(self):
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"])
        self.when(lambda: self.act.called)
        self.act.assert_called_once_with("sleep")
        info = self.night_info()
        self.assertEqual((info["after"], info["countdown"]), ("nothing", None))

    def test_the_queue_answers_while_the_computer_goes_to_sleep(self):
        asleep, awake = threading.Event(), threading.Event()
        self.addCleanup(awake.set)
        self.act.side_effect = lambda action: (asleep.set(), awake.wait(5))
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"])
        self.assertTrue(asleep.wait(3))
        jobs = self.client.app.state.jobs
        self.assertTrue(jobs.lock.acquire(timeout=1), "nothing may be locked: this can take until the morning")
        jobs.lock.release()

    def test_an_empty_queue_does_not_trigger_it(self):
        self.night_put(after="shutdown")
        time.sleep(0.4)
        self.act.assert_not_called()
        self.assertEqual(self.night_info()["after"], "shutdown")

    def test_a_queue_that_is_only_paused_does_not_trigger_it(self):
        self.engine.release.clear()
        first = self.job(self.photo())
        self.assertTrue(self.engine.entered.wait(3))
        second = self.job(self.photo())
        self.queue(paused=True)
        self.night_put(after="sleep")
        self.engine.release.set()
        self.job_in(first["id"])
        time.sleep(0.4)
        self.act.assert_not_called()
        self.assertEqual(self.job_now(second["id"])["state"], "queued")
        self.assertIsNone(self.night_info()["countdown"])

    def test_stay_awake_calls_the_countdown_off(self):
        self.patch(night, "COUNTDOWN", 30)
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"])
        self.when(lambda: self.night_info()["countdown"])
        info = self.client.post("/api/night/cancel").json()
        self.assertEqual((info["after"], info["countdown"]), ("nothing", None))
        time.sleep(0.3)
        self.act.assert_not_called()

    def test_a_new_job_calls_the_countdown_off(self):
        self.patch(night, "COUNTDOWN", 30)
        self.night_put(after="shutdown")
        self.job_in(self.job(self.photo())["id"])
        self.when(lambda: self.night_info()["countdown"])
        second = self.job(self.photo())
        self.when(lambda: self.night_info()["countdown"] is None)
        self.assertEqual(self.night_info()["after"], "nothing")
        self.job_in(second["id"])
        time.sleep(0.3)
        self.act.assert_not_called()

    def test_changing_after_calls_the_countdown_off(self):
        self.patch(night, "COUNTDOWN", 30)
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"])
        self.when(lambda: self.night_info()["countdown"])
        info = self.night_put(after="shutdown").json()
        self.assertEqual((info["after"], info["countdown"]), ("shutdown", None))
        time.sleep(0.3)
        self.act.assert_not_called()

    def test_cancelling_one_queued_job_prevents_auto_sleep_after_the_others_finish(self):
        self.engine.release.clear()
        self.night_put(after="sleep")
        first = self.job(self.clip())
        self.assertTrue(self.engine.entered.wait(3))
        second = self.job(self.photo())
        response = self.client.post(f"/api/jobs/{second['id']}/cancel")
        self.assertEqual(response.json()["state"], "cancelled")
        self.engine.release.set()
        self.assertEqual(self.job_in(first["id"])["state"], "done")
        time.sleep(0.4)
        self.act.assert_not_called()
        self.assertIsNone(self.night_info()["countdown"])
        self.assertEqual(self.night_info()["after"], "sleep")

    def test_a_failed_job_counts_as_finished(self):
        self.engine.fail_next = True
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"], "error")
        self.when(lambda: self.act.called)
        self.act.assert_called_once_with("sleep")

    def test_a_job_that_is_being_resumed_counts_as_work(self):
        editor = self.client.app.state.editor
        editor.jobs["resume"] = SimpleNamespace(id="resume", state="cancelled", resuming=True)
        try:
            self.night_put(after="sleep")
            self.job_in(self.job(self.photo())["id"])
            time.sleep(0.4)
            self.act.assert_not_called()
        finally:
            editor.jobs.pop("resume", None)

    def test_an_edit_counts_as_work(self):
        editor = self.client.app.state.editor
        editor.jobs["edit"] = SimpleNamespace(id="edit", state="running")
        try:
            self.night_put(after="sleep")
            self.job_in(self.job(self.photo())["id"])
            time.sleep(0.4)
            self.act.assert_not_called()
            editor.jobs["edit"].state = "done"
            editor.publish({"type": "edit"})
            self.when(lambda: self.act.called)
            self.act.assert_called_once_with("sleep")
        finally:
            editor.jobs.pop("edit", None)

    def test_same_time_stop_and_start_leave_the_queue_running(self):
        at = time.time() + 0.3
        response = self.night_put(stop_at=at, start_at=at)
        self.assertEqual(response.status_code, 200, response.text)
        self.when(lambda: self.night_info()["stop_at"] is None and self.night_info()["start_at"] is None)
        self.assertFalse(self.client.get("/api/queue").json()["paused"])

    def test_a_stop_time_waits_for_the_running_clip_and_then_sleeps(self):
        self.engine.release.clear()
        job = self.job(self.photo())
        self.assertTrue(self.engine.entered.wait(3))
        self.night_put(after="sleep", stop_at=time.time() + 0.4)
        self.when(lambda: self.client.get("/api/queue").json()["paused"])
        time.sleep(0.3)
        self.act.assert_not_called()
        self.engine.release.set()
        self.job_in(job["id"])
        self.when(lambda: self.act.called)
        self.act.assert_called_once_with("sleep")

    def test_stop_now_pauses_the_clip_and_then_sleeps(self):
        self.engine.release.clear()
        job = self.job(self.clip())
        self.assertTrue(self.engine.entered.wait(3))
        self.night_put(after="sleep", stop_at=time.time() + 0.3, stop_how="now")
        self.when(lambda: self.job_now(job["id"])["message"] == "Paused")
        self.assertEqual(self.job_now(job["id"])["kept"], 3)
        self.when(lambda: self.act.called)
        self.act.assert_called_once_with("sleep")

    def test_a_start_time_lets_the_paused_queue_go_on(self):
        self.night_put(stop_at=time.time() + 0.3, start_at=time.time() + 1.2)
        self.when(lambda: self.client.get("/api/queue").json()["paused"])
        job = self.job(self.photo())
        self.assertEqual(self.job_now(job["id"])["state"], "queued")
        self.job_in(job["id"])
        self.assertFalse(self.client.get("/api/queue").json()["paused"])
        self.assertEqual((self.night_info()["stop_at"], self.night_info()["start_at"]), (None, None))

    def test_a_queue_stopped_at_a_stop_time_stays_stopped_over_a_restart(self):
        self.night_put(stop_at=time.time() + 0.3, start_at=time.time() + 3600)
        self.when(lambda: self.client.get("/api/queue").json()["paused"])
        self.close()
        self.open(HeldStop())
        self.assertTrue(self.client.get("/api/queue").json()["paused"])
        self.assertIsNotNone(self.night_info()["start_at"])

    def test_times_and_settings_survive_a_restart_but_not_after(self):
        later = time.time() + 3600
        self.night_put(stop_at=later, stop_how="now", start_at=later + 3600, keep_awake=False, after="sleep")
        self.close()
        self.open(HeldStop())
        info = self.night_info()
        self.assertEqual((info["stop_at"], info["stop_how"], info["start_at"], info["keep_awake"], info["after"]),
                         (later, "now", later + 3600, False, "nothing"))

    def test_times_that_passed_while_recast_was_off_are_dropped(self):
        self.close()
        Path(self.dir.name, "night.json").write_text(json.dumps({
            "stop_at": time.time() - 60, "stop_how": "finish", "start_at": time.time() - 30,
            "keep_awake": True, "stop_fired": False}), "utf-8")
        self.open(HeldStop())
        info = self.night_info()
        self.assertEqual((info["stop_at"], info["start_at"]), (None, None))
        self.assertFalse(self.client.get("/api/queue").json()["paused"])

    def test_times_must_be_in_the_future_and_within_a_week(self):
        for body, words in (({"stop_at": time.time() - 60}, "already passed"),
                            ({"start_at": time.time() + 8 * 86400}, "7 days")):
            response = self.night_put(**body)
            self.assertEqual(response.status_code, 422, body)
            self.assertIn(words, response.json()["detail"])
        self.assertEqual(self.night_put(stop_at=None).status_code, 200)
        self.assertEqual(self.client.put("/api/night", json={"unknown": 1}).status_code, 422)
        self.patch(night, "WINDOWS", False)
        self.assertEqual(self.night_put(after="sleep").status_code, 422)

    def test_the_computer_stays_awake_while_something_runs_or_a_start_is_due(self):
        self.engine.release.clear()
        job = self.job(self.photo())
        self.assertTrue(self.engine.entered.wait(3))
        self.when(lambda: mock.call(ALL) in self.keep.call_args_list)
        self.engine.release.set()
        self.job_in(job["id"])
        self.when(lambda: self.keep.call_args_list[-1] == mock.call(RELEASE))
        self.night_put(start_at=time.time() + 3600)
        self.when(lambda: self.keep.call_args_list[-1] == mock.call(ALL))
        self.night_put(start_at=None)
        self.when(lambda: self.keep.call_args_list[-1] == mock.call(RELEASE))
        self.close()
        self.assertEqual(self.keep.call_args_list[-1], mock.call(RELEASE))

    def test_keep_awake_can_be_turned_off(self):
        self.night_put(keep_awake=False)
        self.job_in(self.job(self.photo())["id"])
        time.sleep(0.2)
        self.assertNotIn(mock.call(ALL), self.keep.call_args_list)
        self.assertTrue(self.night_info()["keep_awake"] is False)

    def test_a_stop_time_passed_while_the_computer_slept_is_used(self):
        self.night_put(stop_at=time.time() + 3600)
        real = time.time
        with mock.patch.object(night, "now", lambda: real() + 7200):
            self.night_put(keep_awake=True)     # wakes the night thread, which reads the clock again
            self.when(lambda: self.client.get("/api/queue").json()["paused"])
        self.assertIsNone(self.night_info()["stop_at"])

    def test_nothing_fires_once_the_server_stops(self):
        self.patch(night, "COUNTDOWN", 1.0)
        self.night_put(after="sleep")
        self.job_in(self.job(self.photo())["id"])
        self.when(lambda: self.night_info()["countdown"])
        self.close()
        time.sleep(1.3)
        self.act.assert_not_called()

    def test_closing_the_server_while_a_clip_runs_does_not_trigger_it(self):
        self.engine.release.clear()
        self.job(self.photo())
        self.assertTrue(self.engine.entered.wait(3))
        self.night_put(after="sleep")
        self.close()
        time.sleep(0.4)
        self.act.assert_not_called()

    def test_the_page_hears_about_every_change(self):
        with self.client.websocket_connect(LOCAL.replace("http", "ws") + "/api/events") as socket:
            hello = socket.receive_json()
            self.assertEqual(hello["night"]["after"], "nothing")
            self.assertEqual(hello["night"]["can"], {"sleep": True, "shutdown": True})
            self.night_put(after="shutdown")
            while (event := socket.receive_json())["type"] != "night":
                pass
            self.assertEqual(event["night"]["after"], "shutdown")


if __name__ == "__main__":
    unittest.main()
