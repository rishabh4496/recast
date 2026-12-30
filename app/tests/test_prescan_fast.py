"""Coverage for the fast Stage 1 scanner and its small-frame reader."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / "tests"))

import roop.globals  # noqa: E402
from roop import frame_times, prescan, scan_source, shots  # noqa: E402
from video_fixtures import make_cfr_h264  # noqa: E402


class FixedCuts:
    def __init__(self, starts=()):
        self._starts = list(starts)
        self.count = 0
        self.known = 0

    def add(self, _thumb):
        self.count += 1
        self.known = self.count

    def finish(self):
        self.known = self.count

    def starts(self):
        return list(self._starts)


class PrescanFastTest(unittest.TestCase):
    def _scan(self, hits, cuts=(), fps=24):
        frames = []
        for hit in hits:
            frame = np.zeros((54, 96, 3), np.uint8)
            frame[0, 0, 0] = int(hit)
            frames.append(frame)
        seen = {}
        result = prescan.scan(
            iter(frames), lambda frame: bool(frame[0, 0, 0]), len(frames), fps,
            cuts=FixedCuts(cuts),
        )
        mask, shot_starts = result
        stride = prescan.stride_of(fps)
        due, count = 0, 0
        for number, hit in enumerate(hits):
            if number >= due:
                seen[number] = bool(hit)
                due = number + (stride if hit else min(stride, prescan.EMPTY_STRIDE))
            count = number + 1
        if count and count - 1 not in seen:
            seen[count - 1] = bool(hits[-1])
        np.testing.assert_array_equal(mask, prescan.active_mask(seen, shot_starts, len(hits)))
        return mask, seen

    def test_incremental_mask_matches_reference_edge_cases(self):
        cases = [
            ([False] * 160, ()),
            ([True] * 160, ()),
            ([False] * 18 + [True] * 3 + [False] * 24, ()),
            ([False] * 23 + [True] + [False] * 29 + [True] + [False] * 23, ()),
            ([False] * 40 + [True] * 3 + [False] * 40 + [True] + [False] * 40, (39, 44, 84)),
            ([False] * 12 + [True] + [False] * 4 + [True] + [False] * 12, (13,)),
        ]
        for hits, cuts in cases:
            with self.subTest(length=len(hits), cuts=cuts):
                self._scan(hits, cuts=cuts)

    def test_callbacks_are_throttled_and_final_callback_is_full_mask(self):
        count = 1400
        frame = np.zeros((54, 96, 3), np.uint8)
        callbacks = []
        result = prescan.scan(
            (frame for _ in range(count)), lambda _frame: False, count, 24,
            cuts=FixedCuts(), decided=lambda mask: callbacks.append(mask.copy()),
        )
        final, _ = result
        self.assertLessEqual(len(callbacks), 8)
        np.testing.assert_array_equal(callbacks[-1], final)

    def test_every_published_prefix_matches_the_final_reference(self):
        random = np.random.default_rng(41)
        count = 1800
        hits = random.random(count) < 0.045
        hits[350:390] = True
        hits[1000:1003] = True
        frames = []
        for hit in hits:
            frame = np.zeros((54, 96, 3), np.uint8)
            frame[0, 0, 0] = int(hit)
            frames.append(frame)
        callbacks = []
        mask, cut_starts = prescan.scan(
            iter(frames), lambda frame: bool(frame[0, 0, 0]), count, 24,
            cuts=FixedCuts((137, 422, 891, 1300)),
            decided=lambda part: callbacks.append(part.copy()),
        )
        expected_seen = {}
        due = 0
        stride = prescan.stride_of(24)
        for number, hit in enumerate(hits):
            if number >= due:
                expected_seen[number] = bool(hit)
                due = number + (stride if hit else min(stride, prescan.EMPTY_STRIDE))
        if count - 1 not in expected_seen:
            expected_seen[count - 1] = bool(hits[-1])
        np.testing.assert_array_equal(mask, prescan.active_mask(expected_seen, cut_starts, count))
        self.assertGreater(len(callbacks), 1)
        for prefix in callbacks:
            np.testing.assert_array_equal(prefix, mask[:len(prefix)])

    def test_scan_result_json_roundtrip(self):
        original = prescan.ScanResult(
            mask=np.asarray([False, True, True, False, True], dtype=bool),
            cuts=[2, 4], seen={0: False, 3: True, 4: True},
        )
        restored = prescan.ScanResult.from_json(original.to_json())
        np.testing.assert_array_equal(restored.mask, original.mask)
        self.assertEqual(restored.cuts, original.cuts)
        self.assertEqual(restored.seen, original.seen)

    def test_100k_sparse_scan_stays_under_ten_seconds(self):
        count = 100_000
        frame = np.zeros((54, 96, 3), np.uint8)
        published = []
        start = time.perf_counter()
        mask, _ = prescan.scan(
            (frame for _ in range(count)), lambda _frame: False, count, 24,
            cuts=FixedCuts(), decided=lambda prefix: published.append(len(prefix)),
        )
        elapsed = time.perf_counter() - start
        self.assertEqual(mask.size, count)
        self.assertFalse(mask.any())
        self.assertGreater(len(published), 100)
        self.assertLess(elapsed, 10.0, f"100k-frame synthetic scan took {elapsed:.2f}s")

    def test_incremental_decided_matches_final_across_pad_and_cross_shot_gaps(self):
        # Exact regression cases for PAD reach into context window, cross-shot SHORT_GAP, and count > total.
        cases = [
            (280, 8, [], lambda n: n in (250, 266)),
            (200, 12, [109, 159, 173], lambda n: n in (161, 162, 163)),
            (50, 10, [25], lambda n: n in (5, 35)),
        ]
        for count, fps, cut_list, detector in cases:
            with self.subTest(count=count, fps=fps, cuts=cut_list):
                prefixes = []
                frame_ids = [np.full((4, 4, 3), i % 251, np.uint8) for i in range(count)]
                idx = [-1]

                def feed():
                    for i, pic in enumerate(frame_ids):
                        idx[0] = i
                        yield pic

                total_hint = 10 if count == 50 else count  # exercise count > total capacity growth
                final, _ = prescan.scan(
                    feed(), lambda _pic: detector(idx[0]), total_hint, fps,
                    cuts=FixedCuts(cut_list), decided=lambda p: prefixes.append(p.copy()),
                )
                self.assertTrue(prefixes)
                for prefix in prefixes:
                    np.testing.assert_array_equal(prefix, final[:len(prefix)])

    def test_scan_video_returns_scan_result_and_seen_samples(self):
        frame = np.zeros((54, 96, 3), np.uint8)
        frames = [frame.copy() for _ in range(8)]
        with mock.patch.object(scan_source, "small_frames", return_value=iter(frames)):
            result = prescan.scan_video(
                "unused.mp4", 20, 28, 24, lambda _frame: False,
                cuts=FixedCuts(),
            )
        self.assertIsInstance(result, prescan.ScanResult)
        self.assertEqual(len(result.mask), 8)
        self.assertEqual(result.seen, {0: False, 3: False, 6: False, 7: False})

    def test_scan_video_closes_source_on_cancellation(self):
        closed = []

        def source():
            try:
                yield np.zeros((54, 96, 3), np.uint8)
                yield np.zeros((54, 96, 3), np.uint8)
            finally:
                closed.append(True)

        with mock.patch.object(scan_source, "small_frames", return_value=source()):
            result = prescan.scan_video(
                "unused.mp4", 0, 2, 24, lambda _frame: False,
                stopped=lambda: True, cuts=FixedCuts(),
            )
        self.assertIsNone(result)
        self.assertEqual(closed, [True])


class SmallFramesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "fixture.mp4"
        make_cfr_h264(self.path, frames=90, fps=30, size="640x360", audio=False)

    def tearDown(self):
        self.temp.cleanup()

    def test_trim_count_and_even_scaled_dimensions(self):
        frames = list(scan_source.small_frames(self.path, 7, 43, long_side=160, hw="cpu"))
        full = list(scan_source.small_frames(self.path, 0, 43, long_side=160, hw="cpu"))
        self.assertEqual(len(frames), 36)
        self.assertEqual(frames[0].shape, (90, 160, 3))
        self.assertTrue(all(frame.dtype == np.uint8 for frame in frames))
        for actual, expected in zip(frames, full[7:]):
            np.testing.assert_array_equal(actual, expected)

    def test_no_upscaling_when_source_is_smaller(self):
        small = Path(self.temp.name) / "small.mp4"
        make_cfr_h264(small, frames=12, fps=24, size="160x90", audio=False)
        frames = list(scan_source.small_frames(small, 0, 12, long_side=960, hw="cpu"))
        self.assertEqual(len(frames), 12)
        self.assertEqual(frames[0].shape, (90, 160, 3))

    def test_early_break_terminates_and_reaps_ffmpeg(self):
        real_popen = scan_source.subprocess.Popen
        children = []

        def capture_child(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        with mock.patch.object(scan_source.subprocess, "Popen", side_effect=capture_child):
            frames = scan_source.small_frames(self.path, 0, 90, long_side=160, hw="cpu")
            next(frames)
            frames.close()
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll())

    def test_ffmpeg_open_failure_falls_back_to_opencv(self):
        with mock.patch.object(scan_source.subprocess, "Popen", side_effect=OSError("no ffmpeg")):
            with mock.patch.object(frame_times, "go_to", wraps=frame_times.go_to) as seek:
                frames = list(scan_source.small_frames(self.path, 11, 31, long_side=160, hw="cpu"))
        self.assertEqual(len(frames), 20)
        self.assertEqual(frames[0].shape, (90, 160, 3))
        seek.assert_called_once()

    def test_short_ffmpeg_pipe_continues_from_the_next_opencv_frame(self):
        import io

        class PartialProcess:
            def __init__(self):
                self.stdout = io.BytesIO(bytes(160 * 90 * 3 * 3))
                self.stderr = None

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

            def terminate(self):
                pass

            def kill(self):
                pass

        with mock.patch.object(scan_source.subprocess, "Popen", return_value=PartialProcess()), \
                mock.patch.object(frame_times, "real_times", return_value=None):
            with mock.patch.object(frame_times, "go_to", wraps=frame_times.go_to) as seek:
                frames = list(scan_source.small_frames(self.path, 11, 31, long_side=160, hw="cpu"))
        self.assertEqual(len(frames), 20)
        self.assertTrue(all(frame.shape == (90, 160, 3) for frame in frames))
        self.assertEqual(seek.call_args.args[1], 14)

    def test_seek_seconds_uses_relative_vfr_offset(self):
        times = np.array([1.5, 1.54, 1.58, 1.9], dtype=np.float64)
        with mock.patch.object(frame_times, "real_times", return_value=times):
            self.assertAlmostEqual(scan_source._seek_seconds(self.path, 3), 0.4, places=6)


class ShotSessionTest(unittest.TestCase):
    def tearDown(self):
        shots.release()

    def test_cuts_uses_shared_session_factory_and_force_cpu(self):
        class Model:
            def get_inputs(self):
                return [SimpleNamespace(name="input")]

            def run(self, _outputs, _feed):
                return [np.zeros((1, shots.WINDOW, 1), dtype=np.float32)]

        prior_cfg = getattr(roop.globals, "CFG", None)
        roop.globals.CFG = SimpleNamespace(force_cpu=True)
        try:
            with tempfile.TemporaryDirectory() as folder:
                model_path = Path(folder) / "transnetv2.onnx"
                model_path.write_bytes(b"mock model")
                factory = mock.Mock(return_value=Model())
                with mock.patch.object(shots, "resolve_relative_path", return_value=folder), \
                        mock.patch.object(shots, "conditional_download"), \
                        mock.patch.object(shots.hashlib, "sha256") as digest, \
                        mock.patch("roop.utilities.create_inference_session", factory):
                    digest.return_value.hexdigest.return_value = shots.SHA256
                    cuts = shots.Cuts()
                    thumb = np.zeros((shots.SIZE[1], shots.SIZE[0], 3), dtype=np.uint8)
                    for _ in range(shots.WINDOW):
                        cuts.add(thumb)
                    cuts.finish()
                factory.assert_called_once_with(
                    str(model_path), None, ["CPUExecutionProvider"]
                )
        finally:
            roop.globals.CFG = prior_cfg

    def test_missing_model_degrades_to_single_shot(self):
        with tempfile.TemporaryDirectory() as folder:
            cuts = shots.Cuts()
            thumb = np.zeros((shots.SIZE[1], shots.SIZE[0], 3), dtype=np.uint8)
            with mock.patch.object(shots, "resolve_relative_path", return_value=folder), \
                    mock.patch.object(shots, "conditional_download", side_effect=RuntimeError("offline")):
                for _ in range(shots.WINDOW):
                    cuts.add(thumb)
                cuts.finish()
            self.assertEqual(cuts.starts(), [])


if __name__ == "__main__":
    unittest.main()
