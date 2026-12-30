"""Collecting face angles from a video, with the stand-in engine."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from server.engine import EngineError
from server.tests.test_api import ApiCase


class CaptureAnglesTest(ApiCase):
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
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["added"], response.json()["views"]), (1, ["front"]))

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

        def quality(picture, face):
            marker = int(picture[0, 0, 0])
            if face is stranger:
                return {"yaw": 99, "pitch": 0, "sharp": 1.0, "light": 1.0, "size": 1.0}
            score = {10: 0.6, 20: 0.95, 30: 0.7, 40: 0.7, 50: 0.7, 60: 0.7}[marker]
            return {"yaw": marker, "pitch": 0, "sharp": score, "light": 1.0, "size": 1.0}

        views = {10: "front", 20: "front", 30: "left", 40: "right", 50: "up", 60: "down", 99: "front"}
        with (patch.object(self.engine, "find_faces", return_value=[(selected, None), (stranger, None)]),
              patch.object(self.engine, "people", side_effect=identities),
              patch("server.quality.measure", side_effect=quality),
              patch("server.quality.view_of", side_effect=lambda yaw, pitch: views[yaw]),
              patch("server.app.crop_face", side_effect=lambda picture, face, padding: np.full(
                  (12, 12, 3), int(picture[0, 0, 0]) if face is selected else 250, np.uint8))):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": selected_id})

        self.assertEqual(response.status_code, 200, response.text)
        answer = response.json()
        self.assertEqual((answer["scanned"], answer["added"], answer["views"], answer["missing"]),
                         (6, 5, ["front", "left", "right", "up", "down"], []))
        self.assertLessEqual(len(requested), 24)
        self.assertEqual((min(requested), max(requested)), (0, 9999))
        stored = [cv2.imdecode(np.frombuffer(self.client.get(p["url"]).content, np.uint8), cv2.IMREAD_COLOR)
                  for p in answer["faceset"]["pictures"]]
        self.assertEqual([round(float(frame.mean())) for frame in stored], [90, 20, 30, 40, 50, 60])

    def test_detection_failure_is_not_reported_as_a_missing_person(self):
        source, _ = self.ready()
        target = self.clip()
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        with patch.object(self.engine, "find_faces", side_effect=EngineError("Face detection failed")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target, "face_id": face["id"]})
        self.assertEqual((response.status_code, response.json()["detail"]), (422, "Face detection failed"))

    def test_incomplete_person_results_are_reported_by_angle_capture(self):
        source, _ = self.ready()
        target = self.clip()
        face = self.client.post(f"/api/targets/{target}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        detected = self.client.app.state.context.targets[target].faces[face["id"]][0]
        with (patch.object(self.engine, "find_faces", return_value=[(detected, None)]),
              patch.object(self.engine, "people", side_effect=[["selected"], []])):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target, "face_id": face["id"]})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"], "Face tracking did not identify every detected face. Find faces again.")

    def test_capture_marks_the_35_second_limit(self):
        source, _ = self.ready()
        target_id = self.clip()
        face = self.client.post(f"/api/targets/{target_id}/faces").json()[0]
        key = self.client.post("/api/facesets", json={"name": "Ada", "source_id": source}).json()["id"]
        target = self.client.app.state.context.targets[target_id]
        target.frames_at = lambda indices: iter((number, np.full((80, 120, 3), 90, np.uint8)) for number in indices)
        quality = {"yaw": 0.0, "pitch": 0.0, "sharp": 1.0, "light": 1.0, "size": 1.0}
        with (patch("server.app.time", SimpleNamespace(monotonic=iter([100.0, 136.0]).__next__)),
              patch("server.quality.measure", return_value=quality),
              patch("server.quality.view_of", return_value="front")):
            response = self.client.post(f"/api/facesets/{key}/capture-angles",
                                        json={"target_id": target_id, "face_id": face["id"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["scanned"], response.json()["timed_out"]), (1, True))
