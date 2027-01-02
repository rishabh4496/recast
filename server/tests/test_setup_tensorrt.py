"""Tests for the optional TensorRT RTX folder in the setup runner."""

import contextlib
import io
import os
import re
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from server import setup
from server.tests.test_setup import QuietScreen, SetupFixture


class RecordingExecutor:
    def __init__(self, code=0, lines=()):
        self.calls = []
        self.code = code
        self.lines = list(lines)

    def __call__(self, command, cwd):
        self.calls.append(list(command))
        return setup.CommandResult(self.code, list(self.lines))


class CollectingScreen(QuietScreen):
    def __init__(self):
        self.lines = []

    def output(self, step, line):
        self.lines.append(f"  {step}   {line}")


def fake_install(target, runtime_version=None):
    """Write the dist-info folders pip would leave behind for the pinned packages."""
    runtime_version = tuple((runtime_version or setup.sys.version_info)[:2])
    for requirement in setup.TENSORRT_PACKAGES:
        name, _, version = requirement.partition("==")
        version = version or "1.0"
        info = Path(target) / f"{re.sub(r'[-.]+', '_', name)}-{version}.dist-info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    bindings = Path(target) / "tensorrt_rtx_bindings"
    bindings.mkdir(parents=True, exist_ok=True)
    (bindings / f"tensorrt_rtx.cp{runtime_version[0]}{runtime_version[1]}-win_amd64.pyd").write_bytes(b"binding")


class TensorRTRemovalTests(unittest.TestCase):
    def test_remove_detaches_folder_before_cleanup_can_partially_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / setup.TENSORRT_DIR
            bindings = target / "tensorrt_rtx_bindings"
            bindings.mkdir(parents=True)
            (bindings / "locked.pyd").write_bytes(b"binding")
            with mock.patch.object(setup.shutil, "rmtree", side_effect=PermissionError("locked DLL")):
                self.assertEqual(setup.remove_tensorrt(folder), 1)
            self.assertFalse(target.exists())
            quarantine = list(target.parent.glob(".recast-tensorrt-remove-*"))
            self.assertEqual(len(quarantine), 1)
            self.assertTrue((quarantine[0] / "tensorrt_rtx_bindings" / "locked.pyd").is_file())


class TensorRTTests(SetupFixture):
    def test_engine_setup_writes_to_the_data_folder_without_rotating_the_installer_log(self):
        data = self.root / "writable"
        installer = self.write("writable/logs/setup.log", "installer")
        runner = self.runner(executor=RecordingExecutor())
        runner.tensorrt = True
        with mock.patch.dict(os.environ, RECAST_DATA=str(data)), mock.patch.object(runner, "_apply"):
            self.assertEqual(runner.run(), 0)
        self.assertTrue((data / "logs/faster-setup.log").is_file())
        self.assertEqual(installer.read_text("utf-8"), "installer")
        self.assertFalse((self.root / "data/logs").exists())

    def target(self):
        return self.root / setup.TENSORRT_DIR

    def test_optional_step_is_left_out_unless_asked_for_or_installed(self):
        names = []

        def record(step, force):
            names.append(step.name)
            return False

        with mock.patch.object(setup.Setup, "_steps", side_effect=lambda: []), mock.patch.object(setup.Setup, "_apply", side_effect=record):
            self.runner(executor=RecordingExecutor()).run()
            self.assertEqual(names, [])
            runner = self.runner(executor=RecordingExecutor())
            runner.tensorrt = True
            runner.run()
            self.assertEqual(names, [setup.TENSORRT_STEP])
            names.clear()
            fake_install(self.target())
            self.runner(executor=RecordingExecutor()).run()
            self.assertEqual(names, [setup.TENSORRT_STEP])

    def test_install_command_touches_only_its_own_folder(self):
        def install_into_target(command, cwd):
            fake_install(command[command.index("--target") + 1])
            return setup.CommandResult(0, [])

        executor = RecordingExecutor()
        runner = self.runner(executor=lambda cmd, cwd: (executor(cmd, cwd), install_into_target(cmd, cwd))[1])
        runner.log = io.StringIO()
        step = runner._tensorrt_step()
        step.action()
        command = executor.calls[0]
        self.assertIn("--target", command)
        staged = Path(command[command.index("--target") + 1])
        self.assertEqual(staged.name, "next")
        self.assertEqual(staged.parent.parent, self.target().parent)
        self.assertIn("--no-deps", command)
        names = {item.partition("==")[0] for item in command if not item.startswith("-")}
        self.assertFalse(names & {"torch", "torchvision", "onnxruntime-gpu", "insightface", "fastapi"})

    def test_install_preserves_engine_cache_on_success(self):
        fake_install(self.target())
        cache_file = self.target() / "cache" / "hyperswap.mixed.plan"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_bytes(b"existing engine plan")
        runner = self.runner(executor=lambda cmd, cwd: (fake_install(cmd[cmd.index("--target") + 1]), setup.CommandResult(0, []))[1])
        runner.log = io.StringIO()
        step = runner._tensorrt_step()

        step.action()

        self.assertTrue(setup.tensorrt_satisfied(self.target()))
        self.assertEqual(cache_file.read_bytes(), b"existing engine plan")

    def test_install_preserves_engine_cache_on_failure(self):
        fake_install(self.target())
        cache_file = self.target() / "cache" / "hyperswap.mixed.plan"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_bytes(b"existing engine plan")
        runner = self.runner(executor=RecordingExecutor(code=1, lines=["download failed"]))
        runner.log = io.StringIO()
        step = runner._tensorrt_step()

        with self.assertRaises(setup.SetupFailure):
            step.action()

        self.assertTrue(setup.tensorrt_satisfied(self.target()))
        self.assertEqual(cache_file.read_bytes(), b"existing engine plan")

    def test_corrupt_metadata_is_not_satisfied(self):
        fake_install(self.target())
        meta = next(self.target().glob("*.dist-info/METADATA"))
        meta.write_bytes(b"\xff\xfe\x00invalid")
        self.assertFalse(setup.tensorrt_satisfied(self.target()))

    def test_pins_name_the_faster_engine_build(self):
        self.assertFalse([p for p in setup.TENSORRT_PACKAGES if p.startswith("onnxruntime")], "a second onnxruntime would hide the app's own")
        self.assertIn("tensorrt-rtx-cu12-libs==1.8.2.18", setup.TENSORRT_PACKAGES)

    def test_satisfied_needs_every_pinned_package_at_its_version(self):
        fake_install(self.target(), (3, 10))
        self.assertTrue(setup.tensorrt_satisfied(self.target(), (3, 10)))
        self.assertFalse(setup.tensorrt_satisfied(self.target(), (3, 12)))
        shutil.rmtree(self.target() / "tensorrt_rtx_cu12_libs-1.8.2.18.dist-info")
        self.assertFalse(setup.tensorrt_satisfied(self.target()))
        shutil.rmtree(self.target())
        fake_install(self.target())
        shutil.rmtree(self.target() / "tensorrt_rtx_cu12_libs-1.8.2.18.dist-info")
        wrong = self.target() / "tensorrt_rtx_cu12_libs-9.9.9.dist-info"
        wrong.mkdir()
        (wrong / "METADATA").write_text("Metadata-Version: 2.1\nName: tensorrt-rtx-cu12-libs\nVersion: 9.9.9\n", encoding="utf-8")
        self.assertFalse(setup.tensorrt_satisfied(self.target()))

    def test_stamp_changes_when_the_pins_change(self):
        first = self.runner(executor=RecordingExecutor())._tensorrt_step().fingerprint
        with mock.patch.object(setup, "TENSORRT_PACKAGES", [*setup.TENSORRT_PACKAGES, "tqdm==4.66.4"]):
            second = self.runner(executor=RecordingExecutor())._tensorrt_step().fingerprint
        self.assertNotEqual(first, second)

    def test_remove_deletes_the_folder_and_is_repeatable(self):
        fake_install(self.target())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(setup.remove_tensorrt(self.root), 0)
            self.assertEqual(setup.remove_tensorrt(self.root), 0)
        self.assertFalse(self.target().exists())
        self.assertNotIn("Error:", out.getvalue())
        self.assertTrue((self.root / "app/models/xseg.onnx").is_file())

    def test_remove_detaches_folder_before_cleanup_can_partially_fail(self):
        fake_install(self.target())
        with mock.patch.object(setup.shutil, "rmtree", side_effect=PermissionError("locked DLL")):
            self.assertEqual(setup.remove_tensorrt(self.root), 1)
        self.assertFalse(self.target().exists())
        quarantine = list(self.target().parent.glob(".recast-tensorrt-remove-*"))
        self.assertEqual(len(quarantine), 1)
        self.assertTrue((quarantine[0] / "tensorrt_rtx_bindings").is_dir())

    def test_optional_update_failure_does_not_fail_setup(self):
        screen = CollectingScreen()

        def fail(step, force):
            raise setup.SetupFailure("TensorRT RTX could not be completed.")

        fake_install(self.target())
        with mock.patch.object(setup.Setup, "_steps", side_effect=lambda: []), mock.patch.object(setup.Setup, "_apply", side_effect=fail):
            code = self.runner(executor=RecordingExecutor(), screen=screen).run()
        self.assertEqual(code, 0)
        self.assertTrue(any("not updated this time" in line for line in screen.lines))

    def test_asked_for_install_failure_is_reported(self):
        out = io.StringIO()
        state_path = self.write("app/env/.recast-setup-state.json", '{"revision":"good"}')
        runtime_path = self.write("app/env/" + setup.RUNTIME_MARKER, '{"python":"3.12"}')

        def fail(step, force):
            raise setup.SetupFailure("TensorRT RTX could not be completed.")

        with mock.patch.object(setup.Setup, "_steps", side_effect=AssertionError("optional setup must not inspect core steps")), \
                mock.patch.object(setup.Setup, "_apply", side_effect=fail):
            runner = self.runner(executor=RecordingExecutor())
            runner.tensorrt = True
            with contextlib.redirect_stdout(out):
                code = runner.run()
        self.assertEqual(code, 1)
        self.assertIn("Error: TensorRT RTX could not be completed.", out.getvalue())
        self.assertEqual(state_path.read_text(encoding="utf-8"), '{"revision":"good"}')
        self.assertEqual(runtime_path.read_text(encoding="utf-8"), '{"python":"3.12"}')

    def test_disk_space_is_checked_before_download(self):
        step = self.runner(executor=RecordingExecutor())._tensorrt_step()
        usage = types.SimpleNamespace(total=10, used=9, free=1)
        with mock.patch.object(setup.shutil, "disk_usage", return_value=usage):
            with self.assertRaises(setup.SetupFailure) as caught:
                self.runner(executor=RecordingExecutor())._apply(step)
        self.assertIn("Not enough free disk space", str(caught.exception))
        self.assertFalse(step.stamp.exists())

    def test_screen_turns_a_pip_error_line_into_no_pinokio_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            setup.Screen().output(setup.TENSORRT_STEP, "Error: wheel not found")
        for line in out.getvalue().splitlines():
            self.assertFalse(line.startswith("Error:"))


if __name__ == "__main__":
    unittest.main()
