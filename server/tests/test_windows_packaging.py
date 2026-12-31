"""Unit and small-tool integration checks for the Windows offline release."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import verify_windows_offline as verify

ISCC_DEFAULT = Path(
    r"C:\Users\rishr\AppData\Local\Programs\Antigravity IDE\resources\app\node_modules\innosetup\bin\ISCC.exe"
)
SEVEN_ZIP_DEFAULT = Path(r"C:\Program Files\NVIDIA Corporation\NVIDIA App\7z.exe")


def _tool_from_env(name: str, default: Path) -> Path | None:
    configured = os.environ.get(name)
    candidate = Path(configured) if configured else default
    return candidate if candidate.is_file() else None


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
        "app/optional/tensorrt-rtx/.recast-setup-tensorrt.json",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"fixture")
    for relative in verify.MODEL_FILES:
        target = root / "app/models" / Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"model fixture")


class WindowsBundleAuditTests(unittest.TestCase):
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
        iscc = _tool_from_env("RECAST_ISCC", ISCC_DEFAULT)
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
                str(ROOT / "packaging" / "windows" / "recast.iss"),
            ]
            compiled = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            installer = output / "Recast-Setup-v9.8.7-test.exe"
            self.assertTrue(installer.is_file(), compiled.stdout + compiled.stderr)
            self.assertTrue((output / "Recast-Setup-v9.8.7-test-1.bin").is_file(), compiled.stdout + compiled.stderr)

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
        seven_zip = _tool_from_env("RECAST_7Z", SEVEN_ZIP_DEFAULT)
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


if __name__ == "__main__":
    unittest.main()
