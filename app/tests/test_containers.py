"""Container and timing checks for videos made from finished parts."""
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import roop.globals as g
import roop.ProcessMgr as pm
import roop.util_ffmpeg as ffmpeg
from server.options import CODECS


WIDTH = HEIGHT = 256
FPS = 30000 / 1001
FRAME_COUNT = 48


def numbered(number, pulse_frames=()):
    frame = np.full((HEIGHT, WIDTH, 3), 60, np.uint8)
    for bit in range(8):
        frame[:128, bit * 32:(bit + 1) * 32] = 235 if number >> bit & 1 else 16
    if number in pulse_frames:
        frame[128:, :] = 255
    return frame


def number_of(frame):
    return sum(int(frame[48, bit * 32 + 16].mean() > 127) << bit for bit in range(8))


def run(args, data=None):
    result = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                            input=data, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace"))


def read_numbers(path):
    capture, numbers = cv2.VideoCapture(str(path)), []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        numbers.append(number_of(frame))
    capture.release()
    return numbers


class ContainersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.source = cls.root / "numbered.mp4"
        raw = b"".join(numbered(number).tobytes() for number in range(FRAME_COUNT))
        run(["-f", "rawvideo", "-pixel_format", "bgr24", "-video_size", f"{WIDTH}x{HEIGHT}",
             "-framerate", str(FPS), "-i", "-", "-c:v", "libx264", "-g", "48", "-bf", "3",
             "-pix_fmt", "yuv420p", cls.source], raw)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.length = mock.patch("roop.parts.LENGTH", 8)
        self.length.start()
        self.addCleanup(self.length.stop)
        self.old_encoder = g.video_encoder
        self.old_quality = g.video_quality
        self.addCleanup(setattr, g, "video_encoder", self.old_encoder)
        self.addCleanup(setattr, g, "video_quality", self.old_quality)

    def run_job(self, output, encoder, stop=None, source=None, frame_count=FRAME_COUNT, fps=FPS, drop=(), start=0, end=None):
        g.video_encoder, g.video_quality, g.processing = encoder, 18, True

        def progress(position, **_):
            if position[0] == stop:
                g.processing = False

        manager = pm.ProcessMgr(progress)
        manager.options = SimpleNamespace(max_num_reuse_frame=15, steady_video=False)
        manager.process_frame = lambda frame, chosen=None: None if number_of(frame) in drop else frame.copy()
        manager._unused_models = lambda: set()
        with mock.patch("builtins.print"):
            manager.run_batch_inmem(str(source or self.source), str(output), start,
                                    start + frame_count if end is None else end, fps, 2)
        self.spans = manager.sound_spans
        return manager

    def assert_beeps(self, path, expected_frames, fps):
        decoded = []
        cap = cv2.VideoCapture(str(path))
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            decoded.append(frame[160:, :, :].mean() > 220)
        cap.release()
        white = [index for index, is_white in enumerate(decoded) if is_white]
        self.assertEqual(white, list(expected_frames))
        pcm = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path),
                              "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        audio = np.frombuffer(pcm, np.float32)
        rms = np.sqrt(np.mean(audio[:len(audio) // 480 * 480].reshape(-1, 480) ** 2, axis=1))
        times = np.arange(len(rms)) * 0.01
        for number in expected_frames:
            target = number / fps
            window = np.where((times >= target - 0.08) & (times <= target + 0.12) & (rms > 0.08))[0]
            self.assertTrue(len(window), f"no beep near frame {number}")
            self.assertLessEqual(abs(window[0] * 0.01 - target), 0.04)

    def assert_timing(self, path, count, fps):
        times = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, check=True).stdout.replace(",", " ").split()
        self.assertEqual(len(times), count)
        start = float(times[0])
        for number, time in enumerate(times):
            self.assertAlmostEqual(float(time) - start, number / fps, delta=0.0011)

    def test_allowed_container_and_encoder_pairs_join_in_order(self):
        expected = list(range(FRAME_COUNT))
        pairs = [(container, codec) for container, codecs in CODECS.items() for codec in codecs]
        for container, encoder in pairs:
            with self.subTest(container=container, encoder=encoder):
                output_dir = self.root / f"{container}-{encoder}"
                output_dir.mkdir()
                output = output_dir / f"result.{container}"
                # NVENC stays in one short part; the software encoders also test concat joins.
                if encoder.endswith("_nvenc"):
                    with mock.patch("roop.parts.LENGTH", FRAME_COUNT + 1):
                        self.run_job(output, encoder)
                else:
                    self.run_job(output, encoder)
                self.assertEqual(read_numbers(output), expected)
                self.assert_timing(output, FRAME_COUNT, FPS)

    def test_trimmed_video_keeps_its_frames_in_every_codec(self):
        first, end = 7, 35
        expected = list(range(first, end))
        pairs = [(container, codec) for container, codecs in CODECS.items() for codec in codecs]
        for container, encoder in pairs:
            with self.subTest(container=container, encoder=encoder):
                output_dir = self.root / f"trim-{container}-{encoder}"
                output_dir.mkdir()
                output = output_dir / f"result.{container}"
                with mock.patch("roop.parts.LENGTH", end - first + 1):
                    self.run_job(output, encoder, start=first, end=end)
                self.assertEqual(read_numbers(output), expected)
                self.assert_timing(output, len(expected), FPS)

    def test_common_input_rates_keep_their_frame_times(self):
        raw = b"".join(numbered(number).tobytes() for number in range(FRAME_COUNT))
        for fps in (24000 / 1001, 50, 60000 / 1001):
            with self.subTest(fps=fps):
                source = self.root / f"rate-{fps}.mp4"
                run(["-f", "rawvideo", "-pixel_format", "bgr24", "-video_size", f"{WIDTH}x{HEIGHT}",
                     "-framerate", str(fps), "-i", "-", "-c:v", "libx264", "-g", "48", "-bf", "3",
                     "-pix_fmt", "yuv420p", source], raw)
                output_dir = self.root / f"rate-output-{fps}"
                output_dir.mkdir()
                output = output_dir / "result.mp4"
                self.run_job(output, "libx264", source=source, fps=fps)
                self.assertEqual(read_numbers(output), list(range(FRAME_COUNT)))
                self.assert_timing(output, FRAME_COUNT, fps)

    def test_two_stops_keep_all_frames_and_sound_markers_in_step(self):
        output_dir = self.root / "stopped-twice"
        output_dir.mkdir()
        output = output_dir / "result.mp4"
        pulse_frames = (2, 22, 44)
        picture = b"".join(numbered(number, pulse_frames).tobytes() for number in range(FRAME_COUNT))
        rate = 48000
        samples = np.zeros(round(FRAME_COUNT / FPS * rate), np.int16)
        for number in pulse_frames:
            start = round(number / FPS * rate)
            end = min(len(samples), start + round(0.07 * rate))
            samples[start:end] = (np.sin(2 * np.pi * 1000 * np.arange(start, end) / rate) * 22000).astype(np.int16)
        wav = self.root / "beeps.wav"
        with wave.open(str(wav), "wb") as sound:
            sound.setnchannels(1)
            sound.setsampwidth(2)
            sound.setframerate(rate)
            sound.writeframes(samples.tobytes())
        source = self.root / "beeps.mp4"
        run(["-f", "rawvideo", "-pixel_format", "bgr24", "-video_size", f"{WIDTH}x{HEIGHT}",
             "-framerate", str(FPS), "-i", "-", "-i", wav, "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "libx264", "-g", "48", "-bf", "3", "-pix_fmt", "yuv420p", "-c:a", "aac", source], picture)
        self.run_job(output, "libx264", stop=13, source=source)
        self.run_job(output, "libx264", stop=29, source=source)
        self.run_job(output, "libx264", source=source)
        self.assertEqual(read_numbers(output), list(range(FRAME_COUNT)))
        self.assert_timing(output, FRAME_COUNT, FPS)
        final = self.root / "beeps-final.mp4"
        self.assertTrue(ffmpeg.restore_audio(str(output), str(source), self.spans, str(final)))
        self.assert_beeps(final, pulse_frames, FPS)

        skipped = (3, 23, 45)
        skip_dir = self.root / "skipped-after-stop"
        skip_dir.mkdir()
        skip_video = skip_dir / "beeps.mp4"
        self.run_job(skip_video, "libx264", stop=13, source=source, drop=skipped)
        self.run_job(skip_video, "libx264", source=source, drop=skipped)
        kept_markers = tuple(frame - sum(number < frame for number in skipped) for frame in pulse_frames)
        self.assertEqual(read_numbers(skip_video), [number for number in range(FRAME_COUNT) if number not in skipped])
        skip_final = self.root / "beeps-skipped-final.mp4"
        self.assertTrue(ffmpeg.restore_audio(str(skip_video), str(source), self.spans, str(skip_final)))
        self.assert_beeps(skip_final, kept_markers, FPS)

        trim_dir = self.root / "trimmed"
        trim_dir.mkdir()
        trimmed = trim_dir / "beeps.mp4"
        self.run_job(trimmed, "libx264", source=source, start=7, end=43)
        self.assertEqual(read_numbers(trimmed), list(range(7, 43)))
        self.assert_timing(trimmed, 36, FPS)
        trim_final = self.root / "beeps-trimmed-final.mp4"
        self.assertTrue(ffmpeg.restore_audio(str(trimmed), str(source), self.spans, str(trim_final)))
        self.assert_beeps(trim_final, (15,), FPS)


if __name__ == "__main__":
    unittest.main()
