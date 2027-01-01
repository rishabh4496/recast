"""An interrupted model download must never look like a finished one."""
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from roop import downloads, model_files, utilities
from roop.utilities import DownloadStopped, conditional_download

BODY = os.urandom(3 * 1024 * 1024)


class Handler(http.server.BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        self.send_response(200)
        if "unsized" not in self.path:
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

    def test_download_of_unstated_size(self):
        conditional_download(self.dir.name, [f"{self.base}/unsized.onnx"])
        self.assertEqual(Path(self.dir.name, "unsized.onnx").read_bytes(), BODY)

    def test_another_file_than_the_expected_one_is_not_kept(self):
        file = "scrfd_34g_gnkps.onnx"
        fetch = lambda: model_files.fetch(file, folder=self.dir.name, urls={file: f"{self.base}/page.html"})
        with self.assertRaises(OSError):
            fetch()
        self.assertEqual(os.listdir(self.dir.name), [])
        with mock.patch.dict(model_files.SHA256, {file: hashlib.sha256(BODY).hexdigest()}):
            fetch()
            self.assertEqual(Handler.hits, 2)
            fetch()
            self.assertEqual(Handler.hits, 2)
            Path(self.dir.name, file).write_bytes(b"broken")     # a damaged one is fetched again
            fetch()
        self.assertEqual(Path(self.dir.name, file).read_bytes(), BODY)

    def test_every_model_download_url_has_a_valid_pinned_sha256(self):
        missing = sorted(set(model_files.URLS) - set(model_files.SHA256))
        malformed = sorted(
            file for file in model_files.URLS
            if file in model_files.SHA256
            and (len(model_files.SHA256[file]) != 64
                 or any(character not in "0123456789abcdef" for character in model_files.SHA256[file]))
        )
        self.assertEqual(missing, [], f"model downloads without SHA-256 pins: {missing}")
        self.assertEqual(malformed, [], f"model files with malformed SHA-256 pins: {malformed}")

    def test_bootstrapper_manifest_matches_the_app_model_sources_and_checksums(self):
        root = Path(__file__).resolve().parents[2]
        manifest_path = root / "packaging" / "bootstrapper" / "model-assets.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assets = {asset["path"]: asset for asset in manifest["assets"]}

        expected_paths = {
            ("CLIP/ViT-B-16.pt" if file == "ViT-B-16.pt" else file)
            for file in model_files.URLS
        } | {"transnetv2.onnx"}
        self.assertEqual(set(assets), expected_paths)
        for file, url in model_files.URLS.items():
            path = "CLIP/ViT-B-16.pt" if file == "ViT-B-16.pt" else file
            self.assertEqual(assets[path]["url"], url, path)
            self.assertEqual(assets[path]["sha256"], model_files.SHA256[file], path)
            self.assertGreater(assets[path]["bytes"], 0, path)

        from roop import shots
        self.assertEqual(assets["transnetv2.onnx"]["url"], shots.URL)
        self.assertEqual(assets["transnetv2.onnx"]["sha256"], shots.SHA256)
        for file in manifest["recommended"]:
            self.assertIn(file, assets)
        for picks in manifest["optional"].values():
            for file in picks:
                self.assertIn(file, assets)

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
