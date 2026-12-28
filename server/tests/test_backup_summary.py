"""The backup page is polled. summary() must count again only when a set or a project changed, and it must notice a change."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from server import backup
from server.facesets import Facesets
from server.settings import Store

PNG = cv2.imencode(".png", np.full((16, 16, 3), 90, np.uint8))[1].tobytes()


class SummaryCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.store = Facesets(self.root / "facesets", engine=None)
        self.ctx = SimpleNamespace(facesets=self.store, saved=Store(self.root), data=self.root)

    def make_set(self, name, pictures=2):
        key = self.store.create(name, [np.full((16, 16, 3), 40 + i, np.uint8) for i in range(pictures)])
        return key

    def counting_plan(self):
        """Wraps backup._plan and counts the calls that count face sets or projects."""
        real = backup._plan
        calls = []

        def plan(ctx, parts):
            if "facesets" in parts or "projects" in parts:
                calls.append(tuple(parts))
            return real(ctx, parts)

        return mock.patch.object(backup, "_plan", side_effect=plan), calls

    def test_nothing_changed_means_no_second_count(self):
        self.make_set("Anna")
        patch, calls = self.counting_plan()
        with patch:
            first = backup.summary(self.ctx, self.root)
            second = backup.summary(self.ctx, self.root)
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["parts"]["facesets"], second["parts"]["facesets"])
        self.assertEqual(second["parts"]["facesets"]["count"], 1)

    def test_a_changed_set_is_counted_again(self):
        key = self.make_set("Anna", pictures=1)
        backup.summary(self.ctx, self.root)
        before = backup.summary(self.ctx, self.root)["parts"]["facesets"]["bytes"]
        self.store.add(key, [np.full((16, 16, 3), 200, np.uint8)])
        after = backup.summary(self.ctx, self.root)["parts"]["facesets"]
        self.assertEqual(after["count"], 1)
        self.assertGreater(after["bytes"], before)

    def test_a_new_and_a_deleted_set_are_seen(self):
        backup.summary(self.ctx, self.root)
        key = self.make_set("Bea")
        self.assertEqual(backup.summary(self.ctx, self.root)["parts"]["facesets"]["count"], 1)
        self.store.delete(key)
        self.assertEqual(backup.summary(self.ctx, self.root)["parts"]["facesets"]["count"], 0)

    def test_a_new_project_file_is_seen(self):
        backup.summary(self.ctx, self.root)
        folder = self.root / "projects" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        (folder / "project.json").write_text("{}")
        (folder / "clip.bin").write_bytes(b"x" * 500)
        counted = backup.summary(self.ctx, self.root)["parts"]["projects"]
        self.assertEqual((counted["count"], counted["bytes"]), (1, 502))   # project.json (2 bytes) and clip.bin (500)

    def test_presets_and_settings_are_always_fresh(self):
        backup.summary(self.ctx, self.root)
        self.ctx.saved.change({"threads": 3})
        self.assertEqual(backup.summary(self.ctx, self.root)["parts"]["settings"]["count"], 1)
        self.assertEqual(backup.summary(self.ctx, self.root)["parts"]["presets"]["count"], 0)


if __name__ == "__main__":
    unittest.main()
