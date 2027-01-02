import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from server import backup, projects


class BackupLifecycleTests(unittest.TestCase):
    def desk(self, root):
        root.mkdir(parents=True, exist_ok=True)
        ctx = SimpleNamespace(data=root, publish=lambda event: None)
        desk = backup.Desk(ctx)
        desk.temp.mkdir(parents=True, exist_ok=True)
        return desk

    def test_failed_upload_stream_removes_the_partial_file(self):
        class Request:
            headers = {}

            async def stream(self):
                yield b"x"
                yield b"too large"

        with tempfile.TemporaryDirectory() as temporary:
            desk = self.desk(Path(temporary))
            upload = desk.temp / "incoming.recast"
            with mock.patch.object(backup, "MAX_TOTAL", 3):
                with self.assertRaises(HTTPException):
                    asyncio.run(desk.receive(Request(), upload))
            self.assertFalse(upload.exists())

    def test_only_the_first_concurrent_restore_can_consume_a_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            desk = self.desk(Path(temporary))
            item = backup.Backup("check", "checked.recast")
            item.state = "checked"
            item.busy = False
            item.path = desk.temp / item.id
            item.path.mkdir()
            with desk.lock:
                desk.items[item.id] = item
            first_ref = desk.find(item.id, "check")
            second_ref = desk.find(item.id, "check")
            entered, release = threading.Event(), threading.Event()
            calls, results, errors = [], [], []

            def fake_restore(one, body):
                calls.append(one.path.exists())
                if len(calls) == 1:
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("restore was not released")
                return {"restored": True}

            desk._restore = fake_restore
            body = backup.Restore(parts=["projects"])

            def run(ref):
                try:
                    results.append(desk.restore(ref, body))
                except HTTPException as exc:
                    errors.append(exc.status_code)

            one = threading.Thread(target=run, args=(first_ref,))
            two = threading.Thread(target=run, args=(second_ref,))
            one.start()
            self.assertTrue(entered.wait(3))
            two.start()
            time.sleep(0.05)
            release.set()
            one.join(3)
            two.join(3)
            self.assertFalse(one.is_alive())
            self.assertFalse(two.is_alive())
            self.assertEqual(len(results), 1)
            self.assertEqual(errors, [409])
            self.assertEqual(calls, [True])

    def test_delete_cannot_remove_a_backup_after_restore_has_claimed_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            desk = self.desk(Path(temporary))
            stop_reading, release_stop = threading.Event(), threading.Event()

            class ControlledBackup(backup.Backup):
                def __init__(self):
                    self._busy = False
                    self.stop_checked = stop_reading
                    super().__init__("check", "checked.recast")
                    self.busy = False
                    self.state = "checked"
                    self.path = desk.temp / self.id
                    self.path.mkdir()

                @property
                def busy(self):
                    if threading.current_thread().name == "stop-request" and not self.stop_checked.is_set():
                        self.stop_checked.set()
                        if not release_stop.wait(5):
                            raise TimeoutError("stop was not released")
                    return self._busy

                @busy.setter
                def busy(self, value):
                    self._busy = value

            item = ControlledBackup()
            with desk.lock:
                desk.items[item.id] = item
            restore_entered, release_restore = threading.Event(), threading.Event()
            errors, stop_errors = [], []

            def fake_restore(one, body):
                restore_entered.set()
                if not release_restore.wait(5):
                    raise TimeoutError("restore was not released")
                return {"restored": True}

            desk._restore = fake_restore
            def stop():
                try:
                    desk.stop(item.id)
                except HTTPException as exc:
                    stop_errors.append(exc.status_code)

            stopper = threading.Thread(target=stop, name="stop-request")

            def restore():
                try:
                    desk.restore(item, backup.Restore(parts=["projects"]))
                except HTTPException as exc:
                    errors.append(exc.status_code)

            worker = threading.Thread(target=restore)
            stopper.start()
            self.assertTrue(stop_reading.wait(3))
            worker_started_during_stop = None
            try:
                worker.start()
                worker_started_during_stop = restore_entered.wait(0.2)
            finally:
                release_stop.set()
                release_restore.set()
            stopper.join(3)
            worker.join(3)
            self.assertFalse(worker_started_during_stop, "DELETE must claim the checked item before restore can start")
            self.assertFalse(stopper.is_alive())
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [409])
            self.assertEqual(stop_errors, [])
            self.assertFalse(item.path.exists())

    def test_backup_project_restore_waits_for_an_inflight_save(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "data"
            key = "a" * 32
            destination = data / "projects" / key
            destination.mkdir(parents=True)
            (destination / "project.json").write_text(json.dumps({"id": key, "name": "Before"}), "utf-8")
            archive = root / "backup" / "projects" / key
            archive.mkdir(parents=True)
            (archive / "project.json").write_text(json.dumps({"id": key, "name": "Restored"}), "utf-8")
            pending = data / "projects" / f".tmp-{key}-pending"
            pending.mkdir()
            (pending / "project.json").write_text(json.dumps({"id": key, "name": "Pending save"}), "utf-8")
            desk = self.desk(data)
            held, release, restored = threading.Event(), threading.Event(), threading.Event()
            out = {"added": [], "replaced": [], "skipped": [], "damaged": []}

            def check(folder):
                try:
                    info = json.loads((Path(folder) / "project.json").read_text("utf-8"))
                    return info if isinstance(info, dict) and info.get("id") else None
                except OSError:
                    return None

            def pending_save():
                with projects.saving:
                    held.set()
                    if not release.wait(5):
                        raise TimeoutError("save was not released")
                    projects._replace_folder(pending, destination)

            def restore():
                with mock.patch.object(projects, "check", check):
                    desk._restore_projects(root / "backup", backup.Restore(parts=["projects"], existing="replace"), None, out)
                restored.set()

            saver = threading.Thread(target=pending_save)
            saver.start()
            self.assertTrue(held.wait(3))
            worker = threading.Thread(target=restore)
            worker.start()
            self.assertFalse(restored.wait(0.2), "restore must wait for the save's atomic folder swap")
            release.set()
            saver.join(3)
            worker.join(3)
            self.assertFalse(saver.is_alive())
            self.assertFalse(worker.is_alive())
            self.assertEqual(json.loads((destination / "project.json").read_text("utf-8"))["name"], "Restored")
            self.assertEqual(out["replaced"], ["Restored"])


if __name__ == "__main__":
    unittest.main()
