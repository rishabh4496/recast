"""The staged render: what is scanned, what is skipped, and the hand-over between stages."""
import sys
import tempfile
import threading
import time
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import roop.globals  # noqa: E402
from roop import prescan, shots, splice_merge  # noqa: E402
from roop.parts import Parts  # noqa: E402
from roop.ProcessMgr import Ahead, Gate, ProcessMgr  # noqa: E402
from roop.splice_merge import EncoderSettings  # noqa: E402
from roop.splice_plan import Plan, Segment  # noqa: E402

from server.stages import Stages  # noqa: E402


class FakeModel:
    """Says a shot ends where the pictures change colour."""

    def get_inputs(self):
        return [type("Input", (), {"name": "input"})()]

    def run(self, _, feed):
        window = feed["input"][0].mean(axis=(1, 2, 3))
        ends = np.zeros(len(window), np.float32)
        ends[:-1] = np.abs(np.diff(window)) > 20
        return [ends[None, :, None]]


def clip(*shots_):
    """[(frames, brightness, has a face)] -> frames that carry their number and face."""
    frames = []
    for length, level, face in shots_:
        for _ in range(length):
            frame = np.full((54, 96, 3), level, np.uint8)
            frame[0, 0] = (len(frames) % 256, len(frames) // 256, 1 if face else 0)
            frames.append(frame)
    return frames


def has_face(frame):
    return bool(frame[0, 0, 2])


class PartsFinishTest(unittest.TestCase):
    def test_standalone_finish_still_cleans_checkpoint_media(self):
        with tempfile.TemporaryDirectory() as folder:
            parts = Parts(folder, "clip")
            path = parts.folder / "0.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"checkpoint")
            parts.state = {"frames": 2, "parts": [{"file": "0.mp4", "frames": 2}], "done": False}
            try:
                parts.finish()
            finally:
                parts.closer.shutdown(wait=True)

            self.assertFalse(path.exists())
            self.assertTrue((parts.folder / "state.json").is_file())

    def test_server_finalization_can_keep_checkpoint_media_until_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            parts = Parts(folder, "clip")
            path = parts.folder / "0.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"checkpoint")
            parts.state = {"frames": 2, "parts": [{"file": "0.mp4", "frames": 2}], "done": False}
            try:
                parts.finish(cleanup=False)
            finally:
                parts.closer.shutdown(wait=True)

            self.assertTrue(path.is_file())
            self.assertTrue(parts.done)

    def test_server_job_keeps_splice_segments_for_final_verification_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = root / "job"
            segment = job / "parts" / "clip" / "seg-00000000"
            segment.mkdir(parents=True)
            (segment / "0.mp4").write_bytes(b"checkpoint")
            (job / "job.json").write_text("{}", encoding="utf-8")

            ProcessMgr._cleanup_completed_segments(job / "parts" / "clip", job)

            self.assertTrue(segment.is_dir())

    def test_standalone_splice_cleanup_still_removes_segments(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder, "output")
            segment = output / "parts" / "clip" / "seg-00000000"
            segment.mkdir(parents=True)
            (segment / "0.mp4").write_bytes(b"checkpoint")

            ProcessMgr._cleanup_completed_segments(output / "parts" / "clip", output)

            self.assertFalse(segment.exists())


class CutsTest(unittest.TestCase):
    def test_cuts_found_across_windows(self):
        for lengths in ([30, 45], [100, 100, 7], [1, 260, 3], [49, 1], [150]):
            frames = clip(*[(n, 40 + 80 * (i % 2), True) for i, n in enumerate(lengths)])
            thumbs = [shots.small(f) for f in frames]
            self.assertEqual(shots.starts(thumbs, FakeModel()), list(np.cumsum(lengths)[:-1]), lengths)

    def test_known_never_changes_afterwards(self):
        frames = clip((70, 40, True), (90, 140, True), (55, 40, True))
        cuts, seen = shots.Cuts(FakeModel()), []
        for frame in frames:
            cuts.add(shots.small(frame))
            seen.append((cuts.known, [c for c in cuts.starts() if c <= cuts.known]))
        cuts.finish()
        for known, then in seen:
            self.assertEqual([c for c in cuts.starts() if c <= known], then)


class ScanTest(unittest.TestCase):
    def scan(self, frames, **kw):
        return prescan.scan(iter(frames), has_face, len(frames), 24, cuts=shots.Cuts(FakeModel()), **kw)

    def test_only_faceless_stretches_are_left_out(self):
        frames = clip((100, 40, True), (200, 140, False), (100, 40, True))
        mask, cuts = self.scan(frames)
        self.assertEqual(cuts, [100, 300])
        self.assertTrue(mask[:100].all() and mask[300:].all())
        self.assertFalse(mask[100:300].any())      # the cut bounds it exactly

    def test_a_face_in_the_middle_of_a_shot_is_kept_with_room_around_it(self):
        frames = clip((300, 40, False))
        for frame in frames[120:180]:
            frame[0, 0, 2] = 1
        mask, _ = self.scan(frames)
        self.assertTrue(mask[120:180].all())
        self.assertFalse(mask[:100].any() or mask[200:].any())

    def test_a_shot_between_two_samples_is_swapped(self):
        mask, _ = self.scan(clip((97, 40, False), (4, 140, True), (99, 40, False)))
        self.assertTrue(mask[97:101].all())

    def test_a_three_frame_appearance_is_never_missed(self):
        for start in range(40, 56):
            frames = clip((120, 40, False))
            for frame in frames[start:start + 3]:
                frame[0, 0, 2] = 1
            mask, _ = self.scan(frames)
            self.assertTrue(mask[start:start + 3].all(), start)

    def test_what_is_decided_early_matches_the_end(self):
        frames = clip((100, 40, True), (170, 140, False), (13, 40, True), (90, 140, False), (60, 40, True))
        told = []
        mask, _ = self.scan(frames, decided=told.append)
        # Stage 1 now publishes at most about once per 250 input frames, plus
        # the mandatory full-mask flush at finish.
        self.assertGreater(len(told), 0)
        self.assertLessEqual(len(told), 3)
        for part in told:
            np.testing.assert_array_equal(part, mask[:len(part)])

    def test_stop(self):
        self.assertIsNone(self.scan(clip((30, 40, True)), stopped=lambda: True))


class HandOverTest(unittest.TestCase):
    def setUp(self):
        self.before = getattr(roop.globals, "processing", False)
        roop.globals.processing = True

    def tearDown(self):
        roop.globals.processing = self.before

    def test_stage_3_stays_behind_stage_2_and_gets_every_record(self):
        ahead, got = Ahead(lead=5, room=8), []

        def make():
            for i in range(100):
                ahead.put(i)
                self.assertLessEqual(ahead.made - ahead.taken, 8)
            ahead.finish()

        thread = threading.Thread(target=make)
        thread.start()
        for i in range(100):
            got.append(ahead.get(i))
        thread.join(5)
        self.assertEqual(got, list(range(100)))
        self.assertIsNone(ahead.get(100))

    def test_stopping_releases_a_waiting_stage(self):
        ahead, gate = Ahead(), Gate()
        roop.globals.processing = False
        self.assertIsNone(ahead.get(0))
        self.assertFalse(gate.skipped(0))       # never decided: swap it

    def test_gate_waits_for_the_answer(self):
        gate, got = Gate(), []
        thread = threading.Thread(target=lambda: got.append(gate.skipped(3)))
        thread.start()
        gate.decided(np.array([True, True, True, False]))
        thread.join(5)
        self.assertEqual(got, [True])

    def test_resume_warmup_frames_before_scan_are_never_skipped(self):
        gate = Gate()
        self.assertFalse(gate.skipped(-1))  # empty mask while the scan is still running
        gate.decided(np.array([False, True, False]))
        self.assertFalse(gate.skipped(-32))


class StagesTest(unittest.TestCase):
    def test_report(self):
        stages = Stages(video=True)
        self.assertTrue(stages.set("scan", "running", 0))
        self.assertFalse(stages.set("scan", "running", 0.5))
        stages.set("swap", "running")
        self.assertEqual(stages.current(), "swap")
        stages.set("scan", "done", 1, "x", {"ranges": 2, "active": 75, "total": 100, "shots": 1})
        report = stages.report(100, 10, {"verified": True, "warnings": ["w"]})
        self.assertEqual((report["skipped_frames_pct"], report["active_frames"], report["effective_fps"],
                          report["verified"], report["warnings"]), (25.0, 75, 10.0, True, ["w"]))

    def test_report_keeps_measured_model_stage_timings(self):
        stages = Stages(video=True)
        stages.set("swap", "running", 0.5, "Swapped 50 of 100 frames",
                    {"model_timings_ms": {"swapper": 125.5, "enhancer": 20.0},
                     "model_calls": {"swapper": 10, "enhancer": 10}})
        report = stages.report(100, 10)
        self.assertEqual(report["model_timings_ms"], {"swapper": 125.5, "enhancer": 20.0})
        self.assertEqual(report["model_calls"], {"swapper": 10, "enhancer": 10})

    def test_stage_info_has_counts_rate_remaining_and_eta(self):
        stages = Stages(video=True)
        with mock.patch("server.stages.time.monotonic", side_effect=(1.0, 1.1, 2.0, 2.1, 3.0)):
            stages.set("scan", "running", 0.1, "Scanning", done=10, total=100)
            stages.set("scan", "running", 0.2, "Scanning", done=20, total=100)
            scan_row = stages.info()[0]
            stages.set("scan", "done", 1, done=100, total=100)
        finished_row = stages.info()[0]
        self.assertEqual((scan_row["done"], scan_row["total"], scan_row["remaining"]), (20, 100, 80))
        self.assertGreater(scan_row["rate"], 0)
        self.assertGreater(scan_row["eta_s"], 0)
        self.assertIsNone(finished_row["eta_s"])

    def test_still_images_keep_model_metrics_without_video_stages(self):
        stages = Stages(video=False)
        stages.record_metrics({"analysis": 420.0, "swapper": 2800.0},
                              {"analysis": 200, "swapper": 200}, "swapper",
                              {"swapper": "HyperSwap Zero"})
        self.assertIsNone(stages.info())
        self.assertEqual(stages.model_metrics(), {
            "model_timings_ms": {"analysis": 420.0, "swapper": 2800.0},
            "model_calls": {"analysis": 200, "swapper": 200},
            "active_step": "swapper", "model_names": {"swapper": "HyperSwap Zero"},
        })

    def test_model_metrics_are_stored_even_without_a_video_stage_row(self):
        stages = Stages(video=False)
        self.assertFalse(stages.set("swap", "running", stats={
            "model_timings_ms": {"swapper": 125.5}, "model_calls": {"swapper": 10},
            "active_step": "mask", "model_names": {"swapper": "HyperSwap Zero"},
        }))
        self.assertEqual(stages.model_metrics()["model_timings_ms"], {"swapper": 125.5})
        self.assertEqual(stages.model_metrics()["active_step"], "mask")

    def test_pipeline_call_finalizer_counts_failed_calls_and_clears_active_step(self):
        from roop.ProcessMgr import ProcessMgr

        manager = ProcessMgr(None)
        token, started = manager._pipeline_start("swapper")
        try:
            raise RuntimeError("inference failed")
        except RuntimeError:
            pass
        finally:
            manager._pipeline_finish(token, "swapper", started)
        metrics = manager.pipeline_metrics()
        self.assertEqual(metrics["model_calls"]["swapper"], 1)
        self.assertIsNone(metrics["active_step"])

    def test_pictures_have_no_stages(self):
        stages = Stages(video=False)
        self.assertFalse(stages.set("swap", "running"))
        self.assertIsNone(stages.info())



class GpuTurnTest(unittest.TestCase):
    def test_the_shot_model_waits_for_its_turn(self):
        lock, held = threading.Lock(), []

        class Model(FakeModel):
            def run(self, _, feed):
                held.append(lock.locked())
                return super().run(_, feed)

        cuts = shots.Cuts(Model(), turn=lambda: lock)
        for frame in clip((120, 40, True)):
            cuts.add(shots.small(frame))
        cuts.finish()
        self.assertTrue(held and all(held))


class ProviderFallbackTest(unittest.TestCase):
    def test_shot_model_keeps_cuda_options_excludes_tensorrt_and_adds_cpu(self):
        cuda = ("CUDAExecutionProvider", {"device_id": 0})
        self.assertEqual(shots._providers(False, [cuda, "TensorRTExecutionProvider"]),
                         [cuda, "CPUExecutionProvider"])
        self.assertEqual(shots._providers(False, [cuda, "CPUExecutionProvider"]),
                         [cuda, "CPUExecutionProvider"])


class SpliceMergeProgressTest(unittest.TestCase):
    def test_assemble_probes_source_timing_once_and_reports_segment_progress(self):
        plan = Plan(0, 4, "copy", "fixture", (
            Segment("encode", 0, 2, ((0, 2),)),
            Segment("encode", 2, 4, ((2, 4),)),
        ))
        encoder = EncoderSettings("libx264", "h264", "yuv420p", 64, 48)
        kx = SimpleNamespace(count=4, pts=np.arange(4), time_base=Fraction(1, 1), last_duration=1)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.mp4"
            parts = {0: root / "part-0.mp4", 2: root / "part-2.mp4"}
            source_timing_calls = []

            def packet_timing(path):
                if Path(path) == source:
                    source_timing_calls.append(path)
                    rows = [{"pts": number, "dts": number} for number in range(4)]
                else:
                    rows = [{"pts": number, "dts": number} for number in range(2)]
                return Fraction(1, 1), rows

            progress = []
            with mock.patch.object(splice_merge, "_probe", return_value={"video": {"codec_name": "h264"}}), \
                 mock.patch.object(splice_merge, "_packet_timing", side_effect=packet_timing), \
                 mock.patch.object(splice_merge, "_packet_count",
                                   side_effect=lambda path: 4 if Path(path).name == "silent.nut" else 2), \
                 mock.patch.object(splice_merge, "_ffmpeg"):
                splice_merge._assemble(source, plan, parts, root / "silent.nut", kx, encoder, 18,
                                       on_progress=lambda done, total, detail:
                                       progress.append((done, total, detail)))

        self.assertEqual(len(source_timing_calls), 1)
        self.assertEqual([row[2] for row in progress], [
            "Assembling segment 1 / 2", "Assembling segment 2 / 2", "Muxing assembled segments",
        ])


class ScanCompletionTest(unittest.TestCase):
    def test_swap_rest_does_not_mark_a_fresh_scan_skipped(self):
        class Parts:
            frames = 0

            def failed(self):
                return 0

            def close(self):
                pass

        manager = ProcessMgr(None)
        manager._active_plan = object()
        manager._scan_completed = True
        events = []
        old_processing = roop.globals.processing
        old_callback = getattr(roop.globals, "on_stage", None)
        had_callback = hasattr(roop.globals, "on_stage")
        roop.globals.processing = False
        roop.globals.on_stage = lambda stage, state, *args, **kwargs: events.append((stage, state))
        try:
            manager._swap_rest(Parts(), "source.mp4", 0, 1, 1, [])
        finally:
            roop.globals.processing = old_processing
            if had_callback:
                roop.globals.on_stage = old_callback
            else:
                del roop.globals.on_stage
        self.assertNotIn(("scan", "skipped"), events)


if __name__ == "__main__":
    unittest.main()
