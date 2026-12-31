"""Update policy, credential handling boundaries, and verified-download state."""
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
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

    def latest_release(self, token):
        self.token_seen = token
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
        stale_patch = asset("Recast-Patch-v0.4.5-from-v0.4.3.exe", 2, b"P")
        chosen = updates.select_update(release(assets=[full, stale_patch]), "0.4.4")
        self.assertEqual(chosen["method"], "full")

        large_patch = asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 3, b"P" * 800)
        chosen = updates.select_update(release(assets=[full, large_patch]), "0.4.4")
        self.assertEqual(chosen["method"], "full")

    def test_portable_install_uses_full_installer_even_when_patch_matches(self):
        full = asset("Recast-Setup-v0.4.5.exe", 1, b"F" * 1000)
        patch = asset("Recast-Patch-v0.4.5-from-v0.4.4.exe", 2, b"P")
        chosen = updates.select_update(release(assets=[full, patch]), "0.4.4", allow_patch=False)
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
        client = FakeClient(release(assets=[setup]))
        store = MemoryTokenStore()
        with tempfile.TemporaryDirectory() as folder:
            manager = updates.UpdateManager(Path(folder), "0.4.4", client=client, token_store=store)
            status = manager.save_token("github-read-only-token-value")
            self.assertTrue(status["configured"])
            self.assertTrue(status["update"]["available"])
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
            self.assertEqual(client.downloaded, [setup["name"]])
            self.assertEqual(client.token_seen, "github-read-only-token-value")
            checked = manager.check()
            self.assertEqual(checked["download"]["state"], "ready")
            self.assertTrue((Path(folder) / "updates" / setup["name"]).is_file())

    def test_saving_token_fails_before_persisting_when_github_denies_it(self):
        class DeniedClient:
            @staticmethod
            def latest_release(_):
                raise updates.UpdateError("denied")

        store = MemoryTokenStore()
        manager = updates.UpdateManager(Path("unused"), "0.4.4", client=DeniedClient(), token_store=store)
        with self.assertRaisesRegex(updates.UpdateError, "denied"):
            manager.save_token("github-read-only-token-value")
        self.assertIsNone(store.value)


if __name__ == "__main__":
    unittest.main()
