"""A real round trip with the real projects module: a project with a video, a face and paint is backed up, restored into an
empty data folder, restored on top of itself with keep, replace and both, and each restored project is opened."""
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from insightface.app.common import Face

from server.tests.test_api import PICTURE
from server.tests.test_backup import ALL, server, wait_done

PAINT = [{"points": [[4, 5], [20, 30]], "colour": "#ff0000", "size": 6}]


def video_bytes():
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder, "clip.mp4"))
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
        for i in range(20):
            writer.write(np.full((48, 64, 3), 100 + i * 5, np.uint8))   # bright enough for a face in the stand-in engine
        writer.release()
        return Path(path).read_bytes()


VIDEO = video_bytes()


def add_face(client, source, target):
    """A face on the source picture and on the video, as the Studio has them after a face search."""
    ctx = client.app.state.context
    face = Face({
        "bbox": np.array([10.0, 12.0, 60.0, 68.0], np.float32),
        "kps": np.arange(10, dtype=np.float32).reshape(5, 2),
        "landmark_2d_106": np.arange(212, dtype=np.float32).reshape(106, 2),
        "pose": np.array([0.1, -0.2, 0.3], np.float32),
        "embedding": np.array([0.2, 0.3, 0.4], np.float32),
        "det_score": 0.91, "gender": 1, "age": 32,
    })
    ctx.sources[source].face_set.faces[0] = face
    ctx.sources[source].face_set.embeddings_backup = np.array([0.5, 0.6, 0.7], np.float32)
    ctx.sources[source].face_set.face_poses = [(12.0, -4.0)]
    ctx.sources[source].face_set.ref_images[0] = np.arange(27, dtype=np.uint8).reshape(3, 3, 3)
    found = client.post(f"/api/targets/{target}/faces")
    assert found.status_code == 200, found.text
    face_id = found.json()[0]["id"]
    ctx.targets[target].faces[face_id] = (face, b"face-thumb", 0)
    return face_id


def make_backup(client):
    response = client.post("/api/backup", json={"parts": list(ALL)})
    assert response.status_code == 201, response.text
    job = wait_done(client)
    assert job["state"] == "ready", job
    return client.get(f"/api/backup/{job['id']}/file").content


def check(client, payload):
    response = client.post("/api/backup/check", params={"name": "Recast backup.recast"}, content=payload,
                           headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 200, response.text
    return response.json()


def restore(client, checked, existing):
    response = client.post(f"/api/backup/{checked['id']}/restore", json={"parts": list(ALL), "existing": existing})
    assert response.status_code == 200, response.text
    return response.json()


class ProjectRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def folder(self, name):
        return Path(self.dir.name, name)

    def project_folders(self, root):
        return sorted(p for p in (root / "projects").iterdir() if p.is_dir() and not p.name.startswith("."))

    def open_project(self, client, project_id):
        opened = client.post(f"/api/projects/{project_id}/open")
        self.assertEqual(opened.status_code, 200, opened.text)
        return opened.json()

    def test_a_project_without_files_survives_backup_and_restore(self):
        with server(self.folder("idea")) as client:
            project = client.post("/api/projects", json={"name": "Idea", "state": {"v": 1}}).json()
            made = make_backup(client)
        with server(self.folder("fresh")) as fresh:
            checked = check(fresh, made)
            self.assertEqual([i["state"] for i in checked["parts"]["projects"]["items"]], ["new"])
            restore(fresh, checked, "keep")
            self.assertEqual(self.open_project(fresh, project["id"])["state"], {"v": 1})

    def test_project_with_video_face_and_paint_survives_backup_and_restore(self):
        with server(self.folder("first")) as client:
            source = client.post("/api/sources", files=[("files", ("me.png", PICTURE))]).json()[0]["id"]
            target = client.post("/api/targets", files=[("files", ("clip.mp4", VIDEO))]).json()[0]["id"]
            face = add_face(client, source, target)
            saved = client.post("/api/projects", json={"name": "Trip", "state": {"page": "studio", "paint": {target: PAINT}}})
            self.assertEqual(saved.status_code, 201, saved.text)
            project_id = saved.json()["id"]
            made = make_backup(client)
            before = self.open_project(client, project_id)
            self.assertEqual(before["state"]["paint"], {target: PAINT})
        self.assertEqual(before["targets"][0]["id"], target)
        self.assertEqual(before["sources"][0]["id"], source)

        # 1. into an empty data folder
        with server(self.folder("empty")) as fresh:
            self.assertEqual(fresh.get("/api/projects").json(), [])
            checked = check(fresh, made)
            self.assertEqual([(i["id"], i["state"]) for i in checked["parts"]["projects"]["items"]], [(project_id, "new")])
            result = restore(fresh, checked, "keep")
            self.assertEqual([d for part in result["parts"].values() for d in part["damaged"]], [], result)
            listed = fresh.get("/api/projects").json()
            self.assertEqual([p["id"] for p in listed], [project_id])
            self.assertEqual(listed[0]["files"], ["clip.mp4"])
            self.assertGreaterEqual(listed[0]["faces"], 1)
            opened = self.open_project(fresh, project_id)
            self.assertEqual(opened["state"]["paint"], {target: PAINT})
            self.assertEqual([t["id"] for t in opened["targets"]], [target])
            self.assertEqual([s["id"] for s in opened["sources"]], [source])
            videos = list(self.project_folders(self.folder("empty"))[0].rglob("*.mp4"))   # stored as files/<target id>.mp4
            self.assertEqual([v.read_bytes() for v in videos], [VIDEO])

        # 2. on top of itself: keep changes nothing, replace takes the file's copy, both adds a second copy
        with server(self.folder("first")) as again:
            checked = check(again, made)
            kept = restore(again, checked, "keep")
            self.assertEqual([p["id"] for p in again.get("/api/projects").json()], [project_id])
            self.assertEqual(kept["parts"]["projects"]["skipped"], ["Trip"])

            replaced = restore(again, check(again, made), "replace")
            self.assertEqual(replaced["parts"]["projects"]["replaced"], ["Trip"])
            self.assertEqual([p["id"] for p in again.get("/api/projects").json()], [project_id])
            self.assertEqual(self.open_project(again, project_id)["state"]["paint"], {target: PAINT})

            both = restore(again, check(again, made), "both")
            self.assertEqual(both["parts"]["projects"]["added"], ["Trip (backup)"], both)
            listed = again.get("/api/projects").json()
            self.assertEqual(len(listed), 2)
            copy = next(p for p in listed if p["id"] != project_id)
            self.assertEqual(copy["name"], "Trip (backup)")
            self.assertEqual(self.open_project(again, copy["id"])["state"]["paint"], {target: PAINT})
            self.assertEqual(self.open_project(again, project_id)["state"]["paint"], {target: PAINT})


if __name__ == "__main__":
    unittest.main()
