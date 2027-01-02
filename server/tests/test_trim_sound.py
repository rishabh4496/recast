"""The sound of a trimmed video starts with its picture."""
import json
import re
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

    def test_text_subtitles_follow_kept_spans_and_are_mp4_compatible(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            captions = folder / "captions.srt"
            captions.write_text(
                "1\n00:00:00,200 --> 00:00:00,500\nfirst cue\n\n"
                "2\n00:00:01,000 --> 00:00:01,800\nspans a cut\n\n"
                "3\n00:00:02,000 --> 00:00:02,400\nlast cue\n", "utf-8")
            source, silent, final = folder / "source.mp4", folder / "silent.mp4", folder / "restored.mp4"
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:r=12:d=3",
                   "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                   "-i", captions, "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
                   "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", source)
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:r=12:d=2", "-c:v", "libx264",
                   "-preset", "ultrafast", "-pix_fmt", "yuv420p", silent)
            self.assertTrue(restore_audio(str(silent), str(source), [(0, 1), (1.5, 2.5)], str(final)))
            decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", str(final), "-map", "0:s:0",
                                      "-c:s", "srt", "-f", "srt", "pipe:1"], check=True,
                                     capture_output=True, text=True).stdout
            found = re.findall(r"(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})", decoded)
            self.assertEqual(found, [("00:00:00,200", "00:00:00,500"),
                                     ("00:00:01,000", "00:00:01,300"),
                                     ("00:00:01,500", "00:00:01,900")])
            self.assertIn("mov_text", subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0",
                            "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(final)],
                            check=True, capture_output=True, text=True).stdout)

    def test_the_converter_keeps_text_subtitles(self):
        from server.converter import subtitle_args
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            captions = folder / "captions.srt"
            captions.write_text("1\n00:00:00,200 --> 00:00:00,800\nkept\n", "utf-8")
            source, made = folder / "source.mkv", folder / "made.mp4"
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:r=12:d=1", "-i", captions, "-map", "0:v:0", "-map", "1:s:0",
                   "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:s", "srt", source)
            args = subtitle_args(source)
            self.assertEqual(args, ["-map", "0:s:0", "-c:s", "mov_text"])
            ffmpeg("-i", source, "-map", "0:v:0", *args, "-c:v", "copy", made)
            self.assertEqual(subtitle_args(made), args)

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
