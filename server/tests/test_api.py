"""API behaviour with a stand-in engine, so no models are needed."""
import asyncio
import builtins
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from fastapi import HTTPException
from starlette.requests import ClientDisconnect, Request

from server.app import _TargetUploadStream, create_app
from server.engine import Engine, EngineError
from server.facesets import Facesets
from server.settings import Store

PICTURE = cv2.imencode(".png", np.full((80, 120, 3), 90, np.uint8))[1].tobytes()
LOCAL = "http://127.0.0.1:8600"


class FakeEngine(Engine):
    def __init__(self):
        super().__init__()
        self.release, self.seen, self.fail, self.ran = threading.Event(), None, None, []
        self.release.set()
        self.looks, self.paints = np.array([1.0, 0, 0]), None

    def _start(self):
        self.g, self.provider = SimpleNamespace(processing=False), "Fake"

    def detect(self, frame):
        return [SimpleNamespace(bbox=np.array([10, 10, 60, 60.0]), det_score=0.9, embedding=self.looks)] if frame.mean() > 10 else []

    def square(self, face):
        return [0.02, 0, -0.2, 0, 0.02, -0.2]

    def _face_set(self, pairs):
        return SimpleNamespace(faces=[f for f, _ in pairs], ref_images=[i for _, i in pairs])

    def preview(self, frame, options, face_sets, target_faces, paints=(), number=0, stage_timings=None, cancelled=None):
        self.seen, self.paints = (options, face_sets, target_faces), paints
        return frame

    def run(self, items, output_dir, options, face_sets, target_faces, on_progress, draft=False):
        for path, start, end, _, self.paints in items:
            self.ran.append(path.stem)
            on_progress(1)
            while not self.release.wait(0.01):
                if self._cancel.is_set():
                    self._cancel.clear()
                    return 0
            if self.fail:
                raise EngineError(self.fail)
            output = Path(output_dir) / path.name
            if path.suffix.lower() in {".avi", ".mp4", ".mkv", ".mov", ".webm"}:
                capture = cv2.VideoCapture(str(path))
                fps = capture.get(cv2.CAP_PROP_FPS) or 25
                width, height = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
                writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
                capture.set(cv2.CAP_PROP_POS_FRAMES, start)
                for _ in range(max(0, end - start)):
                    ok, frame = capture.read()
                    if not ok:
                        break
                    writer.write(frame)
                capture.release()
                writer.release()
            else:
                output.write_bytes(path.read_bytes())
        return 0


class ApiCase(unittest.TestCase):
    """A server with the stand-in engine, for the tests of this and other files."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = FakeEngine()
        self.client = TestClient(create_app(self.engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        # The older tests look at the swap itself; test_cast.py covers the conversion that follows one.
        self.client.app.state.context.saved.settings.auto_convert = False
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


class ApiTest(ApiCase):
    def test_sources_reject_while_engine_is_unavailable_before_staging_upload(self):
        with patch.object(self.engine, "require_ready", side_effect=HTTPException(503, "Engine is unavailable")), \
             patch("server.app._TargetUploadStream._write_batch") as write_batch:
            response = self.client.post("/api/sources", files=[("files", ("me.png", PICTURE))])

        self.assertEqual(response.status_code, 503)
        write_batch.assert_not_called()

    def test_preview_stage_timings_partition_the_server_clock(self):
        source, target = self.ready()
        original_preview = self.engine.preview

        def slow_preview(frame, options, face_sets, target_faces, paints=(), number=0, stage_timings=None, cancelled=None):
            time.sleep(0.025)
            if stage_timings is not None:
                stage_timings["analysis"] = 0.004
            return original_preview(frame, options, face_sets, target_faces, paints, number, stage_timings, cancelled)

        self.engine.preview = slow_preview
        response = self.client.post("/api/preview", json={"source_ids": [source], "target_id": target})
        self.assertEqual(response.status_code, 200, response.text)
        seconds = float(response.headers["X-Swap-Seconds"])
        timings = json.loads(response.headers["X-Stage-Timings"])
        self.assertEqual(set(timings), {"setup", "decode", "engine", "encode", "other", "total", "stages"})
        self.assertEqual(set(timings["stages"]), {"analysis", "swap", "mask", "enhance", "composite"})
        self.assertEqual(timings["stages"]["analysis"], 4.0)
        self.assertGreater(timings["engine"], 20)
        self.assertTrue(all(value >= 0 for name, value in timings.items() if name != "stages"))
        stages = sum(timings[name] for name in ("setup", "decode", "engine", "encode", "other"))
        self.assertLessEqual(abs(stages - timings["total"]), 0.01)
        self.assertLessEqual(abs(timings["total"] / 1000 - seconds), max(0.001, seconds * 0.05))

    def test_target_uploads_are_written_once_and_keep_identical_bytes(self):
        uploads = Path(self.dir.name, "uploads")
        opened_for_write = []
        real_open = builtins.open

        def record_open(path, *args, **kwargs):
            if args and args[0] == "wb" and Path(path).parent.parent == uploads:
                opened_for_write.append(Path(path))
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=record_open):
            response = self.client.post("/api/targets", files=[
                ("files", ("once.png", PICTURE)), ("files", ("twice.png", PICTURE))])
        self.assertEqual(response.status_code, 201, response.text)
        infos = response.json()
        self.assertEqual([info["name"] for info in infos], ["once.png", "twice.png"])
        for info in infos:
            self.assertEqual(self.client.get(f"/api/targets/{info['id']}/file").content, PICTURE)
        expected_paths = [uploads / info["id"] / f"{info['id']}.png" for info in infos]
        self.assertEqual(opened_for_write, expected_paths)
        schema = self.client.get("/api/openapi.json").json()["paths"]["/api/targets"]["post"]["requestBody"]
        self.assertTrue(schema["required"])
        self.assertEqual(schema["content"]["multipart/form-data"]["schema"]["properties"]["files"]["type"], "array")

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

    def test_completed_job_audit_survives_forgetting_the_queue_row(self):
        started = self.start()
        completed = self.wait(started)
        self.assertEqual(completed["state"], "done")

        audit = self.client.get(f"/api/audits/{started['id']}")
        self.assertEqual(audit.status_code, 200, audit.text)
        record = audit.json()
        self.assertEqual((record["id"], record["outcome"]), (started["id"], "done"))
        self.assertEqual(record["models"]["swapper"], "hyperswap_zero")
        self.assertTrue(record["finished"] >= record["created"])
        self.assertEqual(self.client.get("/api/audits").json()[0]["id"], started["id"])

        self.assertEqual(self.client.delete(f"/api/jobs/{started['id']}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/audits/{started['id']}").status_code, 200)

    def test_target_file_supports_head_with_real_content_length(self):
        _, target = self.ready()
        head = self.client.head(f"/api/targets/{target}/file")
        self.assertEqual(head.status_code, 200)
        self.assertEqual(int(head.headers["content-length"]), len(PICTURE))
        self.assertEqual(head.content, b"")

    def test_failed_job_reports_why(self):
        self.engine.fail = "out of memory"
        with self.assertLogs("server.jobs", level="ERROR") as logged:
            info = self.wait(self.start())
        self.assertEqual((info["state"], info["message"]),
                         ("error", "This job could not be completed. Try again."))
        self.assertIn("out of memory", "\n".join(logged.output))
        self.assertEqual(self.client.get("/api/results").json(), [])

    def test_stop_running_and_waiting_jobs(self):
        self.engine.release.clear()
        running, waiting = self.start(), self.start()
        for job in (waiting, running):
            self.client.post(f"/api/jobs/{job['id']}/cancel")
        self.assertEqual([self.wait(j)["state"] for j in (running, waiting)], ["cancelled"] * 2)
        self.engine.release.set()
        self.assertEqual(self.wait(self.start())["state"], "done", "the queue must still work")

    def test_queue_order_pause_and_retry(self):
        source, target = self.ready()
        copy = self.client.post(f"/api/targets/{target}/copy").json()
        self.assertEqual(copy["name"], "Ünï (2).png")
        self.client.put("/api/queue", json={"paused": True})
        body = [{"source_ids": [source], "targets": [{"target_id": t}], "batch": "Evening"} for t in (target, copy["id"])]
        first, second = [job["id"] for job in self.client.post("/api/jobs/batch", json={"jobs": body}).json()]
        self.assertEqual(self.client.get("/api/queue").json(), {"paused": True, "order": [first, second]})
        self.assertEqual(self.client.put("/api/jobs/order", json={"ids": [second]}).status_code, 409)
        self.assertEqual(self.client.put("/api/jobs/order", json={"ids": [second, first]}).json()["order"], [second, first])
        self.assertEqual(self.client.delete(f"/api/jobs/{first}").status_code, 409)
        self.client.put("/api/queue", json={"paused": False})
        for key in (first, second):
            self.assertEqual(self.wait({"id": key})["state"], "done")
        self.assertEqual(self.engine.ran, [copy["id"], target])
        again = self.client.post(f"/api/jobs/{first}/retry").json()
        self.assertEqual((again["batch"], self.wait(again)["state"]), ("Evening", "done"))
        self.assertEqual(self.client.delete(f"/api/jobs/{first}").status_code, 204)
        body[1]["targets"][0]["end"] = 9
        count = len(self.client.get("/api/jobs").json())
        self.assertEqual(self.client.post("/api/jobs/batch", json={"jobs": body}).status_code, 422)
        self.assertEqual(len(self.client.get("/api/jobs").json()), count, "all or nothing")

    def test_facesets(self):
        source, target = self.ready()
        key = self.client.post("/api/facesets", json={"name": "Ünï?", "source_id": source}).json()["id"]
        black = cv2.imencode(".png", np.zeros((80, 80, 3), np.uint8))[1].tobytes()
        answer = self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("a.png", PICTURE)), ("files", ("b.png", black))]).json()
        self.assertEqual((answer["added"], answer["skipped"]), (1, ["b.png"]))
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]["id"]
        info = self.client.post(f"/api/facesets/{key}/faces", json={"target_id": target, "face_id": face}).json()
        pictures = [p["id"] for p in info["pictures"]]
        self.assertEqual(len(pictures), 3)
        self.assertEqual(self.client.get(info["pictures"][0]["url"] + "?width=32").headers["content-type"], "image/jpeg")
        info = self.client.patch(f"/api/facesets/{key}", json={"name": "Anna", "pictures": pictures[::-1]}).json()
        self.assertEqual((info["name"], [p["id"] for p in info["pictures"]]), ("Anna", pictures[::-1]))
        self.assertEqual(self.client.patch(f"/api/facesets/{key}", json={"pictures": ["x"]}).status_code, 422)
        self.assertEqual(len(self.client.delete(f"/api/facesets/{key}/pictures/{pictures[0]}").json()["pictures"]), 2)
        self.assertEqual(self.client.delete(f"/api/facesets/{key}/pictures/nope").status_code, 404)
        used = self.client.post(f"/api/facesets/{key}/use").json()
        self.assertEqual((used["name"], used["pictures"], used["faceset_id"]), ("Anna", 2, key))
        file = self.client.get(f"/api/facesets/{key}/file")
        self.assertIn("Anna.fsz", file.headers["content-disposition"])
        copy = self.client.post("/api/facesets/import", files=[("files", ("Bea.fsz", file.content))]).json()[0]
        self.assertEqual((copy["name"], len(copy["pictures"])), ("Bea", 2))
        self.assertEqual(self.client.delete(f"/api/facesets/{key}").status_code, 204)
        kept = Facesets(Path(self.dir.name, "facesets"), self.engine).list()
        self.assertEqual(([s["name"] for s in kept], self.client.get("/api/facesets").json()), (["Bea"], kept))

    def test_settings_and_presets_are_remembered(self):
        folder = str(Path(self.dir.name).parent / (Path(self.dir.name).name + "-elsewhere"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for bad in ({"threads": 99}, {"unknown": 1}, {"output_dir": "just a name"}):
            self.assertEqual(self.client.patch("/api/settings", json=bad).status_code, 422, bad)
        self.client.patch("/api/settings", json={"threads": 4, "output_dir": folder})
        self.assertEqual(self.engine.threads, 4)
        self.client.post("/api/presets", json={"name": "Film", "options": {"enhancer": "none"}})
        Path(folder, "holiday.png").write_bytes(PICTURE)
        self.wait(self.start())
        names = [r["name"] for r in self.client.get("/api/results").json()]
        self.assertEqual(len(names), 1, "other files in the folder are not results")
        self.assertEqual(self.client.delete("/api/results/holiday.png").status_code, 404)
        self.assertEqual(self.client.delete("/api/results").status_code, 204)
        self.assertEqual([p.name for p in Path(folder).iterdir()], ["holiday.png"])
        again = Store(Path(self.dir.name))
        self.assertEqual((again.settings.threads, again.presets[0].name, again.presets[0].options.enhancer), (4, "Film", "none"))
        key = again.presets[0].id
        self.client.put(f"/api/presets/{key}", json={"name": "Cinema", "options": {}})
        self.assertEqual(self.client.get("/api/presets").json()[0]["name"], "Cinema")
        self.client.delete(f"/api/presets/{key}")
        self.assertEqual(self.client.get("/api/presets").json(), [])
        self.assertEqual(self.client.get("/api/storage").json()["results"]["count"], 0)
        self.assertIn("version", self.client.get("/api/about").json())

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
                event = socket.receive_json()
                if event["type"] == "job":
                    states.append(event["job"]["state"])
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

    def test_paint_reaches_the_right_person(self):
        source, target = self.ready()

        def look(key, *looks):
            self.engine.looks = np.array(looks, float)
            face = self.client.post(f"/api/targets/{key}/faces").json()[0]
            self.assertEqual(len(face["to_face"]), 6)
            return face["person"]
        one = look(target, 1, 0, 0)
        self.assertEqual(look(target, 0.9, 0.3, 0), one)
        other = look(target, 0, 0, 1)
        self.assertNotEqual(other, one)

        stroke = {"kind": "original", "size": 0.1, "points": [[0.5, 0.5], [0.6, 0.5]]}
        paint = [{"person": one, "keys": [{"frame": 0, "strokes": [stroke]}, {"frame": 9, "strokes": []}]},
                 {"person": other, "keys": [{"frame": 0, "strokes": []}]}]
        copy = self.client.post(f"/api/targets/{target}/copy").json()["id"]
        for key in (target, copy):
            response = self.client.post("/api/preview", json={"source_ids": [source], "target_id": key, "paint": paint})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(self.engine.paints), 1, "nothing is painted on the other person")
            self.assertGreater(self.engine.paints[0].embedding[0], 1)
            self.assertIsNotNone(self.engine.paints[0].at(8))
            self.assertIsNone(self.engine.paints[0].at(9))
        self.engine.paints = None
        body = {"source_ids": [source], "targets": [{"target_id": target, "paint": paint}]}
        job = self.wait(self.client.post("/api/jobs", json=body).json())
        self.assertEqual((job["state"], len(self.engine.paints)), ("done", 1))
        self.engine.paints = None
        self.wait(self.client.post(f"/api/jobs/{job['id']}/retry").json())
        self.assertEqual(len(self.engine.paints), 1, "trying again keeps the paint")

        for wrong, status in (({**paint[0], "person": "nobody"}, 404),
                              ({"person": one, "keys": [{"frame": 0}, {"frame": 0}]}, 422),
                              ({"person": one, "keys": [{"strokes": [{**stroke, "kind": "gone"}]}]}, 422),
                              ({"person": one, "keys": [{"strokes": [{**stroke, "points": []}]}]}, 422)):
            body["targets"][0]["paint"] = [wrong]
            self.assertEqual(self.client.post("/api/jobs", json=body).status_code, status)
        body["targets"][0]["paint"] = [paint[0], paint[0]]
        self.assertEqual(self.client.post("/api/jobs", json=body).status_code, 422)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_uneven_video_gives_its_real_frame_times(self):
        """A phone's frames are not spaced evenly: /times gives each frame's real time; an evenly timed file gives null."""
        even = Path(self.dir.name, "even.avi")  # OpenCV writes frames evenly
        writer = cv2.VideoWriter(str(even), cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
        for n in range(30):
            writer.write(np.full((48, 64, 3), n * 8, np.uint8))
        writer.release()
        uneven = Path(self.dir.name, "uneven.mp4")  # frames from 10 on come 8 frame times late
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(even), "-vf", "setpts='if(gte(N,10),N+8,N)/(25*TB)'",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(uneven)], check=True, timeout=120)
        ids = {}
        for path in (even, uneven):
            info = self.upload("targets", path.name, path.read_bytes()).json()[0]
            ids[path.name] = info["id"]
        self.assertIsNone(self.client.get(f"/api/targets/{ids['even.avi']}/times").json())
        times = self.client.get(f"/api/targets/{ids['uneven.mp4']}/times").json()
        self.assertEqual(len(times), 30)
        self.assertAlmostEqual(times[0], 0, places=3)
        self.assertAlmostEqual(times[9], 9 / 25, places=3)
        self.assertAlmostEqual(times[10], 18 / 25, places=3)
        for number in (0, 9, 10, 21, 29):       # the still picture is the frame itself, not one nearby
            picture = self.client.get(f"/api/targets/{ids['uneven.mp4']}/frames/{number}").content
            self.assertAlmostEqual(cv2.imdecode(np.frombuffer(picture, np.uint8), 1).mean(), number * 8, delta=3)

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

    def test_face_set_source_upload_is_size_limited(self):
        with patch("server.app.MAX_FSZ_BYTES", 10):
            response = self.upload("sources", "large.fsz", b"x" * 11)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("large.fsz is too large", response.json()["detail"])
        self.assertEqual(self.client.get("/api/sources").json(), [])
        self.assertEqual(list(Path(self.dir.name, "uploads").iterdir()), [])

    def test_group_photo_sources_are_named_and_selected_individually(self):
        black = cv2.imencode(".png", np.zeros((80, 80, 3), np.uint8))[1].tobytes()
        rejected = self.client.post("/api/sources", files=[
            ("files", ("good.png", PICTURE)), ("files", ("no-face.png", black))])
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.client.get("/api/sources").json(), [])

        faces = [
            SimpleNamespace(bbox=np.array([10, 10, 45, 55.0]), embedding=np.array([1.0, 0.0, 0.0]), det_score=0.9),
            SimpleNamespace(bbox=np.array([65, 10, 105, 55.0]), embedding=np.array([0.0, 1.0, 0.0]), det_score=0.9),
        ]
        with patch.object(self.engine, "detect", return_value=faces):
            source_response = self.upload("sources", "group.png")
            target = self.upload("targets", "group.png").json()[0]
            people = self.client.post(f"/api/targets/{target['id']}/faces").json()
        self.assertEqual([source["name"] for source in source_response.json()], ["group.png · face 1", "group.png · face 2"])
        self.assertEqual(len(people), 2)

        selected = [source["id"] for source in source_response.json()]
        response = self.client.post("/api/preview", json={
            "target_id": target["id"], "options": {"mode": "selected"},
            "assignments": [{"face_id": face["id"], "source_id": source_id}
                            for face, source_id in zip(people, selected)],
        })
        self.assertEqual(response.status_code, 200, response.text)
        chosen_sources, chosen_faces = self.engine.seen[1:]
        context = self.client.app.state.context
        self.assertEqual([id(item) for item in chosen_sources], [id(context.sources[key].face_set) for key in selected])
        self.assertEqual([id(item) for item in chosen_faces],
                         [id(context.targets[target["id"]].faces[face["id"]][0]) for face in people])

    def test_faces_endpoint_returns_empty_and_refuses_incomplete_tracking(self):
        _, target = self.ready()
        black = cv2.imencode(".png", np.zeros((80, 80, 3), np.uint8))[1].tobytes()
        empty_target = self.upload("targets", "empty.png", black).json()[0]["id"]
        self.assertEqual(self.client.post(f"/api/targets/{empty_target}/faces").json(), [])
        with patch.object(self.engine, "people", return_value=[]):
            response = self.client.post(f"/api/targets/{target}/faces")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"], "Face tracking did not identify every detected face. Find faces again.")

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
                self.assertEqual(self.client.get("/api/status", headers=headers).status_code, 403)
        with self.assertRaises(Exception):
            with self.client.websocket_connect(LOCAL.replace("http", "ws") + "/api/events",
                                               headers={"origin": "https://evil.example"}) as socket:
                socket.receive_json()


class TargetUploadStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_large_file_ending_in_a_single_chunk_is_written_once(self):
        with tempfile.TemporaryDirectory() as folder:
            uploads = Path(folder, "uploads")
            uploads.mkdir()
            opened = []
            real_open = builtins.open
            payload = b"x" * (1024 * 1024 + 128)
            head = (b"--upload-once\r\nContent-Disposition: form-data; name=\"files\"; "
                    b"filename=\"large.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n")
            body = head + payload + b"\r\n--upload-once--\r\n"

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            request = Request({"type": "http", "method": "POST", "path": "/api/targets",
                               "headers": [(b"content-type", b"multipart/form-data; boundary=upload-once")]}, receive)
            def record_open(path, *args, **kwargs):
                if args and args[0] == "wb" and Path(path).parent.parent == uploads:
                    opened.append(Path(path))
                return real_open(path, *args, **kwargs)
            with patch("builtins.open", side_effect=record_open):
                staged = await _TargetUploadStream(uploads).parse(request)
            self.assertEqual(len(opened), 1)
            self.assertEqual(staged[0][2].read_bytes(), payload)

    async def test_truncated_multipart_after_completed_part_is_rejected_and_cleaned(self):
        with tempfile.TemporaryDirectory() as folder:
            uploads = Path(folder, "uploads")
            uploads.mkdir()
            body = (b"--bad\r\nContent-Disposition: form-data; name=\"files\"; filename=\"first.bin\"\r\n"
                    b"Content-Type: application/octet-stream\r\n\r\nfirst\r\n--bad\r\nContent-Dispos")

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            request = Request({"type": "http", "method": "POST", "path": "/api/targets",
                               "headers": [(b"content-type", b"multipart/form-data; boundary=bad")]}, receive)
            with self.assertRaises(HTTPException) as raised:
                await _TargetUploadStream(uploads).parse(request)
            self.assertEqual(raised.exception.status_code, 400)
            self.assertEqual(list(uploads.iterdir()), [])

    async def test_non_file_part_named_files_is_rejected_and_cleaned(self):
        with tempfile.TemporaryDirectory() as folder:
            uploads = Path(folder, "uploads")
            uploads.mkdir()
            body = (b"--mixed\r\nContent-Disposition: form-data; name=\"files\"; filename=\"first.bin\"\r\n"
                    b"Content-Type: application/octet-stream\r\n\r\nfirst\r\n--mixed\r\n"
                    b"Content-Disposition: form-data; name=\"files\"\r\n\r\nnot-a-file\r\n--mixed--\r\n")

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            request = Request({"type": "http", "method": "POST", "path": "/api/targets",
                               "headers": [(b"content-type", b"multipart/form-data; boundary=mixed")]}, receive)
            with self.assertRaises(HTTPException) as raised:
                await _TargetUploadStream(uploads).parse(request)
            self.assertEqual(raised.exception.status_code, 422)
            self.assertEqual(list(uploads.iterdir()), [])

    async def test_repeated_cancel_waits_for_write_batch_before_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            uploads = Path(folder, "uploads")
            uploads.mkdir()
            entered = threading.Event()
            release = threading.Event()
            original_write = _TargetUploadStream._write_batch
            head = (b"--cancel\r\nContent-Disposition: form-data; name=\"files\"; "
                    b"filename=\"partial.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n")
            body = head + b"x" * (1024 * 1024 + 128)
            messages = iter((
                {"type": "http.request", "body": body, "more_body": True},
                {"type": "http.disconnect"},
            ))

            async def receive():
                return next(messages)

            request = Request({"type": "http", "method": "POST", "path": "/api/targets",
                               "headers": [(b"content-type", b"multipart/form-data; boundary=cancel")]}, receive)

            def blocked_write(writes, finished):
                entered.set()
                release.wait(timeout=5)
                original_write(writes, finished)

            with patch.object(_TargetUploadStream, "_write_batch", new=staticmethod(blocked_write)):
                task = asyncio.create_task(_TargetUploadStream(uploads).parse(request))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    upload_dir = next(uploads.iterdir())
                    task.cancel()
                    await asyncio.sleep(0.02)
                    task.cancel()
                    await asyncio.sleep(0.02)
                    self.assertFalse(task.done())
                    self.assertTrue(upload_dir.exists())
                finally:
                    release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(list(uploads.iterdir()), [])

    async def test_disconnect_removes_a_partially_written_upload(self):
        with tempfile.TemporaryDirectory() as folder:
            uploads = Path(folder, "uploads")
            uploads.mkdir()
            opened = []
            real_open = builtins.open
            head = (b"--upload-abort\r\nContent-Disposition: form-data; name=\"files\"; "
                    b"filename=\"partial.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n")
            messages = iter((
                {"type": "http.request", "body": head + b"x" * (1024 * 1024 + 128), "more_body": True},
                {"type": "http.disconnect"},
            ))

            async def receive():
                return next(messages)

            request = Request({"type": "http", "method": "POST", "path": "/api/targets",
                               "headers": [(b"content-type", b"multipart/form-data; boundary=upload-abort")]}, receive)
            def record_open(path, *args, **kwargs):
                if args and args[0] == "wb" and Path(path).parent.parent == uploads:
                    opened.append(Path(path))
                return real_open(path, *args, **kwargs)
            with patch("builtins.open", side_effect=record_open):
                with self.assertRaises(ClientDisconnect):
                    await _TargetUploadStream(uploads).parse(request)
            self.assertEqual(len(opened), 1)
            self.assertEqual(list(uploads.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
