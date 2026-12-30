"""Segment driven Stages 2 and 3, persistence, and colour decode controls."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import roop.ProcessMgr as pm
import roop.colour as colour
import roop.globals as g
from roop.splice_merge import EncoderSettings, SpliceReport
from roop.splice_plan import Plan, Segment


class FakeParts:
    """Small in-memory Parts stand-in that keeps the real checkpoint shape."""
    saved = {}

    def __init__(self, output_dir, stem, open_part=None):
        self.folder = Path(output_dir) / "parts" / stem
        self.folder.mkdir(parents=True, exist_ok=True)
        self.open_part = open_part
        self.state = self.saved.get(str(self.folder), {"frames": 0, "parts": [], "done": False})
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
            self.state["parts"].append({"file": "0.mp4", "frames": self.count, "dropped": [],
                                        "failed": 0, "people": []})
            self.state["frames"] += self.count
            self.count = 0
        self.saved[str(self.folder)] = self.state

    def last(self):
        return self.state["parts"][-1] if self.state["parts"] else None

    def dropped(self):
        return []


class PipelineRangesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name, "source.mp4")
        self.source.write_bytes(b"fixture source")
        self.output = Path(self.temp.name, "output.mp4")
        FakeParts.saved.clear()
        self.old = (g.processing, g.draft, g.video_encoder, g.video_quality, g.no_face_action,
                    getattr(g, "skip_faceless", None), hasattr(g, "skip_faceless"), g.execution_providers)
        g.processing, g.draft = True, False
        g.video_encoder, g.video_quality, g.no_face_action = "libx264", 18, 0
        g.skip_faceless, g.execution_providers = True, ["CPUExecutionProvider"]
        self.addCleanup(self._restore_globals)

    def _restore_globals(self):
        (g.processing, g.draft, g.video_encoder, g.video_quality, g.no_face_action,
         skip_faceless, had_skip_faceless, g.execution_providers) = self.old
        if had_skip_faceless:
            g.skip_faceless = skip_faceless
        else:
            del g.skip_faceless

    @staticmethod
    def plan():
        return Plan(0, 12, "copy", "fixture", (
            Segment("copy", 0, 3),
            Segment("encode", 3, 7, ((4, 6),)),
            Segment("copy", 7, 9),
            Segment("encode", 9, 11, ((10, 11),)),
            Segment("copy", 11, 12),
        ))

    @staticmethod
    def encoder():
        return EncoderSettings("libx264", "h264", "yuv420p", 64, 48)

    def manager(self, progress=None):
        manager = pm.ProcessMgr(progress)
        manager.input_face_datas = [object()]
        manager.options = SimpleNamespace(max_num_reuse_frame=15, steady_video=False,
                                          swap_mode="all", splice_mode="auto")
        return manager

    def test_segment_runner_never_visits_copy_frames_and_swaps_ai_only(self):
        plan = self.plan()
        stage2_decoded, stage3_decoded, detected, swapped = [], [], [], []
        manager = self.manager()

        def fake_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
            self.assertTrue(segment_mode)
            for frame_index in range(first, end):
                stage2_decoded.append(frame_index)
                if plan.is_ai(frame_index):
                    # Detection/tracking receives only AI frames.
                    detected.append(frame_index)
            for frame_index in range(first, end):
                stage3_decoded.append(frame_index)
                if plan.is_ai(frame_index):
                    swapped.append(frame_index)
                pixels = np.full((48, 64, 3), frame_index, np.uint8)
                parts.add(pixels, pixels, [], time=frame_index / 30)
            parts.close()

        manager._swap_rest = fake_swap_rest
        kx = SimpleNamespace(count=12, safe=np.array([0, 3, 7, 9, 11]),
                             pts=np.arange(12, dtype=np.int64), time_base=1 / 30)
        with mock.patch.object(pm, "Parts", FakeParts), \
             mock.patch.object(pm.splice_merge, "merge", return_value=(SpliceReport("copy", "fixture"), [])):
            handled = manager._run_splice_segments(str(self.source), str(self.output), 0, 12, 30, 2,
                                                   False, (), plan, self.encoder(), kx, (64, 48))

        self.assertTrue(handled)
        encoded = [index for segment in plan.encode_segments() for index in range(segment.first, segment.end)]
        self.assertEqual(stage2_decoded, encoded)
        self.assertEqual(stage3_decoded, encoded)
        self.assertFalse(set(stage2_decoded) & {0, 1, 2, 7, 8, 11})
        self.assertFalse(set(stage3_decoded) & {0, 1, 2, 7, 8, 11})
        self.assertEqual(len(stage3_decoded), sum(segment.length for segment in plan.encode_segments()))
        self.assertEqual(detected, [index for index in encoded if plan.is_ai(index)])
        self.assertEqual(swapped, [index for index in encoded if plan.is_ai(index)])

    def test_real_follow_gate_only_runs_detection_for_ai_frames(self):
        plan = self.plan()
        manager = self.manager()
        manager.mask_start = 0
        manager.gate = pm.Gate()
        manager.gate.decided(np.asarray([plan.is_ai(index) for index in range(12)], dtype=bool))
        manager.gate.finish()
        manager._unused_models = lambda: set()
        detected = []
        manager.find_faces = lambda frame, skip, side_by_side=map: (detected.append(int(frame[0, 0, 0])) or [])
        frames = pm.Queue()
        for index in range(3, 7):
            frames.put(np.full((2, 2, 3), index, np.uint8))
        frames.put(None)
        emitted = []
        manager._follow(frames, lambda tracked, alive: emitted.append(tracked), first=3)
        self.assertEqual(detected, [4, 5])
        self.assertEqual(len(emitted), 4)

    def test_resume_across_segment_boundaries_keeps_exact_coverage(self):
        plan = self.plan()
        manager = self.manager()
        calls, stopped_once = [], [True]

        def fake_swap_rest(parts, source, first, end, threads, paints, segment_mode=False):
            calls.extend(range(first, end))
            pixels = np.zeros((48, 64, 3), np.uint8)
            for _ in range(first, end):
                parts.add(pixels, pixels, [], time=0)
            parts.close()
            if stopped_once[0] and first == 3:
                stopped_once[0] = False
                g.processing = False

        manager._swap_rest = fake_swap_rest
        kx = SimpleNamespace(count=12, safe=np.array([0, 3, 7, 9, 11]),
                             pts=np.arange(12, dtype=np.int64), time_base=1 / 30)
        merge = mock.Mock(return_value=(SpliceReport("copy", "fixture"), []))
        with mock.patch.object(pm, "Parts", FakeParts), mock.patch.object(pm.splice_merge, "merge", merge):
            first = manager._run_splice_segments(str(self.source), str(self.output), 0, 12, 30, 2,
                                                 False, (), plan, self.encoder(), kx, (64, 48))
            self.assertTrue(first)
            self.assertFalse(merge.called)
            g.processing = True
            second = manager._run_splice_segments(str(self.source), str(self.output), 0, 12, 30, 2,
                                                  False, (), plan, self.encoder(), kx, (64, 48))

        self.assertTrue(second)
        self.assertEqual(calls, [3, 4, 5, 6, 9, 10])
        self.assertTrue(merge.called)
        self.assertEqual(json.loads((Path(self.temp.name) / "parts" / "source" / "state.json").read_text())["frames"], 12)

    def test_persisted_plan_skips_stage_one_on_resume(self):
        manager = self.manager()
        manager._may_skip_faceless = lambda: True
        manager._face_probe = lambda: (lambda picture: False)
        plan = self.plan()
        kx = SimpleNamespace(count=12, safe=np.array([0, 3, 7, 9, 11]),
                             pts=np.arange(12, dtype=np.int64), time_base=1 / 30)
        encoder = self.encoder()
        scan_result = SimpleNamespace(mask=np.ones(12, dtype=bool), cuts=[0], seen={})
        with mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=encoder), \
             mock.patch.object(pm.splice_plan, "build_plan", return_value=plan), \
             mock.patch.object(pm.prescan, "scan_video", return_value=scan_result) as scan_video:
            first = manager._splice_plan(str(self.source), str(self.output), 0, 12, 30, kx)
            self.assertIsNotNone(first)
            scan_video.assert_called_once()
            second = manager._splice_plan(str(self.source), str(self.output), 0, 12, 30, kx)

        self.assertEqual(second[0], plan)
        scan_video.assert_called_once()
        data = json.loads((Path(self.temp.name) / "parts" / "source" / "plan.json").read_text("utf-8"))
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["decided_until"], 12)

    def test_key_index_count_clamps_the_requested_frame_end(self):
        manager = self.manager()
        manager.input_face_datas = []
        observed = []

        def stop_at_clamped_end(parts, source, first, end, threads, paints):
            observed.append((first, end))
            g.processing = False

        manager._swap_rest = stop_at_clamped_end
        kx = SimpleNamespace(count=8)
        with mock.patch.object(pm.frame_times, "key_index", return_value=kx), \
             mock.patch.object(pm, "Parts", FakeParts):
            manager.run_batch_inmem(str(self.source), str(self.output), 0, 12, 30, 2)
        self.assertEqual(observed, [(0, 8)])

    def test_incomplete_plan_resumes_stage_one_from_decided_until(self):
        manager = self.manager()
        manager._may_skip_faceless = lambda: True
        manager._face_probe = lambda: (lambda picture: False)
        plan, encoder = self.plan(), self.encoder()
        partial = SimpleNamespace(mask=np.ones(6, dtype=bool), cuts=[0], seen={})
        tail = SimpleNamespace(mask=np.ones(6, dtype=bool), cuts=[0], seen={})
        kx = SimpleNamespace(count=12, safe=np.array([0, 3, 7, 9, 11]),
                             pts=np.arange(12, dtype=np.int64), time_base=1 / 30)
        scan_calls = []

        def scan_video(source, start, end, fps, has_face, **kwargs):
            scan_calls.append((start, end))
            return partial if start == 0 else tail

        with mock.patch.object(pm.splice_plan, "compatibility", return_value=("copy", "fixture")), \
             mock.patch.object(pm.splice_merge, "encoder_settings", return_value=encoder), \
             mock.patch.object(pm.splice_plan, "build_plan", return_value=plan) as build_plan, \
             mock.patch.object(pm.prescan, "scan_video", side_effect=scan_video):
            manager._splice_plan(str(self.source), str(self.output), 0, 12, 30, kx)
            manager._splice_plan(str(self.source), str(self.output), 0, 12, 30, kx)

        self.assertEqual(scan_calls, [(0, 12), (6, 12)])
        self.assertEqual(build_plan.call_args.args[0].shape[0], 12)

    def test_colour_false_skips_transform_and_keeps_capture_controls(self):
        frame = np.zeros((2, 3, 3), np.uint8)

        class Capture:
            def __init__(self, *args):
                self.calls = []

            def isOpened(self):
                return True

            def read(self):
                return True, frame

            def get(self, name):
                self.calls.append(("get", name))
                return 7

            def set(self, name, value):
                self.calls.append(("set", name, value))
                return True

            def grab(self):
                self.calls.append(("grab",))
                return True

            def release(self):
                self.calls.append(("release",))

        capture = Capture()
        with mock.patch.object(colour.cv2, "VideoCapture", return_value=capture), \
             mock.patch.object(colour, "fix_of", side_effect=AssertionError("fix_of should not run")), \
             mock.patch.object(colour.cv2, "transform", side_effect=AssertionError("transform should not run")):
            video = colour.Video("unused.mp4", colour=False)
            self.assertIs(video.read()[1], frame)
            self.assertEqual(video.get(cv2.CAP_PROP_FPS), 7)
            video.set(cv2.CAP_PROP_POS_FRAMES, 3)
            self.assertTrue(video.grab())
            video.release()
        self.assertIn(("set", cv2.CAP_PROP_POS_FRAMES, 3), capture.calls)
        self.assertIn(("release",), capture.calls)


if __name__ == "__main__":
    unittest.main()
