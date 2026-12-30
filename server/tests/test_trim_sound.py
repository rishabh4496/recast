"""The sound of a trimmed video starts with its picture."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

from roop.util_ffmpeg import restore_audio  # noqa: E402
from tests.video_fixtures import make_dual_audio  # noqa: E402


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def starts(path):
    """First timestamp of the picture and of the sound."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                          "-of", "json", str(path)], check=True, capture_output=True, text=True).stdout
    return {s["codec_type"]: float(s["start_time"]) for s in json.loads(out)["streams"]}


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class TrimSoundTest(unittest.TestCase):
    def test_trim_between_keyframes(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            original, silent = folder / "original.mp4", folder / "silent.mp4"
            # a keyframe every five seconds, so the trim starts between two of them
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:r=12:d=20", "-f", "lavfi", "-i", "sine=d=20",
                   "-c:v", "libx264", "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
                   "-c:a", "aac", original)
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:r=12:d=6", "-c:v", "libx264", silent)
            for kind in ("mkv", "mp4"):
                with self.subTest(kind):
                    made = folder / f"made.{kind}"
                    self.assertTrue(restore_audio(str(silent), str(original), [(8, 14)], str(made)))
                    at = starts(made)
                    self.assertAlmostEqual(at["video"], at["audio"], delta=0.1)

    def test_dual_audio_tracks_and_start_offset_survive_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source = make_dual_audio(folder / "dual.mp4", frames=60, audio_delay_s=0.05)
            silent = folder / "silent.mp4"
            final = folder / "restored.mp4"
            ffmpeg("-i", source, "-map", "0:v:0", "-c:v", "copy", "-an", silent)
            self.assertTrue(restore_audio(str(silent), str(source), [(0, 2)], str(final)))
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                                    "-of", "json", str(final)], check=True, capture_output=True, text=True)
            streams = json.loads(probe.stdout)["streams"]
            self.assertEqual(sum(one["codec_type"] == "audio" for one in streams), 2)
            starts_by_type = [float(one["start_time"]) for one in streams]
            self.assertLessEqual(max(starts_by_type) - min(starts_by_type), 0.1)


if __name__ == "__main__":
    unittest.main()
