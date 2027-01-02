"""The version history: parsing notes, what the app lists, and the one-click installer."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import changelog, updates


def release(tag, body="### Fixed\n- a thing", **extra):
    return {"tag_name": tag, "body": body, "published_at": "2027-01-02T10:00:00Z", **extra}


class ParseTest(unittest.TestCase):
    def test_versions_sections_and_wrapped_points(self):
        text = ("# Changelog\n\nintro\n\n## v1.1 — 2027-01-02\n\n### New\n- **Audit tab:** follows a swap,\n"
                "  stage by stage.\n- `code` and [a link](https://x)\n\n## v1.0\n\n**Fixed**\n* one\n")
        newest, oldest = changelog.parse_changelog(text)
        self.assertEqual((newest["version"], newest["date"]), ("1.1", "2027-01-02"))
        self.assertEqual(newest["sections"], [{"title": "New", "items": ["Audit tab: follows a swap, stage by stage.",
                                                                       "code and a link"]}])
        self.assertEqual(oldest, {"version": "1.0", "date": None, "sections": [{"title": "Fixed", "items": ["one"]}]})

    def test_notes_without_any_list_still_show(self):
        self.assertEqual(changelog.parse_sections("Latest installer.\r\n"), [{"title": "", "items": ["Latest installer."]}])
        self.assertEqual(changelog.parse_sections(""), [])

    def test_the_bundled_history_is_newest_first(self):
        versions = [updates.parse_version(each["version"]) for each in changelog.bundled()]
        self.assertGreater(len(versions), 5)
        self.assertEqual(versions, sorted(versions, reverse=True))

    def test_a_copy_without_the_file_has_no_history(self):
        self.assertEqual(changelog.bundled(Path("no-such-folder/CHANGELOG.md")), [])


class Client:
    def __init__(self, releases=None):
        self.list = releases

    def latest_release(self):
        return release("v9.2", assets=[{
            "name": "Recast-Online-Setup-v9.2.exe", "id": 1, "size": 11, "digest": "sha256:" + "a" * 64,
            "url": f"{updates.API_ROOT}/releases/assets/1", "state": "uploaded",
        }])

    def releases(self):
        if self.list is None:
            raise updates.UpdateError("offline")
        return self.list


class HistoryTest(unittest.TestCase):
    def manager(self, folder, client, current="1.1.0"):
        with mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            return updates.UpdateManager(Path(folder), current, client=client)

    def test_every_release_this_copy_lacks_is_listed_newest_first(self):
        listed = [release("v9.1"), release("v9.2"), release("v1.0"), release("v9.3", prerelease=True),
                  release("v9.4", draft=True), release("nightly")]
        with tempfile.TemporaryDirectory() as folder:
            manager = self.manager(folder, Client(listed))
            offer = manager.check()["update"]
            self.assertEqual([each["version"] for each in offer["releases"]], ["9.2", "9.1"])
            history = manager.history()["versions"]
        self.assertEqual([(each["version"], each["newer"]) for each in history[:3]],
                         [("9.2", True), ("9.1", True), ("1.1", False)])
        self.assertEqual([each["version"] for each in history if each["installed"]], ["1.1"])
        self.assertNotIn("1.2", [each["version"] for each in history], "a version not released yet is not history")

    def test_the_latest_release_still_shows_when_the_list_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as folder:
            offer = self.manager(folder, Client()).check()["update"]
        self.assertEqual([each["version"] for each in offer["releases"]], ["9.2"])


class InstallerCommandTest(unittest.TestCase):
    def launched(self, name, app_root):
        body = b"setup bytes"
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
                "RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0", "RECAST_APP_ROOT": app_root,
                "RECAST_UPDATE_SIGNER_THUMBPRINT": ""}):
            manager = updates.UpdateManager(Path(folder), "1.1.0",
                                            signature_verifier=lambda _: {"status": "unsigned", "signed": False})
            path = Path(folder, "updates", name)
            path.parent.mkdir()
            path.write_bytes(body)
            manager.update = {"executable": name, "assets": [{"name": name, "sha256": updates.hashlib.sha256(body).hexdigest()}]}
            manager.installer_path, manager.state["state"] = path, "ready"
            with mock.patch.object(updates.os, "name", "nt"), mock.patch.object(updates.subprocess, "Popen") as popen:
                manager.launch_installer()
            return popen.call_args.args[0][1:]

    def test_the_online_installer_is_told_to_update_by_itself(self):
        app = r"C:\Program Files\My Recast"
        self.assertEqual(self.launched("Recast-Online-Setup-v1.2.exe", app), ["--update", f"--app-dir={app}"])
        self.assertEqual(self.launched("Recast-Online-Setup-v1.2.exe", ""), ["--update"])

    def test_other_installers_are_opened_as_before(self):
        self.assertEqual(self.launched("Recast-Setup-v1.2.exe", ""), [])


if __name__ == "__main__":
    unittest.main()
