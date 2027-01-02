"""Tests for the stamp based setup runner."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import setup


class QuietScreen:
    def begin(self, steps):
        pass

    def start(self, step):
        pass

    def running(self, step, line):
        pass

    def output(self, step, line):
        pass

    def finish(self, step, state, seconds, note=""):
        pass

    def end(self, ok, seconds):
        pass


class SetupFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.write(setup.insightface_wheel(), b"wheel")
        self.write("app/requirements-engine.txt", "numpy>=1.26,<2.0\ninsightface==0.7.3\n")
        self.write("server/requirements.txt", "fastapi==1.2.3\n")
        self.write("app/roop/core.py", "core = 1\n")
        self.write("app/roop/blend.py", "blend = 1\n")
        self.write("server/options.py", "options = 1\n")
        self.write("app/roop/processors/processor.py", "processor = 1\n")
        self.write("web/package.json", '{"name":"page"}\n')
        self.write("web/package-lock.json", '{"lockfileVersion":3}\n')
        self.write("web/index.html", "<html></html>\n")
        self.write("web/vite.config.ts", "export default {};\n")
        self.write("web/tsconfig.json", "{}\n")
        self.write("web/src/main.tsx", "export {};\n")
        self.write("web/public/icon.svg", "<svg/>\n")
        for model in setup.STANDARD_MODELS:
            self.write("app/models/" + model, b"model")

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8", newline="")
        return path

    def runner(self, executor=None, screen=None):
        return setup.Setup(self.root, screen=screen or QuietScreen(), executor=executor, node_ver="v22.1.0")


class FingerprintTests(SetupFixture):
    def test_text_fingerprint_ignores_line_endings(self):
        path = self.write("sample.py", b"one\r\ntwo\r\n")
        windows = setup.fingerprint(self.root, ["sample.py"])
        path.write_bytes(b"one\ntwo\n")
        self.assertEqual(windows, setup.fingerprint(self.root, ["sample.py"]))

    def test_added_and_removed_files_change_fingerprint(self):
        path = self.write("web/src/extra.ts", "export const x = 1;\n")
        before = setup.fingerprint(self.root, setup.build_inputs(self.root))
        self.write("web/src/added.ts", "export const y = 2;\n")
        added = setup.fingerprint(self.root, setup.build_inputs(self.root))
        self.assertNotEqual(before, added)
        path.unlink()
        removed = setup.fingerprint(self.root, setup.build_inputs(self.root))
        self.assertNotEqual(added, removed)

    def test_requirement_change_does_not_change_torch_fingerprint(self):
        first = self.runner()._steps()
        self.write("server/requirements.txt", "fastapi==9.8.7\n")
        second = self.runner()._steps()
        self.assertEqual(first[0].fingerprint, second[0].fingerprint)
        self.assertNotEqual(first[1].fingerprint, second[1].fingerprint)

    def test_insightface_wheel_selection_follows_supported_python_abis(self):
        self.assertEqual(setup.insightface_wheel((3, 10)),
                         "app/vendor/insightface-0.7.3-cp310-cp310-win_amd64.whl")
        self.assertEqual(setup.insightface_wheel((3, 12)),
                         "app/vendor/insightface-0.7.3-cp312-cp312-win_amd64.whl")
        self.assertIsNone(setup.insightface_wheel((3, 11)))
        self.assertIsNone(setup.insightface_wheel((3, 13)))

    def test_requirement_markers_choose_python_compatible_security_versions(self):
        self.write("app/requirements-engine.txt", (
            'Pillow>=13,<14; python_version >= "3.11"\n'
            'Pillow<13; python_version < "3.11"\n'
            'filelock>=4.3.0; python_version >= "3.11"\n'
            'filelock<4.3.0; python_version < "3.11"\n'
        ))
        self.write("server/requirements.txt", "")
        self.assertEqual(setup.requirement_lines(self.root, (3, 10)),
                         [("Pillow", "<13"), ("filelock", "<4.3.0")])
        self.assertEqual(setup.requirement_lines(self.root, (3, 12)),
                         [("Pillow", ">=13,<14"), ("filelock", ">=4.3.0")])
        with self.assertRaisesRegex(ValueError, "Unsupported Python requirement marker"):
            setup._marker_applies("sys_platform == 'win32'", (3, 12))

    def test_python_312_runtime_marker_is_only_written_for_python_312(self):
        self.assertTrue(setup.write_runtime_marker(self.root, (3, 12)))
        marker = self.root / "app/env" / setup.RUNTIME_MARKER
        self.assertTrue(marker.is_file())
        self.assertFalse(setup.write_runtime_marker(self.root, (3, 10)))
        self.assertFalse(marker.exists())

    def test_torch_cuda_local_versions_match_the_pinned_releases(self):
        versions = {"torch": "2.13.0+cu126", "torchvision": "0.28.0+cu126"}
        with mock.patch.object(setup, "package_version", side_effect=lambda name: versions.get(name)):
            self.assertTrue(setup.python_packages_satisfy(self.root, "torch"))
        self.assertEqual(setup.TORCH_MINIMUM_FREE, 12 * 1024 ** 3)

    def test_torch_cpu_and_other_cuda_builds_do_not_satisfy_the_cuda_step(self):
        for versions in (
            {"torch": "2.13.0+cpu", "torchvision": "0.28.0+cpu"},
            {"torch": "2.13.0+cu128", "torchvision": "0.28.0+cu128"},
            {"torch": "2.13.0+cu126", "torchvision": "0.28.0+cu128"},
            {"torch": "2.13.0", "torchvision": "0.28.0"},
        ):
            with self.subTest(versions=versions), mock.patch.object(
                setup, "package_version", side_effect=lambda name, values=versions: values.get(name)
            ):
                self.assertFalse(setup.python_packages_satisfy(self.root, "torch"))


class PreflightTests(SetupFixture):
    def test_preflight_checks_disk_node_npm_and_ffmpeg_without_mutating_the_environment(self):
        runner = self.runner()
        with mock.patch.object(runner, "_space") as check_space, \
                mock.patch.object(runner, "_node_version", return_value="v22.12.0"), \
                mock.patch.object(setup.shutil, "which", side_effect=lambda name: name):
            runner.preflight()
        check_space.assert_called_once_with(self.root / "app/env", setup.TORCH_MINIMUM_FREE)
        self.assertFalse((self.root / "app/env/.recast-setup-state.json").exists())

    def test_preflight_rejects_low_disk_before_other_checks(self):
        runner = self.runner()
        with mock.patch.object(runner, "_space", side_effect=setup.SetupFailure("Not enough free space")), \
                mock.patch.object(runner, "_node_version") as node_version:
            with self.assertRaisesRegex(setup.SetupFailure, "Not enough free space"):
                runner.preflight()
        node_version.assert_not_called()

    def test_preflight_rejects_old_node(self):
        runner = self.runner()
        with mock.patch.object(runner, "_space"), \
                mock.patch.object(runner, "_node_version", return_value="v20.19.0"):
            with self.assertRaisesRegex(setup.SetupFailure, "Node.js 22 or newer"):
                runner.preflight()

    def test_preflight_can_check_node_without_a_setup_log(self):
        runner = setup.Setup(
            self.root,
            screen=QuietScreen(),
            executor=lambda command, cwd: setup.CommandResult(0, ["v22.12.0"]),
        )
        with mock.patch.object(runner, "_space"), \
                mock.patch.object(setup.shutil, "which", side_effect=lambda name: f"{name}.exe"):
            runner.preflight()
        self.assertEqual(runner.node_ver, "v22.12.0")

    def test_npm_hidden_lock_proves_installed_package_versions(self):
        package = {"name": "page", "dependencies": {"react": "^1.0.0"}}
        root = {"name": "page", "dependencies": {"react": "^1.0.0"}}
        entry = {"version": "1.2.3", "resolved": "https://registry.example/react.tgz", "integrity": "sha512-a"}
        self.write("web/package.json", json.dumps(package))
        self.write("web/package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {"": root, "node_modules/react": entry}}))
        self.write("web/node_modules/.package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {"node_modules/react": entry}}))
        self.assertTrue(setup.npm_packages_satisfy(self.root))
        self.write("web/node_modules/.package-lock.json", json.dumps({"lockfileVersion": 3, "packages": {"node_modules/react": dict(entry, version="9.9.9")}}))
        self.assertFalse(setup.npm_packages_satisfy(self.root))


class StepTests(SetupFixture):
    def test_each_defined_step_skips_matching_stamp_and_runs_without_one(self):
        steps = self.runner()._steps()
        self.assertEqual([step.name for step in steps], [
            "PyTorch", "Python packages", "Page packages", "Page build", "Models and engine"
        ])
        for step in steps:
            calls = []
            step.already_right = lambda: False
            step.verify = lambda: True
            step.action = lambda: calls.append("run")
            setup.write_stamp(step.stamp, step.fingerprint)
            self.assertFalse(self.runner()._apply(step))
            self.assertEqual(calls, [])
            step.stamp.unlink()
            self.assertTrue(self.runner()._apply(step))
            self.assertEqual(calls, ["run"])

    def test_all_forces_a_step_even_with_matching_stamp(self):
        step = self.runner()._steps()[0]
        calls = []
        step.already_right = lambda: True
        step.verify = lambda: True
        step.action = lambda: calls.append("run")
        setup.write_stamp(step.stamp, step.fingerprint)
        self.assertTrue(self.runner()._apply(step, force=True))
        self.assertEqual(calls, ["run"])

    def test_failed_or_interrupted_action_leaves_no_stamp(self):
        step = self.runner()._steps()[0]
        step.already_right = lambda: False
        step.verify = lambda: True
        step.action = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.runner()._apply(step, force=True)
        self.assertFalse(step.stamp.exists())

        step.action = lambda: (_ for _ in ()).throw(setup.SetupFailure("failed"))
        with self.assertRaises(setup.SetupFailure):
            self.runner()._apply(step, force=True)
        self.assertFalse(step.stamp.exists())

    def test_stamp_match_is_checked_against_output(self):
        step = self.runner()._steps()[0]
        calls = []
        ready = [False]
        setup.write_stamp(step.stamp, step.fingerprint)
        step.already_right = lambda: False
        step.verify = lambda: ready[0]

        def action():
            calls.append("run")
            ready[0] = True

        step.action = action
        self.assertTrue(self.runner()._apply(step))
        self.assertTrue(step.stamp.exists())
        self.assertEqual(calls, ["run"])


class PipAvailabilityTests(unittest.TestCase):
    def test_pip_install_reports_missing_pip_when_uv_is_absent(self):
        with mock.patch.object(setup.shutil, "which", return_value=None), \
                mock.patch.object(setup.importlib.util, "find_spec", return_value=None):
            with self.assertRaisesRegex(setup.SetupFailure, "pip is not available"):
                setup.pip_install()


class CommandTests(SetupFixture):
    def test_network_failure_is_retried_once(self):
        responses = [setup.CommandResult(1, ["fetch failed"]), setup.CommandResult(0, ["ok"])]
        calls = []

        def executor(command, cwd):
            calls.append(command)
            return responses.pop(0)

        runner = self.runner(executor)
        runner.log = io.StringIO()
        runner._commands("Page packages", [(["npm", "ci"], self.root)])
        self.assertEqual(len(calls), 2)

    def test_non_network_failure_is_not_retried(self):
        calls = []

        def executor(command, cwd):
            calls.append(command)
            return setup.CommandResult(1, ["invalid package"])

        runner = self.runner(executor)
        runner.log = io.StringIO()
        with self.assertRaises(setup.SetupFailure):
            runner._commands("Page packages", [(["npm", "ci"], self.root)])
        self.assertEqual(len(calls), 1)

    def test_failure_output_has_one_pinokio_error_line(self):
        logs = self.root / "data/logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "setup.log").write_text("previous run\n", encoding="utf-8")

        def executor(command, cwd):
            if command[1:3] == ["rev-parse", "HEAD"]:
                return setup.CommandResult(1, ["fatal: no git history"])
            if "pip" in command:
                return setup.CommandResult(1, ["Error: download failed", "connection reset"])
            return setup.CommandResult(1, ["download failed"])

        runner = self.runner(executor, screen=setup.Screen())
        with mock.patch.object(setup.Setup, "_space", return_value=None):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = runner.run(all_steps=True)
        self.assertEqual(result, 1)
        error_lines = [line for line in output.getvalue().splitlines() if line.startswith("Error:")]
        self.assertEqual(len(error_lines), 1)
        self.assertEqual(output.getvalue().count("Error:"), 1)
        self.assertFalse((self.root / "app/env/.recast-setup-torch.json").exists())
        self.assertEqual((logs / "setup.previous.log").read_text(encoding="utf-8"), "previous run\n")
        self.assertIn("Error: download failed", (logs / "setup.log").read_text(encoding="utf-8"))


class RunTests(SetupFixture):
    def test_python_310_update_explains_the_required_install_without_running_setup(self):
        output = io.StringIO()
        with mock.patch.object(setup, "python_version", return_value="3.10.11"), \
                mock.patch.object(setup, "Setup") as constructor, \
                contextlib.redirect_stdout(output):
            self.assertEqual(setup.main([]), 0)
        constructor.assert_not_called()
        self.assertIn("click Install Python 3.12", output.getvalue())

    def test_the_real_python_version_is_understood(self):
        with mock.patch.object(setup.sys, "version_info", (3, 12, 4, "final", 0)), \
                mock.patch.object(setup, "Setup") as constructor, \
                mock.patch.object(setup, "choose_screen"):
            constructor.return_value.run.return_value = 0
            self.assertEqual(setup.main(["--all"]), 0)
        constructor.return_value.run.assert_called_once_with(True)

    def test_preflight_flag_routes_to_the_read_only_check(self):
        with mock.patch.object(setup, "Setup") as constructor, \
                contextlib.redirect_stdout(io.StringIO()):
            constructor.return_value.preflight.return_value = None
            self.assertEqual(setup.main(["--preflight"]), 0)
        constructor.return_value.preflight.assert_called_once_with()

    def test_install_all_uses_an_installing_panel_title(self):
        with mock.patch.object(setup, "python_version", return_value="3.12.4"), \
                mock.patch.object(setup, "choose_screen") as choose_screen, \
                mock.patch.object(setup, "Setup") as constructor:
            constructor.return_value.run.return_value = 0
            self.assertEqual(setup.main(["--all"]), 0)
        self.assertEqual(choose_screen.call_args.args[1], "Installing Recast")

    def test_all_flag_requests_repair_mode(self):
        with mock.patch.object(setup, "python_version", return_value="3.12.4"), \
                mock.patch.object(setup, "Setup") as constructor:
            constructor.return_value.run.return_value = 0
            self.assertEqual(setup.main(["--all"]), 0)
        constructor.return_value.run.assert_called_once_with(True)

    def test_first_run_accepts_installed_packages_and_checks_models_once(self):
        commands = []

        def executor(command, cwd):
            commands.append(command)
            if command[1:3] == ["rev-parse", "HEAD"]:
                return setup.CommandResult(1, [])
            if Path(command[0]).name.lower().startswith("npm") and command[1] == "ci":
                (self.root / "web/node_modules").mkdir(parents=True, exist_ok=True)
            if Path(command[0]).name.lower().startswith("npm") and command[1:3] == ["run", "build"]:
                self.write("web/dist/index.html", "built")
            return setup.CommandResult(0, ["ok"])

        runner = self.runner(executor)
        with mock.patch.object(setup, "python_packages_satisfy", return_value=True), \
                mock.patch.object(setup, "npm_packages_satisfy", return_value=True), \
                mock.patch.object(setup.Setup, "_space", return_value=None):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = runner.run()
        self.assertEqual(result, 0)
        self.assertFalse(any("pip" in command for command in commands))
        self.assertFalse(any(len(command) > 1 and command[1] == "ci" for command in commands))
        self.assertTrue(any(command[1:] == ["-m", "server", "--prepare"] for command in commands))
        self.assertTrue((self.root / "app/env/.recast-setup-state.json").is_file())
        self.assertTrue((self.root / "app/env/.recast-setup-torch.json").is_file())
        self.assertTrue((self.root / "app/env/.recast-setup-python.json").is_file())

    def test_all_runs_steps_in_order(self):
        commands = []

        def executor(command, cwd):
            commands.append(command)
            if command[1:3] == ["rev-parse", "HEAD"]:
                return setup.CommandResult(1, [])
            if Path(command[0]).name.lower().startswith("npm") and command[1] == "ci":
                (self.root / "web/node_modules").mkdir(parents=True, exist_ok=True)
            if Path(command[0]).name.lower().startswith("npm") and command[1:3] == ["run", "build"]:
                self.write("web/dist/index.html", "built")
            return setup.CommandResult(0, ["ok"])

        runner = self.runner(executor)
        with mock.patch.object(setup, "python_packages_satisfy", return_value=True), \
                mock.patch.object(setup, "npm_packages_satisfy", return_value=True), \
                mock.patch.object(setup.Setup, "_space", return_value=None):
            with contextlib.redirect_stdout(io.StringIO()):
                result = runner.run(all_steps=True)
        self.assertEqual(result, 0)
        setup_commands = [command for command in commands if command[0] != "git"]
        kinds = []
        for command in setup_commands:
            if "pip" in command:
                kinds.append("pip")
            elif len(command) > 1 and command[1] == "ci":
                kinds.append("npm")
            elif len(command) > 2 and command[1:3] == ["run", "build"]:
                kinds.append("npm")
            elif command[1:3] == ["-m", "server"]:
                kinds.append("python")
        self.assertEqual(kinds, ["pip", "pip", "npm", "npm", "python"])
        self.assertEqual(setup_commands[-1][1:], ["-m", "server", "--prepare"])

    def test_new_commits_are_limited_to_twelve(self):
        self.write("app/env/.recast-setup-state.json", json.dumps({"revision": "old"}))
        commands = []
        subjects = [f"subject {number}" for number in range(14)]

        def executor(command, cwd):
            commands.append(command)
            if command[1:3] == ["rev-parse", "HEAD"]:
                return setup.CommandResult(0, ["new"])
            if command[1:3] == ["log", "--format=%s"]:
                return setup.CommandResult(0, subjects)
            return setup.CommandResult(0, ["ok"])

        runner = self.runner(executor, screen=setup.Screen())
        steps = runner._steps()
        for step in steps:
            step.target.mkdir(parents=True, exist_ok=True)
            setup.write_stamp(step.stamp, step.fingerprint)
        (self.root / "web/dist/index.html").write_text("built", encoding="utf-8")
        (self.root / "web/node_modules").mkdir(parents=True, exist_ok=True)
        output = io.StringIO()
        with mock.patch.object(setup, "python_packages_satisfy", return_value=True), \
                mock.patch.object(setup, "npm_packages_satisfy", return_value=True), \
                contextlib.redirect_stdout(output):
            result = runner.run()
        self.assertEqual(result, 0)
        lines = [line for line in output.getvalue().splitlines() if "New commits" in line]
        self.assertEqual(len(lines), 13)
        self.assertIn("and 2 more", lines[-1])
        self.assertNotIn("subject 12", "\n".join(lines))

    def test_failed_setup_invalidates_readiness_after_recording_old_revision(self):
        state_path = self.write("app/env/.recast-setup-state.json", json.dumps({"revision": "old"}))
        setup.write_runtime_marker(self.root, (3, 12))
        runner = self.runner()
        seen_revisions = []
        with mock.patch.object(runner, "_revision", return_value="new"), \
                mock.patch.object(runner, "_show_new_commits",
                                  side_effect=lambda old, new: seen_revisions.append((old, new))), \
                mock.patch.object(runner, "_apply", side_effect=setup.SetupFailure("step failed")), \
                contextlib.redirect_stdout(io.StringIO()):
            result = runner.run()

        self.assertEqual(result, 1)
        self.assertFalse(state_path.exists())
        self.assertFalse((self.root / "app/env" / setup.RUNTIME_MARKER).exists())
        self.assertEqual(seen_revisions, [("old", "new")])

    def test_failed_setup_reads_previous_revision_after_pinokio_clears_readiness(self):
        previous_path = self.write("app/env/.recast-setup-state.previous.json",
                                   json.dumps({"revision": "old"}))
        runner = self.runner()
        seen_revisions = []
        with mock.patch.object(runner, "_revision", return_value="new"), \
                mock.patch.object(runner, "_show_new_commits",
                                  side_effect=lambda old, new: seen_revisions.append((old, new))), \
                mock.patch.object(runner, "_apply", side_effect=setup.SetupFailure("step failed")), \
                contextlib.redirect_stdout(io.StringIO()):
            result = runner.run()

        self.assertEqual(result, 1)
        self.assertFalse((self.root / "app/env/.recast-setup-state.json").exists())
        self.assertFalse(previous_path.exists())
        self.assertEqual(seen_revisions, [("old", "new")])


if __name__ == "__main__":
    unittest.main()
