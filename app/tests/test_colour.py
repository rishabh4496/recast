"""Videos are read with the colours they were made with."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from roop import colour
from roop.ffmpeg_writer import FFMPEG_VideoWriter

PATCHES = [(40, 40, 200), (40, 200, 40), (200, 40, 40), (120, 150, 194), (30, 200, 200), (128, 128, 128), (235, 235, 235), (20, 20, 20)]


class ColourTest(unittest.TestCase):
    def test_each_kind_of_video_comes_back_as_it_was(self):
        picture = np.zeros((720, 1280, 3), np.uint8)
        for i, patch in enumerate(PATCHES):
            picture[i // 4 * 360:(i // 4 + 1) * 360, i % 4 * 320:(i % 4 + 1) * 320] = patch
        kinds = {"tagged": ("bt709", ["-colorspace", "bt709"]), "untagged HD": ("bt709", []),
                 "standard": ("smpte170m", ["-colorspace", "smpte170m"])}
        with tempfile.TemporaryDirectory() as folder:
            for name, (matrix, tags) in kinds.items():
                path = str(Path(folder, f"{name}.mp4"))
                subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "1280x720", "-i", "-",
                                "-vf", f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p", "-c:v", "libx264", "-crf", "4",
                                *tags, path], input=picture.tobytes(), check=True)
                video = colour.Video(path)
                read = video.read()[1]
                video.release()
                off = [np.abs(read[i // 4 * 360 + 180, i % 4 * 320 + 160].astype(int) - patch).max() for i, patch in enumerate(PATCHES)]
                with self.subTest(name):
                    self.assertLessEqual(max(off), 6)       # OpenCV rounds a few steps off, grey too
                    self.assertLessEqual(np.mean(off), 3.5)

    def test_what_is_written_is_read_back_as_it_was(self):
        for width, height in ((1280, 720), (1281, 721), (640, 360)):
            picture = np.zeros((height, width, 3), np.uint8)
            for i, patch in enumerate(PATCHES):
                picture[i // 4 * height // 2:(i // 4 + 1) * height // 2, i % 4 * width // 4:(i % 4 + 1) * width // 4] = patch
            with self.subTest(size=(width, height)), tempfile.TemporaryDirectory() as folder:
                path = str(Path(folder, "written.mp4"))
                writer = FFMPEG_VideoWriter(path, (width, height), 10, codec="libx264", crf=4)
                for _ in range(3):
                    writer.write_frame(picture)
                writer.close()
                video = colour.Video(path)
                read = video.read()[1]
                video.release()
                off = [np.abs(read[(i // 4 * 2 + 1) * height // 4, (i % 4 * 2 + 1) * width // 8].astype(int) - patch).max()
                       for i, patch in enumerate(PATCHES)]
                self.assertLessEqual(max(off), 6, off)
                self.assertLessEqual(np.mean(off), 3.5, off)

    def test_wide_and_full_range_videos_come_back_as_they_were(self):
        picture = np.zeros((720, 1280, 3), np.uint8)
        for i, patch in enumerate(PATCHES):
            picture[i // 4 * 360:(i // 4 + 1) * 360, i % 4 * 320:(i % 4 + 1) * 320] = patch
        kinds = {"10-bit full range": ("bt709", "yuv420p10le", "pc", "bt709"), "BT.2020 10-bit": ("bt2020nc", "yuv420p10le", "tv", "bt2020nc")}
        with tempfile.TemporaryDirectory() as folder:
            for name, (matrix, pix, rng, space) in kinds.items():
                path = str(Path(folder, f"{name.replace(' ', '_')}.mp4"))
                subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "1280x720", "-i", "-",
                                "-vf", f"scale=out_color_matrix={matrix}:out_range={rng},format={pix}", "-c:v", "libx264", "-crf", "4",
                                "-colorspace", space, "-color_range", rng, path], input=picture.tobytes(), check=True)
                video = colour.Video(path)
                read = video.read()[1]
                video.release()
                off = [np.abs(read[i // 4 * 360 + 180, i % 4 * 320 + 160].astype(int) - patch).max() for i, patch in enumerate(PATCHES)]
                with self.subTest(name):
                    self.assertLessEqual(max(off), 6, off)
                    self.assertLessEqual(np.mean(off), 3.5, off)


if __name__ == "__main__":
    unittest.main()
