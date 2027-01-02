"""Every file that states the app's version states the same one (see CLAUDE.md)."""

import re
import unittest
from pathlib import Path

from server import VERSION, changelog

ROOT = Path(__file__).resolve().parents[2]


class VersionTest(unittest.TestCase):
    def found(self, name, pattern):
        match = re.search(pattern, (ROOT / name).read_text(encoding="utf-8-sig"))
        self.assertIsNotNone(match, f"No version found in {name}")
        return match.group(1)

    def test_releases_stay_in_the_v1_series(self):
        self.assertRegex(VERSION, r"^1\.\d+\.0$")

    def test_the_changelog_says_what_this_version_brought(self):
        entry = next((each for each in changelog.bundled() if f"{each['version']}.0" == VERSION), None)
        self.assertIsNotNone(entry, f"CHANGELOG.md has no section for {VERSION}")
        self.assertTrue(entry["date"] and entry["sections"], "the section needs a date and points")

    def test_every_file_agrees(self):
        places = {
            "desktop/src-tauri/Cargo.toml": [r'(?m)^version = "([^"]+)"'],
            "desktop/src-tauri/Cargo.lock": [r'name = "recast-desktop"\s+version = "([^"]+)"'],
            "desktop/src-tauri/tauri.conf.json": [r'"version": "([^"]+)"', r"RecastDesktop/([\d.]+)"],
            "packaging/windows/recast.iss": [r'#define MyAppVersion "([^"]+)"'],
            "packaging/windows/build_release_artifacts.ps1": [r'\$MyAppVersion = "([^"]+)"'],
        }
        for name, patterns in places.items():
            for pattern in patterns:
                with self.subTest(file=name, pattern=pattern):
                    self.assertEqual(self.found(name, pattern), VERSION)


if __name__ == "__main__":
    unittest.main()
