"""Drafts read a video at half its size, with every frame at its own time."""
import os
import subprocess
import tempfile
import unittest

import roop.globals
from roop.ProcessMgr import ProcessMgr, draft_size


class DraftTest(unittest.TestCase):
    def tearDown(self):
        roop.globals.draft = False

    def test_size(self):
        self.assertEqual(draft_size(1920, 1080), (960, 540))
        self.assertEqual(draft_size(1080, 1920), (540, 960))
        self.assertEqual(draft_size(1280, 720), (640, 360))
        self.assertEqual(draft_size(640, 480), (480, 360))      # small faces would get lost
        self.assertEqual(draft_size(320, 240), (320, 240))
        self.assertEqual(draft_size(1277, 719), (640, 360))     # encoders want even numbers

    def test_frames(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = os.path.join(folder, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=1000x800:r=25:d=1", "-pix_fmt", "yuv420p", clip], check=True)
            roop.globals.processing = True
            full = list(ProcessMgr._frames(clip, 5, 15))
            roop.globals.draft = True
            half = list(ProcessMgr._frames(clip, 5, 15))
        self.assertEqual([time for _, time in half], [time for _, time in full])
        self.assertEqual({frame.shape for frame, _ in half}, {(400, 500, 3)})
        self.assertEqual({frame.shape for frame, _ in full}, {(800, 1000, 3)})


if __name__ == "__main__":
    unittest.main()
