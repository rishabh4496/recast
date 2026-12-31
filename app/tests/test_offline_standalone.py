"""Offline and relocatable path behavior for the standalone backend."""
import os
import importlib
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from clip import clip  # noqa: E402
from roop import downloads, fast_models, faster, ffmpeg_writer, model_files, scan_source, util_ffmpeg, utilities  # noqa: E402


class StandaloneAppTests(unittest.TestCase):
    def test_model_and_tensorrt_package_paths_follow_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            package = Path(folder, "tensorrt")
            with mock.patch.dict(os.environ, {
                "RECAST_MODELS_DIR": str(models),
                "RECAST_TRT_PACKAGE_DIR": str(package),
            }):
                self.assertEqual(utilities.models_dir(), str(models.resolve()))
                self.assertEqual(utilities.trt_package_dir(), str(package.resolve()))
                self.assertEqual(utilities.resolve_relative_path("../models/CLIP/ViT-B-16.pt"),
                                 str(models / "CLIP" / "ViT-B-16.pt"))
                self.assertEqual(utilities.resolve_relative_path("../optional/tensorrt-rtx"), str(package.resolve()))

    def test_model_file_fetch_uses_environment_and_keeps_explicit_folder_override(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            explicit = Path(folder, "explicit")
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models)}):
                self.assertEqual(model_files.path_for("hrffa.onnx"), str(models / "hrffa.onnx"))
                self.assertEqual(model_files.path_for("hrffa.onnx", explicit), str(explicit / "hrffa.onnx"))

    def test_ffmpeg_discovery_is_used_by_processing_helpers(self):
        with tempfile.TemporaryDirectory() as folder:
            ffmpeg_dir = Path(folder, "bin")
            ffmpeg_dir.mkdir()
            ffmpeg = ffmpeg_dir / "ffmpeg.exe"
            ffprobe = ffmpeg_dir / "ffprobe.exe"
            ffmpeg.touch()
            ffprobe.touch()
            with mock.patch.dict(os.environ, {"RECAST_FFMPEG_DIR": str(ffmpeg_dir), "PATH": ""}):
                importlib.reload(ffmpeg_writer)
                self.assertEqual(utilities.ffmpeg_executable("ffmpeg"), str(ffmpeg))
                self.assertEqual(utilities.ffmpeg_executable("ffprobe"), str(ffprobe))
                self.assertEqual(utilities.ensure_bundled_ffmpeg_on_path(), str(ffmpeg_dir))
                utilities.ensure_bundled_ffmpeg_on_path()
                self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(ffmpeg_dir))
                self.assertEqual(os.environ["PATH"].split(os.pathsep).count(str(ffmpeg_dir)), 1)
                self.assertEqual(scan_source._command("source.mp4", 1, (64, 48), None, False)[0], str(ffmpeg))
                self.assertEqual(ffmpeg_writer.FFMPEG_BINARY, str(ffmpeg))
                with mock.patch.object(util_ffmpeg.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=b"")) as run:
                    self.assertTrue(util_ffmpeg.run_ffmpeg(["-version"], copy=True))
                self.assertEqual(run.call_args.args[0][0], str(ffmpeg))
                with mock.patch.object(util_ffmpeg.subprocess, "run", return_value=mock.Mock(stdout=b"25\n")) as run:
                    self.assertEqual(util_ffmpeg._probe("video.mp4", "stream=r_frame_rate"), ["25"])
                self.assertEqual(run.call_args.args[0][0], str(ffprobe))
                importlib.reload(ffmpeg_writer)

    def test_offline_model_download_fails_before_network_access(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"RECAST_OFFLINE": "1"}), \
                mock.patch.object(downloads.urllib.request, "urlopen") as urlopen:
            self.assertTrue(downloads.is_offline_mode())
            with self.assertRaises(downloads.OfflineModeError):
                downloads._download_file("https://example.test/model", str(Path(folder, "model.onnx")))
            urlopen.assert_not_called()

    def test_clip_offline_download_uses_bundled_cache_and_blocks_missing_or_bad_files(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            cache = models / "CLIP"
            cache.mkdir(parents=True)
            bundled = cache / "ViT-B-16.pt"
            content = b"already bundled"
            bundled.write_bytes(content)
            url = f"https://example.test/{hashlib.sha256(content).hexdigest()}/ViT-B-16.pt"
            model_name = "ViT-B/16"
            with mock.patch.dict(clip._MODELS, {model_name: url}):
                with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models), "RECAST_OFFLINE": "1"}):
                    self.assertEqual(clip._default_download_root(), str(cache))
                    self.assertEqual(clip._download(url, str(cache)), str(bundled))
                    bundled.unlink()
                    with mock.patch.object(clip.urllib.request, "urlopen") as urlopen:
                        with self.assertRaises(OSError):
                            clip._download(url, str(cache))
                        urlopen.assert_not_called()
                    bad = cache / "ViT-B-16.pt"
                    bad.write_bytes(b"wrong checksum")
                    with mock.patch.object(clip.urllib.request, "urlopen") as urlopen:
                        with self.assertWarns(UserWarning), self.assertRaises(OSError):
                            clip._download(url, str(cache))
                        urlopen.assert_not_called()

    def test_clip_cache_uses_the_requested_model_filename_when_online(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            cache = models / "CLIP"
            cache.mkdir(parents=True)
            (cache / "RN50.pt").touch()
            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models)}):
                os.environ.pop("RECAST_OFFLINE", None)
                os.environ.pop("RECAST_CLIP_CACHE_DIR", None)
                self.assertEqual(clip._default_download_root("RN50.pt"), str(cache))

    def test_fast_models_and_tensorrt_cache_choose_writable_data_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            data = Path(folder, "data")
            package = Path(folder, "package")
            package.mkdir()
            env = {"RECAST_MODELS_DIR": str(models), "RECAST_DATA": str(data)}
            blocked = {models / "fast", package / "cache"}
            real_probe = tempfile.NamedTemporaryFile

            def probe(*args, **kwargs):
                if Path(kwargs["dir"]) in blocked:
                    raise PermissionError("write denied by ACL")
                return real_probe(*args, **kwargs)

            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(fast_models.os, "access", return_value=True), \
                    mock.patch.object(fast_models.tempfile, "NamedTemporaryFile", side_effect=probe):
                self.assertEqual(fast_models._fast_models_dir(), str(data / "fast_models"))
                self.assertEqual(faster.trt_cache_dir(str(package)), str(data / "trt-cache"))

    def test_explicit_fast_and_tensorrt_cache_directories_win(self):
        with tempfile.TemporaryDirectory() as folder:
            fast = Path(folder, "fast")
            trt = Path(folder, "trt")
            with mock.patch.dict(os.environ, {
                "RECAST_FAST_MODELS_DIR": str(fast),
                "RECAST_TRT_CACHE_DIR": str(trt),
            }):
                self.assertEqual(fast_models._fast_models_dir(), str(fast.resolve()))
                self.assertEqual(faster.trt_cache_dir(folder), str(trt.resolve()))

    def test_inswapper_matrix_falls_back_when_bundled_model_folder_cannot_be_written(self):
        import numpy as np
        from roop.processors import FaceSwapInsightFace

        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            data = Path(folder, "data")
            fast = Path(folder, "fast")
            models.mkdir()
            matrix = np.eye(2, dtype=np.float32)
            real_save = np.save

            def save(path, values):
                if Path(path.name).parent in {models, fast}:
                    raise PermissionError("write denied by ACL")
                return real_save(path, values)

            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models), "RECAST_DATA": str(data)}), \
                    mock.patch.dict(os.environ, {"RECAST_FAST_MODELS_DIR": str(fast)}), \
                    mock.patch("roop.processors.FaceSwapInsightFace.onnx.load", return_value=mock.Mock(
                        graph=mock.Mock(initializer=[object()]))), \
                    mock.patch("roop.processors.FaceSwapInsightFace.onnx.numpy_helper.to_array", return_value=matrix), \
                    mock.patch("roop.processors.FaceSwapInsightFace.np.save", side_effect=save), \
                    mock.patch("roop.processors.FaceSwapInsightFace.os.access", return_value=True):
                actual = FaceSwapInsightFace.FaceSwapInsightFace._inswapper_matrix("inswapper.onnx")
            np.testing.assert_array_equal(actual, matrix)
            self.assertTrue((data / "fast_models" / "inswapper_128_emap.npy").is_file())

    def test_inswapper_matrix_reads_data_cache_before_loading_bundled_model(self):
        import numpy as np
        from roop.processors import FaceSwapInsightFace

        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            fast = Path(folder, "fast")
            data_cache = Path(folder, "data", "fast_models", "inswapper_128_emap.npy")
            models.mkdir()
            data_cache.parent.mkdir(parents=True)
            expected = np.eye(2, dtype=np.float32)
            np.save(data_cache, expected)
            with mock.patch.dict(os.environ, {
                "RECAST_MODELS_DIR": str(models),
                "RECAST_FAST_MODELS_DIR": str(fast),
                "RECAST_DATA": str(data_cache.parents[1]),
            }), mock.patch("roop.processors.FaceSwapInsightFace.onnx.load") as load_model, \
                    mock.patch("roop.processors.FaceSwapInsightFace.os.access", return_value=True):
                actual = FaceSwapInsightFace.FaceSwapInsightFace._inswapper_matrix("inswapper.onnx")
            np.testing.assert_array_equal(actual, expected)
            load_model.assert_not_called()

    def test_fast_graph_write_error_retries_in_data_cache(self):
        import onnx

        with tempfile.TemporaryDirectory() as folder:
            models = Path(folder, "models")
            data = Path(folder, "data")
            models.mkdir()
            original = models / "sample.onnx"
            original.write_bytes(b"model")
            graph = object()

            def save(_model, path):
                if Path(path).parent == models / "fast":
                    raise PermissionError("read-only")
                Path(path).write_bytes(b"rewritten")

            with mock.patch.dict(os.environ, {"RECAST_MODELS_DIR": str(models), "RECAST_DATA": str(data)}), \
                    mock.patch.dict(fast_models._REWRITES, {"sample.onnx": lambda _model: graph}), \
                    mock.patch.object(onnx, "load", return_value=graph), \
                    mock.patch.object(onnx, "save", side_effect=save):
                result = fast_models._fast_file(str(original), "sample.onnx")
            self.assertEqual(Path(result).parent, data / "fast_models")
            self.assertEqual(Path(result).read_bytes(), b"rewritten")


if __name__ == "__main__":
    unittest.main()
