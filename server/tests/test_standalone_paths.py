"""Server model and health reporting behavior in a standalone install."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import options
from server.app import create_app, parse_initial_model_picks
from server.engine import Engine
from server.models import Models, add_routes
from server.settings import tensorrt_ready
from server.tests.test_api import ApiCase, LOCAL


class StandalonePathTests(unittest.TestCase):
    def test_catalogue_uses_dynamic_models_dir_and_preserves_online_clip_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            clip = models / "CLIP"
            clip.mkdir(parents=True)
            (clip / "rd64-uni-refined.pth").touch()
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models)}, clear=False):
                os.environ.pop("RECAST_OFFLINE", None)
                os.environ.pop("RECAST_CLIP_CACHE_DIR", None)
                row = next(item for item in options.catalogue()["masks"] if item["id"] == "clip")
                self.assertTrue(row["installed"])
                os.environ["RECAST_OFFLINE"] = "1"
                row = next(item for item in options.catalogue()["masks"] if item["id"] == "clip")
                self.assertFalse(row["installed"])
                (clip / "ViT-B-16.pt").touch()
                row = next(item for item in options.catalogue()["masks"] if item["id"] == "clip")
                self.assertTrue(row["installed"])

    def test_default_model_dir_still_observes_module_constant_patches(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder, "CLIP")
            clip.mkdir()
            (clip / "rd64-uni-refined.pth").touch()
            with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(options, "MODELS_DIR", folder):
                os.environ.pop("RECAST_MODELS_DIR", None)
                os.environ.pop("RECAST_OFFLINE", None)
                os.environ.pop("RECAST_CLIP_CACHE_DIR", None)
                self.assertEqual(options.get_models_dir(), str(Path(folder).resolve()))
                self.assertTrue(next(item for item in options.catalogue()["masks"] if item["id"] == "clip")["installed"])

    def test_installer_model_pack_choices_are_allowlisted(self):
        self.assertEqual(
            parse_initial_model_picks("swappers/inswapper,../outside,enhancers/dmdnet,unknown/model"),
            [("swappers", "inswapper"), ("enhancers", "dmdnet")],
        )

    def test_explicit_clip_cache_is_required_when_configured(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            clip = models / "CLIP"
            clip.mkdir(parents=True)
            (clip / "rd64-uni-refined.pth").touch()
            cache = Path(folder, "clip-cache")
            cache.mkdir()
            with mock.patch.dict(os.environ, {
                "RECAST_MODELS_DIR": str(models), "RECAST_CLIP_CACHE_DIR": str(cache),
            }):
                row = next(item for item in options.catalogue()["masks"] if item["id"] == "clip")
                self.assertFalse(row["installed"])
                (cache / "ViT-B-16.pt").touch()
                row = next(item for item in options.catalogue()["masks"] if item["id"] == "clip")
                self.assertTrue(row["installed"])

    def test_models_default_tracks_environment_and_explicit_override_is_stable(self):
        app = FastAPI()
        ctx = SimpleNamespace(app=app, engine=SimpleNamespace(), on_start=[], on_stop=[])
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": first}):
                manager = Models(ctx)
                explicit = Models(ctx, models_dir=second)
                self.assertEqual(manager.models_dir, Path(first))
                self.assertEqual(explicit.models_dir, Path(second))
                os.environ["RECAST_MODELS_DIR"] = second
                self.assertEqual(manager.models_dir, Path(second))
                self.assertEqual(explicit.models_dir, Path(second))

    def test_remove_silently_skips_missing_or_read_only_files(self):
        path = Path("read-only-models", "weight.onnx")
        with mock.patch.object(Path, "unlink", autospec=True, side_effect=FileNotFoundError()):
            Models._remove(path)
            Models._remove(path, ignore_errors=True)
        for error in (PermissionError(), OSError()):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(Path, "unlink", autospec=True, side_effect=error):
                with self.assertRaises(type(error)):
                    Models._remove(path)
                Models._remove(path, ignore_errors=True)
        ctx = SimpleNamespace(app=FastAPI(), engine=SimpleNamespace(lock=threading.Lock()),
                              on_start=[], on_stop=[], publish=lambda _: None)
        manager = Models(ctx, models_dir=Path("read-only-models"))
        for error in (PermissionError(), OSError()):
            with self.subTest(clean=type(error).__name__), \
                    mock.patch.object(Models, "_disk", return_value={"leftovers": [("weight.onnx", 0)]}), \
                    mock.patch.object(Path, "unlink", autospec=True, side_effect=error), \
                    mock.patch.object(Models, "_publish"), \
                    mock.patch.object(Models, "info", return_value={}):
                manager.clean()

    def test_models_endpoint_checks_offline_clip_weights_from_resolved_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            clip = models / "CLIP"
            clip.mkdir(parents=True)
            (clip / "rd64-uni-refined.pth").touch()
            app = FastAPI()
            ctx = SimpleNamespace(app=app, engine=SimpleNamespace(), on_start=[], on_stop=[], publish=lambda _: None)
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models), "RECAST_OFFLINE": "1"}):
                add_routes(ctx)
                client = TestClient(app)
                row = next(item for item in client.get("/api/models").json()["models"]
                           if item["kind"] == "masks" and item["id"] == "clip")
                self.assertFalse(row["installed"])
                (clip / "ViT-B-16.pt").touch()
                row = next(item for item in client.get("/api/models").json()["models"]
                           if item["kind"] == "masks" and item["id"] == "clip")
                self.assertTrue(row["installed"])

    def test_model_inspection_follows_fast_cache_after_models_folder_is_read_only(self):
        from roop import fast_models

        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            data = Path(folder, "data")
            models.mkdir()
            fallback = data / "fast_models"
            fallback.mkdir(parents=True)
            stale = fallback / "GPEN-BFR-256.v1-1-1.onnx"
            stale.write_bytes(b"stale")
            app = FastAPI()
            ctx = SimpleNamespace(app=app, engine=SimpleNamespace(), on_start=[], on_stop=[])
            real_probe = tempfile.NamedTemporaryFile

            def probe(*args, **kwargs):
                if Path(kwargs["dir"]) == models / "fast":
                    raise PermissionError("write denied by ACL")
                return real_probe(*args, **kwargs)

            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models), "RECAST_DATA": str(data)}), \
                    mock.patch.object(fast_models.os, "access", return_value=True), \
                    mock.patch.object(fast_models.tempfile, "NamedTemporaryFile", side_effect=probe):
                inspected = Models(ctx)._disk(force=True)
            self.assertEqual(inspected["leftovers"], [("fast/GPEN-BFR-256.v1-1-1.onnx", len(b"stale"))])

    def test_tensorrt_readiness_uses_environment_package_before_checkout_path(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"RECAST_TRT_PACKAGE_DIR": folder}), \
                mock.patch("server.setup.tensorrt_satisfied", return_value=True) as satisfied:
            self.assertTrue(tensorrt_ready())
            self.assertEqual(satisfied.call_args.args[0], Path(folder))


class DesktopHealthTests(ApiCase):
    def test_create_app_adds_the_bundled_ffmpeg_directory_to_path(self):
        with tempfile.TemporaryDirectory() as folder:
            ffmpeg_dir = Path(folder, "bin")
            ffmpeg_dir.mkdir()
            (ffmpeg_dir / "ffmpeg.exe").touch()
            with mock.patch.dict(os.environ, {"RECAST_FFMPEG_DIR": str(ffmpeg_dir), "PATH": ""}):
                create_app(Engine(), Path(folder, "data"))
                self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(ffmpeg_dir))

    def test_health_and_websocket_engine_info_report_standalone(self):
        with mock.patch.dict(os.environ, {"RECAST_STANDALONE": "yes", "RECAST_OFFLINE": "on"}):
            health = self.client.get("/api/desktop/health")
            self.assertEqual(health.status_code, 200, health.text)
            body = health.json()
            self.assertEqual(body["version"], "0.4.5")
            self.assertEqual(body["engine_state"], self.engine.state)
            self.assertTrue(body["standalone"])
            self.assertEqual(body["pid"], os.getpid())
            with self.client.websocket_connect(LOCAL.replace("http", "ws") + "/api/events") as socket:
                hello = socket.receive_json()
            self.assertTrue(hello["engine"]["standalone"])
            self.assertTrue(hello["engine"]["offline"])

    def test_storage_uses_the_current_models_folder_override(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            models.mkdir()
            (models / "weight.onnx").write_bytes(b"weight")
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models)}):
                response = self.client.get("/api/storage")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["models"], {"count": 1, "bytes": len(b"weight")})


if __name__ == "__main__":
    unittest.main()
