"""The face set library: favourites, tags, notes, bulk changes, copy and merge, zip export and import, picture checks kept."""
import io
import json
import math
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from server import engine as engine_module
from server import facesets as module
from server.facesets import Facesets, clean_tags
from server.tests.test_api import PICTURE, ApiCase

BLACK = cv2.imencode(".png", np.zeros((80, 80, 3), np.uint8))[1].tobytes()


class LibraryCase(ApiCase):
    def make(self, name, *pictures):
        key = self.client.post("/api/facesets", json={"name": name}).json()["id"]
        if pictures:
            files = [("files", (f"{i}.png", data)) for i, data in enumerate(pictures)]
            self.assertEqual(self.client.post(f"/api/facesets/{key}/pictures", files=files).status_code, 200)
        return key

    def fsz(self, key):
        return self.client.get(f"/api/facesets/{key}/file").content

    def listed(self):
        return {s["id"]: s for s in self.client.get("/api/facesets").json()}


class SetFileTest(LibraryCase):
    def test_old_set_file_still_loads_with_defaults(self):
        folder = Path(self.dir.name, "facesets", "a" * 32)
        folder.mkdir(parents=True)
        (folder / f"{'b' * 32}.png").write_bytes(PICTURE)
        (folder / "set.json").write_text(json.dumps({"name": "Old", "pictures": ["b" * 32], "created": 5, "updated": 6}))
        info = Facesets(Path(self.dir.name, "facesets"), self.engine).info("a" * 32)
        self.assertEqual((info["name"], info["favourite"], info["tags"], info["note"], info["used"], info["quality"]),
                         ("Old", False, [], "", 0, None))
        self.assertEqual(len(info["pictures"]), 1)

    def test_damaged_sets_are_skipped_or_cleaned(self):
        root = Path(self.dir.name, "facesets")
        broken = {"broken": "{not json", "list": "[1, 2]", "noname": json.dumps({"pictures": []}),
                  "blankname": json.dumps({"name": "  "}), "numname": json.dumps({"name": 7})}
        for key, text in broken.items():
            (root / key).mkdir(parents=True)
            (root / key / "set.json").write_text(text)
        good = "c" * 32
        (root / good).mkdir()
        (root / good / f"{'d' * 32}.png").write_bytes(PICTURE)
        (root / good / "set.json").write_text(
            '{"name": "Kept", "pictures": ["%s", "../escape", 5, "%s"], "created": NaN, "updated": "soon",'
            ' "favourite": "yes", "tags": {"a": 1}, "note": 12, "used": true,'
            ' "quality": {"score": 300, "grade": "gold", "checked": 1, "fingerprint": "x"}}' % ("d" * 32, "e" * 32))
        kept = Facesets(root, self.engine)
        self.assertEqual(set(kept.sets), {good})
        info = kept.info(good)
        self.assertEqual((info["favourite"], info["tags"], info["note"], info["used"], info["quality"]),
                         (False, [], "", 0, None))
        self.assertEqual([p["id"] for p in info["pictures"]], ["d" * 32])
        self.assertEqual((info["created"], info["updated"]), (0, 0))

    def test_unknown_fields_are_kept_when_saving(self):
        key = self.make("Keep")
        path = Path(self.dir.name, "facesets", key, "set.json")
        data = json.loads(path.read_text("utf-8"))
        data["colour"], data["future"] = "red", {"a": [1]}
        path.write_text(json.dumps(data))
        self.engine.release.set()
        Facesets(Path(self.dir.name, "facesets"), self.engine).change(key, favourite=True)  # a restart reads the file again
        saved = json.loads(path.read_text("utf-8"))
        self.assertEqual((saved["colour"], saved["future"], saved["favourite"]), ("red", {"a": [1]}, True))


class FieldsTest(LibraryCase):
    def test_favourite_tags_and_note_do_not_change_updated(self):
        key = self.make("Anna", PICTURE)
        before = self.listed()[key]["updated"]
        time.sleep(0.01)
        self.client.patch(f"/api/facesets/{key}", json={"favourite": True, "tags": ["Family"], "note": " Fine light "})
        info = self.listed()[key]
        self.assertEqual((info["favourite"], info["tags"], info["note"], info["updated"]), (True, ["Family"], "Fine light", before))
        time.sleep(0.01)
        self.client.patch(f"/api/facesets/{key}", json={"name": "Anna K"})
        self.assertGreater(self.listed()[key]["updated"], before)

    def test_same_name_or_order_does_not_change_updated(self):
        key = self.make("Anna", PICTURE, BLACK)
        info = self.client.get("/api/facesets").json()[0]
        before = info["updated"]
        time.sleep(0.01)
        self.client.patch(f"/api/facesets/{key}", json={"name": "Anna"})
        self.client.patch(f"/api/facesets/{key}", json={"pictures": [p["id"] for p in info["pictures"]]})
        self.assertEqual(self.listed()[key]["updated"], before)

    def test_tags_are_trimmed_and_have_no_doubles(self):
        key = self.make("Anna")
        answer = self.client.patch(f"/api/facesets/{key}", json={"tags": ["  Family  ", "family", "Trip  to   Rome"]}).json()
        self.assertEqual(answer["tags"], ["Family", "Trip to Rome"])

    def test_bad_tags_and_notes_are_refused(self):
        key = self.make("Anna")
        bad = [{"tags": [f"t{i}" for i in range(13)]}, {"tags": ["x" * 25]}, {"tags": ["   "]}, {"tags": "Family"},
               {"tags": [3]}, {"note": "n" * 501}, {"favourite": "maybe"}]
        for body in bad:
            self.assertEqual(self.client.patch(f"/api/facesets/{key}", json=body).status_code, 422, body)
        self.assertEqual(self.client.patch(f"/api/facesets/{key}", json={"note": "n" * 500}).json()["note"], "n" * 500)
        self.assertEqual(self.client.patch(f"/api/facesets/{key}", json={"tags": [f"t{i}" for i in range(12)]}).status_code, 200)

    def test_clean_tags_rules(self):
        self.assertEqual(clean_tags(["Ab", "ab ", " Cd "]), ["Ab", "Cd"])
        for bad in (["x" * 25], [""], [f"t{i}" for i in range(13)], None, "x"):
            with self.assertRaises(ValueError, msg=str(bad)):
                clean_tags(bad)

    def test_use_marks_used_but_not_updated(self):
        source, _ = self.ready()
        key = self.make("Anna", PICTURE)
        before = self.listed()[key]
        time.sleep(0.01)
        self.assertEqual(self.client.post(f"/api/facesets/{key}/use").status_code, 201)
        after = self.listed()[key]
        self.assertGreater(after["used"], 0)
        self.assertEqual(after["updated"], before["updated"])

    def test_quality_is_kept_while_the_pictures_stay(self):
        key = self.make("Anna", PICTURE, BLACK)
        updated = self.listed()[key]["updated"]
        self.assertIsNone(self.listed()[key]["quality"])
        answer = self.client.get(f"/api/facesets/{key}/check").json()
        quality = self.listed()[key]["quality"]
        self.assertEqual((quality["score"], quality["grade"]), (answer["score"], module.grade_of(answer["score"])))
        self.assertGreater(quality["checked"], 0)
        self.assertEqual(self.listed()[key]["updated"], updated)
        self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("c.png", PICTURE))])
        self.assertIsNone(self.listed()[key]["quality"])

    def test_check_of_changed_pictures_is_not_kept(self):
        key = self.make("Anna", PICTURE)
        facesets = Facesets(Path(self.dir.name, "facesets"), self.engine)
        facesets.remember_quality(key, {"id": key, "score": 80, "pictures": [{"id": "f" * 32}]})
        self.assertIsNone(facesets.info(key)["quality"], "a check that does not match the pictures is not kept")


class BulkTest(LibraryCase):
    def test_many_tag_untag_favourite_and_delete(self):
        a, b, c = self.make("A"), self.make("B"), self.make("C")
        answer = self.client.post("/api/facesets/many", json={"ids": [a, b], "do": "tag", "tag": "Trip"}).json()
        self.assertEqual({s["id"]: s["tags"] for s in answer if s["id"] in (a, b)}, {a: ["Trip"], b: ["Trip"]})
        self.client.post("/api/facesets/many", json={"ids": [a, b], "do": "untag", "tag": "trip"})
        self.client.post("/api/facesets/many", json={"ids": [a], "do": "favourite"})
        self.assertEqual((self.listed()[a]["favourite"], self.listed()[a]["tags"], self.listed()[b]["tags"]), (True, [], []))
        self.client.post("/api/facesets/many", json={"ids": [a], "do": "unfavourite"})
        self.assertFalse(self.listed()[a]["favourite"])
        answer = self.client.post("/api/facesets/many", json={"ids": [b, c], "do": "delete"})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(sorted(s["id"] for s in answer.json()), sorted([a]))

    def test_bulk_change_is_all_or_nothing(self):
        a, b = self.make("A"), self.make("B")
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [a, "nope"], "do": "favourite"}).status_code, 404)
        self.assertFalse(self.listed()[a]["favourite"])
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [a], "do": "delete", "tag": None}).status_code, 200)
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [b], "do": "tag"}).status_code, 422)
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [b], "do": "tag", "tag": " "}).status_code, 422)
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [b], "do": "burn"}).status_code, 422)
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": [], "do": "favourite"}).status_code, 422)
        self.assertEqual(list(self.listed()), [b])

    def test_tag_limit_is_checked_before_any_change(self):
        keys = [self.make(f"S{i}") for i in range(2)]
        for i in range(12):
            self.client.patch(f"/api/facesets/{keys[0]}", json={"tags": [f"t{j}" for j in range(i + 1)]})
        full = self.client.patch(f"/api/facesets/{keys[1]}", json={"tags": [f"t{j}" for j in range(12)]})
        self.assertEqual(full.status_code, 200)
        self.assertEqual(self.client.post("/api/facesets/many", json={"ids": keys, "do": "tag", "tag": "new"}).status_code, 422)
        self.assertEqual(self.listed()[keys[0]]["tags"], [f"t{j}" for j in range(12)])

    def test_export_many_is_a_zip_of_unique_fsz_files(self):
        one, two = self.make("Anna", PICTURE), self.make("Anna", PICTURE, BLACK)
        response = self.client.post("/api/facesets/export", json={"ids": [one, two]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Face%20sets.zip", response.headers["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = sorted(archive.namelist())
            self.assertEqual(names, ["Anna (2).fsz", "Anna.fsz"])
            with zipfile.ZipFile(io.BytesIO(archive.read("Anna.fsz"))) as inner:
                self.assertEqual(inner.namelist(), ["recast.json", "001.png"])
        self.assertEqual(self.client.post("/api/facesets/export", json={"ids": []}).status_code, 422)
        self.assertEqual(self.client.post("/api/facesets/export", json={"ids": ["nope"]}).status_code, 404)


class CopyMergeTest(LibraryCase):
    def test_copy_keeps_pictures_tags_and_note(self):
        key = self.make("Anna", PICTURE, PICTURE)
        self.client.patch(f"/api/facesets/{key}", json={"tags": ["Family"], "note": "Summer", "favourite": True})
        copy = self.client.post(f"/api/facesets/{key}/copy")
        self.assertEqual(copy.status_code, 201)
        copy = copy.json()
        self.assertNotEqual(copy["id"], key)
        self.assertEqual((copy["name"], copy["tags"], copy["note"], copy["favourite"], len(copy["pictures"])),
                         ("Anna (copy)", ["Family"], "Summer", False, 2))
        self.assertEqual(set(p["id"] for p in copy["pictures"]).isdisjoint(p["id"] for p in self.listed()[key]["pictures"]), True)

    def test_merge_adds_pictures_and_keeps_the_other_set(self):
        target, other = self.make("Anna", PICTURE), self.make("Bea", PICTURE, PICTURE)
        answer = self.client.post(f"/api/facesets/{target}/merge", json={"from": other})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(len(answer.json()["pictures"]), 3)
        self.assertEqual(len(self.listed()[other]["pictures"]), 2)
        self.assertEqual(self.client.post(f"/api/facesets/{target}/merge", json={"from": target}).status_code, 422)
        self.assertEqual(self.client.post(f"/api/facesets/{target}/merge", json={"from": "nope"}).status_code, 404)
        self.assertEqual(self.client.post(f"/api/facesets/{target}/merge", json={}).status_code, 422)

    def test_merge_respects_the_picture_limit(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        store = Facesets(folder, self.engine)
        crop = np.full((16, 16, 3), 120, np.uint8)
        big, other = store.create("Big", [crop] * 150), store.create("Other", [crop] * 60)
        with self.assertRaises(module.EngineError):
            store.merge(big, other)
        self.assertEqual(len(store.sets[big]["pictures"]), 150)
        self.assertEqual(len(store.sets[other]["pictures"]), 60)


class ImportTest(LibraryCase):
    def zip_of(self, entries):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)
        return out.getvalue()

    def test_unreadable_or_unsupported_faceset_members_are_controlled_errors(self):
        class BrokenArchive:
            def __init__(self, error, filename):
                self.error, self.filename = error, filename

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def infolist(self):
                return [type("Entry", (), {"filename": self.filename, "file_size": 1, "is_dir": lambda _: False})()]

            def read(self, *_):
                raise self.error("broken member")

            def open(self, *_):
                class Member:
                    def read(inner, *_):
                        raise self.error("broken member")
                return Member()

        for error in (RuntimeError, NotImplementedError):
            with self.subTest(error=error.__name__):
                archive = BrokenArchive(error, "face.png")
                with mock.patch.object(engine_module.zipfile, "ZipFile", return_value=archive):
                    with self.assertRaisesRegex(engine_module.EngineError, "picture in this faceset cannot be read"):
                        engine_module.Engine.read_faceset(object.__new__(engine_module.Engine), io.BytesIO(b"archive"))

                archive = BrokenArchive(error, "nested.fsz")
                with mock.patch.object(module.zipfile, "ZipFile", return_value=archive):
                    with self.assertRaisesRegex(module.EngineError, "faceset in this zip cannot be read"):
                        list(module.fsz_files("bundle.zip", io.BytesIO(b"archive")))

    def test_many_files_keep_going_when_one_is_bad(self):
        good = self.fsz(self.make("Anna", PICTURE))
        bundle = self.zip_of([("Bea.fsz", good), ("notes.txt", b"hi"), ("Cy.fsz", good)])
        files = [("files", ("Anna.fsz", good)), ("files", ("bad.fsz", b"not a zip")), ("files", ("my bundle.zip", bundle)),
                 ("files", ("photo.jpg", b"jpg")), ("files", ("black.fsz", self.zip_of([("1.png", BLACK)])))]
        answer = self.client.post("/api/facesets/import/many", files=files)
        self.assertEqual(answer.status_code, 201, answer.text)
        body = answer.json()
        self.assertEqual(sorted(s["name"] for s in body["facesets"]), ["Anna", "Bea", "Cy"])
        self.assertEqual(sorted(body["failed"], key=lambda f: f["name"]), [
            {"name": "bad.fsz", "why": "This is not a valid faceset file"},
            {"name": "black.fsz", "why": "No face found"},
            {"name": "photo.jpg", "why": "photo.jpg is not a .fsz or .zip file"},
        ])
        self.assertEqual(len(self.client.get("/api/facesets").json()), 4)

    def test_old_import_route_still_answers_a_plain_list(self):
        good = self.fsz(self.make("Anna", PICTURE))
        answer = self.client.post("/api/facesets/import", files=[("files", ("Bea.fsz", good))])
        self.assertIsInstance(answer.json(), list)

    def test_zip_limits_and_names_are_checked_first(self):
        good = self.fsz(self.make("Anna", PICTURE))
        with mock.patch.object(module, "MAX_IMPORT_FILES", 1):
            too_many = self.zip_of([("a.fsz", good), ("b.fsz", good)])
            answer = self.client.post("/api/facesets/import/many", files=[("files", ("many.zip", too_many))]).json()
        self.assertEqual((answer["facesets"], answer["failed"][0]["name"]), ([], "many.zip"))
        self.assertIn("A zip can hold up to 1", answer["failed"][0]["why"])
        unsafe = self.zip_of([("../evil.fsz", good)])
        answer = self.client.post("/api/facesets/import/many", files=[("files", ("unsafe.zip", unsafe))]).json()
        self.assertEqual(answer["failed"], [{"name": "unsafe.zip", "why": "The zip file has a name that is not safe"}])
        with mock.patch.object(module, "MAX_FSZ_BYTES", 10):
            answer = self.client.post("/api/facesets/import/many", files=[("files", ("big.fsz", good))]).json()
        self.assertEqual(answer["failed"], [{"name": "big.fsz", "why": "This faceset is too large"}])
        answer = self.client.post("/api/facesets/import/many", files=[("files", ("empty.zip", self.zip_of([("x.txt", b"x")])))]).json()
        self.assertEqual(answer["failed"], [{"name": "empty.zip", "why": "No .fsz face set in this zip file"}])

    def test_pictures_that_would_fill_the_memory_are_refused(self):
        png = lambda side: cv2.imencode(".png", np.zeros((side, side, 3), np.uint8))[1].tobytes()
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("1.png", png(40))
            archive.writestr("2.png", b"no picture")
            archive.writestr("3.png", png(60))
        reader = engine_module.Engine()
        reader.main_face = lambda frame: "face"
        self.assertEqual([frame.shape[0] for _, frame in reader.read_faceset(io.BytesIO(packed.getvalue()))], [40, 60])
        with mock.patch.object(engine_module, "MAX_FACESET_PIXELS", 5000), self.assertRaises(engine_module.EngineError):
            reader.read_faceset(io.BytesIO(packed.getvalue()))

    def test_import_of_a_bad_zip_is_reported_not_raised(self):
        answer = self.client.post("/api/facesets/import/many", files=[("files", ("broken.zip", b"PK nope"))])
        self.assertEqual(answer.status_code, 201)
        self.assertEqual(answer.json()["failed"], [{"name": "broken.zip", "why": "This is not a valid zip file"}])


class FileFormatTest(LibraryCase):
    """The new .fsz: the pictures as before, with the name and the tags next to them."""
    def load(self, name, content, route="import"):
        answer = self.client.post(f"/api/facesets/{route}", files=[("files", (name, content))]).json()
        return answer[0] if route == "import" else answer["facesets"][0]

    def test_name_and_tags_come_back(self):
        key = self.make('Anna: "Berlin" ❤️', PICTURE, PICTURE)
        self.client.patch(f"/api/facesets/{key}", json={"tags": ["family", "Größe"]})
        names = zipfile.ZipFile(io.BytesIO(self.fsz(key))).namelist()
        self.assertEqual(names, ["recast.json", "001.png", "002.png"])     # other programs take the .png files
        file_name = module.export_name('Anna: "Berlin" ❤️', set())
        for route in ("import", "import/many"):
            back = self.load(file_name, self.fsz(key), route)
            self.assertEqual((back["name"], back["tags"], len(back["pictures"])), ('Anna: "Berlin" ❤️', ["family", "Größe"], 2))

    def test_a_renamed_file_keeps_its_new_name(self):
        key = self.make("Anna", PICTURE)
        self.assertEqual(self.load("Bea.fsz", self.fsz(key))["name"], "Bea")

    def test_old_and_damaged_files_are_read_by_their_pictures(self):
        def fsz(about=None):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                if about is not None:
                    archive.writestr("recast.json", about)
                archive.writestr("001.png", PICTURE)
            return data.getvalue()
        for about in (None, b"{", b"[]", b'{"name": 5, "tags": "x"}', b'{"tags": [1]}', b"\xff\xfe", b" " * 70000):
            for route in ("import", "import/many"):
                back = self.load("Old one.fsz", fsz(about), route)
                self.assertEqual((back["name"], back["tags"], len(back["pictures"])), ("Old one", [], 1))

    def test_an_old_file_becomes_a_new_one_when_it_is_saved_again(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("face.png", PICTURE)
        key = self.load("Old.fsz", data.getvalue())["id"]
        about = json.loads(zipfile.ZipFile(io.BytesIO(self.fsz(key))).read("recast.json"))
        self.assertEqual((about["format"], about["version"], about["name"]), ("recast-faceset", 2, "Old"))


class ListTest(LibraryCase):
    def test_three_hundred_sets_are_listed(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        store = Facesets(folder, self.engine)
        for i in range(300):
            store.create(f"Set {i:03}", [np.full((16, 16, 3), i % 255, np.uint8)])
        again = Facesets(folder, self.engine)
        self.assertEqual(len(again.list()), 300)
        self.assertTrue(all(len(s["pictures"]) == 1 for s in again.list()))
        self.assertTrue(all(math.isfinite(s["updated"]) for s in again.list()))


if __name__ == "__main__":
    unittest.main()
