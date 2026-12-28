"""GPEN: the rewritten graph gives the same picture as the published file, and
GPEN Zero picks the right network. Needs no model for the second part."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

import roop.globals as g
from roop.ProcessMgr import ProcessMgr
from roop.processors import Enhance_GPEN as gpen

MODELS = Path(__file__).resolve().parent.parent / "models"


def smooth_picture(size):
    noise = np.random.default_rng(1).integers(0, 255, (12, 12, 3)).astype(np.uint8)
    return cv2.resize(noise, (size, size), interpolation=cv2.INTER_CUBIC)


class FakeSession:
    """Published interface. Answers with an even grey plus a fine pattern."""

    def __init__(self, size):
        self.size, self.runs = size, 0

    def get_inputs(self):
        return [SimpleNamespace(name="input")]

    def run(self, names, feed):
        self.runs += 1
        assert feed["input"].shape == (1, 3, self.size, self.size)
        checks = np.indices((self.size, self.size)).sum(0) % 2 * 0.2 - 0.1
        return [np.broadcast_to(checks, (1, 3, self.size, self.size)).astype(np.float32)]


class Zero(unittest.TestCase):
    def setUp(self):
        self.gpen = gpen.Enhance_GPEN()
        self.gpen.model = "zero"
        self.gpen.sessions = {256: FakeSession(256), 1024: FakeSession(1024)}

    def run_at(self, on_screen, face):
        scale = face.shape[0] / on_screen
        return self.gpen.Run(None, SimpleNamespace(matrix=np.array([[scale, 0, 0], [0, scale, 0]])), face)[0]

    def runs(self):
        return self.gpen.sessions[256].runs, self.gpen.sessions[1024].runs

    def test_network_follows_the_size_on_screen(self):
        face = smooth_picture(256)
        for on_screen, size, runs in ((120, 256, (1, 0)), (300, 1024, (2, 1)), (600, 1024, (2, 2))):
            self.assertEqual(self.run_at(on_screen, face).shape, (size, size, 3))
            self.assertEqual(self.runs(), runs)

    def test_swap_keeps_its_colours_and_shape(self):
        for size in (128, 256, 512):
            face = smooth_picture(size)
            for on_screen in (120, 300, 600):
                result = cv2.resize(self.run_at(on_screen, face), (64, 64), interpolation=cv2.INTER_AREA).astype(int)
                wanted = cv2.resize(face, (64, 64), interpolation=cv2.INTER_AREA)
                self.assertLess(np.abs(result - wanted).mean(), 2, (size, on_screen))


class Paste(unittest.TestCase):
    def test_close_up_keeps_the_detail_of_1024_pixels(self):
        m = ProcessMgr(None)
        m.options = SimpleNamespace(blend_ratio=1.0, show_face_area_overlay=False)
        lines = np.zeros((1024, 1024, 3), np.uint8)
        lines[:, ::2] = 255
        frame = np.full((1200, 1200, 3), 128, np.uint8)
        # A 256 px crop that covers 1024 px of the picture, pixel on pixel.
        close = np.array([[0.25, 0, -19.875], [0, 0.25, -19.875]])
        result = m.paste_face(np.full((256, 256, 3), 128, np.uint8), lines, close, frame, [0, 0, 0, 0, 20, 10])
        self.assertGreater(result[500:700, 500:700, 0].std(), 60)


@unittest.skipUnless((MODELS / "GPEN-BFR-256.onnx").exists(), "needs GPEN 256")
class SamePicture(unittest.TestCase):
    def test_fast_graph_matches_the_published_one(self):
        import onnxruntime
        if "CUDAExecutionProvider" not in onnxruntime.get_available_providers():
            self.skipTest("needs CUDA")
        face = smooth_picture(256)
        with mock.patch.object(g, "execution_providers", ["CUDAExecutionProvider"]):
            fast = gpen.Enhance_GPEN()
            fast.Initialize({"devicename": "cuda", "model": "256"})
            published = gpen.Enhance_GPEN()
            published.sessions = {256: onnxruntime.InferenceSession(str(MODELS / "GPEN-BFR-256.onnx"),
                                                                    providers=["CUDAExecutionProvider"])}
            self.assertEqual(fast.sessions[256].get_inputs()[0].name, "face")
            for kind in ("result", "detail"):
                gap = np.abs(fast._enhance(face, 256, kind).astype(int) - published._enhance(face, 256, kind))
                self.assertLess(gap.mean(), 0.5, kind)
                self.assertLessEqual(gap.max(), 4, kind)


if __name__ == "__main__":
    unittest.main()
