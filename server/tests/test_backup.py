"""Backup and restore: the file, what is checked before anything is written, keep / replace / both, and the hostile cases."""
import contextlib
import errno
import io
import json
import re
import shutil
import stat
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from server import backup, projects
from server.app import create_app
from server.settings import read_json, write_json
from server.tests.test_api import LOCAL, PICTURE, FakeEngine

HEX_A, HEX_B = "a" * 32, "b" * 32
ALL = ["facesets", "presets", "settings", "projects"]
ALLOWED = re.compile(r"(manifest\.json|presets\.json|settings\.json|facesets/[0-9a-f]{32}/(set\.json|[0-9a-f]{32}\.png)|projects/[0-9a-f]{32}/.+)")


def fake_check(folder):
    """Stand-in for projects.check: a project is readable when its project.json says so."""
    data = read_json(Path(folder) / "project.json", None)
    return data if isinstance(data, dict) and data.get("id") else None


def fake_rename(folder, new_id, new_name):
    path = Path(folder) / "project.json"
    write_json(path, {**read_json(path, {}), "id": new_id, "name": new_name})


@contextlib.contextmanager
def server(folder):
    engine = FakeEngine()
    client = TestClient(create_app(engine, folder), base_url=LOCAL)
    with client:
        while engine.state == "starting":
            time.sleep(0.01)
        yield client


def wait_done(client):
    """The backup that is being made or was made last, once it is no longer being made."""
    for _ in range(1000):
        job = client.get("/api/backup/current").json()
        if job and job["state"] != "making":
            return job
        time.sleep(0.02)
    raise AssertionError("the backup did not finish")


def zipped(entries, manifest=None):
    """A backup file made by hand. entries: (name or ZipInfo, bytes). manifest=False leaves it out."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        if manifest is not False:
            archive.writestr("manifest.json", json.dumps(manifest or {"format": "recast-backup", "version": 1, "app": "t", "created": 1, "parts": {}}))
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def symlink(name):
    info = zipfile.ZipInfo(name)
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.patches = [mock.patch.object(projects, "check", fake_check, create=True),
                        mock.patch.object(projects, "rename", fake_rename, create=True)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def folder(self, name):
        path = self.dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def make_set(self, client, name):
        key = client.post("/api/facesets", json={"name": name}).json()["id"]
        client.post(f"/api/facesets/{key}/pictures", files=[("files", (f"{name}.png", PICTURE))])
        return key

    def fill(self, client, data, name="Anna"):
        """One face set, one preset, settings that differ from the standard ones and one project."""
        self.make_set(client, name)
        client.post("/api/presets", json={"name": "Film", "options": {"enhancer": "none"}})
        client.patch("/api/settings", json={"threads": 4})
        project = data / "projects" / HEX_A
        project.mkdir(parents=True)
        write_json(project / "project.json", {"id": HEX_A, "name": "Trip", "updated": 5})
        (project / "clip.mp4").write_bytes(b"v" * 5000)

    def make(self, client, parts=ALL):
        response = client.post("/api/backup", json={"parts": list(parts)})
        self.assertEqual(response.status_code, 201, response.text)
        job = wait_done(client)
        self.assertEqual(job["state"], "ready", job)
        return client.get(f"/api/backup/{job['id']}/file").content

    def check(self, client, payload, name="Recast backup.recast"):
        return client.post("/api/backup/check", params={"name": name}, content=payload,
                           headers={"Content-Type": "application/octet-stream"})

    def check_ok(self, client, payload):
        response = self.check(client, payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def restore(self, client, check, parts, existing="keep", only=None):
        body = {"parts": parts, "existing": existing}
        if only is not None:
            body["only"] = only
        response = client.post(f"/api/backup/{check['id']}/restore", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_round_trip_to_an_empty_folder_and_no_private_data(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            for name in ("phone.json", "phone-key.pem", "shared.json", "night.json"):
                (a / name).write_text("SECRET-" + name, "utf-8")
            (a / "logs").mkdir()
            (a / "logs" / "details.log").write_text("SECRET-LOG", "utf-8")
            summary = client.get("/api/backup").json()
            self.assertEqual({part: value["count"] for part, value in summary["parts"].items()},
                             {"facesets": 1, "presets": 1, "settings": 1, "projects": 1})
            payload = self.make(client)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            self.assertTrue(all(ALLOWED.fullmatch(name) for name in names), names)
            for name in names:
                self.assertNotIn(b"SECRET", archive.read(name), name)
            self.assertEqual(archive.getinfo(f"projects/{HEX_A}/clip.mp4").compress_type, zipfile.ZIP_STORED)
            picture = next(name for name in names if name.endswith(".png"))
            self.assertEqual(archive.getinfo(picture).compress_type, zipfile.ZIP_STORED)
            self.assertEqual(json.loads(archive.read("manifest.json"))["format"], "recast-backup")

        b = self.folder("b")
        with server(b) as client:
            check = self.check_ok(client, payload)
            self.assertEqual([item["state"] for item in check["parts"]["facesets"]["items"]], ["new"])
            self.assertEqual([item["state"] for item in check["parts"]["presets"]["items"]], ["new"])
            self.assertEqual(check["parts"]["settings"]["state"], "different")
            self.assertEqual([item["state"] for item in check["parts"]["projects"]["items"]], ["new"])
            self.assertEqual([p.name for p in (b / "backups-temp").iterdir()], [check["id"]], "only the checked folder is kept")
            answer = self.restore(client, check, ALL, "replace")
            self.assertEqual(answer["parts"]["facesets"]["added"], ["Anna"])
            self.assertEqual(answer["parts"]["presets"]["added"], ["Film"])
            self.assertEqual(answer["parts"]["settings"]["replaced"], ["Settings"])
            self.assertEqual(answer["parts"]["projects"]["added"], ["Trip"])
            self.assertEqual([s["name"] for s in client.get("/api/facesets").json()], ["Anna"])
            self.assertEqual([p["name"] for p in client.get("/api/presets").json()], ["Film"])
            self.assertEqual(client.get("/api/settings").json()["threads"], 4)
            self.assertTrue((b / "projects" / HEX_A / "clip.mp4").is_file())
            self.assertEqual(list((b / "backups-temp").iterdir()), [], "the checked folder is removed after the restore")

    def test_keep_replace_and_both_on_the_same_sets(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            payload = self.make(client)
            key = client.get("/api/facesets").json()[0]["id"]
            client.patch(f"/api/facesets/{key}", json={"name": "Anna 2"})
            preset = client.get("/api/presets").json()[0]["id"]
            client.put(f"/api/presets/{preset}", json={"name": "Film 2", "options": {"enhancer": "none"}})

            check = self.check_ok(client, payload)
            self.assertEqual(check["parts"]["facesets"]["items"][0]["state"], "older")
            kept = self.restore(client, check, ["facesets", "presets"], "keep")
            self.assertEqual((kept["parts"]["facesets"]["skipped"], kept["parts"]["presets"]["skipped"]), (["Anna"], ["Film"]))
            self.assertEqual([s["name"] for s in client.get("/api/facesets").json()], ["Anna 2"])
            self.assertEqual([p["name"] for p in client.get("/api/presets").json()], ["Film 2"])

            swapped = self.restore(client, self.check_ok(client, payload), ["facesets", "presets"], "replace")
            self.assertEqual((swapped["parts"]["facesets"]["replaced"], swapped["parts"]["presets"]["replaced"]), (["Anna"], ["Film"]))
            self.assertEqual([s["name"] for s in client.get("/api/facesets").json()], ["Anna"])
            self.assertEqual([p["name"] for p in client.get("/api/presets").json()], ["Film"])

            both = self.restore(client, self.check_ok(client, payload), ["facesets", "presets"], "both")
            self.assertEqual((both["parts"]["facesets"]["added"], both["parts"]["presets"]["added"]), (["Anna (backup)"], ["Film (backup)"]))
            self.assertEqual(sorted(s["name"] for s in client.get("/api/facesets").json()), ["Anna", "Anna (backup)"])
            presets = client.get("/api/presets").json()
            self.assertEqual(sorted(p["name"] for p in presets), ["Film", "Film (backup)"])
            self.assertEqual(len({p["id"] for p in presets}), 2)

    def test_a_new_note_tag_or_star_makes_a_set_different(self):
        with server(self.folder("a")) as client:
            key = self.make_set(client, "Anna")
            content = self.make(client, ["facesets"])
            state = lambda: self.check_ok(client, content)["parts"]["facesets"]["items"][0]["state"]
            self.assertEqual(state(), "same")
            for change, back in (({"note": "side light"}, {"note": ""}), ({"tags": ["film"]}, {"tags": []}), ({"favourite": True}, {"favourite": False})):
                client.patch(f"/api/facesets/{key}", json=change)
                self.assertEqual(state(), "different", change)
                client.patch(f"/api/facesets/{key}", json=back)
                self.assertEqual(state(), "same", back)

    def test_only_brings_back_the_chosen_items(self):
        a = self.folder("a")
        with server(a) as client:
            self.make_set(client, "Anna")
            self.make_set(client, "Bea")
            payload = self.make(client, ["facesets"])
            first, second = [s["id"] for s in client.get("/api/facesets").json()]
            check = self.check_ok(client, payload)
            names = {item["id"]: item["name"] for item in check["parts"]["facesets"]["items"]}
            client.delete(f"/api/facesets/{first}")
            client.delete(f"/api/facesets/{second}")
            answer = self.restore(client, check, ["facesets"], "keep", only=[second])
            self.assertEqual(answer["parts"]["facesets"]["added"], [names[second]])
            self.assertEqual([s["id"] for s in client.get("/api/facesets").json()], [second])

    def test_the_output_folder_is_taken_only_when_it_exists_here(self):
        a = self.folder("a")
        missing = self.dir / "not-here"
        with server(a) as client:
            client.patch("/api/settings", json={"output_dir": str(missing)})  # creates the folder
            payload = self.make(client, ["settings"])
            missing.rmdir()
        b = self.folder("b")
        with server(b) as client:
            check = self.check_ok(client, payload)
            self.assertFalse(check["parts"]["settings"]["output_here"])
            answer = self.restore(client, check, ["settings"], "replace")
            self.assertTrue(any("not on this computer" in note for note in answer["notes"]), answer)
            self.assertEqual(client.get("/api/settings").json()["output_dir"], "")

    def test_damaged_items_are_named_and_the_rest_still_comes_back(self):
        payload = zipped([
            (f"facesets/{HEX_A}/set.json", json.dumps({"name": "Good", "pictures": [HEX_B], "created": 1, "updated": 2})),
            (f"facesets/{HEX_A}/{HEX_B}.png", PICTURE),
            (f"facesets/{HEX_B}/set.json", json.dumps({"name": "Broken", "pictures": ["c" * 32]})),
            (f"facesets/{HEX_B}/{'c' * 32}.png", b"not a picture"),
            ("presets.json", b"\x80\x04\x95 pickled stuff"),
            ("settings.json", b"[1, 2]"),
        ])
        b = self.folder("b")
        with server(b) as client:
            check = self.check_ok(client, payload)
            self.assertEqual([item["name"] for item in check["parts"]["facesets"]["items"]], ["Good"])
            self.assertEqual([d["name"] for d in check["parts"]["facesets"]["damaged"]], [HEX_B])
            self.assertIn("not a readable PNG", check["parts"]["facesets"]["damaged"][0]["why"])
            self.assertTrue(check["parts"]["presets"]["damaged"])
            self.assertTrue(check["parts"]["settings"]["damaged"])
            answer = self.restore(client, check, ["facesets", "presets", "settings"], "keep")
            self.assertEqual(answer["parts"]["facesets"]["added"], ["Good"])
            self.assertEqual(answer["parts"]["facesets"]["damaged"][0]["name"], HEX_B)
            self.assertFalse((b / "facesets" / HEX_B).exists())

    def test_a_preset_with_wrong_settings_is_damaged_alone(self):
        good = {"id": HEX_A, "name": "Good", "emoji": "x", "options": {"enhancer": "none"}}
        bad = {"id": HEX_B, "name": "Bad", "emoji": "x", "options": {"enhancer": 12345678}}
        with server(self.folder("b")) as client:
            check = self.check_ok(client, zipped([("presets.json", json.dumps([good, bad]))]))
            self.assertEqual([p["name"] for p in check["parts"]["presets"]["items"]], ["Good"])
            self.assertEqual(check["parts"]["presets"]["damaged"][0]["name"], "Bad")

    def test_hostile_files_are_refused_and_nothing_is_written(self):
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps({"format": "recast-backup", "version": 1}))
            archive.writestr(f"projects/{HEX_A}/big.bin", b"\0" * (50 << 20))   # 50 MB that shrinks to almost nothing
        cases = {
            "not a zip": b"hello, I am not a zip file",
            "no manifest": zipped([], manifest=False),
            "other format": zipped([], manifest={"format": "other", "version": 1}),
            "newer version": zipped([], manifest={"format": "recast-backup", "version": 2}),
            "parent folder": zipped([("../evil.json", "{}")]),
            "absolute": zipped([("/etc/evil.json", "{}")]),
            "drive letter": zipped([("C:/evil.json", "{}")]),
            "parent inside": zipped([("facesets/../evil.json", "{}")]),
            "dot dot in project": zipped([(f"projects/{HEX_A}/../../x.json", "{}")]),
            "unknown name": zipped([("model.pkl", b"\x80\x04pickle")]),
            "pickle in a set": zipped([(f"facesets/{HEX_A}/model.pkl", b"\x80\x04")]),
            "upper case picture": zipped([(f"facesets/{HEX_A}/{HEX_B}.PNG", PICTURE)]),
            "symlink": zipped([(symlink(f"facesets/{HEX_A}/{HEX_B}.png"), b"/etc/passwd")]),
            "symlink in a project": zipped([(symlink(f"projects/{HEX_A}/x"), b"/")]),
            "reserved name": zipped([(f"projects/{HEX_A}/CON.txt", "x")]),
            "zip bomb": bomb.getvalue(),
        }
        b = self.folder("b")
        with server(b) as client:
            for label, payload in cases.items():
                response = self.check(client, payload)
                self.assertEqual(response.status_code, 422, (label, response.text))
                self.assertTrue(response.json()["detail"], label)
            self.assertEqual(client.get("/api/facesets").json(), [])
            self.assertEqual(list((b / "backups-temp").iterdir()), [], "a refused file leaves nothing behind")
            self.assertEqual(list((b / "projects").iterdir()) if (b / "projects").is_dir() else [], [])
        self.assertFalse((self.dir / "evil.json").exists())

    def test_limits_on_count_and_size(self):
        many = zipped([(f"projects/{HEX_A}/f{i}.txt", "x") for i in range(6)])
        with server(self.folder("b")) as client, mock.patch.object(backup, "MAX_ENTRIES", 3):
            self.assertEqual(self.check(client, many).status_code, 422)
        big = zipped([(f"projects/{HEX_A}/f.bin", b"y" * 5000)])
        with server(self.folder("c")) as client, mock.patch.object(backup, "MAX_ENTRY", 1000):
            self.assertEqual(self.check(client, big).status_code, 422)
        with server(self.folder("d")) as client, mock.patch.object(backup, "MAX_TOTAL", 1000):
            self.assertIn(self.check(client, big).status_code, (413, 422))   # the upload itself is too big

    def test_a_file_that_is_not_the_size_it_says_is_refused(self):
        payload = zipped([(f"projects/{HEX_A}/f.bin", b"y" * 5000)])
        real_open = zipfile.ZipFile.open

        def open_short(archive, info, *args, **kwargs):
            if str(info.filename).startswith("projects/"):
                info.file_size = 100   # the header claims less than the real length
            return real_open(archive, info, *args, **kwargs)
        with mock.patch.object(zipfile.ZipFile, "open", open_short), server(self.folder("b")) as client:
            self.assertEqual(self.check(client, payload).status_code, 422)
            self.assertEqual(list((self.dir / "b" / "backups-temp").iterdir()), [])

    def test_disk_full_before_the_check_and_while_making(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            with mock.patch.object(backup, "free_space", return_value=0):
                self.assertEqual(client.post("/api/backup", json={"parts": ["facesets"]}).status_code, 507)
                self.assertEqual(self.check(client, zipped([])).status_code, 507)
        with server(self.folder("c")) as client:
            desk = backup.Desk(client.app.state.context)
            desk.start()
            plan = backup._plan(client.app.state.context, ["presets"])
            item = backup.Backup("make", "x.recast")
            item.total, item.path = plan["total"], desk.temp / f"{item.id}.recast"
            real = backup.write_archive

            def full(path, plan, step):
                real(path, plan, step)   # something is written first, then the disk is full
                raise OSError(errno.ENOSPC, "No space left on device")
            with mock.patch.object(backup, "write_archive", full):
                desk._make(item, plan)
            self.assertEqual(item.state, "failed")
            self.assertIn("disk is full", item.message)
            self.assertEqual(list(desk.temp.iterdir()), [], "the partial file is removed")

    def test_a_project_that_changes_meanwhile_fails_the_backup(self):
        with server(self.folder("a")) as client:
            client.post("/api/targets", files=[("files", ("clip.png", PICTURE))])
            client.post("/api/projects", json={"name": "Trip", "state": {}})
            ctx = client.app.state.context
            plan = backup._plan(ctx, ("projects",))
            next(source for rel, source, _ in plan["projects"][0][1] if rel.startswith("files/")).unlink()
            desk = backup.Desk(ctx)
            desk.start()
            item = backup.Backup("make", "x.recast")
            item.path = desk.temp / f"{item.id}.recast"
            desk._make(item, plan)
            self.assertEqual(item.state, "failed")
            self.assertIn("start it again", item.message)
            self.assertEqual(list(desk.temp.iterdir()), [])

    def test_stop_in_the_middle_keeps_nothing(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            ctx = client.app.state.context
            desk = backup.Desk(ctx)
            desk.start()
            plan = backup._plan(ctx, ALL)
            item = backup.Backup("make", "x.recast")
            item.total, item.path = plan["total"], desk.temp / f"{item.id}.recast"
            real = backup.write_archive
            seen = []

            def stop_after_three(path, plan, step):
                def counting(count):
                    seen.append(count)
                    if len(seen) == 3:
                        item.cancel.set()
                    step(count)
                return real(path, plan, counting)
            with mock.patch.object(backup, "write_archive", stop_after_three):
                desk._make(item, plan)
            self.assertEqual((item.state, len(seen)), ("stopped", 3))
            self.assertEqual(list(desk.temp.iterdir()), [])

    def test_stop_after_the_last_progress_step_does_not_publish_the_backup(self):
        with server(self.folder("a")) as client:
            ctx = client.app.state.context
            desk = backup.Desk(ctx)
            desk.start()
            item = backup.Backup("make", "x.recast")
            item.path = desk.temp / f"{item.id}.recast"
            at_end, release = threading.Event(), threading.Event()

            def finish_after_pause(path, plan, step):
                step(1)  # the final progress callback has already returned
                Path(path).write_bytes(b"complete archive")
                at_end.set()
                release.wait(5)

            with desk.lock:
                desk.items[item.id] = item
            with mock.patch.object(backup, "write_archive", finish_after_pause):
                worker = threading.Thread(target=desk._make, args=(item, {}), daemon=True)
                worker.start()
                self.assertTrue(at_end.wait(5))
                desk.stop(item.id)
                release.set()
                worker.join(5)

            self.assertFalse(worker.is_alive())
            self.assertEqual(item.state, "stopped")
            self.assertFalse(item.path.exists())
            self.assertEqual(list(desk.temp.iterdir()), [])

    def test_progress_events_and_download_name(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            events = []
            with mock.patch.object(client.app.state.context, "publish", events.append):
                payload = self.make(client, ["presets"])
                for _ in range(200):
                    if events and events[-1]["backup"]["state"] == "ready":
                        break
                    time.sleep(0.01)
            self.assertTrue(all(event["type"] == "backup" for event in events))
            self.assertEqual(events[-1]["backup"]["state"], "ready")
            self.assertTrue(payload.startswith(b"PK"))
            job = client.get("/api/backup/current").json()
            disposition = client.get(f"/api/backup/{job['id']}/file").headers["content-disposition"]
            self.assertIn("Recast%20backup%20", disposition)
            self.assertTrue(disposition.endswith(".recast"), disposition)

    def test_a_made_backup_expires(self):
        with server(self.folder("a")) as client:
            job = client.post("/api/backup", json={"parts": ["presets"]}).json()
            self.assertEqual(wait_done(client)["state"], "ready")
            with mock.patch.object(backup, "KEEP_FOR", 0):
                self.assertIsNone(client.get("/api/backup/current").json())
                self.assertEqual(client.get(f"/api/backup/{job['id']}/file").status_code, 404)

    def test_one_backup_at_a_time_and_stop_is_possible(self):
        a = self.folder("a")
        with server(a) as client:
            self.fill(client, a)
            client.post("/api/backup", json={"parts": ["projects"]})
            again = client.post("/api/backup", json={"parts": ["projects"]})
            self.assertIn(again.status_code, (201, 409))
            job = client.get("/api/backup/current").json()
            self.assertEqual(client.delete(f"/api/backup/{job['id']}").status_code, 204)
            for _ in range(1000):
                current = client.get("/api/backup/current").json()
                if current is None or current["state"] != "making":
                    break
                time.sleep(0.02)
            self.assertTrue(current is None or current["state"] in ("ready", "stopped"), current)

    def test_bad_requests(self):
        with server(self.folder("a")) as client:
            self.assertEqual(client.post("/api/backup", json={"parts": []}).status_code, 422)
            self.assertEqual(client.post("/api/backup", json={"parts": ["phones"]}).status_code, 422)
            self.assertEqual(client.get("/api/backup/nope/file").status_code, 404)
            self.assertEqual(client.post("/api/backup/nope/restore", json={"parts": ["presets"]}).status_code, 404)
            self.assertEqual(client.delete("/api/backup/nope").status_code, 404)
            check = self.check_ok(client, zipped([]))
            self.assertEqual(client.post(f"/api/backup/{check['id']}/restore", json={"parts": ["presets"], "existing": "merge"}).status_code, 422)


class SwapTest(unittest.TestCase):
    def test_the_old_folder_goes_only_after_the_new_one_is_in_place(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            target, trash = root / "set", root / "trash"
            trash.mkdir()
            target.mkdir()
            (target / "old.txt").write_text("old", "utf-8")
            new = root / "new"
            new.mkdir()
            (new / "new.txt").write_text("new", "utf-8")
            backup._swap(target, new, trash)
            self.assertEqual([p.name for p in target.iterdir()], ["new.txt"])
            self.assertEqual(list(trash.iterdir()), [])
            (target / "keep.txt").write_text("keep", "utf-8")
            with self.assertRaises(OSError):
                backup._swap(target, root / "missing", trash)
            self.assertEqual(sorted(p.name for p in target.iterdir()), ["keep.txt", "new.txt"], "the old folder is back when the new one cannot be placed")

    def test_stage_finishing_does_not_clear_busy_while_restore_is_running(self):
        import threading
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            desk = backup.Desk(SimpleNamespace(data=root))
            desk.temp.mkdir(parents=True)
            seen = []

            class ObservedBackup(backup.Backup):
                @property
                def state(self):
                    return self._state

                @state.setter
                def state(self, value):
                    self._state = value
                    if value == "checked":
                        seen.append(self.busy)

            item = ObservedBackup("check", "b.recast")
            desk.items[item.id] = item
            upload = desk.temp / f"{item.id}.recast"
            upload.write_bytes(zipped([]))
            with mock.patch.object(backup, "inspect", return_value={"ok": True}):
                desk.stage(item, upload)
            self.assertEqual(item.state, "checked")
            self.assertFalse(item.busy)
            self.assertTrue(seen == [True])


if __name__ == "__main__":
    unittest.main()
