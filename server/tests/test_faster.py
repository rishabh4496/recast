"""The optional faster engine: the setting, the session choice with its fallbacks, and the install routes.

No graphics card and no real TensorRT: the native session is a stand-in.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from server.faster import Faster
from server.settings import AppSettings, tensorrt_ready
from server.tests.test_api import ApiCase

FASTER_FILE = Path(__file__).resolve().parent.parent.parent / "app/roop/faster.py"
CUDA = ["CUDAExecutionProvider", "CPUExecutionProvider"]


class Fast:
    """Stands in for roop.trt.TensorRTSession. Like trt.py, it puts its package folder first on sys.path."""
    made, fail_start, fail_run = [], None, None
    label = "fast"

    def __init__(self, model_path, **kwargs):
        sys.path.insert(0, kwargs["package_dir"])
        if Fast.fail_start:
            raise Fast.fail_start
        self.kwargs, self.runs = kwargs, 0
        Fast.made.append(self)

    def run(self, output_names, input_feed):
        self.runs += 1
        if Fast.fail_run:
            raise Fast.fail_run
        return ["fast"]

    def get_inputs(self):
        return ["fast-input"]


class Plain:
    made = 0
    label = "plain"

    def __init__(self):
        Plain.made += 1

    def run(self, output_names, input_feed):
        return ["plain"]

    def get_inputs(self):
        return ["plain-input"]


class SettingsTest(unittest.TestCase):
    def test_engine_defaults_to_cuda(self):
        self.assertEqual(AppSettings().engine, "cuda")

    def test_engine_takes_tensorrt_and_refuses_other_names(self):
        self.assertEqual(AppSettings(engine="tensorrt").engine, "tensorrt")
        with self.assertRaises(ValidationError):
            AppSettings(engine="metal")

    def test_precision_is_mixed_unless_chosen(self):
        self.assertEqual(AppSettings().precision, "mixed")
        self.assertEqual(AppSettings(precision="fp32").precision, "fp32")
        with self.assertRaises(ValidationError):
            AppSettings(precision="int8")


class JointTest(unittest.TestCase):
    def setUp(self):
        Fast.made, Fast.fail_start, Fast.fail_run = [], None, None
        Plain.made = 0
        self.folder = Path(tempfile.mkdtemp())
        self.flags = types.SimpleNamespace(tensorrt_wanted=False)
        pkg = types.ModuleType("roop")
        pkg.globals = self.flags
        trt = types.ModuleType("roop.trt")
        trt.TensorRTSession = Fast
        patcher = mock.patch.dict(sys.modules, {"roop": pkg, "roop.globals": self.flags, "roop.trt": trt})
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location("roop.faster", FASTER_FILE)
        self.faster = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.faster)
        self.path_before = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), self.path_before))

    def installed(self):
        (self.folder / ".recast-setup-tensorrt.json").write_text(json.dumps({}), encoding="utf-8")

    def session(self, providers=CUDA):
        return self.faster.session("models/hrffa.onnx", providers, lambda: Plain(), self.folder)

    def test_off_gives_the_plain_session_and_never_loads_tensorrt(self):
        with mock.patch.object(Fast, "__init__", side_effect=AssertionError("must not be called")):
            self.installed()
            self.assertIsInstance(self.session(), Plain)
        self.assertEqual(self.faster.note, "off")

    def test_not_installed_stays_on_cuda(self):
        self.flags.tensorrt_wanted = True
        self.assertIsInstance(self.session(), Plain)
        self.assertEqual(self.faster.note, "not installed")
        self.assertEqual(Fast.made, [])

    def test_cpu_only_models_never_use_the_faster_engine(self):
        self.flags.tensorrt_wanted = True
        self.installed()
        self.assertIsInstance(self.session(["CPUExecutionProvider"]), Plain)
        self.assertEqual(Fast.made, [])

    def test_installed_uses_the_faster_session_and_restores_sys_path(self):
        self.flags.tensorrt_wanted = True
        self.installed()
        session = self.session()
        self.assertIsInstance(session, self.faster._Fallback)
        self.assertEqual(sys.path, self.path_before)
        self.assertEqual(self.faster.note, "on")
        kwargs = Fast.made[0].kwargs
        self.assertEqual(kwargs["precision"], "MIXED")
        self.assertEqual(kwargs["runtime_module"], "tensorrt_rtx")
        self.assertEqual(kwargs["package_dir"], self.folder)
        self.assertEqual(session.run(None, {}), ["fast"])
        self.assertEqual(session.get_inputs(), ["fast-input"])
        self.assertEqual(Plain.made, 0)

    def test_a_session_that_will_not_start_falls_back_and_restores_sys_path(self):
        self.flags.tensorrt_wanted = True
        self.installed()
        Fast.fail_start = RuntimeError("no bindings")
        self.assertIsInstance(self.session(), Plain)
        self.assertEqual(self.faster.note, "could not start: no bindings")
        self.assertEqual(sys.path, self.path_before)

    def test_a_failing_run_moves_that_model_to_cuda_for_good(self):
        self.flags.tensorrt_wanted = True
        self.installed()
        session = self.session()
        Fast.fail_run = RuntimeError("out of memory")
        self.assertEqual(session.run(None, {}), ["plain"])
        self.assertEqual(self.faster.note, "stopped: out of memory")
        Fast.fail_run = None
        self.assertEqual(session.run(None, {}), ["plain"])
        self.assertEqual(Fast.made[0].runs, 1)
        self.assertEqual(Plain.made, 1)

    def test_other_attributes_come_from_the_active_session(self):
        self.flags.tensorrt_wanted = True
        self.installed()
        session = self.session()
        self.assertEqual(session.label, "fast")
        Fast.fail_run = RuntimeError("out of memory")
        session.run(None, {})
        self.assertEqual(session.label, "plain")


class FasterInstallerTest(unittest.TestCase):
    def test_install_log_uses_data_override(self):
        data = self.root / "writable"
        with mock.patch.dict(os.environ, RECAST_DATA=str(data)), mock.patch("server.faster.subprocess.Popen") as popen:
            Faster(self.root).install()
        self.assertEqual(popen.call_args.kwargs["env"]["RECAST_DATA"], str(data.resolve()))
        self.assertTrue((data / "logs/faster-engine.log").is_file())
        self.assertFalse((self.root / "data").exists())

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)

    def test_install_runs_the_setup_step_in_its_own_process_and_logs(self):
        installer = Faster(self.root)
        with mock.patch("server.faster.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            installer.install()
        command = popen.call_args.args[0]
        self.assertEqual(command[1:], ["-m", "server.setup", "--tensorrt"])
        self.assertTrue((self.root / "data/logs/faster-engine.log").is_file())
        self.assertTrue(installer.busy())

    def test_a_second_change_while_busy_is_refused(self):
        installer = Faster(self.root)
        with mock.patch("server.faster.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            installer.install()
            with self.assertRaises(RuntimeError):
                installer.remove()
        self.assertEqual(popen.call_count, 1)

    def test_remove_uses_the_remove_flag_and_is_not_installed_on_an_empty_folder(self):
        installer = Faster(self.root)
        self.assertFalse(installer.installed())
        with mock.patch("server.faster.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = 0
            installer.remove()
        self.assertEqual(popen.call_args.args[0][-1], "--remove-tensorrt")
        self.assertFalse(installer.busy())


class FasterRoutesTest(ApiCase):
    def test_file_and_launch_failures_are_reported(self):
        for action in ("install", "remove"):
            with mock.patch.object(Faster, action, side_effect=OSError("no access")):
                response = self.client.post("/api/faster/" + action)
                self.assertEqual(response.status_code, 503)
                self.assertIn("no access", response.json()["detail"])

    def test_settings_report_the_faster_engine(self):
        with mock.patch.object(Faster, "installed", return_value=False):    # it may really be installed here
            info = self.client.get("/api/settings").json()
        self.assertEqual(info["engine"], "tensorrt" if tensorrt_ready() else "cuda")
        self.assertFalse(info["faster_installed"])
        self.assertFalse(info["faster_busy"])
        self.assertEqual(info["faster_note"], "off")

    def test_engine_choice_is_saved_and_checked(self):
        self.assertEqual(self.client.patch("/api/settings", json={"engine": "tensorrt"}).status_code, 200)
        self.assertEqual(self.engine.engine_choice, "tensorrt")
        self.assertEqual(self.client.patch("/api/settings", json={"engine": "metal"}).status_code, 422)
        self.assertEqual(self.engine.engine_choice, "tensorrt")

    def test_engine_settings_survive_restart_and_are_applied(self):
        wanted = {"threads": 6, "keep_models": False, "engine": "tensorrt", "precision": "fp16"}
        self.assertEqual(self.client.patch("/api/settings", json=wanted).status_code, 200)
        from server.tests.test_api import FakeEngine, LOCAL
        from server.app import create_app
        from fastapi.testclient import TestClient
        self.client.__exit__(None, None, None)
        engine = FakeEngine()
        self.client = TestClient(create_app(engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        while engine.state == "starting":
            time.sleep(0.01)
        self.assertEqual((engine.threads, engine.keep_models, engine.engine_choice, engine.precision),
                         (6, False, "tensorrt", "fp16"))
        settings = self.client.get("/api/settings").json()
        self.assertEqual({key: settings[key] for key in wanted}, wanted)

    def test_install_and_remove_go_through_the_installer(self):
        with mock.patch.object(Faster, "install") as install, mock.patch.object(Faster, "remove") as remove:
            self.assertEqual(self.client.post("/api/faster/install").status_code, 200)
            self.assertEqual(self.client.post("/api/faster/remove").status_code, 200)
        install.assert_called_once_with()
        remove.assert_called_once_with()

    def test_busy_installer_answers_409(self):
        with mock.patch.object(Faster, "install", side_effect=RuntimeError("being changed already")):
            response = self.client.post("/api/faster/install")
        self.assertEqual(response.status_code, 409)
        self.assertIn("being changed already", response.text)

    def test_a_running_engine_blocks_install_and_remove(self):
        self.engine.faster = "on"
        with mock.patch.object(Faster, "install") as install, mock.patch.object(Faster, "remove") as remove:
            self.assertEqual(self.client.post("/api/faster/install").status_code, 409)
            self.assertEqual(self.client.post("/api/faster/remove").status_code, 409)
        install.assert_not_called()
        remove.assert_not_called()

    def test_removal_is_blocked_when_live_engine_can_still_create_tensorrt_sessions(self):
        self.engine.g.tensorrt_wanted = True
        self.engine.faster = "not installed"
        with mock.patch.object(Faster, "installed", return_value=True), mock.patch.object(Faster, "remove") as remove:
            settings = self.client.get("/api/settings").json()
            self.assertFalse(settings["faster_can_remove"])
            response = self.client.post("/api/faster/remove")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Choose CUDA and restart", response.json()["detail"])
        remove.assert_not_called()

    def test_removal_is_blocked_while_the_engine_is_starting(self):
        self.engine.state = "starting"
        with mock.patch.object(Faster, "remove") as remove:
            settings = self.client.get("/api/settings").json()
            self.assertFalse(settings["faster_can_remove"])
            response = self.client.post("/api/faster/remove")
        self.assertEqual(response.status_code, 409)
        self.assertIn("finish starting", response.json()["detail"])
        remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
