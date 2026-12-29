"""Focused tests for B5: frame cache/single-flight, decoder lifecycle, near-keyframe parity, and single-pass packet scan."""
import gc
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

from roop import colour, frame_times as ft
from server import hdr, media


def _reference_frame(path: Path, index: int) -> np.ndarray:
    capture = colour.Video(str(path), media.DECODE_THREADS)
    try:
        ft.go_to(capture, index, str(path))
        ok, frame = capture.read()
        assert ok and frame is not None
        return frame
    finally:
        capture.release()


def _sequential_reference_frames(path: Path) -> list[np.ndarray]:
    capture = colour.Video(str(path), media.DECODE_THREADS)
    frames = []
    try:
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            frames.append(frame)
    finally:
        capture.release()
    return frames


def _safe_seek_pts(pts: np.ndarray, kfs: np.ndarray, index: int, fps: float) -> float:
    kf = media._keyframe_at_or_before(kfs, index)
    kf_pts = max(0.0, float(pts[kf] - pts[0])) if kf is not None else 0.0
    seek_pts = max(0.0, float(pts[index] - pts[0]))
    if fps > 0 and kf is not None and index > kf:
        guard = 0.5 / fps
        step = float(pts[index] - pts[index - 1])
        if step > 0:
            guard = min(guard, 0.5 * step)
        seek_pts = max(kf_pts, seek_pts - guard)
    return seek_pts


class MediaB5Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hdr.start()     # an earlier test's app shutdown leaves the converter stopped, and every open_target would be refused
        cls.dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.dir.name)
        cls.has_ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
        if cls.has_ffmpeg:
            cls.cfr_bf = cls.root / "cfr_bf.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=4",
                    "-c:v", "libx264", "-preset", "veryfast", "-bf", "3", "-g", "30",
                    "-colorspace", "bt709", "-pix_fmt", "yuv420p", "-an", str(cls.cfr_bf),
                ],
                check=True,
            )
            cls.cfr_2997 = cls.root / "cfr_2997.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30000/1001:d=3",
                    "-c:v", "libx264", "-preset", "veryfast", "-bf", "2", "-g", "25",
                    "-pix_fmt", "yuv420p", "-an", str(cls.cfr_2997),
                ],
                check=True,
            )
            cls.late_start = cls.root / "late_start.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-itsoffset", "0.08", "-i", str(cls.cfr_bf),
                    "-c", "copy", str(cls.late_start),
                ],
                check=True,
            )

    @classmethod
    def tearDownClass(cls):
        media.release_all()
        cls.dir.cleanup()

    def tearDown(self):
        media.release_all()
        media._drain_pending_releases()

    def test_packet_index_and_player_times_single_ffprobe(self):
        listing = b"0.066000,___\r\n0.000000,K__\r\n0.033000,_D_\r\n0.120000,K__\r\n0.034000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=listing) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=456)
            times, kfs = ft._packet_index("mock2.mkv", 456)
            self.assertEqual(times.tolist(), [0.0, 0.034, 0.066, 0.120])
            self.assertEqual(kfs.tolist(), [0, 3])
            self.assertEqual(ft._frame_times("mock2.mkv", 456).tolist(), [0.0, 0.034, 0.066, 0.120])
            self.assertEqual(probe.call_count, 1)

    def test_player_times_reuses_first_packet_without_second_ffprobe(self):
        # Even CFR video starting at 0 -> None, only 1 ffprobe call.
        even_zero = b"0.000000,K__\r\n0.040000,___\r\n0.080000,___\r\n0.120000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=even_zero) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=1)
            self.assertIsNone(ft.player_times("even0.mp4", 4, 25.0))
            self.assertEqual(probe.call_count, 1)

        # Even CFR video starting late (> 0.005 s) -> shifted times, still only 1 ffprobe call.
        even_late = b"0.080000,K__\r\n0.120000,___\r\n0.160000,___\r\n0.200000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=even_late) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=2)
            result = ft.player_times("late.mp4", 4, 25.0)
            self.assertEqual(result, [0.08, 0.12, 0.16, 0.2])
            self.assertEqual(probe.call_count, 1)

    def test_player_times_preserves_first_packet_in_file_order(self):
        # First packet in file order is later than subsequent packet (matches old `-read_intervals %+#1` behavior).
        out_of_order = b"0.080000,___\r\n0.000000,K__\r\n0.040000,___\r\n0.120000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=out_of_order) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=10)
            # Sorted times are [0.0, 0.04, 0.08, 0.12] -> real_times is None, start comes from line 0 (0.08).
            self.assertEqual(ft.player_times("ooo.mp4", 4, 25.0), [0.08, 0.12, 0.16, 0.2])
            self.assertEqual(probe.call_count, 1)

        # First packet discarded (`D`) is still inspected for start time, matching old `-read_intervals %+#1`.
        discarded_first = b"0.080000,_D_\r\n0.000000,K__\r\n0.040000,___\r\n0.080000,___\r\n0.120000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=discarded_first) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=11)
            self.assertEqual(ft.player_times("disc.mp4", 4, 25.0), [0.08, 0.12, 0.16, 0.2])
            self.assertEqual(probe.call_count, 1)

        # First packet N/A -> treated as 0.0 (same as old ValueError -> 0), even if later packets start at 0.08.
        na_first = b"N/A,K__\r\n0.080000,___\r\n0.120000,___\r\n0.160000,___\r\n0.200000,___\r\n"
        ft._packet_index.cache_clear()
        with mock.patch.object(ft, "_ffprobe", return_value=na_first) as probe, mock.patch("os.stat") as st:
            st.return_value = mock.Mock(st_mtime_ns=12)
            self.assertIsNone(ft.player_times("na.mp4", 4, 25.0))
            self.assertEqual(probe.call_count, 1)

    def test_single_flight_coalesces_concurrent_requests_and_isolates_copies(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        target = media.open_target("t1", "cfr_bf.mp4", self.cfr_bf)
        media.release_all()  # force cold miss for frame 12

        calls = 0
        calls_lock = threading.Lock()
        owner_entered = threading.Event()
        release_owner = threading.Event()
        waiters_lock = threading.Lock()
        waiters = 0
        all_waiting = threading.Event()
        real_decode = media._decode_video_frame
        real_inflight = media._Inflight

        class TrackedEvent:
            def __init__(self):
                self._inner = threading.Event()

            def set(self):
                self._inner.set()

            def wait(self, timeout=None):
                nonlocal waiters
                with waiters_lock:
                    waiters += 1
                    if waiters == 3:
                        all_waiting.set()
                return self._inner.wait(timeout)

        class TrackedInflight(real_inflight):
            def __init__(self):
                super().__init__()
                self.event = TrackedEvent()

        def blocked_decode(tgt, path_str, file_key, index):
            nonlocal calls
            with calls_lock:
                calls += 1
            owner_entered.set()
            self.assertTrue(release_owner.wait(timeout=5))
            return real_decode(tgt, path_str, file_key, index)

        results = [None] * 4
        errors = []

        def owner_worker():
            try:
                results[0] = target.frame(12)
            except Exception as exc:
                errors.append(exc)

        def follower_worker(slot):
            try:
                self.assertTrue(owner_entered.wait(timeout=5))
                results[slot] = target.frame(12)
            except Exception as exc:
                errors.append(exc)

        with (
            mock.patch.object(media, "_Inflight", TrackedInflight),
            mock.patch.object(media, "_decode_video_frame", side_effect=blocked_decode),
        ):
            threads = [threading.Thread(target=owner_worker)] + [
                threading.Thread(target=follower_worker, args=(i,)) for i in range(1, 4)
            ]
            for t in threads:
                t.start()
            self.assertTrue(owner_entered.wait(timeout=5))
            self.assertTrue(all_waiting.wait(timeout=5))
            release_owner.set()
            for t in threads:
                t.join(timeout=5)
                self.assertFalse(t.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(calls, 1)
        with media._frame_lock:
            self.assertEqual(media._inflight, {})
        ref = _reference_frame(self.cfr_bf, 12)
        for img in results:
            self.assertTrue(img.flags.writeable)
            np.testing.assert_array_equal(img, ref)

        # Mutating one caller's frame must not affect the cached copy or other callers.
        results[0][:] = 0
        np.testing.assert_array_equal(results[1], ref)
        np.testing.assert_array_equal(target.frame(12), ref)
        target.close()

    def test_single_flight_owner_error_propagates_and_cleans_up(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        target = media.open_target("t_err", "cfr_bf.mp4", self.cfr_bf)
        media.release_all()

        owner_entered = threading.Event()
        release_owner = threading.Event()
        waiters_lock = threading.Lock()
        waiters = 0
        all_waiting = threading.Event()
        created_slots = []
        real_inflight = media._Inflight

        class TrackedEvent:
            def __init__(self):
                self._inner = threading.Event()

            def set(self):
                self._inner.set()

            def wait(self, timeout=None):
                nonlocal waiters
                with waiters_lock:
                    waiters += 1
                    if waiters == 3:
                        all_waiting.set()
                return self._inner.wait(timeout)

        class TrackedInflight(real_inflight):
            def __init__(self):
                super().__init__()
                self.event = TrackedEvent()
                created_slots.append(self)

        def failing_decode(tgt, path_str, file_key, index):
            owner_entered.set()
            release_owner.wait(timeout=5)
            raise RuntimeError("boom decode failure")

        errors = [None] * 4

        def owner_worker():
            try:
                target.frame(12)
            except Exception as exc:
                errors[0] = exc

        def follower_worker(slot):
            try:
                owner_entered.wait(timeout=5)
                target.frame(12)
            except Exception as exc:
                errors[slot] = exc

        with (
            mock.patch.object(media, "_Inflight", TrackedInflight),
            mock.patch.object(media, "_decode_video_frame", side_effect=failing_decode),
        ):
            threads = [threading.Thread(target=owner_worker)] + [
                threading.Thread(target=follower_worker, args=(i,)) for i in range(1, 4)
            ]
            for t in threads:
                t.start()
            self.assertTrue(owner_entered.wait(timeout=5))
            self.assertTrue(all_waiting.wait(timeout=5))
            release_owner.set()
            for t in threads:
                t.join(timeout=5)
                self.assertFalse(t.is_alive())

        self.assertIsInstance(errors[0], RuntimeError)
        self.assertEqual(str(errors[0]), "boom decode failure")
        for idx in range(1, 4):
            self.assertIsInstance(errors[idx], media.MediaError)
            self.assertEqual(str(errors[idx]), "boom decode failure")
        self.assertEqual(len(created_slots), 1)
        # Ensure no exception/traceback object is stored on the slot.
        self.assertIsInstance(created_slots[0].error, str)
        self.assertNotIsInstance(created_slots[0].error, BaseException)
        with media._frame_lock:
            self.assertEqual(media._inflight, {})

        # Subsequent read retries cleanly and succeeds.
        np.testing.assert_array_equal(target.frame(12), _reference_frame(self.cfr_bf, 12))
        target.close()

    def test_near_keyframe_and_forward_grab_are_pixel_identical(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        real_fast = media._decode_near_keyframe_ffmpeg
        for clip, expect_fast_path in (
            (self.cfr_bf, True),
            (self.cfr_2997, True),
            (self.late_start, False),  # excluded because target.times is set on late-start clips
        ):
            with self.subTest(clip=clip.name):
                target = media.open_target("id", clip.name, clip)
                if expect_fast_path:
                    self.assertIsNone(target.times)
                else:
                    self.assertIsNotNone(target.times)
                _, kfs = ft.packet_index(clip)
                indices = {0, 1, 5, target.frames - 1}
                expected_fast_indices = set()
                for kf in kfs:
                    kf_int = int(kf)
                    for off in (0, 1, 6, 15, 16):
                        idx = kf_int + off
                        if idx < target.frames:
                            indices.add(idx)
                            if expect_fast_path and kf_int > 0 and off < media._OPENCV_SEEK_MARGIN:
                                expected_fast_indices.add(idx)
                fast_results = {}
                current_idx = [None]

                def spy_fast(*args, **kwargs):
                    out = real_fast(*args, **kwargs)
                    fast_results[current_idx[0]] = out is not None
                    return out

                with mock.patch.object(media, "_decode_near_keyframe_ffmpeg", side_effect=spy_fast):
                    for idx in sorted(indices):
                        current_idx[0] = idx
                        media.release_all()  # force cold seek (exercises near-keyframe ffmpeg fast path when eligible)
                        got = target.frame(idx)
                        ref = _reference_frame(clip, idx)
                        np.testing.assert_array_equal(got, ref)

                if expect_fast_path:
                    self.assertTrue(expected_fast_indices)
                    for idx in sorted(expected_fast_indices):
                        self.assertTrue(fast_results.get(idx), f"expected ffmpeg fast path hit for {clip.name} frame {idx}")
                else:
                    self.assertEqual(fast_results, {})

                # Also verify sequential forward-grab across a GOP boundary is pixel-identical.
                media.release_all()
                for idx in range(0, min(target.frames, 45), 3):
                    got = target.frame(idx)
                    ref = _reference_frame(clip, idx)
                    np.testing.assert_array_equal(got, ref)
                target.close()

    def test_ffmpeg_fast_path_exhaustive_fractional_fps_parity(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        specs = [
            ("ex_2997.mp4", "30000/1001", 30000 / 1001, "1.5", "15", "2"),
            ("ex_23976.mp4", "24000/1001", 24000 / 1001, "1.5", "15", "3"),
            ("ex_5994.mp4", "60000/1001", 60000 / 1001, "0.75", "15", "3"),
        ]
        for filename, rate_arg, fps, dur, gop, bf in specs:
            with self.subTest(clip=filename):
                clip = self.root / filename
                subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=s=160x120:r={rate_arg}:d={dur}",
                        "-c:v", "libx264", "-preset", "veryfast", "-bf", bf, "-g", gop,
                        "-pix_fmt", "yuv420p", "-an", str(clip),
                    ],
                    check=True,
                )
                pts, kfs = ft.packet_index(clip)
                refs = _sequential_reference_frames(clip)
                self.assertEqual(len(refs), len(pts))
                h, w = refs[0].shape[:2]
                for idx, ref in enumerate(refs):
                    seek_pts = _safe_seek_pts(pts, kfs, idx, fps)
                    got = media._decode_near_keyframe_ffmpeg(str(clip), seek_pts, w, h)
                    self.assertIsNotNone(got, f"{filename} frame {idx}")
                    np.testing.assert_array_equal(got, ref)

    def test_ffmpeg_fast_path_timeout_falls_back_to_opencv(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        target = media.open_target("to", "cfr_bf.mp4", self.cfr_bf)
        _, kfs = ft.packet_index(self.cfr_bf)
        idx = int(kfs[1]) + 6
        media.release_all()
        timeout_exc = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=media._FFMPEG_FAST_PATH_TIMEOUT)
        with mock.patch.object(media.subprocess, "run", side_effect=timeout_exc) as run_mock:
            got = target.frame(idx)
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(run_mock.call_args.kwargs.get("timeout"), media._FFMPEG_FAST_PATH_TIMEOUT)
        np.testing.assert_array_equal(got, _reference_frame(self.cfr_bf, idx))
        target.close()

    def test_rotated_video_parity(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        real_fast = media._decode_near_keyframe_ffmpeg
        for rot in (90, 180, 270):
            with self.subTest(rotation=rot):
                rotated = self.root / f"rot_{rot}.mp4"
                subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-display_rotation", str(rot), "-i", str(self.cfr_bf),
                        "-c", "copy", str(rotated),
                    ],
                    check=True,
                )
                target = media.open_target(f"rot_{rot}", rotated.name, rotated)
                if rot in (90, 270):
                    self.assertEqual((target.width, target.height), (240, 320))
                else:
                    self.assertEqual((target.width, target.height), (320, 240))
                _, kfs = ft.packet_index(rotated)
                idx = int(kfs[1]) + 2
                media.release_all()
                fast_hit = []

                def spy_fast(*args, **kwargs):
                    out = real_fast(*args, **kwargs)
                    fast_hit.append(out is not None)
                    return out

                with mock.patch.object(media, "_decode_near_keyframe_ffmpeg", side_effect=spy_fast):
                    got = target.frame(idx)
                ref = _reference_frame(rotated, idx)
                self.assertEqual(fast_hit, [True])
                self.assertEqual(got.shape, ref.shape)
                np.testing.assert_array_equal(got, ref)
                target.close()

    def test_gc_finalizer_under_locks_does_not_deadlock(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        clip = self.root / "gc_clip.mp4"
        shutil.copy2(self.cfr_bf, clip)
        path_str = str(clip)
        target = media.open_target("gc", "gc_clip.mp4", clip)
        target.frame(0)
        self.assertIn(path_str, media._path_states)
        del target
        # Holding both locks while GC runs must not deadlock.
        with media._pool_lock:
            gc.collect()
        with media._frame_lock:
            gc.collect()
        self.assertIn(path_str, list(media._pending_releases))
        media._drain_pending_releases()
        with media._pool_lock:
            self.assertFalse(any(e.key[0] == path_str for e in media._idle_decoders))
            self.assertNotIn(path_str, media._path_states)
        with media._frame_lock:
            self.assertFalse(any(k[0] == path_str for k in media._frame_cache))

    def test_checkout_close_return_releases_decoder_and_clears_cache(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        clip = self.root / "checkout_clip.mp4"
        shutil.copy2(self.cfr_bf, clip)
        path_str = str(clip)
        target = media.open_target("co", "checkout_clip.mp4", clip)
        target.frame(5)
        file_key = media._file_key(path_str)
        entry = media._acquire_decoder(file_key, 5)
        self.assertIsNotNone(entry)
        real_release = entry.capture.release
        released = []

        def tracked_release():
            released.append(True)
            real_release()

        entry.capture.release = tracked_release
        target.close()
        media._return_decoder(entry)
        self.assertEqual(released, [True])
        with media._pool_lock:
            self.assertFalse(any(e.key[0] == path_str for e in media._idle_decoders))
        with media._frame_lock:
            self.assertFalse(any(k[0] == path_str for k in media._frame_cache))

        # Reopening at the exact same path gets a new generation so a stale decoder cannot re-enter the pool.
        target2 = media.open_target("co2", "checkout_clip.mp4", clip)
        stale_cap = mock.Mock()
        stale_entry = media._PooledDecoder(file_key, stale_cap, 6, entry.path_gen, entry.epoch)
        media._return_decoder(stale_entry)
        stale_cap.release.assert_called_once()
        with media._pool_lock:
            self.assertFalse(any(e.capture is stale_cap for e in media._idle_decoders))
            self.assertFalse(any(e.path_gen == entry.path_gen for e in media._idle_decoders))
        target2.close()

    def test_close_waits_for_active_read_and_prevents_cache_repopulation(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        folder = self.root / "delete_during_read"
        folder.mkdir(exist_ok=True)
        clip = folder / "clip.mp4"
        shutil.copy2(self.cfr_bf, clip)
        path_str = str(clip)
        target = media.open_target("ddr", "clip.mp4", clip)
        media.release_all()

        decode_entered = threading.Event()
        release_decode = threading.Event()
        close_finished = threading.Event()
        read_errors = []
        real_decode = media._decode_video_frame

        def slow_decode(tgt, p, fk, idx):
            decode_entered.set()
            self.assertTrue(release_decode.wait(timeout=5))
            return real_decode(tgt, p, fk, idx)

        def reader():
            try:
                target.frame(10)
            except Exception as exc:
                read_errors.append(exc)

        def closer():
            target.close()
            close_finished.set()

        with mock.patch.object(media, "_decode_video_frame", side_effect=slow_decode):
            t_read = threading.Thread(target=reader)
            t_read.start()
            self.assertTrue(decode_entered.wait(timeout=5))
            t_close = threading.Thread(target=closer)
            t_close.start()
            # Give closer a brief moment to enter wait; it must not finish while read is active.
            self.assertFalse(close_finished.wait(timeout=0.1))
            release_decode.set()
            t_read.join(timeout=5)
            t_close.join(timeout=5)
            self.assertFalse(t_read.is_alive())
            self.assertFalse(t_close.is_alive())

        self.assertTrue(close_finished.is_set())
        # Since close() marked the path closing before real_decode started, the read aborted cleanly.
        self.assertEqual(len(read_errors), 1)
        self.assertIsInstance(read_errors[0], media.MediaError)
        with media._pool_lock:
            self.assertFalse(any(e.key[0] == path_str for e in media._idle_decoders))
        with media._frame_lock:
            self.assertFalse(any(k[0] == path_str for k in media._frame_cache))
        shutil.rmtree(folder)
        self.assertFalse(folder.exists())

    def test_close_waits_for_completed_inflight_decode_and_drops_cache_and_decoder(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        folder = self.root / "delete_after_decode"
        folder.mkdir(exist_ok=True)
        clip = folder / "clip.mp4"
        shutil.copy2(self.cfr_bf, clip)
        path_str = str(clip)
        target = media.open_target("dad", "clip.mp4", clip)
        media.release_all()

        decoded_ready = threading.Event()
        release_return = threading.Event()
        close_finished = threading.Event()
        read_errors = []
        real_decode = media._decode_video_frame

        def decode_then_pause(tgt, p, fk, idx):
            frame = real_decode(tgt, p, fk, idx)
            decoded_ready.set()
            self.assertTrue(release_return.wait(timeout=5))
            return frame

        def reader():
            try:
                target.frame(10)
            except Exception as exc:
                read_errors.append(exc)

        def closer():
            target.close()
            close_finished.set()

        with mock.patch.object(media, "_decode_video_frame", side_effect=decode_then_pause):
            t_read = threading.Thread(target=reader)
            t_read.start()
            self.assertTrue(decoded_ready.wait(timeout=5))
            t_close = threading.Thread(target=closer)
            t_close.start()
            self.assertFalse(close_finished.wait(timeout=0.1))
            release_return.set()
            t_read.join(timeout=5)
            t_close.join(timeout=5)
            self.assertFalse(t_read.is_alive())
            self.assertFalse(t_close.is_alive())

        self.assertTrue(close_finished.is_set())
        self.assertEqual(read_errors, [])
        with media._pool_lock:
            self.assertFalse(any(e.key[0] == path_str for e in media._idle_decoders))
        with media._frame_lock:
            self.assertFalse(any(k[0] == path_str for k in media._frame_cache))
        shutil.rmtree(folder)
        self.assertFalse(folder.exists())

    def test_reaper_reuses_single_timer_and_evicts_expired(self):
        created = []

        class FakeTimer:
            def __init__(self, interval, fn):
                self.interval = interval
                self.fn = fn
                self.daemon = False
                self.started = False
                self.cancelled = False
                created.append(self)

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

        media.release_all()
        path_str = str(self.cfr_bf)
        media._register_path(path_str)
        try:
            gen, epoch = media._current_gen(path_str)
            caps = [mock.Mock(), mock.Mock()]
            key = (path_str, 1, 1)
            with mock.patch.object(media.threading, "Timer", FakeTimer):
                e1 = media._PooledDecoder(key, caps[0], 1, gen, epoch)
                e2 = media._PooledDecoder(key, caps[1], 2, gen, epoch)
                media._return_decoder(e1)
                media._return_decoder(e2)
                # Returning a second decoder must reuse the already-armed timer.
                self.assertEqual(len(created), 1)
                self.assertTrue(created[0].started)
                self.assertFalse(created[0].cancelled)

                # Expire only e1 and run the reaper callback.
                now = time.monotonic()
                e1.last_used = now - media._DECODER_IDLE_SECONDS - 1.0
                e2.last_used = now
                created[0].fn()
                caps[0].release.assert_called_once()
                caps[1].release.assert_not_called()
                # A single replacement timer is scheduled for the surviving entry.
                self.assertEqual(len(created), 2)
        finally:
            media._close_path(path_str, decrement_ref=True)

    def test_sequential_reads_reuse_single_decoder_without_seeking(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        target = media.open_target("seq", "cfr_bf.mp4", self.cfr_bf)
        media.release_all()

        real_video = colour.Video
        opened = 0

        def counting_video(*args, **kwargs):
            nonlocal opened
            opened += 1
            return real_video(*args, **kwargs)

        with mock.patch.object(colour, "Video", side_effect=counting_video), mock.patch.object(ft, "go_to", wraps=ft.go_to) as goto_spy:
            for idx in range(10, 20):
                got = target.frame(idx)
                self.assertEqual(got.shape[:2], (240, 320))
        self.assertEqual(opened, 1)
        self.assertEqual(goto_spy.call_count, 1)
        target.close()

    def test_cache_and_decoder_pool_bounds_and_close_unlocks_file(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        folder = self.root / "deleteme"
        folder.mkdir(exist_ok=True)
        clip = folder / "clip.mp4"
        shutil.copy2(self.cfr_bf, clip)
        target = media.open_target("del", "clip.mp4", clip)
        for idx in range(25):
            target.frame(idx)
        with media._frame_lock:
            self.assertLessEqual(len(media._frame_cache), media._FRAME_CACHE_MAX_ITEMS)
            self.assertLessEqual(media._frame_cache_bytes, media._FRAME_CACHE_MAX_BYTES)
        with media._pool_lock:
            self.assertLessEqual(len(media._idle_decoders), media._MAX_IDLE_DECODERS)
        target.close()
        shutil.rmtree(folder)
        self.assertFalse(folder.exists())

    def test_open_target_keeps_vfr_timed_true(self):
        if not self.has_ffmpeg:
            self.skipTest("needs ffmpeg")
        even = self.root / "even.avi"
        writer = cv2.VideoWriter(str(even), cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
        for n in range(30):
            writer.write(np.full((48, 64, 3), n * 8, np.uint8))
        writer.release()
        vfr = self.root / "vfr.mp4"
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y", "-i", str(even),
                "-vf", "setpts='if(gte(N,10),N+8,N)/(25*TB)'",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(vfr),
            ],
            check=True,
        )
        t_vfr = media.open_target("vfr", "vfr.mp4", vfr)
        self.assertTrue(t_vfr.info()["timed"])
        self.assertEqual(len(t_vfr.times), 30)
        for idx in (0, 9, 10, 21, 29):
            np.testing.assert_array_equal(t_vfr.frame(idx), _reference_frame(vfr, idx))
        t_vfr.close()


if __name__ == "__main__":
    unittest.main()
