"""Model manager routes and cleanup, using only small files in a temporary folder."""
import hashlib
import http.server
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import models
from server.models import add_routes
from roop import model_files
from roop import blend
from roop import downloads


BODY = b"model bytes" * 2048


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if hasattr(self.server, "paths"):
            self.server.paths.append(self.path)
        if "fail" in self.path:
            self.send_error(404, "model is missing")
            return
        body = b"slow model" * 1600000 if "slow" in self.path else BODY
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            if "slow" in self.path:
                self.wfile.write(body[:1024 * 1024])
                self.wfile.flush()
                entered = getattr(self.server, "slow_entered", None)
                release = getattr(self.server, "slow_release", None)
                if entered is not None and release is not None:
                    entered.set()
                    release.wait(10)
                self.wfile.write(body[1024 * 1024:])
                self.wfile.flush()
            else:
                self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class ModelsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.models_dir = Path(self.temp.name, "models")
        self.models_dir.mkdir()
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http_thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.http_thread.start()
        self.events = []
        self.app = FastAPI()
        self.engine = SimpleNamespace(lock=threading.Lock(), core=SimpleNamespace(release_resources=lambda: self.released.append(True)))
        self.released = []
        self.ctx = SimpleNamespace(app=self.app, engine=self.engine, on_start=[], on_stop=[], publish=self.events.append)
        add_routes(self.ctx)
        class MarkPhone:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if any(key.lower() == b"x-test-phone" for key, _ in scope.get("headers", ())):
                    scope["recast.phone"] = True
                await self.app(scope, receive, send)

        self.app.add_middleware(MarkPhone)
        self.manager = self.app.state.models
        self.manager.models_dir = self.models_dir
        self.manager.start()
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.manager.close()
        self.http.shutdown()
        self.http.server_close()
        self.http_thread.join(2)
        self.temp.cleanup()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.http.server_port}"

    def wait_for(self, test, seconds=3):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if test():
                return
            time.sleep(0.01)
        self.fail("model manager did not reach the expected state")

    def test_server_import_does_not_load_inference_libraries(self):
        code = "import sys; import server.app; assert 'torch' not in sys.modules; assert 'onnxruntime' not in sys.modules"
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
                                env={**os.environ, "NO_ALBUMENTATIONS_UPDATE": "1"},
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_model_download_sizes_are_rounded_mib(self):
        expected = {"hrffa.onnx": 34, "scrfd_34g_gnkps.onnx": 38, "buffalo_l.zip": 275, "hyperswap_1a_256.onnx": 384,
                    "alphaface_256.onnx": 530, "GPEN-BFR-256.onnx": 72, "GPEN-BFR-512.onnx": 271,
                    "GPEN-BFR-1024.onnx": 272, "GFPGANv1.4.onnx": 324,
                    "CodeFormer/CodeFormerv0.1.onnx": 359, "restoreformer_plus_plus.onnx": 281,
                    "DMDNet.pth": 576, "inswapper_128.onnx": 529, "xseg.onnx": 67, "xseg_2.onnx": 67,
                    "ViT-B-16.pt": 351}
        self.assertEqual({name: model_files.SIZES_MB[name] for name in expected}, expected)

    def test_huggingface_onnx_assets_are_commit_pinned_and_hashed(self):
        revision = "ee7d0fe0c284700192ff11e14ecdab5b40185204"
        files = ("inswapper_128.onnx", "GPEN-BFR-512.onnx", "GFPGANv1.4.onnx",
                 "CodeFormer/CodeFormerv0.1.onnx", "restoreformer_plus_plus.onnx", "xseg.onnx")
        for name in files:
            with self.subTest(name=name):
                self.assertIn(f"/resolve/{revision}/", model_files.URLS[name])
                self.assertRegex(model_files.SHA256[name], r"^[0-9a-f]{64}$")
        self.assertIn(model_files.SHA256["ViT-B-16.pt"], model_files.URLS["ViT-B-16.pt"])

    def test_catalogue_order_standard_and_shared_file_impact(self):
        body = self.client.get("/api/models").json()
        self.assertEqual(body["models_dir"], str(self.models_dir))
        self.assertEqual([model["kind"] for model in body["models"][:4]], ["swappers"] * 4)
        self.assertEqual([model["id"] for model in body["models"][:4]], list(models.SWAPPERS))
        self.assertNotIn("none", [model["id"] for model in body["models"]])
        self.assertTrue(next(model for model in body["models"] if model["id"] == "hyperswap_zero")["standard"])
        xseg = next(model for model in body["models"] if model["kind"] == "masks" and model["id"] == "xseg")
        self.assertEqual(xseg["takes_along"], [{"kind": "masks", "id": "xseg_zero"}])
        self.assertEqual(body["face_finder"], {"bytes": 0})

    def test_missing_models_drive_and_disk_usage_error_keep_catalogue_available(self):
        self.manager.models_dir = self.models_dir / "unplugged" / "models"
        with mock.patch.object(models.shutil, "disk_usage", side_effect=OSError("drive unavailable")):
            response = self.client.get("/api/models")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["models_dir"], str(self.manager.models_dir))
        self.assertEqual(body["disk"]["free"], 0)

    def test_model_progress_resolves_a_symlinked_download_path(self):
        actual = self.models_dir / "GFPGANv1.4.onnx.part"
        alias = self.models_dir / "junction" / "GFPGANv1.4.onnx.part"
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == alias:
                return actual
            return original_resolve(path, *args, **kwargs)

        with mock.patch.object(Path, "resolve", resolve):
            self.manager._download_event(str(alias), 3, 10, "running")
        status = self.manager.downloads[("enhancers", "gfpgan")]
        self.assertEqual(status["done"], 3)
        self.assertGreaterEqual(status["total"], 10)

    def test_clip_download_installs_both_verified_weights_and_delete_removes_both(self):
        cache = Path(self.temp.name, "clip-cache")
        self.http.paths = []
        mask_path = "CLIP/rd64-uni-refined.pth"
        clip_path = "ViT-B-16.pt"
        with mock.patch.dict(os.environ, {"RECAST_CLIP_CACHE_DIR": str(cache)}), \
                mock.patch.dict(model_files.URLS, {mask_path: self.base + "/mask", clip_path: self.base + "/vit"}), \
                mock.patch.dict(model_files.SHA256, {
                    mask_path: hashlib.sha256(BODY).hexdigest(), clip_path: hashlib.sha256(BODY).hexdigest(),
                }):
            answer = self.client.post("/api/models/masks/clip/download")
            self.assertEqual(answer.status_code, 202, answer.text)
            mask_file = self.models_dir / "CLIP" / "rd64-uni-refined.pth"
            base_file = cache / "ViT-B-16.pt"
            until = time.monotonic() + 8
            while not ((mask_file.is_file() and base_file.is_file() and self.manager.active_key is None) or
                       self.manager.errors.get(("masks", "clip")) is not None) and time.monotonic() < until:
                time.sleep(0.01)
            self.assertTrue(mask_file.is_file() and base_file.is_file(),
                            {"errors": self.manager.errors, "requests": self.http.paths, "downloads": self.manager.downloads})
            row = next(item for item in self.client.get("/api/models").json()["models"]
                       if item["kind"] == "masks" and item["id"] == "clip")
            self.assertTrue(row["installed"])
            self.assertEqual(row["bytes"], len(BODY) * 2,
                             {"row": row, "clip_base": str(self.manager._clip_base_path()),
                              "base_bytes": base_file.stat().st_size, "root": str(self.models_dir.resolve())})
            self.assertEqual(row["download_mb"], 0)

            deleted = self.client.delete("/api/models/masks/clip")
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertFalse(mask_file.exists())
            self.assertFalse(base_file.exists())
            row = next(item for item in deleted.json()["models"]
                       if item["kind"] == "masks" and item["id"] == "clip")
            self.assertFalse(row["installed"])

    def test_stop_reaches_the_clip_weights_that_are_kept_outside_the_models_folder(self):
        cache = Path(self.temp.name, "clip-cache")
        with mock.patch.dict(os.environ, {"RECAST_CLIP_CACHE_DIR": str(cache)}):
            self.manager.active_key = ("masks", "clip")
            self.manager.stop_event = threading.Event()
            self.manager._download_event(str(cache / "ViT-B-16.pt.part"), 3, 10, "running")
            self.assertEqual(self.manager.downloads[("masks", "clip")]["done"], 3)
            self.manager.stop_event.set()
            with self.assertRaises(downloads.DownloadStopped):
                self.manager._download_event(str(cache / "ViT-B-16.pt.part"), 4, 10, "running")

    def test_stop_reaches_clip_weights_in_custom_subdir_inside_models_dir(self):
        cache = self.models_dir / "custom-clip-cache"
        with mock.patch.dict(os.environ, {"RECAST_CLIP_CACHE_DIR": str(cache)}):
            self.manager.active_key = ("masks", "clip")
            self.manager.stop_event = threading.Event()
            self.manager._download_event(str(cache / "ViT-B-16.pt.part"), 3, 10, "running")
            self.assertEqual(self.manager.downloads[("masks", "clip")]["done"], 3)
            self.manager.stop_event.set()
            with self.assertRaises(downloads.DownloadStopped):
                self.manager._download_event(str(cache / "ViT-B-16.pt.part"), 4, 10, "running")

    def test_standard_and_uninstalled_models_cannot_be_deleted(self):
        answer = self.client.delete("/api/models/swappers/hyperswap_zero")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("standard setup", answer.json()["detail"])
        answer = self.client.delete("/api/models/enhancers/gfpgan")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("not installed", answer.json()["detail"])
        self.assertEqual(self.client.delete("/api/models/not-a-kind/x").status_code, 404)
        self.assertEqual(self.client.post("/api/models/masks/none/download").status_code, 404)

    def test_models_shared_with_standard_choices_cannot_be_deleted(self):
        for name in ("xseg.onnx", "GPEN-BFR-256.onnx", "GPEN-BFR-1024.onnx"):
            (self.models_dir / name).write_bytes(b"file")
        cases = (("masks", "xseg", "XSeg Zero needs these files."),
                 ("enhancers", "gpen_256", "GPEN Zero needs these files."),
                 ("enhancers", "gpen_1024", "GPEN Zero needs these files."))
        for kind, model_id, reason in cases:
            answer = self.client.delete(f"/api/models/{kind}/{model_id}")
            self.assertEqual(answer.status_code, 409)
            self.assertEqual(answer.json()["detail"], reason)

    def test_queued_job_blocks_delete(self):
        (self.models_dir / "GPEN-BFR-512.onnx").write_bytes(b"file")
        self.app.state.jobs = SimpleNamespace(
            lock=threading.RLock(),
            jobs={"job": SimpleNamespace(state="queued", options=SimpleNamespace(swapper="inswapper", enhancer="gpen", mask="none"))},
        )
        answer = self.client.delete("/api/models/enhancers/gpen")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("queued or running swap", answer.json()["detail"])
        row = next(item for item in self.client.get("/api/models").json()["models"] if item["kind"] == "enhancers" and item["id"] == "gpen")
        self.assertIsNotNone(row["busy"])

    def test_delete_releases_loaded_models_and_removes_fast_copy(self):
        path = self.models_dir / "inswapper_128.onnx"
        path.write_bytes(b"model")
        emap = self.models_dir / "inswapper_128_emap.npy"
        emap.write_bytes(b"emap")
        fast = self.models_dir / "fast"
        fast.mkdir()
        (fast / "inswapper_128.v2-5-1.onnx").write_bytes(b"fast")
        answer = self.client.delete("/api/models/swappers/inswapper")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertFalse(path.exists())
        self.assertFalse(emap.exists())
        self.assertFalse((fast / "inswapper_128.v2-5-1.onnx").exists())
        self.assertEqual(self.released, [True])

    def test_download_runs_and_reports_a_readable_failure(self):
        url = self.base + "/ok"
        with mock.patch.dict(model_files.URLS, {"GFPGANv1.4.onnx": url}), \
             mock.patch.dict(model_files.SHA256, {"GFPGANv1.4.onnx": hashlib.sha256(BODY).hexdigest()}):
            answer = self.client.post("/api/models/enhancers/gfpgan/download")
            self.assertEqual(answer.status_code, 202)
            self.wait_for(lambda: (self.models_dir / "GFPGANv1.4.onnx").is_file())
            row = next(item for item in self.client.get("/api/models").json()["models"] if item["id"] == "gfpgan")
            self.assertTrue(row["installed"])
            self.assertEqual(row["download_mb"], 0)
            again = self.client.post("/api/models/enhancers/gfpgan/download")
            self.assertEqual(again.status_code, 202)
            (self.models_dir / "GFPGANv1.4.onnx").unlink()
        with mock.patch.dict(model_files.URLS, {"GFPGANv1.4.onnx": self.base + "/fail"}):
            answer = self.client.post("/api/models/enhancers/gfpgan/download")
            self.assertEqual(answer.status_code, 202)
            self.wait_for(lambda: self.manager.errors.get(("enhancers", "gfpgan")) is not None)
            self.assertIn("404", self.manager.errors[("enhancers", "gfpgan")])

    def test_waiting_download_can_be_removed(self):
        entered, release = threading.Event(), threading.Event()

        def held_download(*args, **kwargs):
            entered.set()
            release.wait(2)

        with mock.patch.object(model_files, "fetch", side_effect=held_download):
            self.client.post("/api/models/enhancers/codeformer/download")
            self.assertTrue(entered.wait(1))
            self.client.post("/api/models/enhancers/gfpgan/download")
            answer = self.client.delete("/api/models/enhancers/gfpgan/download")
            self.assertEqual(answer.status_code, 200)
            row = next(item for item in answer.json()["models"] if item["id"] == "gfpgan")
            self.assertIsNone(row["download"])
            release.set()
            self.wait_for(lambda: self.manager.active_key is None)

    def test_active_download_can_be_stopped(self):
        entered, release = threading.Event(), threading.Event()
        self.http.slow_entered = entered
        self.http.slow_release = release
        try:
            with mock.patch.dict(model_files.URLS, {"GFPGANv1.4.onnx": self.base + "/slow"}):
                self.client.post("/api/models/enhancers/gfpgan/download")
                self.assertTrue(entered.wait(3), "download did not reach the held response")
                self.wait_for(lambda: self.manager.active_key == ("enhancers", "gfpgan"))
                stopped = self.client.delete("/api/models/enhancers/gfpgan/download")
                self.assertEqual(stopped.status_code, 200)
                status = self.manager.downloads.get(("enhancers", "gfpgan"))
                self.assertIsNotNone(status, "download ended before the held response was released")
                self.assertTrue(status["stop"].is_set(), status)
                release.set()
                self.wait_for(lambda: ("enhancers", "gfpgan") not in self.manager.downloads, seconds=8)
                states = [next(row["download"] for row in event["models"]["models"] if row["id"] == "gfpgan")
                          for event in self.events if event.get("type") == "models"]
                self.assertFalse((self.models_dir / "GFPGANv1.4.onnx").exists(), (self.manager.errors, states))
        finally:
            release.set()
            del self.http.slow_entered
            del self.http.slow_release

    def test_hyperswap_zero_reports_its_build_step(self):
        entered, release = threading.Event(), threading.Event()
        checksums = {name: hashlib.sha256(BODY).hexdigest() for name in blend.PARTS}
        original = blend.make_hyperswap_zero

        def make(folder):
            return original(folder, source=self.base + "/", parts=checksums)

        def build(files, destination):
            entered.set()
            release.wait(2)
            Path(destination).write_bytes(b"zero model")

        with mock.patch.dict(model_files.SHA256, checksums), \
                mock.patch.object(blend, "make_hyperswap_zero", side_effect=make), \
                mock.patch.object(blend, "average", side_effect=build):
            self.client.post("/api/models/swappers/hyperswap_zero/download")
            self.assertTrue(entered.wait(2), self.manager.errors)
            row = next(item for item in self.client.get("/api/models").json()["models"] if item["id"] == "hyperswap_zero")
            self.assertEqual(row["download"]["state"], "building")
            release.set()
            self.wait_for(lambda: (self.models_dir / blend.FILE).is_file())


    def test_clean_removes_only_known_leftovers(self):
        for name in ("hyperswap_zero_256.onnx", "hyperswap_1b_256.onnx", "hyperswap_1c_256.onnx", "buffalo_l.zip",
                     "GFPGANv1.4.onnx.part", "hyperswap_zero_256.onnx.part", "notes.part"):
            (self.models_dir / name).write_bytes(b"data")
        buffalo = self.models_dir / "buffalo_l"
        buffalo.mkdir()
        for name in models.BUFFALO_FILES:
            (buffalo / name).write_bytes(b"data")
        fast = self.models_dir / "fast"
        fast.mkdir()
        (fast / "GPEN-BFR-256.v1-1-1.onnx").write_bytes(b"stale")
        (fast / "GPEN-BFR-256.v2-1-1.onnx.part").write_bytes(b"part")
        from roop import fast_models

        self.assertFalse(fast_models._BUILD_LOCK.locked())
        answer = self.client.get("/api/models").json()
        self.assertEqual(answer["leftovers"]["count"], 7)
        cleaned = self.client.post("/api/models/clean").json()
        self.assertEqual(cleaned["leftovers"], {"bytes": 0, "count": 0})
        self.assertTrue((self.models_dir / "notes.part").exists())
        self.assertFalse((self.models_dir / "hyperswap_1b_256.onnx").exists())
        self.assertFalse((fast / "GPEN-BFR-256.v2-1-1.onnx.part").exists())

    def test_clean_keeps_current_fast_graph_version_and_removes_older_versions(self):
        from roop import fast_models

        original = self.models_dir / "GPEN-BFR-256.onnx"
        original.write_bytes(b"original graph")
        stat = original.stat()
        fast = self.models_dir / "fast"
        fast.mkdir(exist_ok=True)
        tag = f"{stat.st_size:x}-{int(stat.st_mtime):x}"
        current = fast / f"GPEN-BFR-256.v{fast_models._VERSION}-{tag}.onnx"
        old = fast / f"GPEN-BFR-256.v{fast_models._VERSION - 1}-{tag}.onnx"
        current.write_bytes(b"valid current graph")
        old.write_bytes(b"old graph")

        cleaned = self.client.post("/api/models/clean")
        self.assertEqual(cleaned.status_code, 200, cleaned.text)
        self.assertTrue(current.is_file())
        self.assertFalse(old.exists())

    def test_phone_can_read_catalogue_but_not_change_models(self):
        from server.remote import phone_route_allowed

        self.assertTrue(phone_route_allowed("GET", "/api/models"))
        self.assertFalse(phone_route_allowed("POST", "/api/models/enhancers/gfpgan/download"))
        self.assertEqual(self.client.get("/api/models", headers={"x-test-phone": "1"}).status_code, 200)
        self.assertEqual(self.client.post("/api/models/enhancers/gfpgan/download", headers={"x-test-phone": "1"}).status_code, 403)
        self.assertEqual(self.client.delete("/api/models/enhancers/gfpgan", headers={"x-test-phone": "1"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
