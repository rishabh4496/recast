"""Videos whose frames do not come at an even pace, as phones make them."""
import os
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import roop.frame_times as ft
import roop.globals as g
import roop.ProcessMgr as pm
import roop.util_ffmpeg as ffmpeg
from roop.parts import Parts
from tests.test_parts import numbered, number_of

FRAMES, RATE = 150, 48000
FLASHES = (12, 47, 90, 133)


def run(*args, **more):
    return subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, **more)


def read(path):
    cap, frames, times = cv2.VideoCapture(str(path)), [], []
    while (result := cap.read())[0]:
        frames.append(result[1])
        times.append(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000)
    return frames, np.array(times)


class UnevenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.root = Path(cls.folder.name)
        # 30 pictures per second with a pause, then 20 in the dark, then 30 again, never quite exact
        steps = np.where((np.arange(FRAMES) > 60) & (np.arange(FRAMES) < 110), 1 / 20, 1 / 30)
        steps += np.random.default_rng(0).uniform(-0.004, 0.004, FRAMES)
        steps[30] += 0.4
        cls.times = np.round(np.concatenate([[0], np.cumsum(steps)[:-1]]), 4)
        listing = []
        for number, step in enumerate(steps):
            frame = numbered(number)
            if number in FLASHES:
                frame[80:] = 255
            cv2.imwrite(str(cls.root / f"{number}.png"), frame)
            listing.append(f"file '{number}.png'\noption framerate 10000\nduration {np.append(cls.times, cls.times[-1] + step)[number + 1] - cls.times[number]:.4f}\n")
        (cls.root / "list.txt").write_text("".join(listing))
        samples = np.zeros(int((cls.times[-1] + 0.2) * RATE), np.int16)
        for number in FLASHES:
            start = int(cls.times[number] * RATE)
            samples[start:start + 600] = np.sin(np.arange(600) * 0.4) * 25000
        run("-f", "s16le", "-ar", RATE, "-ac", 1, "-i", "-", cls.root / "beeps.wav", input=samples.tobytes())
        cls.clip = cls.root / "phone.mp4"
        run("-f", "concat", "-safe", 0, "-i", cls.root / "list.txt", "-i", cls.root / "beeps.wav", "-f", "lavfi", "-i", "sine=300:d=6",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-fps_mode", "passthrough", "-enc_time_base", "1/90000", "-c:v", "libx264", "-g", 25,
            "-crf", 12, "-pix_fmt", "yuv420p", "-c:a", "aac", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", cls.clip)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def swap(self, source, stops=(), drop=(), start=0, end=FRAMES, name="result.mp4"):
        folder = Path(tempfile.mkdtemp(dir=self.root))
        silent, final = folder / name, folder / f"final{Path(name).suffix}"
        g.video_encoder, g.video_quality, g.no_face_action = "libx264", 12, 0
        fps = cv2.VideoCapture(str(source)).get(cv2.CAP_PROP_FPS)
        for stop in (*stops, None):
            g.processing = True

            def progress(position, **_):
                if position[0] == stop:
                    g.processing = False
            manager = pm.ProcessMgr(progress)
            manager.options = SimpleNamespace(max_num_reuse_frame=15, steady_video=False)
            manager.process_frame = lambda frame, chosen: None if number_of(frame) in drop else frame.copy()
            manager._unused_models = lambda: set()
            with mock.patch("roop.parts.LENGTH", 40), mock.patch("builtins.print"):
                manager.run_batch_inmem(str(source), str(silent), start, end, fps, 3)
        self.assertTrue(ffmpeg.restore_audio(str(silent), str(source), manager.sound_spans, str(final)))
        return final

    def beeps(self, path):
        sound = np.abs(np.frombuffer(run("-i", path, "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-ac", 1, "-ar", RATE,
                                         "-f", "s16le", "-", capture_output=True).stdout, np.int16).astype(int))
        loud = np.flatnonzero(sound > 6000) / RATE
        return loud[np.diff(loud, prepend=-9) > 0.1]

    def check(self, path, kept, early=0):
        """Every frame is there and shown for its own time, and each flash comes with its beep."""
        frames, times = read(path)
        self.assertEqual([number_of(frame) for frame in frames], kept)
        lengths = np.diff(np.append(self.times, 99))[kept]
        np.testing.assert_allclose(times, np.cumsum([0, *lengths[:-1]]), atol=0.002)
        times += ffmpeg._picture_delay(str(path))       # some files begin a little after 0
        flashes = [time for frame, time in zip(frames, times) if frame[100:].mean() > 200]
        self.assertEqual(len(flashes), len([number for number in FLASHES if number in kept]))
        np.testing.assert_allclose(self.beeps(path), np.array(flashes) - early, atol=0.003)

    def test_sound_and_picture_stay_together(self):
        for name in ("result.mp4", "result.mkv"):
            with self.subTest(name=name):
                result = self.swap(self.clip, name=name)
                self.check(result, list(range(FRAMES)))
                self.assertEqual(ffmpeg._probe(str(result), "stream_tags=language", "a"), ["eng", "fra"])

    def test_after_stops_with_frames_left_out(self):
        drop = (3, 30, 31, 61, 100, 149)
        result = self.swap(self.clip, (25, 70, 71, 130), drop)
        self.check(result, [number for number in range(FRAMES) if number not in drop])
        self.assertEqual(ffmpeg._probe(str(result), "stream_tags=language", "a"), ["eng", "fra"])

    def test_a_trimmed_video(self):
        self.check(self.swap(self.clip, (50,), start=37, end=120), list(range(37, 120)))
        self.check(self.swap(self.clip, start=85), list(range(85, FRAMES)))

    def test_a_picture_that_starts_late(self):
        late = self.root / "late.mp4"
        run("-itsoffset", 0.08, "-i", self.clip, "-i", self.clip, "-map", "0:v", "-map", "1:a:0", "-c", "copy", late)
        self.check(self.swap(late), list(range(FRAMES)), early=0.08)
        self.check(self.swap(late, drop=(5,), start=2), [2, 3, 4, *range(6, FRAMES)], early=0.08)

    def test_jumps_land_on_the_right_frame(self):
        for suffix in ("mp4", "mkv"):
            path = self.root / f"jump.{suffix}"
            run("-i", self.clip, "-map", "0:v", "-c", "copy", path)
            for number in range(0, FRAMES, 3 if suffix == "mp4" else 7):
                capture = cv2.VideoCapture(str(path))
                ft.go_to(capture, number, str(path))
                ok, frame = capture.read()
                self.assertTrue(ok, number)
                self.assertEqual(number_of(frame), number)
                capture.release()

    def test_a_file_that_claims_a_wild_frame_rate(self):
        """As some recorders write it: 10000 frames per second, and far more frames than there are."""
        path = self.root / "wild.mkv"
        run("-f", "concat", "-safe", 0, "-i", self.root / "list.txt", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", path)
        capture = cv2.VideoCapture(str(path))
        self.assertGreater(capture.get(cv2.CAP_PROP_FPS), 1000)
        capture.release()
        sets = 0
        for number in (1, 20, 75, FRAMES - 1):
            capture = mock.Mock(wraps=cv2.VideoCapture(str(path)))
            ft.go_to(capture, number, str(path))
            self.assertEqual(number_of(capture.read()[1]), number)
            sets = max(sets, capture.set.call_count)
            capture.release()
        self.assertLess(sets, 15)

    def test_a_single_odd_pause(self):
        """The file's own frame rate does not give it away."""
        path = self.root / "pause.mp4"
        run("-f", "lavfi", "-i", "testsrc=s=128x128:r=30:d=2", "-vf", "settb=1/30000,setpts='(N+if(eq(N,30),0.6,0))/(30*TB)'", "-fps_mode", "passthrough",
            "-pix_fmt", "yuv420p", "-video_track_timescale", 30000, path)
        self.assertIsNotNone(ft.real_times(path, 60, 30))

    def test_frames_at_the_same_time_stay_in_order(self):
        parts = Parts(self.root, "same")
        for start in (1.0, 1.0):
            parts.state["parts"].append({"frames": 3, "dropped": [], "start": start, "last": start + 0.5, "steps": [2500, 2500]})
        parts.state["frames"] = 6
        self.assertGreater(np.diff(parts._edges(30, 0)[0]).min(), 0)

    def test_an_even_pace_is_left_alone(self):
        for fps in ("30000/1001", "25"):
            for suffix in ("mp4", "mkv"):
                with self.subTest(fps=fps, suffix=suffix):
                    path = self.root / f"even.{suffix}"
                    run("-f", "lavfi", "-i", f"testsrc=s=128x128:r={fps}:d=3", "-pix_fmt", "yuv420p", path)
                    capture = cv2.VideoCapture(str(path))
                    self.assertIsNone(ft.real_times(path, int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), capture.get(cv2.CAP_PROP_FPS)))
                    with mock.patch.object(pm.Parts, "_retime") as retime:
                        g.processing = True
                        self.swap(path, end=60)
                    retime.assert_not_called()

    def test_discarded_packets_are_no_frames(self):
        listing = b"0.066000,___\r\n0.000000,K__\r\n0.033000,_D_\r\nN/A,___\r\n0.034000,___\r\n"
        with mock.patch.object(ft, "_ffprobe", return_value=listing):
            self.assertEqual(ft._frame_times("clip.mkv", 0).tolist(), [0, 0.034, 0.066])

    def test_removed_source_returns_no_frame_times(self):
        missing = self.root / "removed.mp4"
        with mock.patch.object(ft, "key_index", return_value=None):
            self.assertIsNone(ft.real_times(missing, 10, 30))
            self.assertIsNone(ft.player_times(missing, 10, 30))

    def test_replaced_source_with_same_mtime_rebuilds_packet_index(self):
        path = self.root / "replaced-index.mkv"
        stamp = 1_700_000_000_000_000_000
        path.write_bytes(b"first")
        os.utime(path, ns=(stamp, stamp))

        def probe(points):
            packets = [{"pts": str(point), "flags": "K"} for point in points]
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "streams": [{"time_base": "1/30"}], "packets": packets}))

        ft._key_index.cache_clear()
        try:
            with mock.patch.object(ft.subprocess, "run", return_value=probe([0, 1])):
                first = ft.key_index(path)
            path.write_bytes(b"a replacement media file")
            os.utime(path, ns=(stamp, stamp))
            with mock.patch.object(ft.subprocess, "run", return_value=probe([0, 2, 3])):
                second = ft.key_index(path)
            self.assertEqual(first.count, 2)
            self.assertEqual(second.count, 3)
        finally:
            ft._key_index.cache_clear()

    def test_same_size_atomic_replacement_with_same_mtime_rebuilds_packet_index(self):
        path = self.root / "replaced-same-size-index.mkv"
        replacement = self.root / "replacement-index.mkv"
        stamp = 1_700_000_000_000_000_000
        path.write_bytes(b"first")
        os.utime(path, ns=(stamp, stamp))

        def probe(points):
            packets = [{"pts": str(point), "flags": "K"} for point in points]
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "streams": [{"time_base": "1/30"}], "packets": packets}))

        ft._key_index.cache_clear()
        try:
            with mock.patch.object(ft.subprocess, "run", return_value=probe([0, 1])):
                first = ft.key_index(path)
            replacement.write_bytes(b"other")
            os.utime(replacement, ns=(stamp, stamp))
            os.replace(replacement, path)
            with mock.patch.object(ft.subprocess, "run", return_value=probe([0, 2, 3])) as ffprobe:
                second = ft.key_index(path)
                self.assertEqual(ffprobe.call_count, 1)
            self.assertEqual(path.stat().st_size, 5)
            self.assertEqual(first.count, 2)
            self.assertEqual(second.count, 3)
        finally:
            ft._key_index.cache_clear()

    def test_key_index_keeps_display_order_and_is_cached(self):
        indexed = ft.key_index(self.clip)
        self.assertIsNotNone(indexed)
        self.assertEqual(indexed.count, FRAMES)
        self.assertTrue(np.all(np.diff(indexed.pts) >= 0))
        self.assertIs(indexed, ft.key_index(self.clip))
        times, keys = ft.packet_index(self.clip)
        self.assertEqual(len(times), FRAMES)
        np.testing.assert_array_equal(keys, indexed.keys)


if __name__ == "__main__":
    unittest.main()
