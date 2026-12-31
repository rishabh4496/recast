"""Startup defaults and live server thread propagation regressions."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from server.engine import Engine
from server.settings import AppSettings, Store


class SettingsPerfTests(unittest.TestCase):
    def test_model_default_remains_cuda(self):
        self.assertEqual(AppSettings().engine, "cuda")
        self.assertEqual(AppSettings().threads, 3)

    def test_fresh_settings_choose_ready_tensorrt(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch("server.settings.tensorrt_ready", return_value=True):
                settings = Store(Path(folder)).settings
        self.assertEqual(settings.engine, "tensorrt")

    def test_fresh_settings_keep_cuda_when_tensorrt_is_not_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch("server.settings.tensorrt_ready", return_value=False):
                settings = Store(Path(folder)).settings
        self.assertEqual(settings.engine, "cuda")

    def test_legacy_settings_choose_ready_tensorrt(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "settings.json").write_text(json.dumps({"threads": 4}), encoding="utf-8")
            with mock.patch("server.settings.tensorrt_ready", return_value=True):
                settings = Store(Path(folder)).settings
        self.assertEqual(settings.engine, "tensorrt")
        self.assertEqual(settings.threads, 4)

    def test_legacy_settings_keep_cuda_when_tensorrt_is_not_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "settings.json").write_text(json.dumps({"threads": 4}), encoding="utf-8")
            with mock.patch("server.settings.tensorrt_ready", return_value=False):
                settings = Store(Path(folder)).settings
        self.assertEqual(settings.engine, "cuda")

    def test_explicit_engine_choice_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "settings.json").write_text(json.dumps({"engine": "cuda"}), encoding="utf-8")
            with mock.patch("server.settings.tensorrt_ready", return_value=True):
                settings = Store(Path(folder)).settings
        self.assertEqual(settings.engine, "cuda")

    def test_run_syncs_current_threads_after_startup_snapshot(self):
        observed = []
        engine = Engine()
        engine.threads = 8
        engine.runtime_settings = {"threads": 5, "keep_models": True}
        engine.g = SimpleNamespace(execution_threads=5)
        engine.provider = "CUDA"
        engine.core = SimpleNamespace(
            process_mgr=None,
            suggest_execution_threads=lambda: 8,
            batch_process_regular=lambda *args, **kwargs: observed.append(engine.g.execution_threads),
            release_resources=lambda: None,
        )
        engine._apply = lambda *args: setattr(engine.g, "execution_threads", 5)
        engine._mask = lambda *args: None
        engine._expression = lambda *args: None
        options = SimpleNamespace(
            video_codec="libx264", mask_text="", restore_mouth=False, swap_steps=1,
            match_pose=False, source_bank=False, swapper="hyperswap_zero",
            inner_mouth_blend=0.0, expression_strength=0.0, expression_preset="",
            steady_video=False, match_light=0.0)

        engine.run([], Path("output"), options, [], [], lambda _: None)

        self.assertEqual(observed, [8])

    def test_run_keeps_provider_thread_cap(self):
        observed = []
        engine = Engine()
        engine.threads = 8
        engine.runtime_settings = {"threads": 5, "keep_models": True}
        engine.g = SimpleNamespace(execution_threads=5)
        engine.provider = "Dml"
        engine.core = SimpleNamespace(
            process_mgr=None,
            suggest_execution_threads=lambda: 1,
            batch_process_regular=lambda *args, **kwargs: observed.append(engine.g.execution_threads),
            release_resources=lambda: None,
        )
        engine._apply = lambda *args: setattr(engine.g, "execution_threads", 5)
        engine._mask = lambda *args: None
        engine._expression = lambda *args: None
        options = SimpleNamespace(
            video_codec="libx264", mask_text="", restore_mouth=False, swap_steps=1,
            match_pose=False, source_bank=False, swapper="hyperswap_zero",
            inner_mouth_blend=0.0, expression_strength=0.0, expression_preset="",
            steady_video=False, match_light=0.0)

        engine.run([], Path("output"), options, [], [], lambda _: None)

        self.assertEqual(observed, [1])


if __name__ == "__main__":
    unittest.main()
