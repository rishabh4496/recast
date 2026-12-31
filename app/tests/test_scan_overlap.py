"""Unit P6 coverage: overlapping Smart-Splice scan + swap and stable prefix persistence."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
if str(APP / "tests") not in sys.path:
    sys.path.insert(0, str(APP / "tests"))

import roop.ProcessMgr as pm  # noqa: E402
import roop.globals as g  # noqa: E402
from roop import prescan, shots, splice_plan  # noqa: E402
from roop.splice_merge import EncoderSettings, SpliceReport  # noqa: E402
from server.finalize import verify_output  # noqa: E402
from video_fixtures import make_cfr_h264  # noqa: E402


HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class FixedCuts:
    """Deterministic shot-cut stand-in whose `known` frontier advances like TransNetV2."""

    def __init__(self, starts=(), lag: int = 25):
        self._all_starts = sorted(int(s) for s in starts if s > 0)
        self._starts: list[int] = []
        self._lag = max(0, int(lag))
        self.count = 0
        self.known = 0

    def add(self, _thumb):
        self.count += 1
        self.known = max(0, self.count - self._lag)
        while len(self._starts) < len(self._all_starts) and self._all_starts[len(self._starts)] <= self.known:
            self._starts.append(self._all_starts[len(self._starts)])

    def finish(self):
        self.known = self.count
        self._starts = [c for c in self._all_starts if c < self.count]

    def starts(self):
        return [c for c in self._starts if c < self.count]


class FakeParts:
    """In-memory Parts stand-in preserving real checkpoint files/metadata across resumes."""

    saved: dict[str, dict] = {}

    def __init__(self, output_dir, stem, open_part=None):
        self.folder = Path(output_dir) / "parts" / stem
        self.folder.mkdir(parents=True, exist_ok=True)
        self.open_part = open_part
        prior = self.saved.get(str(self.folder))
        self.state = json.loads(json.dumps(prior)) if prior else {"frames": 0, "parts": [], "done": False}
        self.count = 0
        self.last_people = []

    @property
    def frames(self):
        return self.state["frames"] + self.count

    def failed(self):
        return 0

    def add(self, source, frame, people, failed=0, time=None):
        self.count += 1
        self.last_people = people

    def close(self):
        if self.count:
            part_name = f"{len(self.state['parts'])}.mp4"
            (self.folder / part_name).write_bytes(b"fake-segment-part")
            self.state["parts"].append({
                "file": part_name,
                "frames": self.count,
                "dropped": [],
                "failed": 0,
                "people": [],
            })
            self.state["frames"] += self.count
            self.count = 0
        self.saved[str(self.folder)] = json.loads(json.dumps(self.state))

    def last(self):
        return self.state["parts"][-1] if self.state["parts"] else None

    def dropped(self):
        return []


class FakeCapture:
    def __init__(self, width=64, height=48, fps=30.0):
        self._width = width
        self._height = height
        self._fps = fps

    def isOpened(self):
        return True

    def get(self, prop):
        import cv2
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            return self._width
        if prop == cv2.CAP_PROP_FRAME_HEIGHT:
            return self._height
        if prop == cv2.CAP_PROP_FPS:
            return self._fps
        return 0

    def release(self):
        pass


class ScanOverlapTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name, "source.mp4")
        self.source.write_bytes(b"synthetic-source-video-payload")
        self.output = Path(self.temp.name, "output.mp4")
        FakeParts.saved.clear()

        self._saved_globals = (
            g.processing,
            g.draft,
            g.video_encoder,
            g.video_quality,
            g.no_face_action,
            getattr(g, "skip_faceless", None),
            hasattr(g, "skip_faceless"),
            g.execution_providers,
            getattr(g, "CFG", None),
            getattr(g, "on_stage", None),
            hasattr(g, "on_stage"),
        )
        g.processing = True
        g.draft = False
        g.video_encoder = "libx264"
        g.video_quality = 18
        g.no_face_action = 0
        g.skip_faceless = True
        g.execution_providers = ["CPUExecutionProvider"]
        g.CFG = SimpleNamespace(force_cpu=True)
        self.addCleanup(self._restore_globals)

    def _restore_globals(self):
        (
            g.processing,
            g.draft,
            g.video_encoder,
            g.video_quality,
            g.no_face_action,
            skip_faceless,
            had_skip_faceless,
            g.execution_providers,
            g.CFG,
            on_stage,
            had_on_stage,
        ) = self._saved_globals
        if had_skip_faceless:
            g.skip_faceless = skip_faceless
        elif hasattr(g, "skip_faceless"):
            delattr(g, "skip_faceless")
        if had_on_stage:
            g.on_stage = on_stage
        elif hasattr(g, "on_stage"):
            delattr(g, "on_stage")

    @staticmethod
    def _encoder():
        return EncoderSettings("libx264", "h264", "yuv420p", 64, 48)

    @staticmethod
    def _kx(total=360, gop=30):
        return SimpleNamespace(
            count=total,
            safe=np.arange(0, total, gop, dtype=np.int64),
            pts=np.arange(total, dtype=np.int64),
            time_base=1 / 30,
        )

    def _manager(self):
        manager = pm.ProcessMgr(None)
        manager.input_face_datas = [object()]
        manager.options = SimpleNamespace(
            max_num_reuse_frame=15,
            steady_video=False,
            swap_mode="all",
            splice_mode="auto",
            apple_safe=False,
        )
        manager._face_probe = lambda: (lambda _frame: False)
        return manager

    def test_plan_builder_randomized_streaming_matches_batch_build_plan(self):
        rng = np.random.default_rng(20261231)
        for trial in range(100):
            count = int(rng.integers(40, 420))
            frame_start = int(rng.integers(0, count // 3))
            frame_end = int(rng.integers(frame_start, count + 1))
            total = frame_end - frame_start
            key_candidates = sorted({0, *(int(x) for x in rng.choice(count, size=max(1, count // 25), replace=True))})
            kx = SimpleNamespace(count=count, safe=np.asarray(key_candidates, dtype=np.int64))
            fps = float(rng.choice([24.0, 25.0, 30.0, 60.0]))
            min_copy_s = float(rng.choice([0.0, 0.5, 1.5, 2.0, 3.0]))

            full_mask = np.zeros(total, dtype=bool)
            for _ in range(int(rng.integers(0, 6))):
                if total == 0:
                    break
                a = int(rng.integers(0, total))
                b = min(total, a + int(rng.integers(1, 35)))
                full_mask[a:b] = True

            builder = splice_plan.PlanBuilder(frame_start, frame_end, kx, fps, "copy", min_copy_s=min_copy_s)
            streamed = []
            cursor = 0
            while cursor < total:
                cursor = min(total, cursor + int(rng.integers(1, 45)))
                streamed.extend(builder.feed(full_mask[:cursor], frame_start + cursor))

            final_plan, tail = builder.finish_with_tail(full_mask)
            streamed.extend(tail)
            expected = splice_plan.build_plan(full_mask, frame_start, frame_end, kx, fps, "copy", min_copy_s=min_copy_s)
            self.assertEqual(final_plan, expected, f"trial={trial}")
            self.assertEqual(tuple(streamed), expected.segments, f"trial={trial}")

    def test_scan_progress_roundtrip_and_signature_validation(self):
        progress_path = Path(self.temp.name) / prescan.SCAN_PROGRESS_FILE
        fp = prescan.source_fingerprint(self.source)
        mask = np.zeros(150, dtype=bool)
        mask[20:45] = True
        original = prescan.ScanProgress(
            source=fp,
            frame_start=10,
            frame_end=310,
            decided_until=150,
            mask=mask,
            cuts=[50, 120],
            mode="copy",
            safe_keys_digest="abc123",
            fps=30.0,
        )
        prescan.save_scan_progress(progress_path, original)

        loaded = prescan.load_scan_progress(
            progress_path, source=fp, frame_start=10, frame_end=310, mode="copy", safe_keys_digest="abc123"
        )
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.decided_until, 150)
        self.assertEqual(loaded.cuts, [50, 120])
        np.testing.assert_array_equal(loaded.mask, mask)

        # Signature mismatches must return None cleanly.
        self.assertIsNone(prescan.load_scan_progress(
            progress_path, source={**fp, "size": fp["size"] + 1}, frame_start=10, frame_end=310, mode="copy"
        ))
        self.assertIsNone(prescan.load_scan_progress(
            progress_path, source=fp, frame_start=0, frame_end=310, mode="copy"
        ))
        self.assertIsNone(prescan.load_scan_progress(
            progress_path, source=fp, frame_start=10, frame_end=310, mode="transcode"
        ))
        self.assertIsNone(prescan.load_scan_progress(
            progress_path, source=fp, frame_start=10, frame_end=310, mode="copy", safe_keys_digest="different"
        ))

    def test_streaming_scan_overlaps_swap_before_scan_completes(self):
        total = 360
        kx = self._kx(total=total, gop=30)
        full_mask = np.zeros(total, dtype=bool)
        full_mask[35:50] = True     # encode [30, 60)
        full_mask[275:290] = True   # encode [270, 300)

        swap_started = threading.Event()
        scan_finished = threading.Event()
        swapped_while_scanning = []
        swapped_ranges = []
        stage_events = []
        g.on_stage = lambda stage, state, *args, **kwargs: stage_events.append((stage, state))

        def fake_scan_video(path, start, end, fps, has_face, *, stopped=lambda: False,
                            progress=None, cuts=None, decided=None, **kwargs):
            self.assertEqual((start, end), (0, total))
            self.assertIsNotNone(decided)
            # Publish prefix through frame 200: cutoff = 200 - 60 - 30 = 110,
            # which finalises copy [0, 30) and encode [30, 60)!
            if progress:
                progress(200, total)
            decided(full_mask[:200])
            # Block scan completion until swap proves it has already begun swapping [30, 60).
            if not swap_started.wait(timeout=5.0):
                raise RuntimeError("swap did not overlap with running scan")
            if progress:
                progress(total, total)
            decided(full_mask)
            scan_finished.set()
            return prescan.ScanResult(mask=full_mask.copy(), cuts=[120], seen={})

        manager = self._manager()

        def fake_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
            self.assertTrue(segment_mode)
            swapped_ranges.append((first, end))
            if first == 30:
                swapped_while_scanning.append(not scan_finished.is_set())
                swap_started.set()
            pixels = np.zeros((48, 64, 3), dtype=np.uint8)
            for idx in range(first, end):
                # Gate must already know exact AI status for every frame in this segment.
                self.assertEqual(not manager._skipped(idx), bool(full_mask[idx]))
                parts.add(pixels, pixels, [], time=idx / 30.0)
            parts.close()

        manager._swap_rest = fake_swap_rest
        merge_mock = mock.Mock(return_value=(SpliceReport("copy", "fixture"), [(0.0, 12.0)]))

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=fake_scan_video), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertEqual(swapped_while_scanning, [True])
        self.assertEqual(swapped_ranges, [(30, 60), (270, 300)])
        self.assertTrue(merge_mock.called)
        merged_plan = merge_mock.call_args.args[1]
        expected_plan = splice_plan.build_plan(full_mask, 0, total, kx, 30.0, "copy", reason="fixture")
        self.assertEqual(merged_plan, expected_plan)

        root = Path(self.temp.name) / "parts" / "source"
        saved_plan = json.loads((root / "plan.json").read_text("utf-8"))
        self.assertEqual(saved_plan["version"], 2)
        self.assertEqual(saved_plan["decided_until"], total)
        self.assertEqual(splice_plan.Plan.from_json(saved_plan["plan"]), expected_plan)
        self.assertIn(("scan", "running"), stage_events)
        self.assertIn(("scan", "done"), stage_events)
        self.assertNotIn(("scan", "skipped"), stage_events)

    def test_transcode_mode_streams_gate_and_overlaps_swap(self):
        total = 120
        kx = self._kx(total=total, gop=30)
        full_mask = np.zeros(total, dtype=bool)
        full_mask[10:20] = True
        full_mask[90:100] = True

        early_checked = threading.Event()
        release_tail = threading.Event()

        def fake_scan_video(path, start, end, fps, has_face, *, decided=None, **kwargs):
            decided(full_mask[:50])
            if not early_checked.wait(timeout=5.0):
                raise RuntimeError("transcode swap did not read early gate prefix")
            release_tail.set()
            decided(full_mask)
            return prescan.ScanResult(mask=full_mask.copy(), cuts=[], seen={})

        manager = self._manager()
        observed_ai = []

        def fake_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
            self.assertEqual((first, end), (0, total))
            pixels = np.zeros((48, 64, 3), dtype=np.uint8)
            for idx in range(first, end):
                if idx == 30:
                    early_checked.set()
                    self.assertTrue(release_tail.wait(timeout=5.0))
                is_ai = not manager._skipped(idx)
                observed_ai.append(is_ai)
                parts.add(pixels, pixels, [], time=idx / 30.0)
            parts.close()

        manager._swap_rest = fake_swap_rest
        merge_mock = mock.Mock(return_value=(SpliceReport("transcode", "draft"), [(0.0, 4.0)]))

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("transcode", "draft")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=fake_scan_video), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertEqual(observed_ai, full_mask.tolist())
        self.assertTrue(merge_mock.called)

    def test_interrupted_mid_scan_persists_progress_and_resumes_without_rescanning_or_reswapping(self):
        total = 360
        kx = self._kx(total=total, gop=30)
        full_mask = np.zeros(total, dtype=bool)
        full_mask[35:50] = True     # encode [30, 60)
        full_mask[275:290] = True   # encode [270, 300)

        first_seg_swapped = threading.Event()
        scan_ranges = []
        swapped_segments_run1 = []
        swapped_segments_run2 = []

        def scan_run1(path, start, end, fps, has_face, *, stopped=lambda: False, decided=None, **kwargs):
            scan_ranges.append((start, end))
            decided(full_mask[:210])
            # Wait for swap to finish checkpointing encode segment [30, 60), then cancel mid-scan!
            self.assertTrue(first_seg_swapped.wait(timeout=5.0))
            g.processing = False
            self.assertTrue(stopped())
            return None

        manager1 = self._manager()

        def swap_run1(parts, source, first, end, threads, paints, segment_mode=False):
            swapped_segments_run1.append((first, end))
            pixels = np.zeros((48, 64, 3), dtype=np.uint8)
            for idx in range(first, end):
                parts.add(pixels, pixels, [], time=idx / 30.0)
            parts.close()
            if first == 30:
                first_seg_swapped.set()

        manager1._swap_rest = swap_run1
        merge_mock = mock.Mock(return_value=(SpliceReport("copy", "fixture"), [(0.0, 12.0)]))

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=scan_run1), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager1.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        root = Path(self.temp.name) / "parts" / "source"
        progress_file = root / prescan.SCAN_PROGRESS_FILE
        self.assertTrue(progress_file.is_file())
        self.assertFalse((root / "plan.json").exists())
        self.assertFalse(merge_mock.called)
        self.assertEqual(swapped_segments_run1, [(30, 60)])

        saved_prog = json.loads(progress_file.read_text("utf-8"))
        self.assertEqual(saved_prog["decided_until"], 210)
        self.assertEqual(json.loads((root / "state.json").read_text("utf-8"))["frames"], 60)

        # Resume on a new ProcessMgr: must scan ONLY [210, 360) and swap ONLY [270, 300)!
        g.processing = True

        def scan_run2(path, start, end, fps, has_face, *, decided=None, **kwargs):
            scan_ranges.append((start, end))
            tail = full_mask[start:end]
            decided(tail)
            return prescan.ScanResult(mask=tail.copy(), cuts=[], seen={})

        manager2 = self._manager()

        def swap_run2(parts, source, first, end, threads, paints, segment_mode=False):
            swapped_segments_run2.append((first, end))
            pixels = np.zeros((48, 64, 3), dtype=np.uint8)
            for idx in range(first, end):
                parts.add(pixels, pixels, [], time=idx / 30.0)
            parts.close()

        manager2._swap_rest = swap_run2

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=scan_run2), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager2.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertEqual(scan_ranges, [(0, 360), (185, 360)])
        self.assertEqual(swapped_segments_run2, [(270, 300)])
        self.assertTrue(merge_mock.called)
        merged_parts = merge_mock.call_args.args[2]
        self.assertEqual(sorted(merged_parts.keys()), [30, 270])
        self.assertTrue((root / "plan.json").is_file())
        self.assertEqual(json.loads((root / "plan.json").read_text("utf-8"))["decided_until"], total)

    def test_signature_mismatch_discards_stale_scan_progress_and_restarts_cleanly(self):
        total = 180
        kx = self._kx(total=total, gop=30)
        root = Path(self.temp.name) / "parts" / "source"
        stale_seg = root / "seg-00000030"
        stale_seg.mkdir(parents=True)
        (stale_seg / "0.mp4").write_bytes(b"stale-part")
        (root / "state.json").write_text(json.dumps({"frames": 60, "parts": [], "done": False, "version": 2}), "utf-8")

        # Write scan_progress.json with outdated source fingerprint.
        prescan.save_scan_progress(
            root / prescan.SCAN_PROGRESS_FILE,
            prescan.ScanProgress(
                source={"size": 1, "mtime_ns": 1},
                frame_start=0,
                frame_end=total,
                decided_until=120,
                mask=np.zeros(120, dtype=bool),
                mode="copy",
            ),
        )

        scan_ranges = []
        full_mask = np.zeros(total, dtype=bool)

        def fake_scan_video(path, start, end, fps, has_face, *, decided=None, **kwargs):
            scan_ranges.append((start, end))
            decided(full_mask)
            return prescan.ScanResult(mask=full_mask.copy(), cuts=[], seen={})

        manager = self._manager()
        merge_mock = mock.Mock(return_value=(SpliceReport("copy", "fixture"), []))

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=fake_scan_video), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertEqual(scan_ranges, [(0, total)])
        self.assertFalse(stale_seg.exists())
        self.assertTrue(merge_mock.called)

    def test_scan_thread_failure_propagates_without_deadlock(self):
        total = 360
        kx = self._kx(total=total, gop=30)
        full_mask = np.zeros(total, dtype=bool)
        full_mask[35:50] = True

        swap_entered = threading.Event()
        fail_scan = threading.Event()

        def failing_scan_video(path, start, end, fps, has_face, *, decided=None, **kwargs):
            decided(full_mask[:210])
            self.assertTrue(swap_entered.wait(timeout=5.0))
            fail_scan.set()
            raise RuntimeError("synthetic scan failure")

        manager = self._manager()

        def slow_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
            swap_entered.set()
            self.assertTrue(fail_scan.wait(timeout=5.0))
            # Wait briefly for scan failure to flip processing=False; must never deadlock.
            deadline_ok = False
            for _ in range(100):
                if not g.processing:
                    deadline_ok = True
                    break
                threading.Event().wait(0.01)
            self.assertTrue(deadline_ok)
            parts.close()

        manager._swap_rest = slow_swap_rest

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=failing_scan_video), \
             mock.patch.object(pm, "Parts", FakeParts):
            with self.assertRaisesRegex(RuntimeError, "synthetic scan failure"):
                manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertFalse(g.processing)
        self.assertIsNone(manager._active_plan)
        self.assertIsNone(manager.gate)
        self.assertFalse(getattr(manager, "_scan_running", False))

    def test_is_cancelled_flushes_newly_stable_scan_prefix_between_periodic_callbacks(self):
        # At 24 fps: stride=6, PAD=4, SHORT_GAP=6 -> margin=16.
        # Periodic decided() fires at frame 0 (sure<=0 -> no-op), then at frame 250.
        # Stopping at frame 220 (before 250!) must still flush the newly stable prefix!
        count = 400
        frames = [np.zeros((54, 96, 3), dtype=np.uint8) for _ in range(count)]
        for idx in range(30, 60):
            frames[idx][0, 0, 0] = 1
        seen_idx = [0]
        published = []

        def feed():
            for i, frame in enumerate(frames):
                seen_idx[0] = i
                yield frame

        result = prescan.scan(
            feed(),
            lambda pic: bool(pic[0, 0, 0]),
            count,
            24.0,
            stopped=lambda: seen_idx[0] >= 220,
            cuts=FixedCuts(lag=25),
            decided=lambda prefix: published.append(prefix.copy()),
        )
        self.assertIsNone(result)
        # First callback fires once early (around frame 50, ~10 frames); the next
        # periodic callback wouldn't fire until frame 300, so stopping at 220
        # flushes the newly stable prefix (~179 frames) as a second callback.
        self.assertEqual(len(published), 2)
        self.assertLess(len(published[0]), 30)
        self.assertGreater(len(published[-1]), 150)

        # Verify every published prefix matches a complete uninterrupted scan bit-for-bit.
        full_mask, _ = prescan.scan(
            iter(frames),
            lambda pic: bool(pic[0, 0, 0]),
            count,
            24.0,
            cuts=FixedCuts(lag=25),
        )
        for prefix in published:
            np.testing.assert_array_equal(prefix, full_mask[:len(prefix)])

    def test_manager_is_cancelled_stops_streaming_scan_cleanly(self):
        total = 300
        kx = self._kx(total=total, gop=30)
        cancel_flag = [False]

        def cancellable_scan(path, start, end, fps, has_face, *, stopped=lambda: False, decided=None, **kwargs):
            decided(np.zeros(120, dtype=bool))
            cancel_flag[0] = True
            self.assertTrue(stopped())
            return None

        manager = self._manager()
        manager.is_cancelled = lambda: cancel_flag[0]
        merge_mock = mock.Mock()

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch.object(pm.prescan, "scan_video", side_effect=cancellable_scan), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertFalse(g.processing)
        self.assertFalse(merge_mock.called)
        root = Path(self.temp.name) / "parts" / "source"
        self.assertTrue((root / prescan.SCAN_PROGRESS_FILE).is_file())
        self.assertFalse((root / "plan.json").exists())

    def test_gpu_turn_contention_between_shots_scanner_and_swap_never_deadlocks(self):
        # Simulate TensorRT serialized _gpu_lock shared across Cuts, face probe, and swap workers.
        g.CFG = SimpleNamespace(force_cpu=False)
        g.execution_providers = ["TensorrtExecutionProvider", "CPUExecutionProvider"]

        class LockedShotModel:
            def get_inputs(self):
                return [SimpleNamespace(name="input")]

            def run(self, _outputs, _feed):
                self.assert_locked()
                return [np.zeros((1, shots.WINDOW, 1), dtype=np.float32)]

            @staticmethod
            def assert_locked():
                if not pm._gpu_lock.locked():
                    raise AssertionError("expected _gpu_lock to be held during TensorRT shot inference")

        total = 360
        kx = self._kx(total=total, gop=30)
        frames = [np.zeros((54, 96, 3), dtype=np.uint8) for _ in range(total)]
        for idx in range(35, 55):
            frames[idx][0, 0, 0] = 1

        manager = self._manager()

        def locked_probe(picture):
            with pm._gpu_turn():
                self.assertTrue(pm._gpu_lock.locked())
                return bool(picture[0, 0, 0])

        manager._face_probe = lambda: locked_probe
        swap_gpu_acquisitions = [0]

        def swap_with_gpu_lock(parts, source, first, end, threads, paints, segment_mode=False):
            pixels = np.zeros((48, 64, 3), dtype=np.uint8)
            for idx in range(first, end):
                with pm._gpu_turn():
                    self.assertTrue(pm._gpu_lock.locked())
                    swap_gpu_acquisitions[0] += 1
                parts.add(pixels, pixels, [], time=idx / 30.0)
            parts.close()

        manager._swap_rest = swap_with_gpu_lock
        merge_mock = mock.Mock(return_value=(SpliceReport("copy", "fixture"), []))

        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm.cv2, "VideoCapture", return_value=FakeCapture()), \
             mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=self._encoder()), \
             mock.patch("roop.scan_source.small_frames", side_effect=lambda *a, **kw: iter(frames)), \
             mock.patch.object(shots, "_model", return_value=LockedShotModel()), \
             mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", merge_mock):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, total, 30.0, threads=2)

        self.assertGreater(swap_gpu_acquisitions[0], 0)
        self.assertTrue(merge_mock.called)

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg and ffprobe")
    def test_real_mp4_overlap_and_mid_scan_resume_pass_output_verification(self):
        # 450 frames @ 30fps, GOP=30 -> 15 GOPs.
        # Early active samples produce an early encode segment (ending <= 90)
        # that finishes swapping at frame 280's decided() callback (prefix ~253,
        # cutoff ~163) while Stage 1 still has 170 frames left to scan.
        total = 450
        clip_path = Path(self.temp.name) / "real_clip.mp4"
        make_cfr_h264(clip_path, frames=total, fps=30, size="320x240", gop=30, bframes=0, audio=False)
        out_path = Path(self.temp.name) / "real_out.mp4"

        sample_counter = [0]
        first_encode_done = threading.Event()
        stop_after_first = [True]

        def cpu_probe():
            def has_face(_pic):
                idx = sample_counter[0]
                sample_counter[0] += 1
                return 12 <= idx <= 14
            return has_face

        real_scan_video = prescan.scan_video

        def cpu_scan_video(path, start, end, fps, has_face, **kwargs):
            kwargs["hw"] = "cpu"
            kwargs["cuts"] = FixedCuts(lag=10)
            orig_decided = kwargs.get("decided")

            def wrapped_decided(prefix):
                if orig_decided is not None:
                    orig_decided(prefix)
                if stop_after_first[0] and start == 0 and 180 <= len(prefix) < total:
                    for _ in range(200):
                        if first_encode_done.wait(timeout=0.05) or not g.processing:
                            break
                    if first_encode_done.is_set():
                        stop_after_first[0] = False
                        g.processing = False

            kwargs["decided"] = wrapped_decided
            return real_scan_video(path, start, end, fps, has_face, **kwargs)

        def attach_cpu_swap(mgr):
            mgr._face_probe = cpu_probe
            mgr._unused_models = lambda: set()
            mgr.find_faces = lambda frame, skip=(), side_by_side=map: []
            real_swap_rest = mgr._swap_rest

            def tracked_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
                real_swap_rest(parts, source, first, end, threads, paints, segment_mode=segment_mode)
                if parts.frames == (end - first):
                    first_encode_done.set()

            mgr._swap_rest = tracked_swap_rest

        mgr1 = self._manager()
        attach_cpu_swap(mgr1)
        with mock.patch.object(pm.prescan, "scan_video", side_effect=cpu_scan_video):
            mgr1.run_batch_inmem(str(clip_path), str(out_path), 0, total, 30.0, threads=1)

        root = Path(self.temp.name) / "parts" / "real_clip"
        self.assertFalse(out_path.exists())
        self.assertTrue((root / prescan.SCAN_PROGRESS_FILE).is_file())
        self.assertFalse((root / "plan.json").exists())
        decided_run1 = json.loads((root / prescan.SCAN_PROGRESS_FILE).read_text("utf-8"))["decided_until"]
        self.assertGreaterEqual(decided_run1, 180)
        self.assertLess(decided_run1, total)

        # Resume and finish into real merged MP4, then verify container packets & PTS.
        g.processing = True
        mgr2 = self._manager()
        attach_cpu_swap(mgr2)
        resumed_starts = []

        def cpu_scan_resume(path, start, end, fps, has_face, **kwargs):
            resumed_starts.append((start, end))
            return cpu_scan_video(path, start, end, fps, has_face, **kwargs)

        with mock.patch.object(pm.prescan, "scan_video", side_effect=cpu_scan_resume):
            mgr2.run_batch_inmem(str(clip_path), str(out_path), 0, total, 30.0, threads=1)

        self.assertEqual(resumed_starts, [(max(0, decided_run1 - 25), total)])
        self.assertTrue(out_path.is_file())
        self.assertIsNotNone(mgr2.last_splice_report)
        verified = verify_output(clip_path, out_path, 0, total, False, 30.0,
                                 splice=mgr2.last_splice_report.to_json())
        self.assertTrue(verified["verified"], verified["errors"])


if __name__ == "__main__":
    unittest.main()
