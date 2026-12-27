"""API behaviour with a stand-in engine, so no models are needed."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server.app import create_app
from server.engine import Engine, EngineError

PICTURE = cv2.imencode(".png", np.full((80, 120, 3), 90, np.uint8))[1].tobytes()
LOCAL = "http://127.0.0.1:8600"


class FakeEngine(Engine):
    def __init__(self):
        super().__init__()
        self.release, self.seen, self.fail = threading.Event(), None, None
        self.release.set()

    def _start(self):
        self.g, self.provider = SimpleNamespace(processing=False), "Fake"

    def detect(self, frame):
        return [SimpleNamespace(bbox=np.array([10, 10, 60, 60.0]), det_score=0.9)] if frame.mean() > 10 else []

    def _face_set(self, pairs):
        return SimpleNamespace(faces=[f for f, _ in pairs])

    def preview(self, frame, options, face_sets, target_faces):
        self.seen = (options, face_sets, target_faces)
        return frame

    def run(self, items, output_dir, options, face_sets, target_faces, on_progress):
        for path, *_ in items:
            on_progress(1)
            while not self.release.wait(0.01):
                if self._cancel.is_set():
                    self._cancel.clear()
                    return 0
            if self.fail:
                raise EngineError(self.fail)
            (Path(output_dir) / path.name).write_bytes(path.read_bytes())
        return 0


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = FakeEngine()
        self.client = TestClient(create_app(self.engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        while self.engine.state == "starting":
            time.sleep(0.01)

    def tearDown(self):
        self.engine.release.set()
        self.client.__exit__(None, None, None)
        self.dir.cleanup()

    def upload(self, kind, name="me.png", content=PICTURE):
        return self.client.post(f"/api/{kind}", files=[("files", (name, content))])

    def ready(self):
        return self.upload("sources").json()[0]["id"], self.upload("targets", "Ünï (1).png").json()[0]["id"]

    def wait(self, job):
        for _ in range(500):
            info = self.client.get(f"/api/jobs/{job['id']}").json()
            if info["state"] in ("done", "cancelled", "error"):
                return info
            time.sleep(0.01)
        self.fail(f"job did not finish: {info}")

    def start(self, **extra):
        source, target = self.ready()
        response = self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}], **extra})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def test_job_makes_a_result_and_keeps_the_name(self):
        for _ in range(2):  # the second one must not replace the first
            info = self.wait(self.start())
            self.assertEqual((info["state"], info["progress"]), ("done", 1))
        results = self.client.get("/api/results").json()
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r["name"].startswith("Ünï (1) recast ") for r in results))
        self.assertEqual(self.client.get(f"/api/results/{results[0]['name']}").content, PICTURE)
        self.assertEqual(self.client.delete(f"/api/results/{results[0]['name']}").status_code, 204)
        self.assertEqual(len(self.client.get("/api/results").json()), 1)

    def test_failed_job_reports_why(self):
        self.engine.fail = "out of memory"
        info = self.wait(self.start())
        self.assertEqual((info["state"], info["message"]), ("error", "out of memory"))
        self.assertEqual(self.client.get("/api/results").json(), [])

    def test_stop_running_and_waiting_jobs(self):
        self.engine.release.clear()
        running, waiting = self.start(), self.start()
        for job in (waiting, running):
            self.client.post(f"/api/jobs/{job['id']}/cancel")
        self.assertEqual([self.wait(j)["state"] for j in (running, waiting)], ["cancelled"] * 2)
        self.engine.release.set()
        self.assertEqual(self.wait(self.start())["state"], "done", "the queue must still work")

    def test_target_in_use_cannot_be_deleted(self):
        self.engine.release.clear()
        self.start()
        target = self.client.get("/api/targets").json()[0]["id"]
        self.assertEqual(self.client.delete(f"/api/targets/{target}").status_code, 409)

    def test_events(self):
        with self.client.websocket_connect(LOCAL.replace("http", "ws") + "/api/events") as socket:
            self.assertEqual(socket.receive_json()["engine"]["state"], "ready")
            self.start()
            states = []
            while not states or states[-1] != "done":
                states.append(socket.receive_json()["job"]["state"])
            self.assertEqual([states[0], states[-1]], ["queued", "done"])

    def test_selected_face_goes_to_the_assigned_source(self):
        source, target = self.ready()
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]
        self.assertEqual(self.client.get(face["thumb"]).status_code, 200)
        body = {"target_id": target, "options": {"mode": "selected"}}
        self.assertEqual(self.client.post("/api/preview", json=body).status_code, 422)
        body["assignments"] = [{"face_id": face["id"], "source_id": source}]
        self.assertEqual(self.client.post("/api/preview", json=body).status_code, 200)
        self.assertEqual([len(x) for x in self.engine.seen[1:]], [1, 1])

    def test_bad_input_is_refused(self):
        source, target = self.ready()
        black = cv2.imencode(".png", np.zeros((80, 80, 3), np.uint8))[1].tobytes()
        self.assertIn("No face found", self.upload("sources", content=black).json()["detail"])
        self.assertEqual(self.upload("sources", content=b"nope").status_code, 400)
        self.assertEqual(self.upload("sources", "a.fsz", b"nope").status_code, 422)
        self.assertEqual(self.upload("targets", "virus.exe").status_code, 400)
        self.assertEqual(self.upload("targets", "a.mp4", b"nope").status_code, 400)
        for options in ({"video_format": "webm"}, {"swap_steps": 99}, {"unknown": 1}):
            with self.subTest(options):
                self.assertEqual(self.client.post("/api/preview", json={
                    "source_ids": [source], "target_id": target, "options": options}).status_code, 422)
        self.assertEqual(self.client.post("/api/jobs", json={
            "source_ids": [source], "targets": [{"target_id": target, "end": 5}]}).status_code, 422)
        uploads = Path(self.dir.name, "uploads")
        self.assertEqual([p.name for p in uploads.iterdir()], [target], "refused files must be removed")

    def test_files_outside_the_results_are_out_of_reach(self):
        Path(self.dir.name, "secret.txt").write_text("x")
        for name in ("..%2Fsecret.txt", "..%5Csecret.txt", "%2e%2e%2fsecret.txt", "C:%5CWindows%5Cwin.ini"):
            self.assertEqual(self.client.get(f"/api/results/{name}").status_code, 404, name)

    def test_other_websites_are_refused(self):
        for headers in ({"origin": "https://evil.example"}, {"host": "evil.example"}, {"origin": "null"},
                        {"origin": "http://localhost.evil.example"}):
            with self.subTest(headers):
                self.assertEqual(self.client.get("/api/status", headers=headers).status_code, 403)
        for headers in ({"origin": "http://localhost:5173"}, {"host": "8600.localhost", "origin": "https://8600.localhost"}):
            with self.subTest(headers):
                self.assertEqual(self.client.get("/api/status", headers=headers).status_code, 200)
        with self.assertRaises(Exception):
            with self.client.websocket_connect(LOCAL.replace("http", "ws") + "/api/events",
                                               headers={"origin": "https://evil.example"}) as socket:
                socket.receive_json()


if __name__ == "__main__":
    unittest.main()
