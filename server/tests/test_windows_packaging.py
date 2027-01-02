"""Unit and small-tool integration checks for the Windows offline release."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import verify_windows_offline as verify

LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", ""))
PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
PROGRAM_FILES_X86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
ISCC_FALLBACKS = (
    LOCAL_APP_DATA / "Programs" / "Antigravity IDE" / "resources" / "app" / "node_modules" / "innosetup" / "bin" / "ISCC.exe",
    PROGRAM_FILES / "Inno Setup 6" / "ISCC.exe",
    PROGRAM_FILES_X86 / "Inno Setup 6" / "ISCC.exe",
)
SEVEN_ZIP_FALLBACKS = (
    PROGRAM_FILES / "NVIDIA Corporation" / "NVIDIA App" / "7z.exe",
    PROGRAM_FILES / "7-Zip" / "7z.exe",
    PROGRAM_FILES_X86 / "7-Zip" / "7z.exe",
)


def _tool_from_env(name: str, command: str, fallbacks: tuple[Path, ...]) -> Path | None:
    configured = os.environ.get(name)
    if configured:
        candidate = Path(configured)
        if candidate.is_file():
            return candidate
    discovered = shutil.which(command)
    if discovered:
        return Path(discovered)
    return next((candidate for candidate in fallbacks if candidate.is_file()), None)


def _populate_bundle(root: Path) -> None:
    for relative in (
        "Recast.exe",
        "runtime/python/python.exe",
        "runtime/python/vcruntime140.dll",
        "runtime/python/vcruntime140_1.dll",
        "runtime/python/msvcp140.dll",
        "bin/ffmpeg.exe",
        "bin/ffprobe.exe",
        "web/dist/index.html",
        "web/dist/recast.apk",
        "app/settings.py",
        "app/LICENSE",
        "app/optional/tensorrt-rtx/.recast-setup-tensorrt.json",
        "app/optional/tensorrt-rtx/tensorrt_rtx_bindings/tensorrt_rtx.cp312-win_amd64.pyd",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8") if target.name == ".recast-setup-tensorrt.json" else target.write_bytes(b"fixture")
    for relative in verify.MODEL_FILES:
        target = root / "app/models" / Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"model fixture")
    (root / "app/models/small-fixture.onnx").write_bytes(b"small onnx fixture")


class WindowsBundleAuditTests(unittest.TestCase):
    def test_patch_build_checks_release_asset_size_and_omits_install_markers(self):
        script = (ROOT / "packaging" / "windows" / "build_patch_artifacts.ps1").read_text(encoding="utf-8")
        self.assertIn("$maxReleaseBytes = [long]2000000000", script)
        self.assertIn("$relative -ieq 'portable.marker'", script)
        self.assertIn("$relative -ieq 'allow-model-downloads.marker'", script)
        self.assertIn("if ($file.Length -ge $maxReleaseBytes)", script)

    def test_release_workspace_is_removed_from_a_finally_block(self):
        script = (ROOT / "packaging" / "windows" / "build_release_artifacts.ps1").read_text(encoding="utf-8")
        self.assertRegex(script, r"(?s)\$InstallerSourceDir = \$SourceDir\s+try\s*\{.*?\} finally \{.*?\$CoreSourceWorkspace")

    def test_patch_elevation_reuses_silent_and_log_arguments(self):
        script = (ROOT / "packaging" / "windows" / "recast.iss").read_text(encoding="utf-8")
        self.assertIn("RelaunchParams := GetCmdTail", script)
        self.assertIn("ShellExec('runas', ExpandConstant('{srcexe}'), RelaunchParams", script)

    def test_setup_keeps_model_preferences_per_user_without_all_users_override(self):
        script = (ROOT / "packaging" / "windows" / "recast.iss").read_text(encoding="utf-8")
        self.assertIn("PrivilegesRequired=lowest", script)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed", script)
        self.assertIn("{localappdata}\\Recast\\data\\models.path", script)

    def test_signed_patch_passes_inno_arguments_in_a_variable_that_is_not_args(self):
        # $args is an automatic variable. Inside the scriptblock that runs ISCC it is empty, so the
        # signed patch build would compile with no arguments.
        script = (ROOT / "packaging" / "windows" / "build_patch_artifacts.ps1").read_text(encoding="utf-8")
        self.assertNotRegex(script, r"\$args\b")
        self.assertIn("& $IsccPath @isccArgs", script)

    def test_signing_switch_keeps_the_script_path_in_one_argument(self):
        # Windows PowerShell 5.1 splits an argument with spaces and no escaped quotes, so the quotes
        # around the signing script must be written as \" for the repository path with spaces.
        for name in ("build_release_artifacts.ps1", "build_patch_artifacts.ps1"):
            with self.subTest(script=name):
                script = (ROOT / "packaging" / "windows" / name).read_text(encoding="utf-8")
                self.assertIn(r'-File \`"$SignScript\`" -Path `$f"', script)

    def test_uninstall_removes_downloaded_update_installers(self):
        script = (ROOT / "packaging" / "windows" / "recast.iss").read_text(encoding="utf-8")
        self.assertIn(r'Type: filesandordirs; Name: "{localappdata}\Recast\data\updates"', script)
    def test_failed_signing_command_reports_the_tool_output(self):
        script = (ROOT / "packaging" / "windows" / "sign_binary.ps1").read_text(encoding="utf-8")
        self.assertIn("Last output: $detail", script)
    def test_tier_one_catalogue_has_all_24_files_and_clean_fixture_passes(self):
        self.assertEqual(len(verify.MODEL_FILES), 24)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            self.assertEqual(verify.audit_bundle(root), [])

    def test_forbidden_files_are_reported(self):
        forbidden_names = ("host.plan", "host.rcache", "pyvenv.cfg", "buffalo_l.zip", "model.onnx.part")
        for forbidden in forbidden_names:
            with self.subTest(forbidden=forbidden), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "Recast"
                _populate_bundle(root)
                bad = root / "app" / "models" / forbidden
                bad.parent.mkdir(parents=True, exist_ok=True)
                bad.write_bytes(b"forbidden")
                failures = verify.audit_bundle(root)
                self.assertTrue(any("Forbidden bundle file" in failure for failure in failures), failures)

    def test_local_build_path_leaks_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            readme = root / "app" / "build.json"
            readme.write_text('{"source":"F:\\\\Recast\\\\app"}', encoding="utf-8")
            failures = verify.audit_bundle(root)
            self.assertTrue(any("Machine path leak" in failure for failure in failures), failures)

    def test_third_party_docstring_examples_are_not_host_path_leaks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            stdlib = root / "runtime" / "python" / "Lib" / "ntpath.py"
            stdlib.parent.mkdir(parents=True)
            stdlib.write_text('"""Example: C:\\\\Users\\\\example\\\\AppData"""\n', encoding="utf-8")
            failures = verify.audit_bundle(root)
            self.assertFalse(any("Machine path leak" in failure for failure in failures), failures)

    def test_build_path_leaks_in_install_metadata_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            direct_url = root / "runtime" / "python" / "Lib" / "site-packages" / "pkg-1.0.dist-info" / "direct_url.json"
            direct_url.parent.mkdir(parents=True)
            direct_url.write_text('{"url":"file:///F:/Recast/wheels/pkg.whl"}', encoding="utf-8")
            failures = verify.audit_bundle(root)
            self.assertTrue(any("Machine path leak" in failure and "direct_url.json" in failure
                                for failure in failures), failures)

    def test_python_bytecode_and_cache_directories_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            (root / "server" / "__pycache__").mkdir(parents=True)
            (root / "server" / "__pycache__" / "module.pyc").write_bytes(b"bytecode")
            failures = verify.audit_bundle(root)
            self.assertTrue(any("Forbidden bundle directory" in failure for failure in failures), failures)
            self.assertTrue(any("module.pyc" in failure for failure in failures), failures)

    def test_runtime_environment_clears_pythonpath_and_pythonhome(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": "host-checkout", "PYTHONHOME": "host-runtime"}):
            env = verify._runtime_environment(Path("bundle"), Path("data"))
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("PYTHONHOME", env)

    def test_g2_runtime_smoke_keeps_real_clip_enabled(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary)
            with mock.patch.object(verify, "_run_runtime_smoke", return_value={}) as smoke:
                result = verify._run_gate("G2", bundle, None, None, None)
            self.assertEqual(result["status"], "manual_required")
            smoke.assert_called_once_with(bundle.resolve(), mock.ANY, load_clip=True)

    def test_tensorrt_marker_rejects_utf8_bom(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Recast"
            _populate_bundle(root)
            marker = root / "app/optional/tensorrt-rtx/.recast-setup-tensorrt.json"
            marker.write_bytes(b"\xef\xbb\xbf{}")
            failures = verify.audit_bundle(root)
            self.assertTrue(any("Could not parse .recast-setup-tensorrt.json" in failure for failure in failures), failures)

    def test_release_checksums_and_strict_size_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installer = root / "Recast-Setup.exe"
            installer.write_bytes(b"installer")
            digest = hashlib.sha256(installer.read_bytes()).hexdigest()
            (root / "SHA256SUMS.txt").write_text(f"{digest}  {installer.name}\n", encoding="ascii")
            (root / "RELEASE_MANIFEST.json").write_text(
                '{"assets":[{"name":"Recast-Setup.exe","size_bytes":9,"sha256":"' + digest + '"}]}',
                encoding="utf-8",
            )
            self.assertEqual(verify.audit_release(root), [])

            (root / "extra-slice.bin").write_bytes(b"unlisted")
            self.assertTrue(any("not listed in SHA256SUMS.txt: extra-slice.bin" in failure
                                for failure in verify.audit_release(root)))
            (root / "extra-slice.bin").unlink()

            (root / "SHA256SUMS.txt").write_text(f"{'0' * 64}  {installer.name}\n", encoding="ascii")
            self.assertTrue(any("SHA-256 mismatch" in failure for failure in verify.audit_release(root)))

            (root / "SHA256SUMS.txt").write_text(f"{digest}  {installer.name}\n", encoding="ascii")
            self.assertTrue(verify.audit_release(root, max_bytes=installer.stat().st_size))

    def test_self_check_cli_writes_json_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "audit" / "report.json"
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "verify_windows_offline.py"),
                 "--self-check", "--report", str(report)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('"status": "passed"', result.stdout)
            self.assertEqual(report.read_text(encoding="utf-8"), result.stdout.rstrip() + "\n")

    def test_strict_cli_returns_nonzero_when_gate_requires_manual_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary) / "bundle"
            (bundle / "web" / "dist").mkdir(parents=True)
            (bundle / "web" / "dist" / "index.html").write_text("<!doctype html>", encoding="utf-8")
            command = [sys.executable, str(ROOT / "scripts" / "verify_windows_offline.py"),
                       "--gates", "G3", "--bundle-dir", str(bundle)]
            relaxed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(relaxed.returncode, 0, relaxed.stdout + relaxed.stderr)
            self.assertIn('"manual_required"', relaxed.stdout)
            self.assertIn('"failures": []', relaxed.stdout)

            strict = subprocess.run([*command, "--strict"], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertNotEqual(strict.returncode, 0, strict.stdout + strict.stderr)
            self.assertIn('"manual_required"', strict.stdout)
            self.assertIn('"failures": []', strict.stdout)

    def test_strict_cli_returns_nonzero_for_failing_g1_and_g4(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / "bundle"
            bundle.mkdir()
            release = root / "release"
            release.mkdir()
            for args in (("G1", "--bundle-dir", str(bundle)), ("G4", "--release-dir", str(release))):
                with self.subTest(gate=args[0]):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "verify_windows_offline.py"),
                         "--gates", args[0], "--strict", *args[1:]],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)


@unittest.skipUnless(os.name == "nt", "Inno Setup and 7-Zip integration fixtures require Windows.")
class WindowsReleaseToolTests(unittest.TestCase):
    @staticmethod
    def _grant_fixture_access(root: Path) -> None:
        identity = os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
        result = subprocess.run(
            ["icacls.exe", str(root), "/grant", f"{identity}:(OI)(CI)F"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stdout + result.stderr)

    def test_inno_setup_compiles_and_silent_installs_fixture(self):
        iscc = _tool_from_env("RECAST_ISCC", "ISCC.exe", ISCC_FALLBACKS)
        if iscc is None:
            self.skipTest("ISCC.exe is not installed.")
        with tempfile.TemporaryDirectory(prefix="recast-iscc-fixture-", ignore_cleanup_errors=True) as temporary:
            temp = Path(temporary)
            self._grant_fixture_access(temp)
            source = temp / "source tree" / "Recast"
            output = temp / "release output"
            install = temp / "silent install"
            _populate_bundle(source)
            output.mkdir()
            command = [
                str(iscc),
                f"/DSourceDir={source}",
                f"/DOutputDir={output}",
                "/DMyAppVersion=9.8.7-test",
                "/DIncludeOfflineModels=yes",
                str(ROOT / "packaging" / "windows" / "recast.iss"),
            ]
            compiled = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            installer = output / "Recast-Setup-v9.8.7-test.exe"
            self.assertTrue(installer.is_file(), compiled.stdout + compiled.stderr)
            self.assertTrue((output / "Recast-Setup-v9.8.7-test-1.bin").is_file(), compiled.stdout + compiled.stderr)

            # The fixture has the real app's ID: running it would take over an installed Recast's
            # uninstall entry and shortcuts. Only for a machine that is thrown away afterwards.
            if os.environ.get("RECAST_RUN_INSTALLER_FIXTURE") != "1":
                self.skipTest("The fixture installer compiled. Set RECAST_RUN_INSTALLER_FIXTURE=1 to run it too.")

            try:
                installed = subprocess.run(
                    [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={install}"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            except PermissionError as exc:
                if getattr(exc, "winerror", None) == 5:
                    self.skipTest("Windows execution control denied the unsigned fixture installer (WinError 5).")
                raise
            self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
            self.assertTrue((install / "Recast.exe").is_file())
            self.assertTrue((install / "app" / "models" / "buffalo_l" / "det_10g.onnx").is_file())
            self.assertTrue((install / "web" / "dist" / "recast.apk").is_file())

    def test_7zip_multivolume_archive_extracts_from_first_volume(self):
        seven_zip = _tool_from_env("RECAST_7Z", "7z.exe", SEVEN_ZIP_FALLBACKS)
        if seven_zip is None:
            self.skipTest("7-Zip CLI is not installed.")
        with tempfile.TemporaryDirectory(prefix="recast-7z-fixture-") as temporary:
            temp = Path(temporary)
            source = temp / "Recast"
            source.mkdir()
            contents = os.urandom(3 * 1024 * 1024 + 17)
            (source / "payload.bin").write_bytes(contents)
            archive = temp / "portable.7z"
            added = subprocess.run(
                [str(seven_zip), "a", "-t7z", "-mx=1", "-mmt=on", "-v1m", str(archive), "Recast"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
            first_volume = temp / "portable.7z.001"
            self.assertTrue(first_volume.is_file(), added.stdout + added.stderr)
            self.assertGreaterEqual(len(list(temp.glob("portable.7z.*"))), 3)

            destination = temp / "extracted"
            extracted = subprocess.run(
                [str(seven_zip), "x", str(first_volume), f"-o{destination}", "-y"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(extracted.returncode, 0, extracted.stdout + extracted.stderr)
            self.assertEqual((destination / "Recast" / "payload.bin").read_bytes(), contents)

    def test_release_script_strips_stale_marker_before_iscc_and_cleans_it_after_7zip(self):
        self._run_release_script_fixture(sevenzip_fails=False)

    def test_release_script_cleans_marker_when_7zip_fails(self):
        self._run_release_script_fixture(sevenzip_fails=True)

    def _run_release_script_fixture(self, sevenzip_fails: bool) -> None:
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if not powershell:
            self.skipTest("Windows PowerShell is not installed.")
        with tempfile.TemporaryDirectory(prefix="recast-release-script-fixture-") as temporary:
            root = Path(temporary)
            stage = root / "stage"
            source = stage / "Recast"
            source.mkdir(parents=True)
            (source / "Recast.exe").write_bytes(b"app")
            marker = source / "portable.marker"
            marker.write_text("stale marker", encoding="utf-8")
            repo = root / "repo"
            (repo / "web" / "dist").mkdir(parents=True)
            (repo / "web" / "dist" / "recast.apk").write_bytes(b"apk")
            (repo / "android" / "app").mkdir(parents=True)
            (repo / "android" / "app" / "build.gradle.kts").write_text(
                'android {\n    defaultConfig {\n        versionName = "1.0.10"\n    }\n}\n',
                encoding="utf-8",
            )
            output = root / "release"
            output.mkdir()
            for stale_name in (
                "Recast-Setup-v0.1.exe", "Recast-Setup-v0.1-1.bin",
                "Recast-Portable-v0.1-win64.7z.001", "SHA256SUMS.txt", "RELEASE_MANIFEST.json",
            ):
                (output / stale_name).write_bytes(b"stale")

            setup_path = output / "Recast-Setup-v9.8.7.exe"
            slice_path = output / "Recast-Setup-v9.8.7-1.bin"
            archive_path = output / "Recast-Portable-v9.8.7-win64.7z"
            iscc = root / "fake-iscc.cmd"
            iscc.write_text(
                '@echo off\r\n'
                'if exist "%RECAST_TEST_SOURCE%\\portable.marker" exit /b 21\r\n'
                'echo installer>"%RECAST_TEST_SETUP%"\r\n'
                'echo slice>"%RECAST_TEST_SLICE%"\r\n'
                'exit /b 0\r\n', encoding="ascii",
            )
            seven_zip = root / "fake-7z.cmd"
            seven_zip.write_text(
                '@echo off\r\n'
                'if not exist "%RECAST_TEST_SOURCE%\\portable.marker" exit /b 22\r\n'
                'if "%RECAST_TEST_SEVENZIP_FAIL%"=="1" exit /b 9\r\n'
                'echo archive>"%RECAST_TEST_ARCHIVE%"\r\n'
                'exit /b 0\r\n', encoding="ascii",
            )
            env = {
                **os.environ,
                "RECAST_TEST_SOURCE": str(source),
                "RECAST_TEST_SETUP": str(setup_path),
                "RECAST_TEST_SLICE": str(slice_path),
                "RECAST_TEST_ARCHIVE": str(archive_path),
                "RECAST_TEST_SEVENZIP_FAIL": "1" if sevenzip_fails else "0",
            }
            result = subprocess.run(
                [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "packaging" / "windows" / "build_release_artifacts.ps1"),
                 "-RepoRoot", str(repo), "-StageDir", str(stage), "-OutputDir", str(output),
                 "-MyAppVersion", "9.8.7", "-IsccPath", str(iscc), "-SevenZipPath", str(seven_zip)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertFalse(marker.exists(), result.stdout + result.stderr)
            self.assertTrue(setup_path.is_file(), result.stdout + result.stderr)
            self.assertTrue(slice_path.is_file(), result.stdout + result.stderr)
            for stale_name in (
                "Recast-Setup-v0.1.exe", "Recast-Setup-v0.1-1.bin",
                "Recast-Portable-v0.1-win64.7z.001",
            ):
                self.assertFalse((output / stale_name).exists(), result.stdout + result.stderr)
            self.assertEqual(result.returncode != 0, sevenzip_fails, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
