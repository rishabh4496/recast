"""Stopping a video and going on with it later."""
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

import roop.globals as g
import roop.ProcessMgr as pm
import roop.util_ffmpeg as ffmpeg
from roop.face_util import Face
from roop.parts import Parts, kept_frames

FRAMES, SIZE = 90, 128


def numbered(number):
    frame = np.full((SIZE, SIZE, 3), 60, np.uint8)
    for bit in range(8):
        frame[:32, bit * 16:bit * 16 + 16] = 255 if number >> bit & 1 else 0
    return frame


def number_of(frame):
    return sum(int(frame[16, bit * 16 + 8].mean() > 127) << bit for bit in range(8))


def read(path):
    cap, frames = cv2.VideoCapture(str(path)), []
    while (result := cap.read())[0]:
        frames.append(result[1])
    return frames


class PartsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = tempfile.TemporaryDirectory()
        cls.clip = cls.make_clip("30000/1001")

    @classmethod
    def make_clip(cls, fps):
        folder = Path(tempfile.mkdtemp(dir=cls.source.name))
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-s", f"{SIZE}x{SIZE}", "-pix_fmt", "bgr24", "-r", str(fps),
                        "-i", "-", "-pix_fmt", "yuv420p", folder / "clip.mp4"], input=b"".join(numbered(i).tobytes() for i in range(FRAMES)), check=True)
        return str(folder / "clip.mp4")

    @classmethod
    def tearDownClass(cls):
        cls.source.cleanup()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = Path(self.dir.name, "clip__temp.mp4")
        patch = mock.patch("roop.parts.LENGTH", 20)
        patch.start()
        self.addCleanup(patch.stop)
        g.video_encoder, g.video_quality, g.no_face_action = "libx264", 12, 0
        self.done = []

    def run_job(self, stop=None, swap=None, crash=None, start=0, end=FRAMES, fps=30000 / 1001):
        """One run, stopped after `stop` written frames. Returns the numbers of the frames that were swapped."""
        g.processing, swapped = True, []

        def progress(position, **_):
            self.done.append(position[0])
            if position[0] == stop:
                g.processing = False
        manager = pm.ProcessMgr(progress)
        manager.options = SimpleNamespace(max_num_reuse_frame=15, steady_video=False)

        def process(frame, chosen):
            number = number_of(frame)
            swapped.append(number)
            if number == crash:
                raise ValueError("boom")
            return swap(number, frame) if swap else frame.copy()
        manager.process_frame = process
        manager._unused_models = lambda: set()      # would load the models to find out
        try:
            manager.run_batch_inmem(self.clip, str(self.out), start, end, fps, 3)
        finally:
            self.manager = manager
        return swapped

    def result(self):
        return [number_of(frame) for frame in read(self.out)]

    def test_a_video_without_a_stop(self):
        self.run_job()
        self.assertEqual(self.result(), list(range(FRAMES)))
        self.assertEqual(kept_frames(self.dir.name, "clip"), FRAMES)

    def test_joined_parts_keep_time(self):
        """A file rounds its length, and sound must stay in step over hundreds of parts."""
        for kind, fps in (("mp4", 24000 / 1001), ("mkv", 24000 / 1001), ("mov", 59.94), ("webm", 25)):
            with self.subTest(kind=kind):
                self.setUp()
                g.video_encoder = "libvpx-vp9" if kind == "webm" else "libx264"
                self.out = self.out.with_suffix(f".{kind}")
                self.clip = self.make_clip(fps)
                self.run_job(33, fps=fps)
                self.run_job(fps=fps)
                self.assertEqual(self.result(), list(range(FRAMES)))
                times = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "frame=pts_time", "-of", "csv=p=0",
                                        str(self.out)], capture_output=True, text=True).stdout.replace(",", " ").split()
                self.assertEqual(len(times), FRAMES)
                for number, time in enumerate(times):
                    self.assertAlmostEqual(float(time) - float(times[0]), number / fps, delta=0.0011)

    def test_every_frame_is_there_once_wherever_it_stops(self):
        for stops in ((1,), (20,), (33, 34, 71), (89,), (90,)):
            with self.subTest(stops=stops):
                self.setUp()
                for stop in stops:
                    self.run_job(stop)
                    self.assertFalse(self.out.exists())
                    self.assertGreaterEqual(kept_frames(self.dir.name, "clip"), stop - 1)
                kept = kept_frames(self.dir.name, "clip")
                self.done = []
                swapped = self.run_job()
                self.assertEqual(self.result(), list(range(FRAMES)))
                self.assertEqual(self.done, list(range(kept + 1, FRAMES + 1)))
                self.assertGreaterEqual(min(swapped, default=FRAMES), kept - 32, "it must not begin again")

    def test_a_crash_keeps_what_was_done(self):
        with self.assertRaises(RuntimeError):
            self.run_job(crash=50)
        self.assertGreaterEqual(kept_frames(self.dir.name, "clip"), 40)
        self.run_job()
        self.assertEqual(self.result(), list(range(FRAMES)))

    def test_a_trimmed_video(self):
        self.run_job(45, start=7, end=80)
        self.run_job(start=7, end=80)
        self.assertEqual(self.result(), list(range(7, 80)))

    def test_dropped_and_repeated_frames(self):
        def swap(number, frame):
            return None if number in (3, 25, 26, 61) else pm.REUSE_LAST if number in (40, 41) else frame.copy()
        self.run_job(41, swap)
        self.run_job(swap=swap)
        self.assertEqual(self.result(), [39 if n in (40, 41) else n for n in range(FRAMES) if n not in (3, 25, 26, 61)])
        self.assertEqual(self.manager.skipped_frame_indices, [3, 25, 26, 61])

    def test_a_file_in_which_jumps_miss(self):
        self.run_job(50)
        frames = pm.ProcessMgr._frames

        def missing(source, start, end, counted_from=None):
            off = 2 if start and counted_from is None else 0
            return frames(source, start + off, end + off if off else end, counted_from)
        with mock.patch.object(pm.ProcessMgr, "_frames", side_effect=missing):
            self.run_job()
        self.assertEqual(self.result(), list(range(FRAMES)))

    def test_a_full_disk_leaves_no_hole(self):
        class Full:
            made = 0

            def __init__(self, path):
                Full.made += 1
                self.number = Full.made

            def write_frame(self, frame):
                pass

            def close(self):
                return self.number == 2     # only the second part fails
        parts = Parts(self.dir.name, "clip", Full)
        with self.assertRaises(RuntimeError):
            for number in range(100):
                parts.add(numbered(number), numbered(number), [])
            parts.close()
        self.assertEqual(kept_frames(self.dir.name, "clip"), 20)

    def test_broken_notes_begin_again(self):
        self.run_job(50)
        Path(self.dir.name, "parts", "clip", "state.json").write_text("{", "utf-8")
        self.assertEqual(kept_frames(self.dir.name, "clip"), 0)
        self.run_job()
        self.assertEqual(self.result(), list(range(FRAMES)))

    def test_finish_removes_segment_directories_and_keeps_state(self):
        parts = Parts(self.dir.name, "clip")
        segment = parts.folder / "seg-00000030"
        segment.mkdir(parents=True)
        (segment / "0.mp4").write_bytes(b"segment")
        parts.finish()
        parts.closer.shutdown(wait=False)
        self.assertFalse(segment.exists())
        self.assertTrue((parts.folder / "state.json").is_file())
        self.assertTrue(parts.done)

    def test_sound_of_another_length(self):
        """The picture must stay whole, and the sound must not go on after it."""
        self.run_job()
        for seconds, dropped in ((1, []), (9, []), (1, [2]), (9, [2])):
            with self.subTest(seconds=seconds, dropped=dropped):
                source, result = str(Path(self.dir.name, "sound.mp4")), str(Path(self.dir.name, "result.mp4"))
                subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", self.clip, "-f", "lavfi", "-i", f"sine=440:d={seconds}",
                                "-c:v", "copy", "-c:a", "aac", source], check=True)
                self.assertTrue(ffmpeg.restore_audio(str(self.out), source, [(0, 2 / 30), (3 / 30, 3.003)] if dropped else [(0, 3.003)], result))
                self.assertEqual(len(read(result)), FRAMES)
                length = float(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=duration",
                                               "-of", "csv=p=0", result], capture_output=True, text=True).stdout)
                self.assertAlmostEqual(length, min(seconds, 3), delta=0.05)

    def test_sound_leaves_out_exactly_the_skipped_frames(self):
        """Also hundreds of separate ones, which are too many for a filter of ffmpeg."""
        fps, frames, rate = 24000 / 1001, 900, 48000
        samples = np.arange(round(frames / fps * rate), dtype=np.int64).astype(np.int16)
        source, cut = str(Path(self.dir.name, "sound.wav")), Path(self.dir.name, "cut.pcm")
        with wave.open(source, "wb") as file:
            file.setparams((1, 2, rate, 0, "NONE", ""))
            file.writeframes(samples.tobytes())
        skipped = list(range(1, 700, 3))
        spans, first = [], 0
        for number in [*skipped, frames]:
            spans.append((first / fps, number / fps))
            first = number + 1
        with cut.open("wb") as file:
            self.assertIn("48000", ffmpeg._cut_sound(source, 0, spans, file))
        edges = [round(number / fps * rate) for number in range(frames + 1)]
        expected = np.concatenate([samples[edges[n]:edges[n + 1]] for n in range(frames) if n not in set(skipped)])
        np.testing.assert_array_equal(np.frombuffer(cut.read_bytes(), np.int16), expected)

    def test_people_keep_their_faces(self):
        """Somebody left before the stop, so the one who stayed is alone on the left now."""
        def person(vector):
            identity, track = np.float32(vector), type("Track", (), {})()
            track.identity, track.choice = identity, None
            return track, Face(bbox=np.float32([0, 0, 9, 9]), embedding=identity)
        manager = pm.ProcessMgr(None)
        manager.input_face_datas = [None] * 3
        manager.options = SimpleNamespace(swap_mode="all_input", selected_index=0)
        manager.met_before = [{"identity": np.float32([0, 1, 0]), "choice": 1, "first": True}, {"identity": np.float32([0, 0, 1]), "choice": 2, "first": False}]
        stranger, known = person([1, 0, 0]), person([0.1, 1, 0])
        tracker = SimpleNamespace(tracks=[stranger[0], known[0]])
        manager._choose_tracked([stranger, known], tracker)
        self.assertEqual((stranger[0].choice, known[0].choice), (0, 1))
        manager.options.swap_mode = "first"
        manager._choose_tracked([stranger, known], tracker)
        self.assertIs(manager.first_track, known[0])


if __name__ == "__main__":
    unittest.main()
