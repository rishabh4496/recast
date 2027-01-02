"""Focused regression checks for the editor's media offset probe."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import converter, editor


class EditorPacketStartTests(unittest.TestCase):
    def test_probe_uses_first_packet_when_stream_start_is_zero(self):
        metadata = {
            "streams": [{"codec_type": "video", "start_time": "0.000000"}],
            "format": {"start_time": "0.000000", "duration": "2.500000"},
        }
        packet = mock.Mock(stdout=b"0.500000\n")
        with mock.patch.object(editor.subprocess, "run", side_effect=[
            mock.Mock(stdout=json.dumps(metadata).encode("utf-8")), packet,
        ]) as run:
            editor.probe.cache_clear()
            try:
                found = editor.probe("synthetic-late.mkv")
            finally:
                editor.probe.cache_clear()

        self.assertEqual(found["delay"], 0.5)
        packet_command = run.call_args_list[1].args[0]
        self.assertIn("-read_intervals", packet_command)
        self.assertIn("%+#1", packet_command)


class ConverterDecodeProbeTests(unittest.TestCase):
    def test_long_file_spot_checks_seek_before_opening_the_input(self):
        with mock.patch.object(converter.subprocess, "run", return_value=mock.Mock(returncode=0, stderr="")) as run:
            converter._verify_decodes(__import__("pathlib").Path("synthetic.mp4"), 20.0)

        self.assertEqual(run.call_count, 4)  # packet read plus start, middle and end
        for call in run.call_args_list[1:]:
            command = call.args[0]
            self.assertLess(command.index("-ss"), command.index("-i"))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_replacement_check_accepts_synthetic_mkv_webm_gif_and_vfr(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mkv = root / "surround.mkv"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=1.2",
                "-f", "lavfi", "-i", "anullsrc=channel_layout=5.1:sample_rate=48000:duration=1.2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(mkv),
            ], check=True, timeout=60)
            webm = root / "surround.webm"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=1.2",
                "-f", "lavfi", "-i", "anullsrc=channel_layout=5.1:sample_rate=48000:duration=1.2",
                "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "200k",
                "-c:a", "libopus", "-shortest", str(webm),
            ], check=True, timeout=60)
            gif = root / "animation.gif"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=1.2",
                "-vf", "split[a][b];[a]palettegen[p];[b][p]paletteuse", "-loop", "0", str(gif),
            ], check=True, timeout=60)
            vfr = root / "vfr.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
                "-vf", "setpts=PTS+if(gte(N\\,10)\\,0.5/TB\\,0)", "-fps_mode", "passthrough",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(vfr),
            ], check=True, timeout=60)

            for source in (mkv, webm, gif, vfr):
                with self.subTest(container=source.suffix):
                    container_copy = root / f"copy{source.suffix}"
                    shutil.copyfile(source, container_copy)
                    converter.check_replacement(source, container_copy)
                    result = root / f"converted-{source.stem}.mp4"
                    subprocess.run([
                        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                        "-map", "0:v:0", "-map", "0:a?", "-fps_mode", "passthrough",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(result),
                    ], check=True, timeout=60)
                    converter.check_replacement(source, result)


if __name__ == "__main__":
    unittest.main()
