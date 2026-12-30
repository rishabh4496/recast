"""Focused tests for preview cleanup, video finalization, and job failure stages."""
import errno
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP = str(Path(__file__).resolve().parents[2] / "app")
if APP not in sys.path:
    sys.path.insert(0, APP)

from server import jobs
from server.jobs import Job, JobQueue
from server.options import SwapOptions
from server.stages import Stages


class JobFinalizeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "clip.mp4"
        self.source.write_bytes(b"source")
        self.target = SimpleNamespace(path=self.source, kind="video", id="clip-id",
                                      name="clip.mp4", fps=25)

    def tearDown(self):
        self.temp.cleanup()

    def make_queue(self, engine=None):
        queue = object.__new__(JobQueue)
        queue.engine = engine or SimpleNamespace()
        queue.store = SimpleNamespace(output=self.root / "results")
        queue.lock = threading.Condition()
        queue._tell = lambda current: None
        queue.on_terminal = None
        queue.on_change = None
        return queue

    def make_job(self, folder=None):
        job = Job([(self.target, 0, 4, None)], SwapOptions(), [], [])
        job.folder = folder or self.root / "job"
        return job

    def test_preview_stops_during_finalize_and_never_returns_final_render(self):
        folder = self.root / "job"
        folder.mkdir()
        job = self.make_job(folder)
        job.finishing = True
        with mock.patch("server.jobs._v2_splice") as splice:
            self.assertIsNone(self.make_queue().preview_path(job, 1))
        splice.assert_not_called()

        job.finishing = False
        with mock.patch("server.jobs._parts", return_value={"frames": 0}), \
             mock.patch("server.jobs.result_of", return_value=self.source) as result_of:
            self.assertIsNone(self.make_queue().preview_path(job, 2))
        result_of.assert_not_called()

    def test_new_v2_preview_prunes_old_previews_without_join_files(self):
        from roop.splice_merge import EncoderSettings
        from roop.splice_plan import Plan, Segment

        folder = self.root / "job"
        checkpoint = folder / "parts" / "clip" / "seg-00000000"
        checkpoint.mkdir(parents=True)
        part = checkpoint / "0.mp4"
        part.write_bytes(b"encoded part")
        (checkpoint / "state.json").write_text(json.dumps({
            "frames": 2, "done": False,
            "parts": [{"file": "0.mp4", "frames": 2, "dropped": []}],
        }), encoding="utf-8")
        plan = Plan(0, 2, "copy", "test", (Segment("encode", 0, 2, ((0, 2),)),))
        encoder = EncoderSettings("libx264", "h264", "yuv420p", 64, 48)
        plan_root = folder / "parts" / "clip"
        plan_root.mkdir(parents=True, exist_ok=True)
        (plan_root / "plan.json").write_text(json.dumps({
            "version": 2, "plan": plan.to_json(), "encoder": encoder.to_json(),
        }), encoding="utf-8")
        for version in (0, 1):
            (folder / f"preview-{version}.mp4").write_bytes(b"old preview")

        job = self.make_job(folder)
        seen_parts = {}

        def build_preview(source, preview_plan, segment_parts, output, *args, **kwargs):
            seen_parts.update(segment_parts)
            Path(output).write_bytes(b"new preview")
            return Path(output)

        queue = self.make_queue()
        with mock.patch("roop.frame_times.key_index", return_value=object()), \
             mock.patch("roop.splice_merge.merge_prefix", side_effect=build_preview):
            made = queue.preview_path(job, 2)

        self.assertEqual(made, folder / "preview-2.mp4")
        self.assertEqual(seen_parts, {0: [part.resolve()]})
        self.assertTrue(made.is_file())
        self.assertEqual(list(folder.glob("preview-*.mp4")), [made])
        self.assertEqual(list(folder.glob("splice-seg-*.mp4")), [])

    def test_plan_only_v2_load_does_not_open_parts_or_probe_source(self):
        from roop.splice_plan import Plan, Segment

        folder = self.root / "job"
        plan_root = folder / "parts" / "clip"
        plan_root.mkdir(parents=True)
        plan = Plan(0, 2, "copy", "test", (Segment("encode", 0, 2, ((0, 2),)),))
        (plan_root / "plan.json").write_text(json.dumps({"version": 2, "plan": plan.to_json()}), encoding="utf-8")

        with mock.patch("roop.frame_times.key_index", side_effect=AssertionError("must not probe")), \
             mock.patch("roop.parts.Parts", side_effect=AssertionError("must not open parts")):
            splice = jobs._v2_splice(folder, self.target, load_parts=False)

        self.assertIsNotNone(splice)
        self.assertEqual(splice["plan"].frame_end, 2)
        self.assertEqual(splice["parts"], {})
        self.assertEqual(list(folder.glob("splice-seg-*.mp4")), [])

    def test_finalize_uses_sidecar_and_marks_carry_on_stages_skipped(self):
        folder = self.root / "job"
        folder.mkdir()
        (folder / "preview-7.mp4").write_bytes(b"old preview")
        (folder / "splice-seg-00000000.mp4").write_bytes(b"old joined segment")
        state_folder = folder / "parts" / "clip"
        state_folder.mkdir(parents=True)
        (state_folder / "state.json").write_text(json.dumps({
            "frames": 4, "done": True, "parts": [],
        }), encoding="utf-8")

        class CarryOnEngine:
            on_stage = None
            on_status = None
            on_metrics = None
            g = None

            def run(self, items, output_dir, *args, **kwargs):
                made = Path(output_dir, "clip.mp4")
                made.write_bytes(b"finished output")
                Path(str(made) + ".splice.json").write_text(json.dumps({"mode": "copy", "verified": True}),
                                                                encoding="utf-8")
                return 0

        job = self.make_job(folder)
        queue = self.make_queue(CarryOnEngine())
        report = {"verified": True, "errors": [], "warnings": [], "checks": {},
                  "wall_s": 0.01, "output_bytes": 16, "sha256": "digest"}
        saved = SimpleNamespace(name="clip recast.mp4")
        with mock.patch("server.jobs._v2_splice", side_effect=AssertionError("sidecar should avoid plan load")), \
             mock.patch("server.jobs.verify_output", return_value=report) as verify, \
             mock.patch("server.jobs.save_result", return_value=saved):
            state, message = queue._run(job, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        verify.assert_called_once()
        self.assertEqual(verify.call_args.kwargs["splice"], {"mode": "copy", "verified": True})
        stages = {step["id"]: step for step in job.stages.info()}
        for name in ("scan", "prepass"):
            self.assertEqual(stages[name]["state"], "skipped")
            self.assertEqual(stages[name]["detail"], "Already completed")
        self.assertFalse((folder / "preview-7.mp4").exists())
        self.assertFalse((folder / "splice-seg-00000000.mp4").exists())

    def test_work_reports_file_lock_and_fails_finalize_stage(self):
        folder = self.root / "work"

        class OutputEngine:
            on_stage = None
            on_status = None
            on_metrics = None
            g = None

            def run(self, items, output_dir, *args, **kwargs):
                Path(output_dir, "clip.mp4").write_bytes(b"finished output")
                return 0

        job = self.make_job()
        queue = self.make_queue(OutputEngine())
        queue.work_dir = folder
        pending = iter((job, None))
        queue._next = lambda: next(pending)
        lock_error = PermissionError(errno.EACCES, "file in use")
        lock_error.winerror = 32
        report = {"verified": True, "errors": [], "warnings": [], "checks": {},
                  "wall_s": 0.01, "output_bytes": 16, "sha256": "digest"}
        with mock.patch("server.jobs.verify_output", return_value=report), \
             mock.patch("server.jobs.save_result", side_effect=lock_error):
            queue._work()

        expected = ("Could not save the finished file because Windows reported it is in use by another program. "
                    "Close any preview or media player and click Carry on.")
        self.assertEqual(job.state, "error")
        self.assertEqual(job.message, expected)
        stages = {step["id"]: step for step in job.stages.info()}
        self.assertEqual(stages["finalize"]["state"], "failed")
        self.assertEqual(stages["finalize"]["detail"], expected)

    def test_resume_removes_old_preview_and_join_artifacts(self):
        folder = self.root / "job"
        folder.mkdir()
        (folder / "preview-1.mp4").write_bytes(b"old preview")
        (folder / "splice-seg-00000000.mp4").write_bytes(b"old segment")
        job = self.make_job(folder)
        job.face_sets = [object()]
        job.state = "error"
        queue = self.make_queue()
        queue.jobs = {job.id: job}
        queue.waiting = []
        queue.closing = False
        queue.paused = False
        queue.publish = lambda packet: None
        self.assertTrue(queue.resume(job))
        self.assertFalse((folder / "preview-1.mp4").exists())
        self.assertFalse((folder / "splice-seg-00000000.mp4").exists())

    def test_failure_messages_cover_disk_space_and_safe_engine_errors(self):
        full = OSError(errno.ENOSPC, "disk full")
        self.assertEqual(jobs._failure_message(full), "Not enough free disk space to save the finished file.")
        self.assertEqual(jobs._failure_message(RuntimeError("Encoder stopped")),
                         "This job could not be completed. Try again.")
        self.assertEqual(jobs._failure_message(RuntimeError(r"failed at C:\\private\\output.mp4")),
                         "This job could not be completed. Try again.")


if __name__ == "__main__":
    unittest.main()
