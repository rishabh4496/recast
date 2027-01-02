"""Projects persist the Studio without pickling face data."""
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from insightface.app.common import Face

from server import projects
from server.app import create_app
from server.tests.test_api import LOCAL, PICTURE, ApiCase


class ProjectsTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.source, self.target = self.ready()

    def make_face_data(self):
        ctx = self.client.app.state.context
        source = ctx.sources[self.source]
        face = Face({
            "bbox": np.array([10.0, 12.0, 60.0, 68.0], np.float32),
            "kps": np.arange(10, dtype=np.float32).reshape(5, 2),
            "landmark_2d_106": np.arange(212, dtype=np.float32).reshape(106, 2),
            "pose": np.array([0.1, -0.2, 0.3], np.float32),
            "embedding": np.array([0.2, 0.3, 0.4], np.float32),
            "det_score": 0.91,
            "gender": 1,
            "age": 32,
        })
        source.face_set.faces[0] = face
        source.face_set.embeddings_backup = np.array([0.5, 0.6, 0.7], np.float32)
        source.face_set.face_poses = [(12.0, -4.0)]
        source.face_set.ref_images[0] = np.arange(27, dtype=np.uint8).reshape(3, 3, 3)
        result = self.client.post(f"/api/targets/{self.target}/faces")
        self.assertEqual(result.status_code, 200, result.text)
        face_id = result.json()[0]["id"]
        ctx.targets[self.target].faces[face_id] = (face, b"face-thumb", 0)
        return face_id

    def save(self, name="Weekend", state=None):
        response = self.client.post("/api/projects", json={"name": name, "state": state or {"version": 1}})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_open_after_server_restart_keeps_ids_and_face_arrays(self):
        face_id = self.make_face_data()
        project = self.save(state={"page": "studio", "paint": {self.target: []}})
        self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.engine.__class__(), self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        while self.client.app.state.context.engine.state == "starting":
            time.sleep(0.01)

        listed = self.client.get("/api/projects").json()
        self.assertEqual([item["id"] for item in listed], [project["id"]])
        self.assertEqual((len(listed[0]["files"]), listed[0]["faces"]), (1, 1))
        self.assertTrue(listed[0]["files"][0].endswith("(1).png"))
        self.assertGreater(listed[0]["bytes"], len(PICTURE))
        self.assertEqual(self.client.get(listed[0]["thumb"]).status_code, 200)
        opened = self.client.post(f"/api/projects/{project['id']}/open")
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(opened.json()["state"]["paint"], {self.target: []})
        self.assertEqual([item["id"] for item in opened.json()["sources"]], [self.source])
        self.assertEqual([item["id"] for item in opened.json()["targets"]], [self.target])

        ctx = self.client.app.state.context
        saved_source = ctx.sources[self.source]
        self.assertEqual(type(saved_source.face_set).__name__, "FaceSet")
        self.assertTrue(callable(saved_source.face_set.AverageEmbeddings))
        self.assertIsInstance(saved_source.face_set.faces[0], Face)
        np.testing.assert_array_equal(saved_source.face_set.faces[0].landmark_2d_106, np.arange(212, dtype=np.float32).reshape(106, 2))
        np.testing.assert_array_equal(saved_source.face_set.embeddings_backup, np.array([0.5, 0.6, 0.7], np.float32))
        np.testing.assert_array_equal(saved_source.face_set.ref_images[0], np.arange(27, dtype=np.uint8).reshape(3, 3, 3))
        self.assertEqual(saved_source.face_set.face_poses, [(12.0, -4.0)])
        saved_target_face = ctx.targets[self.target].faces[face_id]
        self.assertIsInstance(saved_target_face[0], Face)
        self.assertEqual((saved_target_face[1], saved_target_face[2]), (b"face-thumb", 0))

    def test_open_uses_the_saved_copy_when_the_active_upload_was_removed(self):
        project = self.save()
        ctx = self.client.app.state.context
        original = ctx.targets[self.target].path
        original.unlink()

        opened = self.client.post(f"/api/projects/{project['id']}/open")

        self.assertEqual(opened.status_code, 200, opened.text)
        restored = ctx.targets[self.target].path
        self.assertNotEqual(restored, original)
        self.assertTrue(restored.is_file())
        self.assertEqual(restored.read_bytes(), (Path(self.dir.name) / "projects" / project["id"] / "files" /
                                                  next(path.name for path in (Path(self.dir.name) / "projects" /
                                                                               project["id"] / "files").iterdir())).read_bytes())

    def test_project_open_does_not_invert_queue_and_target_locks(self):
        ctx = self.client.app.state.context
        project_id = "f" * 32
        folder = Path(self.dir.name) / "projects" / project_id
        projects._make_project(folder, project_id, "Empty", {}, [], [], None)
        info = projects.check(folder)
        job_lock_held = threading.Event()
        open_waiting_for_jobs = threading.Event()
        original_uses = ctx.jobs.uses

        def gated_uses(target):
            open_waiting_for_jobs.set()
            return original_uses(target)

        ctx.jobs.uses = gated_uses

        def problem_lookup():
            with ctx.jobs.lock:
                job_lock_held.set()
                if not open_waiting_for_jobs.wait(5):
                    raise TimeoutError("project open did not check target use")
                with ctx.table_lock:
                    pass

        problem = threading.Thread(target=problem_lookup, daemon=True)
        opening = threading.Thread(target=projects._open, args=(ctx, folder, info), daemon=True)
        problem.start()
        self.assertTrue(job_lock_held.wait(3))
        opening.start()
        problem.join(3)
        opening.join(3)
        ctx.jobs.uses = original_uses
        self.assertFalse(problem.is_alive(), "the queue-to-table lock path must finish")
        self.assertFalse(opening.is_alive(), "the table-to-queue lock path must finish")

    def test_new_studio_does_not_invert_queue_and_target_locks(self):
        ctx = self.client.app.state.context
        job_lock_held = threading.Event()
        new_waiting_for_jobs = threading.Event()
        original_uses = ctx.jobs.uses

        def gated_uses(target):
            new_waiting_for_jobs.set()
            return original_uses(target)

        ctx.jobs.uses = gated_uses

        def problem_lookup():
            with ctx.jobs.lock:
                job_lock_held.set()
                if not new_waiting_for_jobs.wait(5):
                    raise TimeoutError("new studio did not check target use")
                with ctx.table_lock:
                    pass

        problem = threading.Thread(target=problem_lookup, daemon=True)
        opening = threading.Thread(target=lambda: self.client.post("/api/projects/new"), daemon=True)
        problem.start()
        self.assertTrue(job_lock_held.wait(3))
        opening.start()
        problem.join(3)
        opening.join(3)
        ctx.jobs.uses = original_uses
        self.assertFalse(problem.is_alive(), "the queue-to-table lock path must finish")
        self.assertFalse(opening.is_alive(), "the table-to-queue lock path must finish")

    def test_save_over_and_failure_leave_old_project_complete(self):
        project = self.save(state={"version": 1})
        saved_path = Path(self.dir.name, "projects", project["id"])
        original = projects.check(saved_path)
        response = self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": 2}})
        self.assertEqual(response.status_code, 200, response.text)
        current = projects.check(saved_path)
        self.assertEqual(current["state"], {"version": 2})
        self.assertEqual(current["created"], original["created"])

        with patch("server.projects._link_or_copy", side_effect=projects.HTTPException(507, "copy failed")):
            failed = self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": 3}})
        self.assertEqual(failed.status_code, 507)
        self.assertEqual(projects.check(saved_path)["state"], {"version": 2})

        replace, calls = projects.os.replace, 0
        def fail_new_folder(source, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("rename failed")
            return replace(source, destination)
        with patch("server.projects.os.replace", side_effect=fail_new_folder):
            with self.assertRaises(OSError):
                self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": 4}})
        self.assertEqual(projects.check(saved_path)["state"], {"version": 2})

    def test_the_later_of_two_saves_wins(self):
        project = self.save(state={"version": 1})
        first_waits, go = threading.Event(), threading.Event()
        real = projects._save

        def slow(ctx, temp, project_id, name, state, created):
            if state == {"version": 2}:
                first_waits.set()
                go.wait(5)
            return real(ctx, temp, project_id, name, state, created)
        put = lambda version: self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": version}})
        with patch.object(projects, "_save", side_effect=slow), ThreadPoolExecutor(2) as pool:
            first = pool.submit(put, 2)
            self.assertTrue(first_waits.wait(5))
            second = pool.submit(put, 3)
            time.sleep(0.2)
            go.set()
            self.assertEqual([first.result(5).status_code, second.result(5).status_code], [200, 200])
        self.assertEqual(projects.check(Path(self.dir.name, "projects", project["id"]))["state"], {"version": 3})

    def test_a_project_deleted_during_a_save_does_not_come_back(self):
        project = self.save()
        real = projects._save

        def deleted_meanwhile(*args):
            self.assertEqual(self.client.delete(f"/api/projects/{project['id']}").status_code, 204)
            return real(*args)
        with patch.object(projects, "_save", side_effect=deleted_meanwhile):
            answer = self.client.put(f"/api/projects/{project['id']}", json={"state": {}})
        self.assertEqual(answer.status_code, 404)
        self.assertEqual(self.client.get("/api/projects").json(), [])

    def test_saving_while_a_file_of_the_project_is_read(self):
        project = self.save(state={"version": 1})
        folder = Path(self.dir.name, "projects", project["id"])
        put = lambda version: self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": version}})
        with (folder / "faces.npz").open("rb") as reader:
            threading.Timer(0.3, reader.close).start()
            self.assertEqual(put(2).status_code, 200)       # waits a little
        with patch.object(projects, "_move_away", side_effect=projects.HTTPException(409, "read")):
            self.assertEqual(put(3).status_code, 409)
        self.assertEqual(projects.check(folder)["state"], {"version": 2})

    def test_big_pictures_of_faces_come_back_exactly_and_stay_small(self):
        picture = np.linspace(0, 255, 1500 * 1200 * 3).astype(np.uint8).reshape(1500, 1200, 3)
        face_set = self.client.app.state.context.sources[self.source].face_set
        face_set.ref_images[0] = picture
        project = self.save()
        folder = Path(self.dir.name, "projects", project["id"])
        self.assertLess((folder / "faces.npz").stat().st_size, picture.size / 3)
        self.assertEqual(self.client.post(f"/api/projects/{project['id']}/open").status_code, 200)
        back = self.client.app.state.context.sources[self.source].face_set.ref_images[0]
        np.testing.assert_array_equal(back, picture)

    def test_a_project_that_cannot_be_read_back_never_replaces_the_old_one(self):
        project = self.save(state={"version": 1})
        folder = Path(self.dir.name, "projects", project["id"])
        with patch("server.projects.MAX_ARRAY_BYTES", 10), patch("server.projects.check", return_value={"name": "Weekend", "created": 1.0}):
            failed = self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": 2}})
        self.assertEqual(failed.status_code, 500)
        self.assertIn("still there", failed.json()["detail"])
        self.assertEqual(projects.check(folder)["state"], {"version": 1})
        with patch("server.projects.np.savez", side_effect=OSError(28, "No space left")):
            full = self.client.put(f"/api/projects/{project['id']}", json={"state": {"version": 3}})
        self.assertEqual(full.status_code, 507)
        self.assertEqual(projects.check(folder)["state"], {"version": 1})
        self.assertEqual([path.name for path in folder.parent.iterdir()], [project["id"]])

    def test_project_open_removes_unused_targets_but_keeps_a_running_job_file(self):
        saved = self.save()
        added = self.upload("targets", "second.png").json()[0]
        self.engine.release.clear()
        started = self.client.post("/api/jobs", json={
            "source_ids": [self.source], "targets": [{"target_id": added["id"]}],
        })
        self.assertEqual(started.status_code, 202, started.text)
        for _ in range(100):
            job = self.client.get(f"/api/jobs/{started.json()['id']}").json()
            if job["state"] == "running":
                break
            time.sleep(0.01)
        path = self.client.app.state.context.targets[added["id"]].path
        opened = self.client.post(f"/api/projects/{saved['id']}/open")
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertNotIn(added["id"], [target["id"] for target in opened.json()["targets"]])
        self.assertTrue(path.is_file())
        self.engine.release.set()
        self.assertEqual(self.wait(started.json())["state"], "done")
        self.assertTrue(path.is_file())

    def test_save_and_open_same_project_while_its_job_is_running(self):
        self.engine.release.clear()
        started = self.client.post("/api/jobs", json={
            "source_ids": [self.source], "targets": [{"target_id": self.target}],
        })
        self.assertEqual(started.status_code, 202, started.text)
        for _ in range(100):
            job = self.client.get(f"/api/jobs/{started.json()['id']}").json()
            if job["state"] == "running":
                break
            time.sleep(0.01)
        self.assertEqual(job["state"], "running")
        target = self.client.app.state.context.targets[self.target]
        original_path = target.path
        project = self.save("Running job")
        opened = self.client.post(f"/api/projects/{project['id']}/open")
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(self.client.app.state.context.targets[self.target].path, original_path)
        self.assertTrue(original_path.is_file())
        self.engine.release.set()
        self.assertEqual(self.wait(started.json())["state"], "done")
        self.assertTrue(original_path.is_file())

    def test_open_uses_copy_fallback_when_hard_links_are_unavailable(self):
        project = self.save("Copy fallback")
        self.assertEqual(self.client.post("/api/projects/new").status_code, 200)
        with patch("server.projects.os.link", side_effect=OSError("cross-device link")):
            opened = self.client.post(f"/api/projects/{project['id']}/open")
        self.assertEqual(opened.status_code, 200, opened.text)
        target = self.client.app.state.context.targets[self.target]
        self.assertTrue(target.path.is_file())
        self.assertEqual(target.path.read_bytes(), PICTURE)

    def test_list_and_thumbnail_do_not_load_face_arrays(self):
        project = self.save()
        with patch("server.projects.np.load", side_effect=AssertionError("array load")):
            listed = self.client.get("/api/projects")
            thumb = self.client.get(f"/api/projects/{project['id']}/thumb")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(len(listed.json()), 1)
        self.assertEqual(thumb.status_code, 200)

    def test_delete_hides_the_project_atomically_and_startup_cleans_deletion_folder(self):
        project = self.save("Delete me")
        root = Path(self.dir.name, "projects")
        folder = root / project["id"]
        with patch("server.projects.shutil.rmtree", return_value=None):
            deleted = self.client.delete(f"/api/projects/{project['id']}")
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertFalse(folder.exists())
        hidden = list(root.glob(f".deleted-{project['id']}-*"))
        self.assertEqual(len(hidden), 1)
        self.assertEqual(self.client.get("/api/projects").json(), [])
        projects._cleanup(root)
        self.assertFalse(hidden[0].exists())

    def test_damage_and_path_tricks_do_not_break_the_project_list(self):
        project = self.save()
        folder = Path(self.dir.name, "projects", project["id"])
        manifest = json.loads((folder / "project.json").read_text("utf-8"))
        manifest["targets"][0]["file"] = "../../outside.mp4"
        (folder / "project.json").write_text(json.dumps(manifest), "utf-8")
        self.assertIsNone(projects.check(folder))
        self.assertEqual(self.client.get("/api/projects").status_code, 200)
        self.assertEqual(self.client.get("/api/projects").json(), [])
        self.assertEqual(self.client.post(f"/api/projects/{project['id']}/open").status_code, 400)
        self.assertNotIn(self.client.post("/api/projects/../open").status_code, (200, 201))

    def test_backup_helpers_accept_a_renamed_folder_and_update_only_id_and_name(self):
        project = self.save()
        source = Path(self.dir.name, "projects", project["id"])
        copy = Path(self.dir.name, "projects", "restore-copy")
        shutil.copytree(source, copy)
        before = projects.check(copy)
        self.assertEqual((before["id"], before["name"]), (project["id"], "Weekend"))
        new_id = "a" * 32
        projects.rename(copy, new_id, "Restored")
        after = projects.check(copy)
        self.assertEqual((after["id"], after["name"]), (new_id, "Restored"))
        self.assertEqual((after["sources"], after["targets"], after["state"]),
                         (before["sources"], before["targets"], before["state"]))

    def test_session_is_available_to_this_server_and_starts_empty_after_restart(self):
        state = {"version": 1, "paint": {self.target: []}}
        self.assertEqual(self.client.put("/api/session", json={"state": state}).status_code, 200)
        self.assertEqual(self.client.get("/api/session").json(), {"state": state})
        self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.engine.__class__(), self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        self.assertEqual(self.client.get("/api/session").json(), {"state": None})

