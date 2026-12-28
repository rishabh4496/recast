"""Folders that phones may look into: what they show, and above all what they do not."""
import ctypes
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server.app import create_app
from server.tests.test_api import LOCAL, PICTURE, ApiCase


class FilesTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.outside = tempfile.TemporaryDirectory()
        self.top = Path(self.outside.name).resolve()
        self.root = self.top / "My Photos"
        (self.root / "Trip").mkdir(parents=True)
        (self.root / "me.png").write_bytes(PICTURE)
        (self.root / "Trip" / "Strand – é.png").write_bytes(PICTURE)
        (self.root / "notes.txt").write_text("private")
        (self.root / ".secret.png").write_bytes(PICTURE)
        (self.top / "other.png").write_bytes(PICTURE)
        self.key = self.client.post("/api/shared", json={"path": str(self.root)}).json()[0]["id"]

    def tearDown(self):
        super().tearDown()
        self.outside.cleanup()

    def get(self, what, **query):
        return self.client.get(f"/api/shared/{self.key}/{what}", params=query)

    def names(self, **query):
        return [one["name"] for one in self.get("list", **query).json()["entries"]]

    def test_lists_only_folders_and_media(self):
        self.assertEqual(self.names(), ["Trip", "me.png"])
        self.assertEqual(self.names(path="Trip"), ["Strand – é.png"])
        self.assertEqual(self.get("list").json()["entries"][1]["kind"], "image")

    def test_nothing_outside_and_nothing_hidden(self):
        for path in ("../other.png", "Trip/../../other.png", "Trip/../me.png", "..\\other.png", str(self.top / "other.png"), "/other.png", "C:other.png",
                     "me.png::$DATA", "me.png.", "me.png ", "notes.txt", ".secret.png", "Trip", "", "Trip//Strand – é.png", "\x00", "nope.png", "CON.png"):
            for what in ("file", "thumb"):
                self.assertEqual(self.get(what, path=path).status_code, 404, (what, path))
            answer = self.client.post(f"/api/shared/{self.key}/open", json={"path": path, "as": "target"})
            self.assertEqual(answer.status_code, 404, path)
        for path in ("..", "Trip/..", str(self.top), "Trip/../..", "nope"):
            self.assertEqual(self.get("list", path=path).status_code, 404, path)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_links_and_hidden_folders(self):
        deep = self.top / "elsewhere"
        deep.mkdir()
        (deep / "x.png").write_bytes(PICTURE)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "way out"), str(deep)], capture_output=True, check=True)
        dark = self.root / "dark side of it"
        dark.mkdir()
        (dark / "x.png").write_bytes(PICTURE)
        ctypes.windll.kernel32.SetFileAttributesW(str(dark), 2)
        self.assertEqual(self.names(), ["Trip", "me.png"])
        for path in ("way out/x.png", "dark side of it/x.png", "DARKSI~1/x.png"):
            self.assertEqual(self.get("file", path=path).status_code, 404, path)
        self.assertEqual(self.get("list", path="way out").status_code, 404)

    def test_small_picture_file_and_download(self):
        self.assertEqual(self.get("thumb", path="me.png").headers["content-type"], "image/jpeg")
        self.assertEqual(self.get("file", path="me.png").content, PICTURE)
        self.assertIn("attachment", self.get("file", path="Trip/Strand – é.png", download=True).headers["content-disposition"])
        (self.root / "broken.png").write_bytes(b"no picture")
        self.assertEqual(self.get("thumb", path="broken.png").status_code, 404)

    def test_open_as_target_and_as_source_leaves_the_file_alone(self):
        path = self.root / "me.png"
        opened = self.client.post(f"/api/shared/{self.key}/open", json={"path": "me.png", "as": "target"})
        self.assertEqual((opened.status_code, opened.json()["target"]["name"]), (201, "me.png"))
        source = self.client.post(f"/api/shared/{self.key}/open", json={"path": "me.png", "as": "source"}).json()["sources"][0]
        self.assertEqual([one["id"] for one in self.client.get("/api/sources").json()], [source["id"]])
        self.client.delete(f"/api/targets/{opened.json()['target']['id']}")
        self.assertEqual(path.read_bytes(), PICTURE)

    def test_a_write_protected_file_can_be_opened_and_forgotten(self):
        path = self.root / "me.png"
        os.chmod(path, 0o444)
        target = self.client.post(f"/api/shared/{self.key}/open", json={"path": "me.png", "as": "target"}).json()["target"]
        self.client.delete(f"/api/targets/{target['id']}")
        self.assertEqual(list((Path(self.dir.name) / "uploads").iterdir()), [])
        os.chmod(path, 0o644)

    def test_choosing_folders(self):
        for path in ("nowhere", str(self.top / "nope"), self.dir.name, str(Path(self.dir.name) / "facesets"), str(self.root / "me.png")):
            self.assertEqual(self.client.post("/api/shared", json={"path": path}).status_code, 422, path)
        self.assertEqual(len(self.client.post("/api/shared", json={"path": f'"{self.root}"'}).json()), 1)  # the same one again
        with TestClient(create_app(self.engine, self.dir.name), base_url=LOCAL) as again:   # after a restart
            self.assertEqual(again.get("/api/shared").json()[0]["path"], str(self.root))
        self.assertEqual(self.client.delete(f"/api/shared/{self.key}").json(), [])
        self.assertEqual(self.get("list").status_code, 404)

    def test_a_missing_folder_says_so(self):
        gone = self.top / "stick"
        gone.mkdir()
        key = self.client.post("/api/shared", json={"path": str(gone)}).json()[1]["id"]
        gone.rmdir()
        self.assertTrue(self.client.get("/api/shared").json()[1]["missing"])
        self.assertEqual(self.client.get(f"/api/shared/{key}/list").status_code, 404)

    def test_pages_of_a_large_folder(self):
        for number in range(230):
            (self.root / "Trip" / f"{number}.jpg").write_bytes(b"")
        first = self.get("list", path="Trip").json()
        self.assertEqual((len(first["entries"]), first["total"]), (200, 231))
        self.assertEqual(len(self.names(path="Trip", offset=200)), 31)

    def test_a_phone_cannot_choose_folders(self):
        app = self.client.app

        async def phone(scope, receive, send):
            await app({**scope, "recast.device": {"id": "1", "name": "Phone"}}, receive, send)
        client = TestClient(phone, base_url="https://192.168.1.5:8601")
        self.assertNotIn("path", client.get("/api/shared").json()[0])
        self.assertEqual(client.get(f"/api/shared/{self.key}/list").status_code, 200)
        for method, url in (("GET", "/api/shared/ideas"), ("POST", "/api/shared/pick"), ("DELETE", f"/api/shared/{self.key}")):
            self.assertEqual(client.request(method, url).status_code, 403, url)
        self.assertEqual(client.post("/api/shared", json={"path": str(self.top)}).status_code, 403)


class DraftTest(ApiCase):
    def video(self):
        path = Path(self.dir.name) / "clip.avi"
        out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
        for shade in range(10):
            out.write(np.full((48, 64, 3), 40 + shade * 10, np.uint8))
        out.release()
        return self.upload("targets", "clip.avi", path.read_bytes()).json()[0]["id"]

    def test_draft_and_then_the_real_thing(self):
        source, target = self.upload("sources").json()[0]["id"], self.video()
        draft = self.wait(self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target, "start": 2, "end": 7}], "draft": True}).json())
        self.assertEqual((draft["state"], draft["kind"]), ("done", "draft"))
        self.assertRegex(draft["results"][0], r"^clip draft \d{8}-\d{6}\.avi$")
        self.assertTrue(self.client.get("/api/results").json()[0]["draft"])
        full = self.wait(self.client.post(f"/api/jobs/{draft['id']}/full").json())
        self.assertEqual((full["kind"], full["items"][0]["start"], full["items"][0]["end"]), ("swap", 2, 7))
        self.assertRegex(full["results"][0], r"^clip recast ")
        self.assertEqual(self.client.post(f"/api/jobs/{full['id']}/full").status_code, 409)
        self.assertEqual(self.wait(self.client.post(f"/api/jobs/{draft['id']}/retry").json())["kind"], "draft")
        frame = self.client.get(f"/api/results/{full['results'][0]}/frames/3", params={"width": 32})
        self.assertEqual(cv2.imdecode(np.frombuffer(frame.content, np.uint8), 1).shape, (24, 32, 3))

    def test_no_draft_of_a_photo(self):
        source, target = self.ready()
        self.assertEqual(self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}], "draft": True}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
