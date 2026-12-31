"""Update policy, credential handling boundaries, and verified-download state."""
import hashlib
import http.server
import json
import os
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


class MemoryTokenStore:
    def __init__(self, token=None):
        self.value = token

    def save(self, token):
        self.value = token

    def load(self):
        return self.value

    def delete(self):
        self.value = None


class FakeClient:
    def __init__(self, latest):
        self.latest = latest
        self.downloaded = []
        self.latest_calls = 0

    def latest_release(self, token):
        self.token_seen = token
        self.latest_calls += 1
        return self.latest

    def download_asset(self, item, token, destination, progress):
        self.downloaded.append(item["name"])
        body = b"setup bytes"
        destination.write_bytes(body)
        progress(len(body), len(body), item["name"])


class UpdatePolicyTests(unittest.TestCase):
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

    def test_token_file_is_dpapi_ciphertext_and_loads_only_through_protection_layer(self):
        def fake_dpapi(value, *, protect):
            return bytes(byte ^ 0xA5 for byte in value)

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(updates, "_dpapi", side_effect=fake_dpapi):
            store = updates.TokenStore(Path(folder))
            store.save("github-secret-token-value")
            self.assertNotIn(b"github-secret-token-value", store.path.read_bytes())
            self.assertEqual(store.load(), "github-secret-token-value")
            store.delete()
            self.assertIsNone(store.load())

    def test_manager_validates_token_before_save_and_downloads_verified_asset_group(self):
        setup = asset("Recast-Setup-v0.4.5.exe", 1, b"setup bytes")
        setup_part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"setup bytes")
        client = FakeClient(release(assets=[setup, setup_part]))
        store = MemoryTokenStore()
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
            status = manager.save_token("github-read-only-token-value")
            self.assertTrue(status["configured"])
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
            self.assertEqual(client.token_seen, "github-read-only-token-value")
            checked = manager.check()
            self.assertEqual(checked["download"]["state"], "ready")
            self.assertTrue((Path(folder) / "updates" / setup["name"]).is_file())
            self.assertEqual(client.latest_calls, 2)

    def test_saving_token_fails_before_persisting_when_github_denies_it(self):
        class DeniedClient:
            @staticmethod
            def latest_release(_):
                raise updates.UpdateError("denied")

        store = MemoryTokenStore()
        with mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path("unused"), "0.4.4", client=DeniedClient(), token_store=store)
        with self.assertRaisesRegex(updates.UpdateError, "denied"):
            manager.save_token("github-read-only-token-value")
        self.assertIsNone(store.value)

    def test_pinokio_mode_does_not_check_github_and_gates_download_and_install(self):
        client = mock.Mock()
        store = MemoryTokenStore("github-read-only-token-value")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "0", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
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
        store = MemoryTokenStore("github-read-only-token-value")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "1"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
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

    def test_status_uses_cached_configured_flag(self):
        class CountingStore(MemoryTokenStore):
            def __init__(self):
                super().__init__("github-read-only-token-value")
                self.loads = 0

            def load(self):
                self.loads += 1
                return super().load()

        store = CountingStore()
        with mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path("unused"), "0.4.4", token_store=store)
            for _ in range(5):
                self.assertTrue(manager.status()["configured"])
        self.assertEqual(store.loads, 1)

    def test_delete_token_cancels_active_download_before_next_asset_or_ready_state(self):
        exe = asset("Recast-Setup-v0.4.5.exe", 1, b"setup bytes")
        part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"setup part")
        entered, release_event = threading.Event(), threading.Event()

        class BlockingClient(FakeClient):
            def download_asset(self, item, token, destination, progress):
                self.downloaded.append(item["name"])
                entered.set()
                release_event.wait(3)
                destination.write_bytes(b"setup bytes")
                progress(destination.stat().st_size, item["size"], item["name"])

        client = BlockingClient(release(assets=[exe, part]))
        store = MemoryTokenStore("github-read-only-token-value")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
            manager.update = updates.select_update(client.latest, "0.4.4")
            manager.start_download()
            self.assertTrue(entered.wait(2))
            manager.delete_token()
            release_event.set()
            manager.thread.join(2)
            self.assertEqual(manager.status()["download"]["state"], "idle")
            self.assertIsNone(manager.installer_path)
            self.assertEqual(client.downloaded, [exe["name"]])

    def test_download_failure_clears_progress_and_leaves_no_partial_file(self):
        exe = asset("Recast-Setup-v0.4.5.exe", 1, b"first asset")
        part = asset("Recast-Setup-v0.4.5-1.bin", 2, b"second asset")

        class FailingClient(FakeClient):
            def download_asset(self, item, token, destination, progress):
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
                                            token_store=MemoryTokenStore("github-read-only-token-value"))
            manager.update = updates.select_update(client.latest, "0.4.4")
            manager.start_download()
            manager.thread.join(3)
            status = manager.status()["download"]
            self.assertEqual(status["state"], "error")
            self.assertEqual(status["done"], 0)
            self.assertFalse((Path(folder, "updates", part["name"] + ".part")).exists())

    def test_insufficient_space_does_not_delete_a_verified_older_installer(self):
        setup = asset("Recast-Setup-v0.4.5.exe", 1)
        setup_part = asset("Recast-Setup-v0.4.5-1.bin", 2)
        client = FakeClient(release(assets=[setup]))
        store = MemoryTokenStore("github-read-only-token-value")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
            client.latest = release(assets=[setup, setup_part])
            manager.update = updates.select_update(client.latest, "0.4.4")
            update_folder = Path(folder, "updates")
            update_folder.mkdir()
            previous = update_folder / "Recast-Setup-v0.4.3.exe"
            previous.write_bytes(b"verified prior setup")
            with mock.patch.object(updates.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(updates.UpdateError, "not enough free space"):
                    manager.start_download()
            self.assertEqual(previous.read_bytes(), b"verified prior setup")

    def test_launch_verifies_every_asset_and_uses_windows_breakaway_flags_with_fallback(self):
        exe_body, part_body = b"verified setup", b"verified setup data"
        exe = asset("Recast-Setup-v0.4.5.exe", 1, exe_body)
        part = asset("Recast-Setup-v0.4.5-1.bin", 2, part_body)
        exe["sha256"] = exe["digest"].removeprefix("sha256:")
        part["sha256"] = part["digest"].removeprefix("sha256:")
        store = MemoryTokenStore("github-read-only-token-value")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            manager = updates.UpdateManager(Path(folder), "0.4.4", token_store=store)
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


class LocalReleaseHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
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


class UpdateHttpIntegrationTests(unittest.TestCase):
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
        server_thread = threading.Thread(target=local_server.serve_forever, daemon=True)
        server_thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}), \
                    mock.patch.object(updates, "API_ROOT", base), \
                    mock.patch.object(updates, "LATEST_RELEASE_URL", f"{base}/releases/latest"):
                manager = updates.UpdateManager(Path(folder), "0.4.4", token_store=MemoryTokenStore("github-read-only-token-value"))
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
