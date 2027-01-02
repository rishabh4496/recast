"""Update policy, credential handling boundaries, and verified-download state."""
import hashlib
import http.server
import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from server import updates


def asset(name, asset_id, content=b"setup bytes"):
    return {
        "name": name,
        "id": asset_id,
        "size": len(content),
        "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        "url": f"{updates.API_ROOT}/releases/assets/{asset_id}",
    }


def release(version="0.4.5", assets=(), **extra):
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "html_url": f"https://github.com/{updates.OWNER}/{updates.REPOSITORY}/releases/tag/v{version}",
        "body": "Update notes",
        "assets": list(assets),
        **extra,
    }


class FakeClient:
    def __init__(self, latest):
        self.latest = latest
        self.downloaded = []
        self.latest_calls = 0

    def latest_release(self):
        self.latest_calls += 1
        return self.latest

    def download_asset(self, item, destination, progress):
        self.downloaded.append(item["name"])
        body = b"setup bytes"
        destination.write_bytes(body)
        progress(len(body), len(body), item["name"])


TEST_SHA256 = "A1" * 32
TEST_SHA256_OTHER = "B2" * 32
TEST_SHA1 = "C3" * 20


def signature(status="unsigned", *, thumbprint=None, publisher="Example Publisher", message="test signature"):
    return {
        "status": status,
        "signed": status != "unsigned",
        "trusted": status == "valid",
        "publisher": publisher if status == "valid" else None,
        "thumbprint": thumbprint if status == "valid" else None,
        "message": message,
    }


def unsigned_signature(_path):
    return signature()


def manager_for_download(folder, signature_verifier):
    executable = asset("Recast-Setup-v0.4.5.exe", 1, b"setup bytes")
    part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"setup bytes")
    client = FakeClient(release(assets=[executable, part]))
    manager = updates.UpdateManager(
        Path(folder), "0.4.4", client=client,
        signature_verifier=signature_verifier,
    )
    manager.update = updates.select_update(client.latest, "0.4.4")
    return manager


class UpdatePolicyTests(unittest.TestCase):
    def setUp(self):
        environment = mock.patch.dict(os.environ, {
            "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

    def test_wintrust_status_mapping_fails_closed_for_malformed_and_unknown_statuses(self):
        self.assertEqual(updates._wintrust_status(0, 0), "valid")
        self.assertEqual(updates._wintrust_status(0x800B0100, 0), "unsigned")
        self.assertEqual(updates._wintrust_status(0x800B0100, 0x800B0100), "unsigned")
        self.assertEqual(updates._wintrust_status(0x800B0100, 0x800B0003), "invalid")
        self.assertEqual(updates._wintrust_status(0x800B0003, 0), "invalid")
        self.assertEqual(updates._wintrust_status(0x800B0001, 0), "invalid")
        self.assertEqual(updates._wintrust_status(0x80096010, 0), "invalid")
        self.assertEqual(updates._wintrust_status(0x8009200D, 0), "invalid")
        self.assertEqual(updates._wintrust_status(0x800B010C, 0), "revoked")
        for status_code in (0x800B0109, 0x800B010A, 0x800B0101, 0x800B0114):
            self.assertEqual(updates._wintrust_status(status_code, 0), "untrusted")
        self.assertEqual(updates._wintrust_status(0x80070005, 0), "invalid")

    def test_authenticode_verifier_returns_nonapplicable_result_without_windows(self):
        path = Path("unused.exe")
        with mock.patch.object(updates.os, "name", "posix"):
            result = updates.verify_authenticode(path)
        self.assertEqual(result["status"], "error")
        self.assertFalse(result["signed"])
        self.assertFalse(result["trusted"])
        self.assertIsNone(result["publisher"])
        self.assertIsNone(result["thumbprint"])

    def test_numeric_versions_compare_missing_trailing_zeroes(self):
        self.assertEqual(updates.compare_versions("0.4.5", "0.4.5.0"), 0)
        self.assertGreater(updates.compare_versions("0.4.10", "0.4.9"), 0)
        with self.assertRaises(updates.UpdateError):
            updates.parse_version("0.4-beta")

    def test_selects_only_exact_base_patch_that_is_at_least_35_percent_smaller(self):
        setup = asset("Recast-Setup-v0.4.5.exe", 1, b"F" * 1000)
        full_slice = asset("Recast-Setup-v0.4.5-1.bin", 2, b"F" * 1000)
        patch_exe = asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 3, b"P" * 100)
        patch_slice = asset("Recast-Patch-v0.4.5-from-v0.4.4-1.bin", 4, b"P" * 100)
        chosen = updates.select_update(release(assets=[setup, full_slice, patch_exe, patch_slice]), "0.4.4")
        self.assertEqual(chosen["method"], "patch")
        self.assertEqual(chosen["size"], 200)

    def test_uses_full_installer_when_patch_is_for_another_base_or_not_smaller(self):
        full = asset("Recast-Setup-v0.4.5.exe", 1, b"F" * 1000)
        full_part = asset("Recast-Setup-v0.4.5-1.bin", 4, b"F" * 1000)
        stale_patch = asset("Recast-Patch-v0.4.5-from-v0.4.3.exe", 2, b"P")
        chosen = updates.select_update(release(assets=[full, full_part, stale_patch]), "0.4.4")
        self.assertEqual(chosen["method"], "full")

        large_patch = asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 3, b"P" * 800)
        chosen = updates.select_update(release(assets=[full, full_part, large_patch]), "0.4.4")
        self.assertEqual(chosen["method"], "full")

    def test_portable_install_uses_full_installer_even_when_patch_matches(self):
        full = asset("Recast-Setup-v0.4.5.exe", 1, b"F" * 1000)
        full_part = asset("Recast-Setup-v0.4.5-1.bin", 3, b"F" * 1000)
        patch = asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 2, b"P")
        chosen = updates.select_update(release(assets=[full, full_part, patch]), "0.4.4", allow_patch=False)
        self.assertEqual(chosen["method"], "full")

    def test_rejects_invalid_digests_and_incomplete_setup_groups(self):
        bad = asset("Recast-Setup-v0.4.5.exe", 1)
        bad["digest"] = "md5:bad"
        with self.assertRaisesRegex(updates.UpdateError, "SHA-256"):
            updates.select_update(release(assets=[bad]), "0.4.4")

        exe = asset("Recast-Setup-v0.4.5.exe", 1)
        first = asset("Recast-Setup-v0.4.5-1.bin", 2)
        third = asset("Recast-Setup-v0.4.5-3.bin", 3)
        with self.assertRaisesRegex(updates.UpdateError, "complete Windows setup"):
            updates.select_update(release(assets=[exe, first, third]), "0.4.4")

    def test_setup_group_without_a_bin_slice_is_not_complete(self):
        exe = asset("Recast-Setup-v0.4.5.exe", 1)
        with self.assertRaisesRegex(updates.UpdateError, "complete Windows setup"):
            updates.select_update(release(assets=[exe]), "0.4.4")

    def test_the_online_installer_is_a_complete_update_by_itself(self):
        exe = asset("Recast-Online-Setup-v1.1.exe", 1)
        chosen = updates.select_update(release("1.1", assets=[exe]), "1.0.0")
        self.assertEqual(chosen["method"], "full")
        self.assertEqual(chosen["executable"], "Recast-Online-Setup-v1.1.exe")
        self.assertEqual([item["name"] for item in chosen["assets"]], ["Recast-Online-Setup-v1.1.exe"])

    def test_the_installer_version_may_spell_out_the_release_number(self):
        exe = asset("Recast-Online-Setup-v1.1.0.exe", 1)
        self.assertIsNotNone(updates.select_update(release("1.1", assets=[exe]), "1.0.0"))
        stale = asset("Recast-Online-Setup-v1.0.exe", 2)
        with self.assertRaisesRegex(updates.UpdateError, "complete Windows setup"):
            updates.select_update(release("1.1", assets=[stale]), "1.0.0")

    def test_an_offline_installer_wins_over_the_online_one(self):
        online = asset("Recast-Online-Setup-v1.1.exe", 1)
        full = asset("Recast-Setup-v1.1.exe", 2, b"F" * 1000)
        part = asset("Recast-Setup-v1.1-1.bin", 3, b"F" * 1000)
        chosen = updates.select_update(release("1.1", assets=[online, full, part]), "1.0.0")
        self.assertEqual(chosen["executable"], "Recast-Setup-v1.1.exe")

    def test_manager_downloads_the_online_installer(self):
        client = FakeClient(release("1.1", assets=[asset("Recast-Online-Setup-v1.1.exe", 1, b"setup bytes")]))
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": ""}):
            old = Path(folder, "updates", "Recast-Online-Setup-v1.0.exe")
            old.parent.mkdir()
            old.write_bytes(b"old")
            manager = updates.UpdateManager(
                Path(folder), "1.0.0", client=client,
                signature_verifier=unsigned_signature,
            )
            manager.start_download()
            manager.thread.join(timeout=10)
            self.assertEqual(manager.status()["download"]["state"], "ready")
            self.assertEqual(client.downloaded, ["Recast-Online-Setup-v1.1.exe"])
            self.assertFalse(old.exists())
            ready_path = Path(folder, "updates", "Recast-Online-Setup-v1.1.exe")
            ready_bytes = ready_path.read_bytes()
            manager.start_download()
            self.assertEqual(ready_path.read_bytes(), ready_bytes)
            self.assertEqual(client.downloaded, ["Recast-Online-Setup-v1.1.exe"])

    def test_concurrent_download_starts_share_one_worker(self):
        entered = threading.Event()
        release_event = threading.Event()

        class BlockingClient(FakeClient):
            def download_asset(self, item, destination, progress):
                entered.set()
                release_event.wait(3)
                super().download_asset(item, destination, progress)

        client = BlockingClient(release("1.1", assets=[asset("Recast-Online-Setup-v1.1.exe", 1)]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "1.0.0", client=client,
                                            signature_verifier=unsigned_signature)
            manager.update = updates.select_update(client.latest, "1.0.0")
            responses, failures = [], []

            def start():
                try:
                    responses.append(manager.start_download())
                except Exception as exc:
                    failures.append(exc)

            first = threading.Thread(target=start)
            second = threading.Thread(target=start)
            first.start()
            self.assertTrue(entered.wait(2))
            second.start()
            first.join(2)
            second.join(2)
            release_event.set()
            manager.thread.join(3)
            self.assertEqual(failures, [])
            self.assertEqual(len(responses), 2)
            self.assertEqual(client.downloaded, ["Recast-Online-Setup-v1.1.exe"])


    def test_patch_base_versions_are_compared_after_zero_padding(self):
        full = asset("Recast-Setup-v0.4.5.exe", 1, b"F" * 1000)
        full_part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"F" * 1000)
        patch = asset("Recast-Patch-v0.4.5-from-v0.4.4.0.exe", 3, b"P" * 10)
        patch_part = asset("Recast-Patch-v0.4.5-from-v0.4.4.0-1.bin", 4, b"P" * 10)
        chosen = updates.select_update(release(assets=[full, full_part, patch, patch_part]), "0.4.4")
        self.assertEqual(chosen["method"], "patch")

    def test_ignores_current_release_and_rejects_prerelease(self):
        self.assertIsNone(updates.select_update(release("0.4.4"), "0.4.4"))
        with self.assertRaisesRegex(updates.UpdateError, "stable"):
            updates.select_update(release("0.4.5", prerelease=True), "0.4.4")

    def test_manager_checks_without_any_setup_and_downloads_verified_asset_group(self):
        setup = asset("Recast-Setup-v0.4.5.exe", 1, b"setup bytes")
        setup_part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"setup bytes")
        client = FakeClient(release(assets=[setup, setup_part]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client,
                                            signature_verifier=unsigned_signature)
            status = manager.check()
            self.assertTrue(status["update"]["available"])
            self.assertEqual(status["install_mode"], "standalone")
            self.assertTrue(status["can_install_in_app"])
            self.assertEqual(client.latest_calls, 1)
            update_folder = Path(folder) / "updates"
            update_folder.mkdir()
            stale = update_folder / "Recast-Setup-v0.4.3.exe"
            unrelated = update_folder / "notes.txt"
            stale.write_bytes(b"stale installer")
            unrelated.write_bytes(b"keep this")
            manager.start_download()
            deadline = time.monotonic() + 3
            while manager.status()["download"]["state"] == "downloading" and time.monotonic() < deadline:
                time.sleep(0.01)
            status = manager.status()
            self.assertEqual(status["download"]["state"], "ready")
            self.assertTrue((Path(folder) / "updates" / setup["name"]).is_file())
            self.assertFalse(stale.exists())
            self.assertTrue(unrelated.is_file())
            self.assertEqual(client.downloaded, [setup["name"], setup_part["name"]])
            checked = manager.check()
            self.assertEqual(checked["download"]["state"], "ready")
            self.assertTrue((Path(folder) / "updates" / setup["name"]).is_file())
            self.assertEqual(client.latest_calls, 2)

    def test_a_token_saved_by_an_earlier_version_is_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder, "github-update-token.dpapi")
            saved.write_bytes(b"RCUT1 encrypted token")
            updates.UpdateManager(Path(folder), "0.4.4")
            self.assertFalse(saved.exists())

    def test_pinokio_mode_does_not_check_github_and_gates_download_and_install(self):
        client = mock.Mock()
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "0", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client,
                                            signature_verifier=unsigned_signature)
            status = manager.check()
            self.assertEqual(status["install_mode"], "pinokio")
            self.assertFalse(status["can_install_in_app"])
            self.assertIsNone(status["update"])
            client.latest_release.assert_not_called()
            with self.assertRaisesRegex(updates.UpdateError, "This copy of Recast runs in Pinokio"):
                manager.start_download()
            with self.assertRaisesRegex(updates.UpdateError, "This copy of Recast runs in Pinokio"):
                manager.launch_installer()

    def test_portable_mode_reports_release_but_gates_download_and_install(self):
        portable = asset("Recast-Portable-v0.4.5-win64.7z.001", 3, b"portable bytes")
        setup = asset("Recast-Setup-v0.4.5.exe", 1, b"S" * 100)
        setup_part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"S" * 100)
        client = FakeClient(release(assets=[setup, setup_part, portable]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "1"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client,
                                            signature_verifier=unsigned_signature)
            status = manager.check()
            self.assertEqual(status["install_mode"], "portable")
            self.assertFalse(status["can_install_in_app"])
            self.assertEqual(status["update"]["method"], "portable")
            self.assertEqual(status["update"]["size"], portable["size"])
            self.assertEqual(status["update"]["setup_size"], setup["size"] + setup_part["size"])
            self.assertEqual(status["update"]["release_url"], release(assets=[])["html_url"])
            with self.assertRaisesRegex(updates.UpdateError, "Portable copies update by downloading the new Portable archive"):
                manager.start_download()
            with self.assertRaisesRegex(updates.UpdateError, "Portable copies update by downloading the new Portable archive"):
                manager.launch_installer()

    def test_download_failure_clears_progress_and_leaves_no_partial_file(self):
        exe = asset("Recast-Setup-v0.4.5.exe", 1, b"first asset")
        part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"second asset")

        class FailingClient(FakeClient):
            def download_asset(self, item, destination, progress):
                if item["extension"] == "exe":
                    destination.write_bytes(b"first asset")
                    progress(len(b"first asset"), item["size"], item["name"])
                    return
                partial = destination.with_suffix(destination.suffix + ".part")
                try:
                    partial.write_bytes(b"incomplete")
                    raise updates.UpdateError("The second file failed its SHA-256 check.")
                finally:
                    partial.unlink(missing_ok=True)

        client = FailingClient(release(assets=[exe, part]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client,
                                            signature_verifier=unsigned_signature)
            manager.update = updates.select_update(client.latest, "0.4.4")
            manager.start_download()
            manager.thread.join(3)
            status = manager.status()["download"]
            self.assertEqual(status["state"], "error")
            self.assertEqual(status["done"], 0)
            self.assertFalse((Path(folder, "updates", part["name"] + ".part")).exists())
            self.assertFalse((Path(folder, "updates", exe["name"])).exists())
            self.assertFalse((Path(folder, "updates", part["name"])).exists())

    def test_insufficient_space_does_not_delete_a_verified_older_installer(self):
        setup = asset("Recast-Setup-v0.4.5.exe", 1)
        setup_part = asset("Recast-Setup-v0.4.5-1.bin", 2)
        client = FakeClient(release(assets=[setup]))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client,
                                            signature_verifier=unsigned_signature)
            client.latest = release(assets=[setup, setup_part])
            manager.update = updates.select_update(client.latest, "0.4.4")
            update_folder = Path(folder, "updates")
            update_folder.mkdir()
            previous = update_folder / "Recast-Setup-v0.4.3.exe"
            previous.write_bytes(b"verified prior setup")
            stale_part = update_folder / "Recast-Setup-v0.4.2-1.bin.part"
            stale_part.write_bytes(b"partial old download")
            with mock.patch.object(updates.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(updates.UpdateError, "not enough free space"):
                    manager.start_download()
            self.assertEqual(previous.read_bytes(), b"verified prior setup")
            self.assertFalse(stale_part.exists())

    def test_launch_verifies_every_asset_and_uses_windows_breakaway_flags_with_fallback(self):
        exe_body, part_body = b"verified setup", b"verified setup data"
        exe = asset("Recast-Setup-v0.4.5.exe", 1, exe_body)
        part = asset("Recast-Setup-v0.4.5-1.bin", 2, part_body)
        exe["sha256"] = exe["digest"].removeprefix("sha256:")
        part["sha256"] = part["digest"].removeprefix("sha256:")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4",
                                            signature_verifier=unsigned_signature)
            directory = Path(folder, "updates")
            directory.mkdir()
            exe_path, part_path = directory / exe["name"], directory / part["name"]
            exe_path.write_bytes(exe_body)
            part_path.write_bytes(part_body)
            manager.update = {"assets": [exe, part], "executable": exe["name"]}
            manager.installer_path = exe_path
            manager.state["state"] = "ready"
            with mock.patch.object(updates.os, "name", "nt"), mock.patch.object(updates.subprocess, "Popen") as popen:
                manager.launch_installer()
                expected_flags = (getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
                                  | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                  | getattr(subprocess, "DETACHED_PROCESS", 0))
                self.assertEqual(popen.call_args.kwargs["creationflags"], expected_flags)

                part_path.unlink()
                with self.assertRaisesRegex(updates.UpdateError, "missing"):
                    manager.launch_installer()
                part_path.write_bytes(part_body)
                part_path.write_bytes(b"tampered setup data")
                with self.assertRaisesRegex(updates.UpdateError, "SHA-256"):
                    manager.launch_installer()

                part_path.write_bytes(part_body)
                breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
                if breakaway:
                    popen.reset_mock(side_effect=True)
                    popen.side_effect = [PermissionError("not in a breakaway job"), mock.Mock()]
                    manager.launch_installer()
                    fallback_flags = expected_flags & ~breakaway
                    self.assertEqual(popen.call_args.kwargs["creationflags"], fallback_flags)

    def _finish_download(self, manager):
        manager.start_download()
        manager.thread.join(3)
        self.assertFalse(manager.thread.is_alive(), "download worker did not finish")
        return manager.status()["download"]

    def test_unsigned_build_accepts_unsigned_update_and_reports_github_hash(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        }):
            manager = manager_for_download(folder, unsigned_signature)
            status = self._finish_download(manager)
            self.assertEqual(status["state"], "ready")
            self.assertEqual(status["signature"]["status"], "unsigned")
            self.assertIn("GitHub SHA-256", status["signature"]["message"])

    def test_unsigned_build_accepts_a_validly_signed_update(self):
        verifier = lambda _path: signature("valid", thumbprint=TEST_SHA256)
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        }):
            manager = manager_for_download(folder, verifier)
            status = self._finish_download(manager)
            self.assertEqual(status["state"], "ready")
            self.assertEqual(status["signature"]["status"], "valid")
            self.assertEqual(status["signature"]["thumbprint"], TEST_SHA256)
            self.assertEqual(status["signature"]["message"], "Verified signature · Example Publisher")

    def test_unsigned_build_rejects_invalid_revoked_and_untrusted_signatures(self):
        for rejected_status in ("invalid", "revoked", "untrusted", "error"):
            with self.subTest(status=rejected_status), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, {
                        "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
                        "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
                    }):
                verifier = lambda _path, value=rejected_status: signature(value, message=f"{value} test")
                manager = manager_for_download(folder, verifier)
                status = self._finish_download(manager)
                self.assertEqual(status["state"], "error")
                self.assertEqual(status["signature"]["status"], rejected_status)
                self.assertEqual(status["signature"]["message"], f"{rejected_status} test")

    def test_signed_running_installation_pins_update_publisher_and_rejects_unsigned_or_different_signer(self):
        for update_signature, expected_state, expected_signature in (
            (signature("valid", thumbprint=TEST_SHA256), "ready", "valid"),
            (signature(), "error", "unsigned"),
            (signature("valid", thumbprint=TEST_SHA256_OTHER), "error", "mismatch"),
        ):
            with self.subTest(expected_signature=expected_signature), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, {
                        "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
                        "RECAST_APP_ROOT": str(Path(folder) / "app"),
                        "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
                    }):
                app_root = Path(folder) / "app"
                app_root.mkdir()
                running_exe = app_root / "Recast.exe"
                running_exe.write_bytes(b"running app")

                def verifier(path):
                    if Path(path) == running_exe:
                        return signature("valid", thumbprint=TEST_SHA256)
                    return dict(update_signature)

                manager = manager_for_download(folder, verifier)
                status = self._finish_download(manager)
                self.assertEqual(status["state"], expected_state)
                self.assertEqual(status["signature"]["status"], expected_signature)
                if expected_signature == "unsigned":
                    self.assertIn("requires a signed update", status["message"])
                if expected_signature == "mismatch":
                    self.assertIn("different publisher", status["signature"]["message"])

    def test_environment_signer_pins_support_comma_separated_sha1_sha256_rotation(self):
        pin_list = f"{TEST_SHA256_OTHER.lower()}," + ":".join(TEST_SHA1.lower()[i:i + 4] for i in range(0, 40, 4))
        verifier = lambda _path: signature("valid", thumbprint=TEST_SHA1)
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": pin_list,
        }):
            manager = manager_for_download(folder, verifier)
            status = self._finish_download(manager)
            self.assertEqual(status["state"], "ready")
            self.assertEqual(status["signature"]["status"], "valid")

    def test_tampered_running_executable_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": str(Path(folder) / "app"),
            "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        }):
            app_root = Path(folder) / "app"
            app_root.mkdir()
            running_exe = app_root / "Recast.exe"
            running_exe.write_bytes(b"tampered running app")

            def verifier(path):
                if Path(path) == running_exe:
                    return signature("invalid", message="running app digest mismatch")
                return signature("valid", thumbprint=TEST_SHA256)

            manager = manager_for_download(folder, verifier)
            status = self._finish_download(manager)
            self.assertEqual(status["state"], "error")
            self.assertEqual(status["signature"]["status"], "invalid")
            self.assertIn("installed Recast executable", status["message"])

    def test_unsigned_running_executable_keeps_unsigned_update_mode(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": str(Path(folder) / "app"),
            "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        }):
            app_root = Path(folder) / "app"
            app_root.mkdir()
            running_exe = app_root / "Recast.exe"
            running_exe.write_bytes(b"unsigned running app")

            def verifier(path):
                if Path(path) == running_exe:
                    return signature()
                return signature()

            manager = manager_for_download(folder, verifier)
            status = self._finish_download(manager)
            self.assertEqual(status["state"], "ready")
            self.assertEqual(status["signature"]["status"], "unsigned")

    def test_launch_reverifies_signature_outside_lock_and_rejects_post_download_tampering(self):
        calls = []
        manager_holder = {}

        def changing_verifier(_path):
            manager = manager_holder["manager"]
            acquired = manager.lock.acquire(blocking=False)
            self.assertTrue(acquired, "signature verification ran while UpdateManager.lock was held")
            if acquired:
                manager.lock.release()
            calls.append("verify")
            if len(calls) == 1:
                return signature("valid", thumbprint=TEST_SHA256)
            return signature("invalid", message="signature changed after download")

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0",
            "RECAST_APP_ROOT": "", "RECAST_UPDATE_SIGNER_THUMBPRINT": "",
        }):
            manager = manager_for_download(folder, changing_verifier)
            manager_holder["manager"] = manager
            manager._download_worker(manager.update)
            downloaded = manager.status()["download"]
            self.assertEqual(downloaded["state"], "ready")
            self.assertEqual(downloaded["signature"]["status"], "valid")
            with mock.patch.object(updates.os, "name", "nt"), mock.patch.object(updates.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(updates.UpdateError, "signature changed"):
                    manager.launch_installer()
                popen.assert_not_called()
            final = manager.status()["download"]
            self.assertEqual(final["state"], "error")
            self.assertEqual(final["signature"]["status"], "invalid")
            self.assertEqual(len(calls), 2)


@unittest.skipUnless(os.name == "nt", "WinVerifyTrust is only available on Windows")
class AuthenticodeWindowsIntegrationTests(unittest.TestCase):
    @staticmethod
    def _pe_certificate_entry(image):
        pe_offset = struct.unpack_from("<I", image, 0x3C)[0]
        if image[pe_offset:pe_offset + 4] != b"PE\0\0":
            raise AssertionError("input is not a PE executable")
        optional_offset = pe_offset + 24
        magic = struct.unpack_from("<H", image, optional_offset)[0]
        directories_offset = 96 if magic == 0x10B else 112 if magic == 0x20B else None
        if directories_offset is None:
            raise AssertionError("input has an unsupported PE optional header")
        return optional_offset + directories_offset + 4 * 8

    def test_real_signed_binary_unsigned_copy_and_tampered_copy(self):
        system_root = Path(os.environ["SystemRoot"])
        signed_binary = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if not signed_binary.is_file():
            signed_binary = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if not signed_binary.is_file():
            self.skipTest("No embedded Microsoft Authenticode-signed Windows executable was found for this integration test")
        signed = updates.verify_authenticode(signed_binary)
        self.assertEqual(signed["status"], "valid", signed)
        self.assertTrue(signed["signed"])
        self.assertTrue(signed["trusted"])
        self.assertIn("Microsoft", signed["publisher"] or "")
        self.assertRegex(signed["thumbprint"] or "", r"^[0-9A-F]{64}$")

        original = bytearray(signed_binary.read_bytes())
        certificate_entry = self._pe_certificate_entry(original)
        certificate_offset, certificate_size = struct.unpack_from("<II", original, certificate_entry)
        self.assertGreater(certificate_offset, 0)
        self.assertGreater(certificate_size, 0)
        with tempfile.TemporaryDirectory() as folder:
            unsigned_path = Path(folder) / "Fresh-Unsigned.exe"
            unsigned_image = bytearray(original)
            struct.pack_into("<II", unsigned_image, certificate_entry, 0, 0)
            unsigned_path.write_bytes(unsigned_image)
            self.assertFalse(updates._pe_has_embedded_signature(unsigned_path))
            unsigned = updates.verify_authenticode(unsigned_path)
            self.assertEqual(unsigned["status"], "unsigned", unsigned)
            self.assertFalse(unsigned["signed"])
            self.assertFalse(unsigned["trusted"])

            tampered_path = Path(folder) / "Tampered.exe"
            tampered_image = bytearray(original)
            changed_offset = certificate_offset - 1
            tampered_image[changed_offset] ^= 0x01
            tampered_path.write_bytes(tampered_image)
            tampered = updates.verify_authenticode(tampered_path)
            self.assertEqual(tampered["status"], "invalid", tampered)
            self.assertTrue(tampered["signed"])
            self.assertFalse(tampered["trusted"])


class LocalReleaseHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.authorizations.append(self.headers.get("Authorization"))
        if self.path.endswith("/releases/latest"):
            body = json.dumps(self.server.release_body).encode("utf-8")
        elif "/releases/assets/" in self.path:
            body = self.server.asset_bodies[int(self.path.rsplit("/", 1)[-1])]
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ResumableAssetHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.server.body
        requested = self.headers.get("Range")
        self.server.ranges.append(requested)
        if requested:
            start = int(requested.removeprefix("bytes=").removesuffix("-"))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            payload = body[start:]
        else:
            self.send_response(200)
            payload = body
        self.send_header("Content-Length", str(len(body) if not requested else len(payload)))
        self.end_headers()
        if not requested and self.server.drop_once:
            self.server.drop_once = False
            self.wfile.write(body[:4 * 1024 * 1024 + 31])
            self.wfile.flush()
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_WR)
            return
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class UpdateHttpIntegrationTests(unittest.TestCase):
    def test_asset_download_retries_with_range_after_a_dropped_connection(self):
        body = b"R" * (9 * 1024 * 1024 + 17)
        local_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ResumableAssetHandler)
        local_server.body = body
        local_server.ranges = []
        local_server.drop_once = True
        thread = threading.Thread(target=local_server.serve_forever, daemon=True)
        thread.start()
        try:
            item = asset("Recast-Online-Setup-v1.1.exe", 1, body)
            item["sha256"] = item["digest"].removeprefix("sha256:")
            item["url"] = f"http://127.0.0.1:{local_server.server_port}/asset"
            with tempfile.TemporaryDirectory() as folder:
                destination = Path(folder, item["name"])
                progress = []
                updates.GitHubReleaseClient().download_asset(
                    item, destination, lambda done, total, _name: progress.append((done, total)),
                )
                self.assertEqual(destination.read_bytes(), body)
                self.assertEqual(local_server.ranges[0], None)
                self.assertEqual(local_server.ranges[1], f"bytes={4 * 1024 * 1024 + 31}-")
                self.assertEqual(progress[-1], (len(body), len(body)))
        finally:
            local_server.shutdown()
            local_server.server_close()
            thread.join(2)

    def test_local_http_release_check_patch_download_hash_and_prelaunch_tamper_check(self):
        payloads = {
            1: b"F" * 200,
            2: b"F" * 200,
            3: b"patch setup",
            4: b"patch data",
        }
        raw = [asset("Recast-Setup-v0.4.5.exe", 1, payloads[1]),
               asset("Recast-Setup-v0.4.5-1.bin", 2, payloads[2]),
               asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 3, payloads[3]),
               asset("Recast-Patch-v0.4.5-from-v0.4.4-1.bin", 4, payloads[4])]
        local_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LocalReleaseHandler)
        base = f"http://127.0.0.1:{local_server.server_port}/repos/{updates.OWNER}/{updates.REPOSITORY}"
        local_server.release_body = release(assets=[{**item, "url": f"{base}/releases/assets/{item['id']}"} for item in raw])
        local_server.asset_bodies = payloads
        local_server.authorizations = []
        server_thread = threading.Thread(target=local_server.serve_forever, daemon=True)
        server_thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}), \
                    mock.patch.object(updates, "API_ROOT", base), \
                    mock.patch.object(updates, "LATEST_RELEASE_URL", f"{base}/releases/latest"):
                manager = updates.UpdateManager(Path(folder), "0.4.4", signature_verifier=unsigned_signature)
                checked = manager.check()
                self.assertEqual(checked["update"]["method"], "patch")
                self.assertEqual([item["name"] for item in checked["update"]["assets"]],
                                 ["Recast-Patch-v0.4.5-from-v0.4.4.exe", "Recast-Patch-v0.4.5-from-v0.4.4-1.bin"])
                self.assertEqual(checked["update"]["size"], len(payloads[3]) + len(payloads[4]))

                full = updates.select_update(local_server.release_body, "0.4.3")
                self.assertEqual(full["method"], "full")
                manager.start_download()
                deadline = time.monotonic() + 4
                while manager.status()["download"]["state"] == "downloading" and time.monotonic() < deadline:
                    time.sleep(0.01)
                ready = manager.status()
                self.assertEqual(ready["download"]["state"], "ready", ready)
                for item in ready["update"]["assets"]:
                    path = Path(folder, "updates", item["name"])
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), item["sha256"])

                # Neither the check nor the downloads send a GitHub credential.
                self.assertEqual(local_server.authorizations, [None, None, None])
                part_path = Path(folder, "updates", ready["update"]["assets"][1]["name"])
                part_path.write_bytes(b"tampered")
                with mock.patch.object(updates.os, "name", "nt"):
                    with self.assertRaisesRegex(updates.UpdateError, "SHA-256"):
                        manager.launch_installer()
        finally:
            local_server.shutdown()
            local_server.server_close()
            server_thread.join(2)


if __name__ == "__main__":
    unittest.main()
