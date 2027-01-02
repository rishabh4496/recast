"""Focused tests for preview cleanup, video finalization, and job failure stages."""
import errno
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP = str(Path(__file__).resolve().parents[2] / "app")
if APP not in sys.path:
    sys.path.insert(0, APP)

from server import jobs
from server.jobs import Job, JobQueue, attempt_video_counts, video_progress_baseline
from server.media import Target
from server.options import SwapOptions
from server.stages import Stages
from server.unfinished import _restore, prepare, record_published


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

    def test_resume_report_counts_only_frames_processed_in_this_attempt(self):
        output = self.root / "results"
        output.mkdir()

        class AttemptEngine:
            on_stage = on_status = on_metrics = g = None

            def run(self, items, output_dir, options, face_sets, target_faces, on_progress, draft=False):
                self.on_stage("swap", "running")
                time.sleep(0.04)
                on_progress(100)
                self.on_stage("swap", "done")
                Path(output_dir, "clip.mp4").write_bytes(b"finished output")
                return 0

        class IdleMonitor:
            def start(self):
                pass

            def stop(self):
                pass

        job = Job([(self.target, 0, 100, None)], SwapOptions(), [], [])
        job.folder = self.root / "job"
        job.started = time.time() - 10   # long enough ago that the moment of the check does not matter
        job.start_done = job.done = job.kept = 50
        engine = AttemptEngine()
        queue = self.make_queue(engine)
        queue.store.output = output

        def save_result(source, destination, name, *args, **kwargs):
            import shutil
            path = Path(destination, name)
            shutil.copyfile(source, path)
            return SimpleNamespace(name=path.name)

        report = {"verified": True, "errors": [], "warnings": [], "checks": {},
                  "wall_s": 0.01, "output_bytes": 15, "sha256": "digest"}
        with mock.patch("server.jobs.Machine", return_value=SimpleNamespace(meters=SimpleNamespace(folder=None))), \
             mock.patch("server.jobs.Monitor", side_effect=lambda *_: IdleMonitor()), \
             mock.patch("server.jobs.verify_output", return_value=report), \
             mock.patch("server.jobs.save_result", side_effect=save_result):
            state, _ = queue._run(job, job.folder)

        self.assertEqual(state, "done")
        elapsed = time.time() - job.started
        self.assertAlmostEqual(job.report["effective_fps"], 50 / elapsed, delta=0.1)
        self.assertEqual(job.report["active_frames"], 50)

    def test_mixed_picture_video_counts_exclude_pictures_from_video_stage_rates(self):
        picture = SimpleNamespace(kind="image")
        job = Job([(picture, 0, 50, None), (self.target, 0, 100, None)], SwapOptions(), [], [])
        job.done, job.start_done = 100, 0  # 50 pictures then 50 video frames in this attempt
        self.assertEqual(attempt_video_counts(job), {"done": 50, "total": 100})
        self.assertEqual(video_progress_baseline(job), 50)

        job.done, job.start_done = 150, 100  # carry on from those 50 saved video frames
        job.start_images = 50
        self.assertEqual(attempt_video_counts(job), {"done": 50, "total": 50})
        self.assertEqual(video_progress_baseline(job), 100)

        job.done, job.start_done, job.start_images = 110, 50, 0  # stills must be replayed before video work
        self.assertEqual(attempt_video_counts(job), {"done": 10, "total": 50})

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

    def test_resume_does_not_publish_a_target_that_was_already_saved(self):
        folder = self.root / "job"
        folder.mkdir()
        output = self.root / "results"
        output.mkdir()
        prior = output / "clip recast 20261231-000000.mp4"
        prior.write_bytes(b"already published")

        class CarryOnEngine:
            on_stage = None
            on_status = None
            on_metrics = None
            g = None

            def run(self, items, output_dir, *args, **kwargs):
                Path(output_dir, "clip.mp4").write_bytes(b"finished output")
                return 0

        job = self.make_job(folder)
        job.results = [prior.name]
        job.made = [(prior.name, self.target.id, 0, 4)]
        queue = self.make_queue(CarryOnEngine())

        with mock.patch("server.jobs.save_result", side_effect=AssertionError("must not publish twice")), \
                mock.patch("server.jobs.verify_output", side_effect=AssertionError("already published")):
            state, message = queue._run(job, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        self.assertEqual(job.results, [prior.name])
        self.assertEqual(len(job.made), 1)

    def test_restart_remembers_published_target_and_finishes_the_rest(self):
        folder = self.root / "jobs" / ("a" * 32)
        output = self.root / "results"
        output.mkdir()
        first_path, second_path = self.root / "first.mp4", self.root / "second.mp4"
        first_path.write_bytes(b"input one")
        second_path.write_bytes(b"input two")
        first = Target("first-id", "first.mp4", first_path, "video", 64, 48, 4, 25)
        second = Target("second-id", "second.mp4", second_path, "video", 64, 48, 4, 25)
        original = Job([(first, 0, 4, None), (second, 0, 4, None)], SwapOptions(), [], [], id="a" * 32)
        prepare(original, folder)

        already_saved = output / "first recast 20261231-000000.mp4"
        already_saved.write_bytes(b"published before restart")
        first_report = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                        "wall_s": 0.01, "output_bytes": 24, "sha256": "first-digest"}
        interrupted_report = {"verified": False, "errors": ["never published"], "warnings": [], "checks": {},
                              "wall_s": 0.01, "output_bytes": 0, "sha256": "discard-this-digest"}
        record_published(folder, [
            {"name": already_saved.name, "target_id": first.id, "finalize": first_report},
            {"name": "missing interrupted publication.mp4", "target_id": second.id,
             "finalize": interrupted_report},
        ])
        restored = _restore(folder)

        class FinishEngine:
            on_stage = on_status = on_metrics = g = None

            def run(self, items, output_dir, *args, **kwargs):
                for path, *_ in items:
                    Path(output_dir, path.name).write_bytes(b"finished " + path.name.encode())
                return 0

        queue = JobQueue(FinishEngine(), self.root / "jobs", SimpleNamespace(output=output), lambda _: None,
                         restored=[restored])
        queue.close()
        self.assertEqual(restored.made, [(already_saved.name, first.id, 0, 4)])
        report = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                  "wall_s": 0.01, "output_bytes": 8, "sha256": "second-digest"}
        with mock.patch("server.jobs.verify_output", return_value=report):
            state, message = queue._run(restored, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        self.assertEqual(sum(path.name.startswith("first recast") for path in output.iterdir()), 1)
        self.assertEqual(len([path for path in output.iterdir() if path.name.startswith("second recast")]), 1)
        saved = json.loads((folder / "job.json").read_text("utf-8"))["published"]
        self.assertEqual([row["target_id"] for row in saved], [first.id, second.id])
        final_report = restored.report["finalize"]
        self.assertEqual([item["sha256"] for item in final_report["outputs"]], ["first-digest", "second-digest"])

    def test_deleted_published_result_is_replaced_once_across_restart(self):
        folder = self.root / "jobs" / ("b" * 32)
        output = self.root / "results"
        output.mkdir()
        target = Target("clip-id", "clip.mp4", self.source, "video", 64, 48, 4, 25)
        job = Job([(target, 0, 4, None)], SwapOptions(), [], [], id="b" * 32)
        prepare(job, folder)
        old_name = "clip recast 20261231-000000.mp4"
        old_path = output / old_name
        old_path.write_bytes(b"old published output")
        old_report = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                      "wall_s": 0.01, "output_bytes": old_path.stat().st_size, "sha256": "old-digest"}
        record_published(folder, [{"name": old_name, "target_id": target.id, "finalize": old_report}])
        restored = _restore(folder)

        class RebuildEngine:
            on_stage = on_status = on_metrics = g = None

            def run(self, items, output_dir, *args, **kwargs):
                Path(output_dir, "clip.mp4").write_bytes(b"replacement output")
                return 0

        queue = self.make_queue(RebuildEngine())
        queue.store.output = output
        old_path.unlink()  # Mimic deleting a published item after the job was restored.
        new_report = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                      "wall_s": 0.02, "output_bytes": 18, "sha256": "new-digest"}
        with mock.patch("server.jobs.verify_output", return_value=new_report), \
             mock.patch("server.jobs._parts", return_value={"parts": []}), \
             mock.patch("server.jobs._v2_splice", return_value=None):
            state, message = queue._run(restored, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        self.assertEqual(len(restored.made), 1)
        self.assertEqual(len(restored.results), 1)
        saved_rows = json.loads((folder / "job.json").read_text("utf-8"))["published"]
        self.assertEqual(len(saved_rows), 1)
        self.assertEqual(saved_rows[0]["target_id"], target.id)
        self.assertNotEqual(saved_rows[0]["name"], old_name)
        self.assertEqual(restored.report["finalize"]["sha256"], "new-digest")

        restarted_again = _restore(folder)
        self.assertEqual(restarted_again.made, restored.made)
        self.assertEqual(restarted_again.published_reports[target.id]["sha256"], "new-digest")

    def test_restore_uses_latest_duplicate_publication_row(self):
        folder = self.root / ("c" * 32)
        target = Target("clip-id", "clip.mp4", self.source, "video", 64, 48, 4, 25)
        job = Job([(target, 0, 4, None)], SwapOptions(), [], [], id="c" * 32)
        prepare(job, folder)
        latest_name = "clip recast replacement.mp4"
        output = self.root / "results"
        output.mkdir()
        (output / latest_name).write_bytes(b"replacement")
        record_published(folder, [
            {"name": "deleted original.mp4", "target_id": target.id,
             "finalize": {"verified": True, "sha256": "old-digest"}},
            {"name": latest_name, "target_id": target.id,
             "finalize": {"verified": True, "sha256": "new-digest"}},
        ])

        restored = _restore(folder)
        self.assertEqual(restored.made, [(latest_name, target.id, 0, 4)])
        self.assertEqual(restored.published_reports[target.id]["sha256"], "new-digest")

    def test_carry_on_drops_an_unpublished_failed_verification_report(self):
        folder = self.root / "job"

        class OutputEngine:
            on_stage = on_status = on_metrics = g = None

            def run(self, items, output_dir, *args, **kwargs):
                Path(output_dir, "clip.mp4").write_bytes(b"finished output")
                return 0

        job = self.make_job(folder)
        queue = self.make_queue(OutputEngine())
        failed = {"verified": False, "errors": ["bad first attempt"], "warnings": [], "checks": {},
                  "wall_s": 0.01, "output_bytes": 16, "sha256": "failed-digest"}
        passed = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                  "wall_s": 0.01, "output_bytes": 16, "sha256": "passed-digest"}
        with mock.patch("server.jobs.verify_output", side_effect=[failed, passed]):
            state, _ = queue._run(job, folder)
            self.assertEqual(state, "error")
            state, message = queue._run(job, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        self.assertTrue(job.report["finalize"]["verified"])
        self.assertEqual(job.report["finalize"]["sha256"], "passed-digest")

    def test_failed_verification_reopens_retained_checkpoints_for_carry_on(self):
        folder = self.root / "job"

        class CheckpointEngine:
            on_stage = on_status = on_metrics = g = None

            def __init__(self):
                self.calls = 0
                self.reused_checkpoint = False

            def run(self, items, output_dir, *args, **kwargs):
                self.calls += 1
                root = Path(output_dir, "parts", "clip")
                root.mkdir(parents=True, exist_ok=True)
                checkpoint = root / "0.mp4"
                checkpoint.write_bytes(b"retained frames")
                state_path = root / "state.json"
                if self.calls > 1:
                    state = json.loads(state_path.read_text("utf-8"))
                    self.reused_checkpoint = state["frames"] == 4 and not state["done"] and checkpoint.is_file()
                state_path.write_text(json.dumps({
                    "frames": 4, "parts": [{"file": "0.mp4", "frames": 4}], "done": True,
                }), encoding="utf-8")
                Path(output_dir, "clip.mp4").write_bytes(
                    b"reassembled from checkpoints" if self.calls > 1 else b"rejected output")
                return 0

        engine = CheckpointEngine()
        job, queue = self.make_job(folder), self.make_queue(engine)
        failed = {"verified": False, "errors": ["bad output"], "warnings": [], "checks": {},
                  "wall_s": 0.01, "output_bytes": 14, "sha256": "failed-digest"}
        passed = {"verified": True, "errors": [], "warnings": [], "checks": {"frame_count": True},
                  "wall_s": 0.01, "output_bytes": 29, "sha256": "passed-digest"}
        with mock.patch("server.jobs.verify_output", side_effect=[failed, passed]):
            state, _ = queue._run(job, folder)
            checkpoint = folder / "parts" / "clip" / "0.mp4"
            saved_state = json.loads((checkpoint.parent / "state.json").read_text("utf-8"))
            self.assertEqual(state, "error")
            self.assertTrue(checkpoint.is_file())
            self.assertFalse(saved_state["done"])
            self.assertFalse((folder / "clip.mp4").exists())

            state, message = queue._run(job, folder)

        self.assertEqual((state, message), ("done", "Finished"))
        self.assertTrue(engine.reused_checkpoint)

    def test_failed_verification_discards_stale_done_state_when_checkpoint_media_is_missing(self):
        folder = self.root / "job"
        checkpoint = folder / "parts" / "clip"
        checkpoint.mkdir(parents=True)
        (checkpoint / "state.json").write_text(json.dumps({
            "frames": 4, "parts": [{"file": "0.mp4", "frames": 4}], "done": True,
        }), encoding="utf-8")
        made = folder / "clip.mp4"
        made.write_bytes(b"rejected")

        from server.unfinished import reopen_unverified
        reopen_unverified(self.target, made, folder)

        self.assertFalse(made.exists())
        self.assertFalse(checkpoint.exists())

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
                    "Close any preview or media player, then click Carry on.")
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
        locked = PermissionError(errno.EACCES, "file in use")
        locked.winerror = 32
        self.assertEqual(
            jobs._failure_message(locked, can_resume=False),
            "Could not save the finished file because Windows reported it is in use by another program. "
            "Close any preview or media player, then retry this result.",
        )
        self.assertEqual(jobs._failure_message(RuntimeError("Encoder stopped")),
                         "This job could not be completed. Try again.")
        self.assertEqual(jobs._failure_message(RuntimeError(r"failed at C:\\private\\output.mp4")),
                         "This job could not be completed. Try again.")


if __name__ == "__main__":
    unittest.main()
