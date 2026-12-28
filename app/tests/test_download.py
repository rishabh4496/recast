"""An interrupted model download must never look like a finished one."""
import http.server
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from roop import downloads, utilities
from roop.utilities import DownloadStopped, conditional_download

BODY = os.urandom(3 * 1024 * 1024)


class Handler(http.server.BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY[: len(BODY) // 2] if "cut" in self.path else BODY)

    def log_message(self, *args):
        pass


class DownloadTest(unittest.TestCase):
    def setUp(self):
        Handler.hits = 0
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def test_complete_download_is_saved_once(self):
        for _ in range(2):
            conditional_download(self.dir.name, [f"{self.base}/ok.onnx"])
        self.assertEqual(Path(self.dir.name, "ok.onnx").read_bytes(), BODY)
        self.assertEqual(Handler.hits, 1)

    def test_file_can_get_another_name(self):
        conditional_download(self.dir.name, [f"{self.base}/ok.onnx"], ["mine.onnx"])
        self.assertEqual(os.listdir(self.dir.name), ["mine.onnx"])

    def test_interrupted_download_leaves_nothing_behind(self):
        with self.assertRaises(OSError):
            conditional_download(self.dir.name, [f"{self.base}/cut.onnx"])
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_two_threads_share_one_download(self):
        errors = []

        def download():
            try:
                conditional_download(self.dir.name, [f"{self.base}/same.onnx"])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=download) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        self.assertFalse(errors)
        self.assertEqual(Path(self.dir.name, "same.onnx").read_bytes(), BODY)
        self.assertEqual(Handler.hits, 1)

    def test_listener_can_stop_and_temporary_file_is_removed(self):
        events = []

        def stop(path, received, total, state):
            events.append((Path(path).name, received, total, state))
            if state == "running":
                raise DownloadStopped("Stopped by test")

        utilities.download_listeners.append(stop)
        try:
            with self.assertRaises(DownloadStopped):
                conditional_download(self.dir.name, [f"{self.base}/stop.onnx"])
        finally:
            utilities.download_listeners.remove(stop)
        self.assertEqual(os.listdir(self.dir.name), [])
        self.assertEqual([event[3] for event in events], ["running", "failed"])

    def test_download_checks_free_space_before_writing(self):
        free = SimpleNamespace(free=1)
        self.assertIs(downloads.download_listeners, utilities.download_listeners)
        with mock.patch.object(downloads.shutil, "disk_usage", return_value=free):
            with self.assertRaisesRegex(OSError, "not enough free disk space"):
                conditional_download(self.dir.name, [f"{self.base}/space.onnx"])
        self.assertEqual(os.listdir(self.dir.name), [])


if __name__ == "__main__":
    unittest.main()
