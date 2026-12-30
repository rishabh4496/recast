import threading
import unittest
from types import SimpleNamespace

from server.stages import Stages
from server.engine import Engine
from server.terminal import Terminal, Watch


class TerminalStartupReadinessTest(unittest.TestCase):
    def setUp(self):
        self.engine = SimpleNamespace(state="starting", message="Warming models")
        self.announcements = []
        self.terminal = Terminal.__new__(Terminal)
        self.terminal.ctx = SimpleNamespace(engine=self.engine)
        self.terminal.url = None
        self.terminal._pending_url = None
        self.terminal._url_lock = threading.Lock()
        self.terminal.console = SimpleNamespace(announce=self.announcements.append)
        self.terminal.bell = threading.Event()
        self.terminal.detailed = False
        self.terminal.version = "test"
        self.terminal.started = 0
        self.terminal.tick = 0
        self.terminal.last = None
        self.terminal.flash = None
        self.terminal.downloads = {}
        self.terminal.notes = SimpleNamespace(latest=lambda _: [])
        self.terminal.meters = SimpleNamespace(read=lambda: {}, gpu_history=[])
        self.terminal._jobs = lambda: None
        self.terminal._phones = lambda: None

    def test_listening_url_is_hidden_until_engine_is_ready(self):
        url = "http://127.0.0.1:8600"

        self.terminal.ready(url)

        self.assertIsNone(self.terminal.url)
        self.assertEqual(self.announcements, [])
        keys = self.terminal._keys({"job": None, "queue": [], "queue_paused": False})
        self.assertNotIn("O", [key for key, _ in keys])
        self.assertIsNone(self.terminal.snapshot()["url"])

        self.engine.state = "ready"
        self.assertEqual(self.terminal.snapshot()["url"], url)

        self.assertEqual(self.terminal.url, url)
        self.assertEqual(self.announcements, [f"Recast is running on {url}"])
        keys = self.terminal._keys({"job": None, "queue": [], "queue_paused": False})
        self.assertIn("O", [key for key, _ in keys])

    def test_engine_failure_does_not_publish_the_listening_url(self):
        self.terminal.ready("http://127.0.0.1:8600")
        self.engine.state = "error"

        self.assertFalse(self.terminal._publish_url_if_ready())
        self.assertIsNone(self.terminal.url)
        self.assertEqual(self.announcements, [])


class TerminalJobPipelineTest(unittest.TestCase):
    def setUp(self):
        self.backend = Stages(video=True)
        self.job = SimpleNamespace(id="job-1", done=400, total=1000, state="running", stages=self.backend)
        self.watch = Watch(self.job)

    def test_terminal_uses_backend_stage_labels_progress_and_details(self):
        self.backend.set("scan", "running", 0.4, "Scanned 400 of 1,000 frames")
        self.watch.update(self.job)

        rows = self.watch.stages(self.job)

        self.assertEqual([row["name"] for row in rows], ["Scan", "Prepass", "Swap", "Finalize"])
        self.assertEqual(rows[0]["state"], "running")
        self.assertEqual(rows[0]["progress"], 0.4)
        self.assertEqual(rows[0]["note"], "Scanned 400 of 1,000 frames")
        self.assertEqual(rows[1]["state"], "waiting")
        self.assertNotIn("Load the models", [row["name"] for row in rows])

    def test_swap_progress_uses_job_frame_counter(self):
        self.backend.set("swap", "running", 0.0)
        rows = self.watch.stages(self.job)
        swap = next(row for row in rows if row["id"] == "swap")
        self.assertEqual(swap["progress"], 0.4)

    def test_terminal_reports_elapsed_time_for_backend_stage(self):
        self.backend.set("prepass", "running", 0.2)
        rows = self.watch.stages(self.job)
        prepass = next(row for row in rows if row["id"] == "prepass")
        self.assertIsNotNone(prepass["seconds"])
        self.assertGreaterEqual(prepass["seconds"], 0)

    def test_watch_passes_structured_stage_telemetry(self):
        self.backend.set("scan", "running", 0.4, "Scanned 400 / 1,000 frames (600 left)",
                         done=400, total=1000)
        row = self.watch.stages(self.job)[0]
        self.assertEqual((row["done"], row["total"], row["remaining"]), (400, 1000, 600))
        self.assertIsNotNone(row["rate"])
        self.assertIsNotNone(row["eta_s"])


class TerminalDownloadStatusTest(unittest.TestCase):
    def test_engine_download_status_names_the_current_weight_file(self):
        engine, messages = Engine(), []
        engine.on_status = messages.append
        engine._download_status("C:/models/hyperswap_zero.onnx", 1024, 2048, "running")
        self.assertEqual(messages, ["Downloading model weights: hyperswap_zero.onnx"])

    def test_download_progress_and_completion_are_visible(self):
        notes = []
        terminal = Terminal.__new__(Terminal)
        terminal.downloads = {}
        terminal.notes = SimpleNamespace(add=lambda *args: notes.append(args))
        terminal.bell = threading.Event()

        terminal._download("buffalo_l.zip", 1024, 4096, "running")
        active = terminal.downloads["buffalo_l.zip"]
        self.assertEqual((active["done"], active["total"]), (1024, 4096))
        self.assertGreaterEqual(active["speed"], 0)

        terminal._download("buffalo_l.zip", 4096, 4096, "done")
        self.assertNotIn("buffalo_l.zip", terminal.downloads)
        self.assertEqual(notes[0][0:2], ("good", "buffalo_l.zip is downloaded"))

    def test_preparation_state_has_exact_model_detail_and_elapsed_time(self):
        stages = Stages(video=True)
        stages.set_preparing("Compiling TensorRT engine for HyperSwap Zero")
        self.assertEqual(stages.preparing, "Compiling TensorRT engine for HyperSwap Zero")
        self.assertIsNotNone(stages.preparing_since)


if __name__ == "__main__":
    unittest.main()
