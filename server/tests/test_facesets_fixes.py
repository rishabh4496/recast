"""Regression tests for the face set library: locks, rollback on a failed copy or merge, a delete that stays deleted,
bulk changes that refuse a missing set, export without holding the lock, and the bounded legacy import route."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from server import facesets as module
from server.facesets import Facesets
from server.tests.test_api import ApiCase


def crop(value=120):
    return np.full((16, 16, 3), value, np.uint8)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name, "facesets")
        self.store = Facesets(self.root, engine=None)

    def files_in(self, key):
        """The picture files of a set folder (set.json is not a picture)."""
        return sorted(p.name for p in (self.root / key).glob("*.png")) if (self.root / key).exists() else []


class ListLockTest(StoreCase):
    def test_list_reads_the_sets_under_the_lock(self):
        key = self.store.create("Anna", [crop()])
        seen = []
        real_info = self.store.info

        def info(k):
            seen.append(self.store.lock._is_owned())
            return real_info(k)

        with mock.patch.object(self.store, "info", side_effect=info):
            self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(seen, [True])
        self.assertTrue(key in self.store.sets)


class BulkMissingSetTest(StoreCase):
    def test_delete_with_a_missing_key_changes_nothing(self):
        a, b = self.store.create("A", [crop()]), self.store.create("B", [crop()])
        with self.assertRaises(module.EngineError):
            self.store.many([a, "f" * 32, b], "delete")
        self.assertEqual(set(self.store.sets), {a, b})
        self.assertTrue((self.root / a / "set.json").is_file())

    def test_tag_with_a_missing_key_changes_nothing(self):
        a = self.store.create("A", [crop()])
        with self.assertRaises(module.EngineError):
            self.store.many([a, "f" * 32], "tag", tag="Family")
        self.assertEqual(self.store.sets[a]["tags"], [])


class DeleteTest(StoreCase):
    def test_a_set_whose_folder_cannot_be_removed_does_not_come_back(self):
        key = self.store.create("Gone", [crop()])
        with mock.patch.object(module.shutil, "rmtree", lambda *a, **k: None):   # files still in use: nothing removed
            self.store.delete(key)
        self.assertNotIn(key, self.store.sets)
        again = Facesets(self.root, engine=None)
        self.assertNotIn(key, again.sets)

    def test_a_failed_set_file_removal_keeps_the_set(self):
        key = self.store.create("Keep", [crop()])
        with mock.patch.object(module.Path, "unlink", side_effect=PermissionError("in use")):
            with self.assertRaises(PermissionError):
                self.store.delete(key)
        self.assertIn(key, self.store.sets)


class CopyRollbackTest(StoreCase):
    def test_a_failed_copy_leaves_no_new_set(self):
        source = self.store.create("Anna", [crop(10), crop(20)])
        real_copy = module.shutil.copyfile
        calls = []

        def flaky(src, dst, *a, **k):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_copy(src, dst, *a, **k)

        with mock.patch.object(module.shutil, "copyfile", side_effect=flaky):
            with self.assertRaises(OSError):
                self.store.copy(source)
        self.assertEqual(set(self.store.sets), {source})
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [source])

    def test_a_picture_gone_from_disk_is_skipped_in_a_copy(self):
        source = self.store.create("Anna", [crop(10), crop(20)])
        gone = self.store.sets[source]["pictures"][0]
        self.store.file(source, gone).unlink()
        new = self.store.copy(source)
        self.assertEqual(len(self.store.sets[new]["pictures"]), 1)
        self.assertEqual(len(self.store.sets[source]["pictures"]), 2)


class MergeRollbackTest(StoreCase):
    def test_a_failed_merge_copy_keeps_the_old_pictures_and_removes_the_new_files(self):
        target = self.store.create("Anna", [crop(10)])
        other = self.store.create("Bea", [crop(20), crop(30)])
        before = list(self.store.sets[target]["pictures"])
        real_copy = module.shutil.copyfile
        calls = []

        def flaky(src, dst, *a, **k):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_copy(src, dst, *a, **k)

        with mock.patch.object(module.shutil, "copyfile", side_effect=flaky):
            with self.assertRaises(OSError):
                self.store.merge(target, other)
        self.assertEqual(self.store.sets[target]["pictures"], before)
        self.assertEqual(self.files_in(target), sorted(f"{p}.png" for p in before))

    def test_a_failed_save_after_a_merge_rolls_the_merge_back(self):
        target = self.store.create("Anna", [crop(10)])
        other = self.store.create("Bea", [crop(20)])
        before = list(self.store.sets[target]["pictures"])
        with mock.patch.object(module, "write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.merge(target, other)
        self.assertEqual(self.store.sets[target]["pictures"], before)
        self.assertEqual(self.files_in(target), sorted(f"{p}.png" for p in before))


class ExportLockTest(StoreCase):
    def test_the_zip_is_written_without_holding_the_lock(self):
        key = self.store.create("Anna", [crop(10)])
        real_write = module.write_fsz
        held = []

        def watch(file, data, pictures):
            held.append(self.store.lock._is_owned())
            return real_write(file, data, pictures)

        with mock.patch.object(module, "write_fsz", side_effect=watch):
            path, name = self.store.export_many([key])
        try:
            self.assertEqual(held, [False])
            self.assertEqual(name, "Face sets.zip")
            self.assertTrue(Path(path).is_file())
        finally:
            Path(path).unlink(missing_ok=True)

    def test_a_picture_removed_during_export_is_an_error_and_no_zip_is_left(self):
        key = self.store.create("Anna", [crop(10)])
        self.store.file(key, self.store.sets[key]["pictures"][0]).unlink()
        made = []
        real_mkstemp = module.tempfile.mkstemp

        def record(*a, **k):
            fd, path = real_mkstemp(*a, **k)
            made.append(path)
            return fd, path

        with mock.patch.object(module.tempfile, "mkstemp", side_effect=record):
            with self.assertRaises(module.EngineError):
                self.store.export_many([key])
        self.assertTrue(made)
        self.assertFalse(Path(made[0]).exists())


class LegacyImportLimitTest(ApiCase):
    def test_the_old_import_route_refuses_a_file_over_the_limit(self):
        with mock.patch("server.app.MAX_FSZ_BYTES", 10):
            answer = self.client.post("/api/facesets/import", files=[("files", ("big.fsz", b"0" * 100))])
        self.assertIn(answer.status_code, (400, 413, 422), answer.text)
        self.assertEqual(self.client.get("/api/facesets").json(), [])


if __name__ == "__main__":
    unittest.main()
