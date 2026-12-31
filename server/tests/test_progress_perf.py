"""Regression coverage for the render progress paths that used to over-publish and reread checkpoints."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server import jobs as jobs_module
from server.jobs import Job, JobQueue
from server.meters import GB
from server.options import SwapOptions
from server.tests.test_api import ApiCase


class ProgressPerfTests(unittest.TestCase):
    def test_checkpoint_counts_are_throttled_and_can_be_forced(self):
        job = SimpleNamespace(frame_counts_at=None, kept=0, preview_frames=0)
        clock = [100.0]
        read = Mock(side_effect=[(1, 1), (3, 2), (4, 3)])

        with patch.object(jobs_module.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(jobs_module, "frame_counts", read):
            self.assertEqual(JobQueue._frame_counts(job, Path("unused")), (1, 1))
            clock[0] = 102.99
            self.assertEqual(JobQueue._frame_counts(job, Path("unused")), (1, 1))
            clock[0] = 103.0
            self.assertEqual(JobQueue._frame_counts(job, Path("unused")), (3, 2))
            clock[0] = 103.1
            self.assertEqual(JobQueue._frame_counts(job, Path("unused"), force=True), (4, 3))

        self.assertEqual(read.call_count, 3)

    def test_stage_and_frame_callbacks_share_one_publish_throttle(self):
        clock = [1000.0]
        events = []

        class CallbackEngine:
            def run(self, _items, _folder, _options, _face_sets, _target_faces, on_progress, draft=False):
                self.on_stage("swap", "running", 0.1)
                on_progress(1)
                clock[0] = 1000.3
                self.on_stage("swap", "running", 0.2)
                on_progress(2)
                clock[0] = 1000.61
                self.on_stage("swap", "running", 0.3)
                on_progress(3)
                raise RuntimeError("stop before finalization")

        queue = object.__new__(JobQueue)
        queue.engine = CallbackEngine()
        queue.publish = events.append
        queue.on_change = None
        job = Job(items=[], options=SwapOptions(), face_sets=[], target_faces=[])
        job.state = "running"

        with tempfile.TemporaryDirectory() as folder, \
                patch.object(jobs_module.time, "monotonic", side_effect=lambda: clock[0]), \
                self.assertRaisesRegex(RuntimeError, "stop before finalization"):
            queue._run(job, Path(folder))

        self.assertEqual([event["type"] for event in events], ["job", "job"])


class StatusMeterPerfTests(ApiCase):
    def test_status_uses_meter_memory_without_querying_torch(self):
        self.engine.provider = "CUDA"
        self.engine.state = "ready"
        self.client.app.state.meters = SimpleNamespace(read=lambda: {
            "gpu_name": "Test GPU", "vram_used": 5.25, "vram_total": 12.0,
        })

        def unexpected_torch_read():
            raise AssertionError("status should use the cached meter reading")

        torch = SimpleNamespace(cuda=SimpleNamespace(
            mem_get_info=unexpected_torch_read,
            get_device_name=unexpected_torch_read,
        ))
        with patch.dict("sys.modules", {"torch": torch}):
            response = self.client.get("/api/status")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["gpu"], {
            "name": "Test GPU", "memory_used": int(5.25 * GB),
            "memory_total": int(12.0 * GB),
        })


if __name__ == "__main__":
    unittest.main()
