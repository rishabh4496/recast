"""Round 8 engine regressions using generated inputs only."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import roop.ProcessMgr as pm
import roop.globals as g


class Round8EngineTests(unittest.TestCase):
    def test_non_finite_reported_fps_does_not_poison_frame_times(self):
        class Capture:
            def __init__(self):
                self.index = 0

            def get(self, prop):
                if prop == cv2.CAP_PROP_FPS:
                    return float("nan")
                if prop == cv2.CAP_PROP_POS_MSEC:
                    return max(0, self.index - 1) * (1000 / 30)
                return 0

            def read(self):
                if self.index >= 2:
                    return False, None
                self.index += 1
                return True, np.zeros((2, 2, 3), dtype=np.uint8)

            def release(self):
                pass

        capture = Capture()
        previous = g.processing
        try:
            g.processing = True
            with mock.patch.object(pm, "Video", return_value=capture):
                frames = list(pm.ProcessMgr._full_frames("synthetic.mp4", 0, 2))
        finally:
            g.processing = previous

        self.assertEqual(len(frames), 2)
        self.assertTrue(all(np.isfinite(when) for _, when in frames))

