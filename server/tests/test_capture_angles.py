"""Collecting face angles from a video, with the stand-in engine."""
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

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
