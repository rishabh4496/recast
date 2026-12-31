"""Video resume coverage using a small, checkpointing stand-in engine."""
import io
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server import jobs
from server.app import create_app
from server.engine import EngineError
from server.tests.test_api import FakeEngine, LOCAL, PICTURE
from server.unfinished import frame_counts


def video_bytes():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "clip.avi")
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 6, (64, 48))
        if not writer.isOpened():
            raise unittest.SkipTest("OpenCV has no MJPG writer")
        for index in range(9):
            writer.write(np.full((48, 64, 3), 30 + index, np.uint8))
        writer.release()
        return path.read_bytes()


class ResumeEngine(FakeEngine):
    """Write three-frame checkpoints and wait at each one for deterministic stops."""
    def __init__(self):
        super().__init__()
        self.entered, self.starts = threading.Event(), []
        self.seen_job_data = []
        self.fail_next = False
        self.hold_stage = None

    def run(self, items, output_dir, options, face_sets, target_faces, on_progress, draft=False):
        if self.hold_stage:
            for stage in ("scan", "prepass", "swap"):
                self.on_stage(stage, "running")
                if stage == self.hold_stage:
                    self.entered.set()
                    while not self._cancel.wait(0.01):
                        pass
                    self._cancel.clear()
                    return 0
                self.on_stage(stage, "done", 1)
        done = 0
        self.seen_job_data.append((face_sets, target_faces, [item[4] for item in items]))
        for path, start, end, fps, paints in items:
            self.starts.append((path.stem, self._kept(output_dir, path.stem)))
            kept = self._kept(output_dir, path.stem)
            on_progress(done + kept)
            length = end - start
            for frame in range(kept + 1, length + 1):
                on_progress(done + frame)
                if frame % 3 == 0 or frame == length:
                    state = Path(output_dir, "parts", path.stem, "state.json")
                    state.parent.mkdir(parents=True, exist_ok=True)
                    temporary = state.with_suffix(".tmp")
                    temporary.write_text(json.dumps({"frames": frame, "parts": []}), encoding="utf-8")
                    temporary.replace(state)
                    self.entered.set()
                    if self.fail_next:
                        self.fail_next = False
                        raise EngineError("stand-in failure")
                    while not self.release.wait(0.01):
                        if self._cancel.is_set():
                            self._cancel.clear()
                            return 0
                    if self._cancel.is_set():
                        self._cancel.clear()
                        return 0
            done += length
            Path(output_dir, path.name).write_bytes(path.read_bytes())
        return 0

    @staticmethod
    def _kept(folder, stem):
        try:
            return json.loads(Path(folder, "parts", stem, "state.json").read_text(encoding="utf-8"))["frames"]
        except (OSError, ValueError, KeyError):
            return 0


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name, "data")
        self.video = video_bytes()
        self.clients = []
        self.engines = []
        self.client, self.engine = self.open_server(self.data)
        self.source = self.client.post("/api/sources", files=[("files", ("source.png", PICTURE))]).json()[0]["id"]

    def tearDown(self):
        for engine in self.engines:
            engine.release.set()
        for client in list(self.clients):
            self.close_server(client)
        self.temp.cleanup()

    def open_server(self, data, engine=None):
        engine = engine or ResumeEngine()
        client = TestClient(create_app(engine, data), base_url=LOCAL)
        client.__enter__()
        self.clients.append(client)
        self.engines.append(engine)
        deadline = time.monotonic() + 3
        while engine.state == "starting" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(engine.state, "ready")
        return client, engine

    def close_server(self, client):
        if client in self.clients:
            self.clients.remove(client)
            client.__exit__(None, None, None)

    def add_video(self, client=None, name="clip.avi", paint=False):
        client = client or self.client
        target = client.post("/api/targets", files=[("files", (name, self.video))]).json()[0]
        body = {"source_ids": [self.source], "targets": [{"target_id": target["id"]}]}
        if paint:
            face = client.post(f"/api/targets/{target['id']}/faces").json()[0]
            body["options"] = {"mode": "selected"}
            body["assignments"] = [{"face_id": face["id"], "source_id": self.source}]
            body["targets"][0]["paint"] = [{"person": face["person"], "keys": [{"frame": 0, "strokes": [
                {"kind": "original", "size": 0.1, "points": [[0.5, 0.5]]}]}]}]
        response = client.post("/api/jobs", json=body)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json(), target["id"]

    def wait_entered(self, engine=None):
        engine = engine or self.engine
        self.assertTrue(engine.entered.wait(3), "the fake engine did not reach a checkpoint")

    def wait_job(self, client, job_id, states=("done", "cancelled", "error")):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            info = client.get(f"/api/jobs/{job_id}").json()
            if info["state"] in states:
                return info
            time.sleep(0.01)
        self.fail(f"job did not finish: {info}")

    def stop_running(self, job):
        self.wait_entered()
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/cancel").status_code, 200)
        return self.wait_job(self.client, job["id"])

    def test_stop_kept_progress_paint_and_resume(self):
        self.engine.release.clear()
        job, _ = self.add_video(paint=True)
        stopped = self.stop_running(job)
        self.assertEqual((stopped["state"], stopped["kept"], stopped["done"], stopped["progress"]),
                         ("cancelled", 3, 3, 0.3333))
        self.assertTrue(stopped["can_resume"])
        self.engine.entered.clear()
        self.engine.release.clear()
        response = self.client.post(f"/api/jobs/{job['id']}/resume")
        self.assertEqual(response.status_code, 202, response.text)
        self.wait_entered()
        swapping = self.client.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual(swapping["done"], 6)
        self.assertGreater(swapping["fps"], 0, "the earlier three frames must not be counted in this run's speed")
        self.engine.release.set()
        done = self.wait_job(self.client, job["id"])
        self.assertEqual((done["state"], done["done"], done["kept"], done["can_resume"]), ("done", 9, 9, False))
        self.assertEqual(self.engine.starts[:2][1][1], 3)
        faces, target_faces, paints = self.engine.seen_job_data[-1]
        self.assertEqual(len(faces), 1)
        self.assertIsInstance(faces[0], SimpleNamespace)
        self.assertEqual(len(target_faces), 1)
        self.assertEqual(len(paints[0]), 1)
        self.assertTrue(hasattr(paints[0][0], "at"))

    def test_error_keeps_checkpoint_and_can_resume(self):
        self.engine.fail_next = True
        job, _ = self.add_video()
        error = self.wait_job(self.client, job["id"])
        self.assertEqual((error["state"], error["message"], error["done"], error["kept"]),
                         ("error", "This job could not be completed. Try again.", 3, 3))
        self.assertTrue(error["can_resume"])
        response = self.client.post(f"/api/jobs/{job['id']}/resume")
        self.assertEqual(response.status_code, 202, response.text)
        done = self.wait_job(self.client, job["id"])
        self.assertEqual(done["state"], "done")
        self.assertEqual(self.engine.starts[-1][1], 3)

    def test_frame_counts_support_v1_parts_and_v2_segment_prefix(self):
        folder = Path(self.temp.name, "coverage")
        parts = folder / "parts" / "clip"
        parts.mkdir(parents=True)
        target = SimpleNamespace(path=Path("clip.mp4"), kind="video")
        job = SimpleNamespace(items=[(target, 0, 10, [])])

        (parts / "state.json").write_text(json.dumps({
            "frames": 5,
            "parts": [{"frames": 3, "dropped": [1]}, {"frames": 2, "dropped": []}],
            "done": False,
        }), encoding="utf-8")
        self.assertEqual(frame_counts(job, folder), (5, 4))

        (parts / "state.json").write_text(json.dumps({
            "frames": 7, "parts": [], "done": False, "version": 2,
        }), encoding="utf-8")
        (parts / "plan.json").write_text(json.dumps({"version": 2, "segments": []}), encoding="utf-8")
        self.assertEqual(frame_counts(job, folder), (7, 7))

    def test_stop_during_scan_prepass_and_swap_is_available(self):
        for stage in ("scan", "prepass", "swap"):
            with self.subTest(stage=stage):
                self.engine.hold_stage = stage
                self.engine.entered.clear()
                job, _ = self.add_video(name=f"{stage}.avi")
                self.wait_entered()
                running = self.client.get(f"/api/jobs/{job['id']}").json()
                self.assertEqual(running["stage"], stage)
                self.assertTrue(running["can_cancel"])
                self.client.post(f"/api/jobs/{job['id']}/cancel")
                stopped = self.wait_job(self.client, job["id"])
                self.assertEqual(stopped["state"], "cancelled")
                self.assertFalse(stopped["can_cancel"])
        self.engine.hold_stage = None

    def test_restart_restores_running_stopped_and_waiting_markers(self):
        self.engine.release.clear()
        running, _ = self.add_video(name="running.avi")
        self.wait_entered()
        stopped, _ = self.add_video(name="stopped.avi")
        self.assertEqual(self.client.post(f"/api/jobs/{stopped['id']}/cancel").status_code, 200)
        waiting, _ = self.add_video(name="waiting.avi")
        self.close_server(self.client)

        client, _ = self.open_server(self.data)
        restored = {info["id"]: info for info in client.get("/api/jobs").json()}
        self.assertEqual([restored[key]["message"] for key in (running["id"], stopped["id"], waiting["id"])],
                         ["Interrupted", "Stopped", "Did not start yet"])
        self.assertTrue(all(restored[key]["state"] == "cancelled" and restored[key]["can_resume"]
                            for key in (running["id"], stopped["id"], waiting["id"])))
        client.put("/api/queue", json={"paused": True})
        retried = client.post(f"/api/jobs/{waiting['id']}/retry")
        self.assertEqual(retried.status_code, 202, retried.text)
        self.assertNotEqual(retried.json()["id"], waiting["id"])
        self.assertEqual(retried.json()["state"], "queued")

    def test_hard_kill_copy_has_resume_state(self):
        self.engine.release.clear()
        job, _ = self.add_video()
        self.wait_entered()
        copy = Path(self.temp.name, "copy")
        shutil.copytree(self.data, copy)
        client, engine = self.open_server(copy)
        info = client.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual((info["state"], info["message"], info["kept"]), ("cancelled", "Interrupted", 3))
        engine.release.set()
        self.assertEqual(client.post(f"/api/jobs/{job['id']}/resume").status_code, 202)
        self.assertEqual(self.wait_job(client, job["id"])["state"], "done")
        retry = client.post(f"/api/jobs/{job['id']}/retry")
        self.assertEqual(retry.status_code, 409)
        self.assertIn("removed", retry.json()["detail"])

    def test_stopped_job_can_resume_after_library_target_is_deleted(self):
        self.engine.release.clear()
        job, target_id = self.add_video()
        self.stop_running(job)
        self.assertEqual(self.client.delete(f"/api/targets/{target_id}").status_code, 204)
        self.engine.release.set()
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/resume").status_code, 202)
        self.assertEqual(self.wait_job(self.client, job["id"])["state"], "done")

    def test_resume_order_pause_double_click_and_forget(self):
        self.client.put("/api/queue", json={"paused": True})
        first, _ = self.add_video(name="first.avi")
        second, _ = self.add_video(name="second.avi")
        for job in (first, second):
            self.client.post(f"/api/jobs/{job['id']}/cancel")
        self.assertEqual(self.client.post(f"/api/jobs/{first['id']}/resume").status_code, 202)
        self.assertEqual(self.client.post(f"/api/jobs/{second['id']}/resume").status_code, 202)
        self.assertEqual(self.client.post(f"/api/jobs/{second['id']}/resume").status_code, 202)
        self.assertEqual(self.client.get("/api/queue").json()["order"], [first["id"], second["id"]])
        self.assertEqual(self.client.put("/api/jobs/order", json={"ids": [second["id"], first["id"]]}).status_code, 200)
        self.assertEqual(self.client.get("/api/queue").json()["order"], [second["id"], first["id"]])
        self.assertEqual(self.client.post(f"/api/jobs/{first['id']}/cancel").status_code, 200)
        folder = self.data / "jobs" / first["id"]
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.client.delete(f"/api/jobs/{first['id']}").status_code, 204)
        self.assertFalse(folder.exists())

    def test_photos_only_stop_removes_work_folder(self):
        self.engine.release.clear()
        target = self.client.post("/api/targets", files=[("files", ("photo.png", PICTURE))]).json()[0]
        body = {"source_ids": [self.source], "targets": [{"target_id": target["id"]}]}
        job = self.client.post("/api/jobs", json=body).json()
        self.wait_entered()
        self.client.post(f"/api/jobs/{job['id']}/cancel")
        stopped = self.wait_job(self.client, job["id"])
        self.assertEqual(stopped["state"], "cancelled")
        self.assertFalse((self.data / "jobs" / job["id"]).exists())

    def test_real_faces_and_paint_survive(self):
        import pickle
        from insightface.app.common import Face
        from server.unfinished import _Pickler
        self.engine.require_ready()
        sys.path.insert(0, str(Path(__file__).parents[2] / "app"))
        from roop.FaceSet import FaceSet
        from roop.paint import Paint
        face_set = FaceSet()
        face_set.faces.append(Face(bbox=np.float32([1, 2, 3, 4]), embedding=np.float32([3, 4]), kps=None))
        face_set.faces[0].mask_offsets = [0, 1]
        file = io.BytesIO()
        _Pickler(file).dump(([face_set], [Paint([1, 0], [(0, [("original", .1, [(.5, .5)])])])]))
        (again,), (paint,) = pickle.loads(file.getvalue())
        self.assertEqual((type(again), type(again.faces[0])), (FaceSet, Face))
        np.testing.assert_allclose(again.faces[0].normed_embedding, [.6, .8])
        self.assertEqual(again.faces[0].mask_offsets, [0, 1])
        self.assertIsNotNone(paint.at(3))

    def test_saved_face_assignments_cannot_silently_drop_job_items(self):
        import pickle
        from server.unfinished import load

        folder = Path(self.temp.name, "bad-saved-job")
        folder.mkdir()
        with (folder / "faces.pkl").open("wb") as file:
            pickle.dump(([], {}, []), file)
        original_items = [("clip", 0, 10, ["paint"])]
        job = SimpleNamespace(folder=folder, items=original_items, face_sets=["keep"], target_faces={"keep": "yes"})

        with self.assertRaisesRegex(ValueError, "Saved face assignments do not match"):
            load(job)

        self.assertEqual(job.items, original_items)
        self.assertEqual(job.face_sets, ["keep"])
        self.assertEqual(job.target_faces, {"keep": "yes"})

    def test_a_file_without_a_result_ends_the_job(self):
        """The other results are out already, so going on would never end well."""
        run = self.engine.run

        def lose_one(items, output_dir, *rest, **_):
            run(items, output_dir, *rest)
            Path(output_dir, items[0][0].name).unlink()
            return 0
        self.engine.run = lose_one
        job, _ = self.add_video()
        info = self.wait_job(self.client, job["id"])
        self.assertEqual((info["state"], info["can_resume"]), ("error", False))

    def test_power_cut_while_the_results_are_handed_out(self):
        self.engine.release.clear()
        job, target = self.add_video()
        self.stop_running(job)
        state = next((self.data / "jobs" / job["id"] / "parts").iterdir()) / "state.json"
        state.write_text(json.dumps({"frames": 9, "parts": [], "done": True}), "utf-8")
        self.engine.release.set()
        self.engine.run = lambda *_, **__: 0      # everything is done and the file has gone out already
        self.client.post(f"/api/jobs/{job['id']}/resume")
        self.assertEqual(self.wait_job(self.client, job["id"])["state"], "done")

    def test_too_late_to_stop(self):
        saving, go_on = threading.Event(), threading.Event()
        save = jobs.save_result

        def slowly(*args, **kwargs):
            saving.set()
            go_on.wait(3)
            return save(*args, **kwargs)
        with mock.patch.object(jobs, "save_result", slowly):
            job, _ = self.add_video()
            self.assertTrue(saving.wait(3))
            finishing = self.client.get(f"/api/jobs/{job['id']}").json()
            self.assertEqual(finishing["stage"], "finalize")
            self.assertFalse(finishing["can_cancel"])
            self.client.post(f"/api/jobs/{job['id']}/cancel")
            go_on.set()
            info = self.wait_job(self.client, job["id"])
        self.assertEqual((info["state"], len(info["results"])), ("done", 1))

    def test_broken_job_json_is_wiped(self):
        self.close_server(self.client)
        bad = self.data / "jobs" / "broken"
        bad.mkdir(parents=True)
        (bad / "job.json").write_text("{", encoding="utf-8")
        client, _ = self.open_server(self.data)
        self.assertEqual(client.get("/api/jobs").json(), [])
        self.assertFalse(bad.exists())


if __name__ == "__main__":
    unittest.main()
