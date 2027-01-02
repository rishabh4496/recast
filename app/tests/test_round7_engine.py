"""Round 7 engine regressions using synthetic media only."""
import os
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import roop.util_ffmpeg as ffmpeg
import roop.ProcessMgr as pm
import roop.capturer as capturer
import roop.frame_times as frame_times
import roop.globals as g
import roop.parts as parts_module
from roop.parts import Parts
import roop.utilities as utilities
from roop.ffmpeg_writer import FFMPEG_VideoWriter
from roop.processors.Mask_XSegZero import Mask_XSegZero


class CutAudioTemporaryFiles(unittest.TestCase):
    def test_cut_audio_does_not_remove_a_neighbor_file_with_old_temp_name(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / "source.mkv"
            silent = folder / "silent.mp4"
            final = folder / "final.mp4"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                 "testsrc2=s=160x120:r=20:d=1", "-f", "lavfi", "-i", "sine=d=1",
                 "-c:v", "libx264", "-c:a", "pcm_s16le", str(source)],
                check=True, capture_output=True)
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                            "-map", "0:v:0", "-an", "-c:v", "libx264", str(silent)],
                           check=True, capture_output=True)
            neighbor = Path(f"{final}.0.pcm")
            sentinel = b"user data at the legacy sidecar path"
            neighbor.write_bytes(sentinel)

            self.assertTrue(ffmpeg.restore_audio(str(silent), str(source), [(0, 0.4), (0.6, 1)], str(final)))
            self.assertEqual(neighbor.read_bytes(), sentinel)


class EngineInputRegressions(unittest.TestCase):
    def test_transparent_png_keeps_its_alpha_when_swapped_as_an_image(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source, output = folder / "source.png", folder / "output.png"
            rgba = np.zeros((24, 32, 4), np.uint8)
            rgba[:, :, :3] = (10, 80, 180)
            rgba[:, :, 3] = np.arange(32, dtype=np.uint8)[None, :] * 8
            cv2.imwrite(str(source), rgba)

            manager = pm.ProcessMgr(None)
            manager.process_frame = lambda frame, **_: frame.copy()
            previous = g.processing
            try:
                g.processing = True
                manager.process_frames([str(source)], [str(output)], [(0, str(source))], None, {})
            finally:
                g.processing = previous

            result = cv2.imread(str(output), cv2.IMREAD_UNCHANGED)
            self.assertEqual(result.shape[2], 4)
            np.testing.assert_array_equal(result[:, :, 3], rgba[:, :, 3])

    def test_transparent_tiff_keeps_its_alpha_when_swapped_as_an_image(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source, output = folder / "source.tiff", folder / "output.tiff"
            rgba = np.zeros((24, 32, 4), np.uint8)
            rgba[:, :, :3] = (10, 80, 180)
            rgba[:, :, 3] = np.arange(32, dtype=np.uint8)[None, :] * 8
            self.assertTrue(cv2.imwrite(str(source), rgba))

            manager = pm.ProcessMgr(None)
            manager.process_frame = lambda frame, **_: frame.copy()
            previous = g.processing
            try:
                g.processing = True
                manager.process_frames([str(source)], [str(output)], [(0, str(source))], None, {})
            finally:
                g.processing = previous

            result = cv2.imread(str(output), cv2.IMREAD_UNCHANGED)
            self.assertEqual(result.shape[2], 4)
            np.testing.assert_array_equal(result[:, :, 3], rgba[:, :, 3])

    def test_scan_settings_digest_changes_when_no_face_action_changes(self):
        manager = pm.ProcessMgr(None)
        manager.options = SimpleNamespace(swap_mode="all", selected_index=0, face_distance_threshold=0.5)
        encoder = SimpleNamespace(codec_family="h264")
        previous = g.no_face_action
        try:
            g.no_face_action = pm.eNoFaceAction.USE_ORIGINAL_FRAME
            original = manager._scan_settings_digest(25, encoder)
            g.no_face_action = pm.eNoFaceAction.RETRY_ROTATED
            retry = manager._scan_settings_digest(25, encoder)
        finally:
            g.no_face_action = previous
        self.assertNotEqual(original, retry)

    def test_player_times_returns_unavailable_when_fps_is_zero(self):
        with mock.patch.object(frame_times, "_ffprobe", return_value=b"0.5"):
            self.assertIsNone(frame_times.player_times("synthetic.mp4", 10, 0))

    def test_parts_join_uses_a_non_nominal_last_frame_duration(self):
        manager = Parts(".", "unused")
        manager.state = {"frames": 3, "parts": [{"frames": 3, "start": 0.0, "last": 0.2}]}
        try:
            edges, uneven = manager._edges(10, 0, last_duration=0.5)
        finally:
            manager.closer.shutdown()
        self.assertTrue(uneven)
        np.testing.assert_allclose(edges, [0.0, 0.1, 0.2, 0.7], atol=1e-9)

    def test_detect_fps_uses_a_positive_fallback_when_capture_reports_zero(self):
        class Capture:
            def isOpened(self):
                return True

            def get(self, _):
                return 0.0

            def release(self):
                pass

        with mock.patch.object(utilities.cv2, "VideoCapture", return_value=Capture()):
            self.assertEqual(utilities.detect_fps("synthetic.mp4"), 24.0)

    def test_bmp_and_tiff_inputs_are_routed_as_still_images(self):
        self.assertTrue(utilities.has_image_extension("still.bmp"))
        self.assertTrue(utilities.has_image_extension("still.tiff"))

    def test_same_path_video_preview_reopens_after_the_file_changes(self):
        class Capture:
            def __init__(self, value):
                self.value = value

            def isOpened(self):
                return True

            def get(self, _):
                return 1

            def set(self, *_):
                return True

            def read(self):
                return True, np.full((2, 2, 3), self.value, np.uint8)

            def release(self):
                pass

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preview.mp4"
            path.write_bytes(b"first")
            first_time = 1_700_000_000_000_000_000
            os.utime(path, ns=(first_time, first_time))
            first_stat = path.stat()
            capturer.release_video()
            with mock.patch.object(capturer, "Video", side_effect=[Capture(1), Capture(2)]) as opened:
                self.assertEqual(int(capturer.get_video_frame(str(path), 1)[0, 0, 0]), 1)
                replacement = Path(folder) / "replacement.mp4"
                replacement.write_bytes(b"other")
                os.utime(replacement, ns=(first_time, first_time))
                os.replace(replacement, path)
                self.assertEqual(path.stat().st_size, first_stat.st_size)
                self.assertEqual(path.stat().st_mtime_ns, first_stat.st_mtime_ns)
                self.assertEqual(int(capturer.get_video_frame(str(path), 1)[0, 0, 0]), 2)
                self.assertEqual(opened.call_count, 2)
            capturer.release_video()

    def test_animated_webp_preview_reopens_after_replacement_with_same_mtime(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "preview.webp"

            def webp_bytes(colors, size=12):
                frames = [Image.new("RGB", (size, size), color) for color in colors]
                if size != 12:
                    ramp = np.arange(size * size, dtype=np.uint8).reshape(size, size)
                    frames[0] = Image.fromarray(np.stack((ramp, ramp[::-1], ramp[:, ::-1]), axis=-1))
                data = io.BytesIO()
                frames[0].save(data, format="WEBP", save_all=True,
                               append_images=frames[1:], duration=[100, 100], loop=0, lossless=True)
                return data.getvalue()

            first_time = 1_700_000_000_000_000_000
            first_bytes = webp_bytes(("red", "blue"))
            second_bytes = webp_bytes(("green", "yellow"))
            self.assertEqual(len(first_bytes), len(second_bytes))
            path.write_bytes(first_bytes)
            os.utime(path, ns=(first_time, first_time))
            first_stat = path.stat()
            capturer.release_video()
            first = capturer.get_video_frame(str(path), 1)

            replacement = Path(folder) / "replacement.webp"
            replacement.write_bytes(second_bytes)
            os.utime(replacement, ns=(first_time, first_time))
            os.replace(replacement, path)
            self.assertEqual(path.stat().st_size, first_stat.st_size)
            self.assertEqual(path.stat().st_mtime_ns, first_stat.st_mtime_ns)
            second = capturer.get_video_frame(str(path), 1)

            self.assertFalse(np.array_equal(first, second))
            self.assertEqual(second.shape[:2], (12, 12))
            capturer.release_video()

    def test_failed_cut_audio_extraction_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(ffmpeg, "_probe", return_value=["1"]), \
                 mock.patch.object(ffmpeg, "_cut_sound", return_value=[]), \
                 mock.patch.object(ffmpeg, "run_ffmpeg") as run:
                self.assertFalse(ffmpeg._restore_cut_audio("silent.mp4", "original.mp4",
                                                            [(0, 0.4), (0.6, 1.0)], [],
                                                            str(Path(folder) / "final.mp4")))
                run.assert_not_called()

    def test_xseg_zero_accepts_single_channel_grayscale_input(self):
        class Session:
            def get_inputs(self):
                return [SimpleNamespace(name="input")]

            def run(self, _outputs, inputs):
                self.asserted_shape = next(iter(inputs.values())).shape
                return [np.full((1, 256, 256, 1), 0.5, dtype=np.float32)]

        mask = Mask_XSegZero()
        mask.sessions = [Session(), Session()]
        result = mask._run_numpy(np.zeros((256, 256), dtype=np.uint8))
        self.assertEqual(result.shape, (256, 256, 1))
        self.assertEqual(mask.sessions[0].asserted_shape, (1, 256, 256, 3))

    def test_uneven_gif_delays_survive_the_engine_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source, silent, output = folder / "source.gif", folder / "silent.mp4", folder / "result.gif"
            frames = [Image.new("RGB", (32, 24), color) for color in ("red", "green", "blue")]
            frames[0].save(source, save_all=True, append_images=frames[1:], duration=[50, 500, 50], loop=0)

            manager = pm.ProcessMgr(None)
            manager.options = SimpleNamespace(swap_mode="all", selected_index=0,
                                              face_distance_threshold=0.5, max_num_reuse_frame=15,
                                              steady_video=False)
            manager.process_frame = lambda frame, chosen=None, **_: frame.copy()
            previous = (g.processing, g.video_encoder, g.video_quality, g.no_face_action, g.draft)
            try:
                g.processing, g.video_encoder, g.video_quality = True, "libx264", 20
                g.no_face_action, g.draft = 0, False
                fps = utilities.detect_fps(str(source))
                manager.run_batch_inmem(str(source), str(silent), 0, 3, fps, 1, skip_audio=True)
                self.assertTrue(ffmpeg.create_gif_from_video(str(silent), str(output), target_fps=fps,
                                                             preserve_timing=True))
            finally:
                g.processing, g.video_encoder, g.video_quality, g.no_face_action, g.draft = previous

            with Image.open(output) as result:
                durations = []
                for index in range(result.n_frames):
                    result.seek(index)
                    durations.append(result.info.get("duration", 0))
            self.assertEqual(durations, [50, 500, 50])


if __name__ == "__main__":
    unittest.main()
