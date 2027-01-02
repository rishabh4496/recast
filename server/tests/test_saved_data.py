"""Saved settings and presets this version cannot fully read must not be lost."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import settings


class SavedDataTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        patch = mock.patch.object(settings, "tensorrt_ready", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_rejected_value_does_not_reset_the_others(self):
        saved = {"version": 2, "threads": 5, "auto_convert": False, "output_dir": "\\\\server\\share"}
        (self.folder / "settings.json").write_text(json.dumps(saved), "utf-8")
        store = settings.Store(self.folder)
        self.assertEqual((store.settings.threads, store.settings.auto_convert, store.settings.output_dir),
                         (5, False, ""))
        copy = json.loads((self.folder / "settings.damaged.json").read_text("utf-8"))
        self.assertEqual(copy, saved)

    def test_a_preset_from_another_version_survives_a_save(self):
        other = {"id": "abc", "name": "Newer", "options": {"made_later": 1}}
        (self.folder / "presets.json").write_text(json.dumps([other]), "utf-8")
        store = settings.Store(self.folder)
        self.assertEqual(store.presets, [])
        store._save_presets(store.presets)
        self.assertEqual(json.loads((self.folder / "presets.json").read_text("utf-8")), [other])

    def test_a_damaged_file_is_copied_aside(self):
        (self.folder / "presets.json").write_text('[{"name": "cut of', "utf-8")
        settings.Store(self.folder)
        self.assertEqual((self.folder / "presets.damaged.json").read_text("utf-8"), '[{"name": "cut of')


if __name__ == "__main__":
    unittest.main()
