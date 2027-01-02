import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from server import night
from server.media import Target
from server.options import SwapOptions
from server.unfinished import prepare


class PrepareInputNameTests(unittest.TestCase):
    def test_generated_duplicate_name_does_not_replace_an_earlier_real_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            generated = "c" * 32
            files = [
                ("first", f"{generated}-clip.mp4", b"first file"),
                ("second", "clip.mp4", b"second file"),
                (generated, "clip.mp4", b"third file"),
            ]
            targets = []
            for target_id, name, content in files:
                path = root / (target_id + "-upload") / name
                path.parent.mkdir()
                path.write_bytes(content)
                targets.append(Target(target_id, name, path, "image", 1, 1, 1, 25))
            job = SimpleNamespace(items=[(target, 0, 1, []) for target in targets], face_sets=[],
                                  target_faces=[], options=SwapOptions(), batch=None, kind="swap",
                                  id="d" * 32, created=0)

            prepare(job, root / "job")

            self.assertEqual([target.path.read_bytes() for target, *_ in job.items],
                             [b"first file", b"second file", b"third file"])


if __name__ == "__main__":
    unittest.main()

class CancelRaceEngine:
    def __init__(self):
        import threading
        self._cancel = threading.Event()
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self.cancel_entered = threading.Event()
        self.allow_cancel = threading.Event()
        self.cancel_finished = threading.Event()
        self.second_started = threading.Event()
        self.calls = 0
        self.on_stage = self.on_status = self.on_metrics = None
        self.g = None

    def cancel(self):
        self.cancel_entered.set()
        if not self.allow_cancel.wait(5):
            raise TimeoutError("cancel was not released")
        self._cancel.set()
        self.cancel_finished.set()

    def run(self, items, output_dir, options, face_sets, target_faces, on_progress, draft=False):
        self.calls += 1
        if self.calls == 1:
            self.first_started.set()
            if not self.release_first.wait(5):
                raise TimeoutError("first run was not released")
            self._cancel.clear()  # Match Engine.run clearing its signal before it returns.
            return 0
        self.second_started.set()
        if not self.cancel_finished.wait(5):
            raise TimeoutError("cancel did not finish")
        if self._cancel.is_set():
            return 0
        path = Path(output_dir) / items[0][0].name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"finished image")
        return 0


def _image_job(root, name):
    from server.jobs import Job
    path = root / name
    path.write_bytes(name.encode())
    target = Target(name, name, path, "image", 1, 1, 1, 25)
    return Job([(target, 0, 1, [])], SwapOptions(), [], [])


def _wait_state(queue, job, state, timeout=5):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with queue.lock:
            if job.state == state:
                return
        time.sleep(0.01)
    raise AssertionError(f"job did not reach {state}: {job.state} / {job.message}")


class JobCancelRaceTests(unittest.TestCase):
    def _queue(self, root, engine):
        from server.jobs import JobQueue
        output = root / "results"
        output.mkdir()
        return JobQueue(engine, root / "jobs", SimpleNamespace(output=output), lambda event: None)

    def _save(self, source, output, name, **kwargs):
        import shutil
        destination = Path(output) / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return SimpleNamespace(name=destination.name)

    def test_cancel_signal_cannot_spill_into_the_next_job(self):
        from unittest import mock
        from server import jobs
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            engine = CancelRaceEngine()
            queue = self._queue(root, engine)
            first, second = _image_job(root, "first.png"), _image_job(root, "second.png")
            queue.add(first, second)
            try:
                with mock.patch.object(jobs, "save_result", side_effect=self._save):
                    self.assertTrue(engine.first_started.wait(3))
                    stopper = __import__("threading").Thread(target=queue.cancel, args=(first,))
                    stopper.start()
                    self.assertTrue(engine.cancel_entered.wait(3))
                    engine.release_first.set()
                    self.assertFalse(engine.second_started.wait(0.2), "the next run must wait for cancel()")
                    engine.allow_cancel.set()
                    stopper.join(3)
                    self.assertFalse(stopper.is_alive())
                    self.assertTrue(engine.second_started.wait(3))
                    _wait_state(queue, first, "cancelled")
                    _wait_state(queue, second, "done")
            finally:
                engine.allow_cancel.set()
                engine.release_first.set()
                queue.close()

    def test_pause_now_does_not_leave_a_cancel_for_the_resumed_job(self):
        from unittest import mock
        from server import jobs
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            engine = CancelRaceEngine()
            queue = self._queue(root, engine)
            job = _image_job(root, "single.png")
            queue.add(job)
            try:
                with mock.patch.object(jobs, "save_result", side_effect=self._save):
                    self.assertTrue(engine.first_started.wait(3))
                    pauser = __import__("threading").Thread(target=queue.pause, args=(True, True))
                    pauser.start()
                    self.assertTrue(engine.cancel_entered.wait(3))
                    engine.release_first.set()
                    engine.allow_cancel.set()
                    pauser.join(3)
                    self.assertFalse(pauser.is_alive())
                    _wait_state(queue, job, "queued")
                    queue.pause(False)
                    self.assertTrue(engine.second_started.wait(3))
                    _wait_state(queue, job, "done")
            finally:
                engine.allow_cancel.set()
                engine.release_first.set()
                queue.close()


class TerminalAuditResumeRaceTests(unittest.TestCase):
    def test_resume_waits_until_the_previous_terminal_audit_is_saved(self):
        from server.jobs import Job, JobQueue

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "clip.avi"
            source.write_bytes(b"synthetic video")
            folder = root / ("f" * 32)
            folder.mkdir()
            target = Target("target", "clip.avi", source, "video", 64, 48, 6, 25)
            job = Job([(target, 0, 6, [])], SwapOptions(), [object()], [], id=folder.name,
                      state="cancelled", folder=folder)
            queue = object.__new__(JobQueue)
            queue.engine = SimpleNamespace()
            queue.work_dir = root
            queue.store = SimpleNamespace(output=root / "results")
            queue.publish = lambda _event: None
            queue.jobs = {job.id: job}
            queue.waiting = []
            queue.paused = queue.closing = False
            queue.on_change = None
            queue.lock = threading.Condition()
            entered, release = threading.Event(), threading.Event()
            calls = []

            def save_audit(_job):
                calls.append(_job.state)
                if len(calls) == 1:
                    entered.set()
                    release.wait(3)

            queue.on_terminal = save_audit
            saving = threading.Thread(target=queue._save_audit, args=(job,))
            saving.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(queue.resume(job))
                self.assertEqual(job.state, "cancelled")
                self.assertEqual(queue.waiting, [])
            finally:
                release.set()
                saving.join(2)
            self.assertFalse(saving.is_alive())
            self.assertEqual(job.state, "queued")
            self.assertFalse(job.audit_saved)
            self.assertEqual(len(queue.waiting), 1)
            job.state = "done"
            queue._save_audit(job)
            self.assertEqual(calls, ["cancelled", "done"])


class MissingCheckpointTests(unittest.TestCase):
    def test_resume_rewinds_to_the_last_existing_legacy_part(self):
        import json
        import threading
        from types import SimpleNamespace
        from server.jobs import Job, JobQueue
        from server.unfinished import frame_counts
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "clip.mp4"
            source.write_bytes(b"synthetic input")
            target = Target("clip-id", "clip.mp4", source, "video", 64, 48, 6, 25)
            work = root / "jobs"
            folder = work / ("e" * 32)
            parts = folder / "parts" / "clip"
            parts.mkdir(parents=True)
            (parts / "0.mp4").write_bytes(b"first complete part")
            (parts / "2.mp4").write_bytes(b"later part after the missing one")
            (parts / "state.json").write_text(json.dumps({
                "frames": 6,
                "done": False,
                "parts": [
                    {"file": "0.mp4", "frames": 2, "dropped": []},
                    {"file": "1.mp4", "frames": 2, "dropped": []},
                    {"file": "2.mp4", "frames": 2, "dropped": []},
                ],
            }), "utf-8")
            job = Job([(target, 0, 6, [])], SwapOptions(), [object()], [], state="cancelled", id="e" * 32,
                      folder=folder)
            queue = JobQueue(SimpleNamespace(), work, SimpleNamespace(output=root / "results"), lambda event: None,
                             restored=[job])
            try:
                queue.pause(True)
                self.assertTrue(queue.resume(job))
                state = json.loads((parts / "state.json").read_text("utf-8"))
                self.assertEqual((state["frames"], state["done"], [part["file"] for part in state["parts"]]),
                                 (2, False, ["0.mp4"]))
                self.assertEqual(frame_counts(job, folder), (2, 2))
                self.assertEqual((job.done, job.kept), (2, 2))
            finally:
                queue.close()
                target.close()

class NightSleepFailureTests(unittest.TestCase):
    def test_sleep_api_failure_is_reported(self):
        import types
        power = types.SimpleNamespace(SetSuspendState=mock.Mock(return_value=False))
        windll = types.SimpleNamespace(powrprof=power)
        with mock.patch.object(night, "WINDOWS", True), mock.patch.object(night.ctypes, "windll", windll, create=True):
            with self.assertRaisesRegex(OSError, "could not put the computer to sleep"):
                night.act("sleep")
        power.SetSuspendState.assert_called_once_with(False, False, False)

class NightKeepAwakeFailureTests(unittest.TestCase):
    def test_windows_keep_awake_failure_is_reported_and_retried(self):
        import tempfile
        import types

        kernel = types.SimpleNamespace(SetThreadExecutionState=mock.Mock(return_value=0))
        with tempfile.TemporaryDirectory() as temporary:
            ctx = SimpleNamespace(data=Path(temporary), publish=mock.Mock())
            controller = night.Night(ctx)
            with mock.patch.object(night, "WINDOWS", True), mock.patch.object(
                night.ctypes, "windll", types.SimpleNamespace(kernel32=kernel), create=True
            ):
                controller._keep(True)
                self.assertFalse(controller.keeping)
                self.assertIn("Could not update keep-awake", controller.last_error)
                kernel.SetThreadExecutionState.return_value = night.ES_CONTINUOUS | night.ES_SYSTEM_REQUIRED
                controller._keep(True)
                self.assertTrue(controller.keeping)
        self.assertEqual(kernel.SetThreadExecutionState.call_count, 2)


class NightCancellationTests(unittest.TestCase):
    def test_cancelled_queued_job_remains_visible_until_queue_idle(self):
        import tempfile
        from types import SimpleNamespace

        running = SimpleNamespace(id="running", state="running", finishing=False)
        cancelled = SimpleNamespace(id="cancelled", state="cancelled", finishing=False)
        editor = SimpleNamespace(jobs={})
        queue = SimpleNamespace(jobs={running.id: running, cancelled.id: cancelled}, paused=False,
                                lock=threading.RLock())
        ctx = SimpleNamespace(data=Path(tempfile.gettempdir()), jobs=queue,
                              app=SimpleNamespace(state=SimpleNamespace(editor=editor, converter=None)),
                              publish=mock.Mock())
        controller = night.Night(ctx)
        controller.after = "sleep"
        controller.worked = True
        controller.last_active = {running.id, cancelled.id}

        controller._review()
        self.assertEqual(controller.last_active, {running.id, cancelled.id})
        running.state = "done"
        controller._review()

        self.assertIsNone(controller.countdown)
        self.assertEqual(controller.after, "sleep")
