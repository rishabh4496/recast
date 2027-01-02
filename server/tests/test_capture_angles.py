"""Collecting face angles from a video, with the stand-in engine."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import threading
import time

import cv2
import numpy as np

from server.captures import CaptureJob
from server.engine import EngineBusy, EngineError
from server.media import MediaError, Target
from server.quality import measure
from server.tests.test_api import ApiCase


class CaptureAnglesTest(ApiCase):
    def wait_capture(self, response):
        self.assertEqual(response.status_code, 202, response.text)
        capture = response.json()
        for _ in range(500):
            info = self.client.get(f"/api/facesets/{capture['faceset_id']}/capture-angles/{capture['id']}").json()
            if info["state"] in ("done", "cancelled", "error"):
                return info
            time.sleep(0.01)
        self.fail(f"angle capture did not finish: {info}")

    def clip(self):
        """A video that starts with a face and also has stretches without one."""
        path = Path(self.dir.name, "clip.avi")
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (120, 80))
        for number in range(30):
            writer.write(np.full((80, 120, 3), 0 if 10 <= number < 20 else 90, np.uint8))
        writer.release()
        return self.upload("targets", "clip.avi", path.read_bytes()).json()[0]["id"]

    def test_frames_without_a_face_are_passed_over(self):
        source, _ = self.ready()
        target = self.clip()
        faces = self.client.post(f"/api/targets/{target}/faces", json={"frame": 0}).json()
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        quality = {"yaw": 0.0, "pitch": 0.0, "sharp": 1.0, "light": 1.0, "size": 1.0}
        with patch("server.quality.measure", return_value=quality), patch("server.quality.view_of", return_value="front"):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target, "face_id": faces[0]["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["added"], answer["result"]["views"]), (1, ["front"]))

    def test_long_video_keeps_only_the_selected_persons_best_picture_per_view(self):
        source, _ = self.ready()
        target_id = self.clip()
        selected_id = self.client.post(f"/api/targets/{target_id}/faces").json()[0]["id"]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        target.frames = 10_000
        selected = target.faces[selected_id][0]
        stranger = SimpleNamespace(bbox=np.array([60, 10, 110, 60.0]), embedding=np.array([0.0, 1.0, 0.0]), det_score=0.9)
        requested = []

        def frames_at(indices):
            requested.extend(indices)
            for marker in (10, 20, 30, 40, 50, 60):
                yield marker, np.full((80, 120, 3), marker, np.uint8)

        target.frames_at = frames_at

        def identities(faces, known):
            return ["selected", "stranger"] if len(faces) == 2 else ["selected"]

        def quality(picture, face, **_):
            marker = int(picture[0, 0, 0])
            if face is stranger:
                return {"yaw": 99, "pitch": 0, "sharp": 1.0, "light": 1.0, "size": 1.0}
            score = {10: 0.6, 20: 0.95, 30: 0.7, 40: 0.7, 50: 0.7, 60: 0.7, 90: 0.4}[marker]
            return {"yaw": marker, "pitch": 0, "sharp": score, "light": 1.0, "size": 1.0}

        views = {10: "front", 20: "front", 30: "left", 40: "right", 50: "up", 60: "down", 90: "front"}
        people_before = {key: value.copy() if hasattr(value, "copy") else value for key, value in target.people.items()}
        with (patch.object(self.engine, "find_faces", return_value=[(selected, None), (stranger, None)]),
              patch.object(self.engine, "people", side_effect=identities) as people,
              patch("server.quality.measure", side_effect=quality),
              patch("server.quality.view_of", side_effect=lambda yaw, pitch: views[yaw]),
              patch("server.app.crop_face", side_effect=lambda picture, face, padding: np.full(
                  (12, 12, 3), int(picture[0, 0, 0]) if face is selected else 250, np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": selected_id})
            answer = self.wait_capture(response)

        self.assertEqual(answer["state"], "done", answer)
        answer = answer["result"]
        self.assertEqual((answer["scanned"], answer["added"], answer["views"], answer["missing"]),
                         (6, 5, ["front", "left", "right", "up", "down"], []))
        people.assert_not_called()
        self.assertEqual(set(target.people), set(people_before))
        for person_id in people_before:
            np.testing.assert_array_equal(target.people[person_id], people_before[person_id])
        self.assertLessEqual(len(requested), 24)
        self.assertEqual((min(requested), max(requested)), (0, 9999))
        stored = [cv2.imdecode(np.frombuffer(self.client.get(p["url"]).content, np.uint8), cv2.IMREAD_COLOR)
                  for p in answer["faceset"]["pictures"]]
        self.assertEqual([round(float(frame.mean())) for frame in stored], [90, 20, 30, 40, 50, 60])

    def test_detection_failure_uses_the_selected_seed_face_fallback(self):
        source, _ = self.ready()
        target = self.clip()
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        with patch.object(self.engine, "find_faces", side_effect=EngineError("Face detection failed")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["added"], answer["result"]["views"]), (1, ["front"]))

    def test_tracking_error_on_a_sample_still_uses_the_selected_seed_face(self):
        source, _ = self.ready()
        target = self.clip()
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        detected = self.client.app.state.context.targets[target].faces[face["id"]][0]
        detected.embedding = None
        target_object = self.client.app.state.context.targets[target]
        target_object.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 90, np.uint8))])
        with (patch.object(self.engine, "find_faces", return_value=[(detected, None)]),
              patch.object(self.engine, "people", side_effect=[["selected"], []]) as people):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertGreaterEqual(people.call_count, 2, answer)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual(answer["result"]["views"], ["front"])

    def test_tracking_error_is_reported_only_when_seed_face_also_has_no_usable_crop(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        detected = self.client.app.state.context.targets[target_id].faces[face["id"]][0]
        detected.embedding = None
        target_object = self.client.app.state.context.targets[target_id]
        target_object.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 90, np.uint8))])
        with (patch.object(self.engine, "find_faces", return_value=[(detected, None)]),
              patch.object(self.engine, "people", side_effect=[["selected"], []]),
              patch("server.quality.measure", return_value=None)):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "error", answer)
        self.assertEqual(answer["error"], "Face tracking did not identify every detected face. Find faces again.")
        self.assertEqual(answer["error_status"], 422)

    def test_capture_marks_the_35_second_limit(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        target.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 90, np.uint8))])
        quality = {"yaw": 0.0, "pitch": 0.0, "sharp": 1.0, "light": 1.0, "size": 1.0}
        clock = iter([100.0, 100.0, 100.0, 136.0])
        with (patch("server.app.time", SimpleNamespace(monotonic=lambda: next(clock, 136.0))),
              patch("server.quality.measure", return_value=quality),
              patch("server.quality.view_of", return_value="front")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["scanned"], answer["result"]["timed_out"]), (1, True))

    def test_capture_returns_job_immediately_and_reports_scanned_frames(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        entered = threading.Event()
        release = threading.Event()

        def slow_frames(indices):
            for index in indices:
                entered.set()
                if not release.wait(2):
                    return
                yield index, np.full((80, 120, 3), 90, np.uint8)

        target.frames_at = slow_frames
        response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                    json={"target_id": target_id, "face_id": face["id"]})
        self.assertEqual(response.status_code, 202, response.text)
        capture = response.json()
        self.assertTrue(entered.wait(1), "capture worker did not reach the video decoder")
        waiting = self.client.get(f"/api/facesets/{key}/capture-angles/{capture['id']}").json()
        self.assertEqual(waiting["stage"], "scan")
        self.assertEqual(waiting["total"], 24)

        release.set()
        complete = self.wait_capture(response)
        self.assertEqual(complete["state"], "done", complete)
        self.assertGreater(complete["scanned"], 0)

    def test_capture_falls_back_to_the_face_the_user_selected_if_sampling_finds_no_faces(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        quality = {"yaw": 0.0, "pitch": 0.0, "sharp": 0.8, "light": 0.9, "size": 0.7}
        with (patch.object(self.engine, "find_faces", return_value=[]),
              patch("server.quality.measure", return_value=quality),
              patch("server.quality.view_of", return_value="front"),
              patch("server.app.crop_face", return_value=np.full((12, 12, 3), 120, np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)

        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["added"], answer["result"]["views"]), (1, ["front"]))

    def test_cancel_endpoint_cancels_active_capture_and_queued_job(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        entered, release = threading.Event(), threading.Event()

        def detect(_picture):
            entered.set()
            release.wait(2)
            return []

        with patch.object(self.engine, "find_faces", side_effect=detect):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            self.assertEqual(response.status_code, 202, response.text)
            active = response.json()
            self.assertTrue(entered.wait(1), "capture worker did not enter face detection")
            cancelling = self.client.post(
                f"/api/facesets/{key}/capture-angles/{active['id']}/cancel"
            )
            self.assertEqual(cancelling.status_code, 200, cancelling.text)
            release.set()
            finished = self.wait_capture(response)
        self.assertEqual((finished["state"], finished["stage"], finished["error"], finished["error_status"]),
                         ("cancelled", "cancelled", None, None))
        self.assertEqual(finished["message"], "Face-angle capture was cancelled")

        jobs = self.client.app.state.capture_jobs
        queued = CaptureJob(key)
        with jobs.lock:
            jobs.jobs[queued.id] = queued
        cancelled = self.client.post(f"/api/facesets/{key}/capture-angles/{queued.id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["state"], "cancelled")

        jobs.close()
        shutdown = self.client.post(f"/api/facesets/{key}/capture-angles",
                                    json={"target_id": target_id, "face_id": face["id"]})
        self.assertEqual(shutdown.status_code, 503, shutdown.text)

    def test_engine_busy_fails_with_409_without_saving_seed_fallback(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        target.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 90, np.uint8))])
        pictures_before = list(self.client.app.state.context.facesets.sets[key]["pictures"])
        with patch.object(self.engine, "find_faces", side_effect=EngineBusy("busy")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual((answer["state"], answer["error_status"]), ("error", 409), answer)
        self.assertEqual(answer["error"],
                         "A swap is currently using the engine. Wait for it to finish or pause it, then try auto-capture again.")
        self.assertEqual(answer["result"], None)
        self.assertEqual(self.client.app.state.context.facesets.sets[key]["pictures"], pictures_before)

    def test_seed_face_fills_its_missing_view_after_other_views_are_found(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        selected = target.faces[face["id"]][0]
        target.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 1, np.uint8))])

        def quality(picture, _face, **_):
            yaw = 40.0 if int(picture[0, 0, 0]) == 1 else 0.0
            return {"yaw": yaw, "pitch": 0.0, "sharp": 0.9, "light": 0.9, "size": 0.9}

        with (patch.object(self.engine, "find_faces", return_value=[(selected, None)]),
              patch("server.quality.measure", side_effect=quality),
              patch("server.quality.view_of", side_effect=lambda yaw, _pitch: "left" if yaw else "front"),
              patch("server.app.crop_face", side_effect=lambda picture, _face, _padding: np.full(
                  (12, 12, 3), int(picture[0, 0, 0]), np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["added"], answer["result"]["views"]), (2, ["front", "left"]))

    def test_measure_uses_front_orientation_for_missing_malformed_or_incomplete_keypoints(self):
        frame = np.full((80, 120, 3), 90, np.uint8)
        base = {"bbox": np.array([10, 10, 60, 60.0]), "embedding": np.array([1.0, 0.0, 0.0])}
        for extra in ({}, {"kps": "not points"}, {"kps": np.array([[1, 2], [3, 4], [5, 6]])}):
            face = SimpleNamespace(**base, **extra)
            quality = measure(frame, face)
            self.assertIsNotNone(quality)
            self.assertEqual((quality["yaw"], quality["pitch"]), (0.0, 0.0))

    def test_frames_at_keeps_old_call_shape_and_reports_skips_and_cancellation(self):
        target = Target("target", "image", Path(self.dir.name, "unused.png"), "image", 120, 80, 1, 0)
        skipped = []
        with patch.object(target, "frame", side_effect=MediaError("unreadable")):
            self.assertEqual(list(target.frames_at([0])), [])
            self.assertEqual(list(target.frames_at([0], on_skip=skipped.append)), [])
            self.assertEqual(skipped, [0])
            self.assertEqual(list(target.frames_at([0], cancelled=lambda: True, on_skip=skipped.append)), [])
            self.assertEqual(skipped, [0])

    def test_full_faceset_fails_before_scanning(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        self.client.app.state.context.facesets.sets[key]["pictures"] = [f"{i:032x}" for i in range(200)]
        with patch.object(self.engine, "find_faces", side_effect=AssertionError("scan should not start")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual((answer["state"], answer["error_status"]), ("error", 422), answer)
        self.assertEqual(answer["error"],
                         "This face set is full (200 pictures). Remove some pictures or create a new face set.")

    def test_nearly_full_faceset_keeps_only_the_top_scoring_views(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        selected = target.faces[face["id"]][0]
        self.client.app.state.context.facesets.sets[key]["pictures"] = [f"{i:032x}" for i in range(198)]
        target.frames_at = lambda indices: iter(
            (number, np.full((80, 120, 3), marker, np.uint8))
            for number, marker in zip(indices, (1, 2, 3, 4))
        )
        angles = {1: (40.0, 0.4), 2: (50.0, 0.9), 3: (0.0, 0.5), 4: (-45.0, 0.8), 90: (0.0, 0.5)}

        def quality(picture, _face, **_):
            yaw, score = angles[int(picture[0, 0, 0])]
            return {"yaw": yaw, "pitch": 0.0, "sharp": score, "light": 1.0, "size": 1.0}

        with (patch.object(self.engine, "find_faces", return_value=[(selected, None)]),
              patch("server.quality.measure", side_effect=quality),
              patch("server.quality.view_of", side_effect=lambda yaw, _pitch:
                    "left" if yaw == 40 else "right" if yaw == 50 else "front" if yaw == 0 else "down"),
              patch("server.app.crop_face", side_effect=lambda picture, _face, _padding: np.full(
                  (12, 12, 3), int(picture[0, 0, 0]), np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            answer = self.wait_capture(response)
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual((answer["result"]["added"], answer["result"]["views"]), (2, ["right", "down"]))
        self.assertEqual(len(answer["result"]["faceset"]["pictures"]), 200)

    def test_progress_counts_after_detection_and_clears_eta_on_save_and_done(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        selected = target.faces[face["id"]][0]
        target.frames_at = lambda indices: iter([(indices[0], np.full((80, 120, 3), 90, np.uint8))])
        entered_detection, release_detection = threading.Event(), threading.Event()
        entered_save, release_save = threading.Event(), threading.Event()
        facesets = self.client.app.state.context.facesets
        original_add = facesets.add

        def detect(_picture):
            entered_detection.set()
            release_detection.wait(2)
            return [(selected, None)]

        def held_add(set_key, crops):
            entered_save.set()
            release_save.wait(2)
            return original_add(set_key, crops)

        quality = {"yaw": 0.0, "pitch": 0.0, "sharp": 1.0, "light": 1.0, "size": 1.0}
        with (patch.object(self.engine, "find_faces", side_effect=detect),
              patch.object(facesets, "add", side_effect=held_add),
              patch("server.quality.measure", return_value=quality),
              patch("server.quality.view_of", return_value="front"),
              patch("server.app.crop_face", return_value=np.full((12, 12, 3), 90, np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
            self.assertTrue(entered_detection.wait(1))
            capture = response.json()
            detecting = self.client.get(f"/api/facesets/{key}/capture-angles/{capture['id']}").json()
            self.assertEqual(detecting["scanned"], 0)
            self.assertIsNone(detecting["seconds_left"])
            release_detection.set()
            self.assertTrue(entered_save.wait(1))
            saving = self.client.get(f"/api/facesets/{key}/capture-angles/{capture['id']}").json()
            self.assertEqual((saving["stage"], saving["scanned"]), ("save", 1))
            self.assertIsNone(saving["seconds_left"])
            release_save.set()
            complete = self.wait_capture(response)
        self.assertEqual(complete["state"], "done", complete)
        self.assertIsNone(complete["seconds_left"])
