"""Faces kept for the cast, the audit file in Downloads, and the conversion that replaces a finished swap."""
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.app import create_app
from server.converter import Converter, audio_codecs, check_replacement, probe_video
from server.night import Night
from server.tests.test_api import LOCAL, ApiCase, FakeEngine
from server.tests.test_converter import _run, _video


class KeptCastTest(ApiCase):
    def keep(self, name="anna.png"):
        source = self.upload("sources", name).json()[0]
        response = self.client.post(f"/api/sources/{source['id']}/keep")
        self.assertEqual(response.status_code, 200, response.text)
        return source["id"], response.json()

    def restart(self):
        self.client.__exit__(None, None, None)
        self.engine = FakeEngine()
        self.client = TestClient(create_app(self.engine, self.dir.name), base_url=LOCAL)
        self.client.__enter__()
        while self.engine.state == "starting":
            time.sleep(0.01)

    def cast(self, count):
        for _ in range(200):    # the saved faces come in once the engine is ready
            found = self.client.get("/api/sources").json()
            if len(found) == count:
                return found
            time.sleep(0.01)
        self.fail(f"the cast has {found}, not {count} faces")

    def test_a_kept_face_is_in_the_cast_after_a_restart(self):
        self.upload("sources", "not-kept.png")
        _, kept = self.keep()
        self.assertEqual((kept["name"], kept["in_cast"]), ("anna", True))
        self.assertTrue(Path(kept["folder"], "set.json").is_file())
        self.restart()
        self.assertEqual([(s["name"], s["faceset_id"]) for s in self.cast(1)], [("anna", kept["id"])])

    def test_keeping_twice_makes_one_set(self):
        source, first = self.keep()
        second = self.client.post(f"/api/sources/{source}/keep").json()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.client.get("/api/facesets").json()), 1)

    def test_rename_follows_into_the_cast_and_delete_removes_it(self):
        _, kept = self.keep()
        self.client.patch(f"/api/facesets/{kept['id']}", json={"name": "Anna B"})
        self.assertEqual([s["name"] for s in self.cast(1)], ["Anna B"])
        self.assertEqual(self.client.delete(f"/api/facesets/{kept['id']}").status_code, 204)
        self.assertEqual(self.cast(0), [])
        self.assertFalse(Path(kept["folder"]).exists())
        self.restart()
        self.assertEqual(self.client.get("/api/sources").json(), [])

    def test_a_blank_set_name_is_refused(self):
        _, kept = self.keep()
        self.assertEqual(self.client.patch(f"/api/facesets/{kept['id']}", json={"name": "   "}).status_code, 422)
        self.assertEqual(self.client.post("/api/facesets", json={"name": "  "}).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/facesets/{kept['id']}", json={"name": " bea "}).json()["name"], "bea")

    def test_a_results_folder_that_cannot_be_listed_does_not_fail_the_page(self):
        with patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            answer = self.client.get("/api/results")
        self.assertEqual((answer.status_code, answer.json()), (200, []))

    def test_one_unreadable_result_entry_does_not_hide_the_rest(self):
        output = self.client.app.state.context.saved.output
        good = output / "good recast 20270101-000000.mp4"
        bad = output / "bad recast 20270101-000000.mp4"
        _video(good)
        _video(bad)
        real_is_file = Path.is_file

        def flaky(path):
            if path == bad:
                raise PermissionError("denied")
            return real_is_file(path)

        with patch.object(Path, "is_file", flaky):
            answer = self.client.get("/api/results")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual([item["name"] for item in answer.json()], [good.name])

    def test_unkept_face_does_not_come_back_and_new_studio_keeps_the_kept_ones(self):
        _, kept = self.keep()
        self.assertEqual(len(self.client.post("/api/projects/new").json()["sources"]), 1)
        self.client.patch(f"/api/facesets/{kept['id']}", json={"in_cast": False})
        self.restart()
        time.sleep(0.2)
        self.assertEqual(self.client.get("/api/sources").json(), [])
        self.client.patch(f"/api/facesets/{kept['id']}", json={"in_cast": True})
        self.assertEqual(len(self.cast(1)), 1)


class AuditExportTest(ApiCase):
    def test_export_writes_the_record_into_the_downloads_folder(self):
        self.client.patch("/api/settings", json={"auto_convert": False})
        job = self.wait(self.start())
        downloads = Path(self.dir.name, "Downloads")
        self.client.app.state.downloads = downloads
        for _ in range(200):
            if self.client.get(f"/api/audits/{job['id']}").status_code == 200:
                break
            time.sleep(0.01)
        with patch("server.media.show_in_folder", return_value=True) as shown:
            answer = self.client.post(f"/api/audits/{job['id']}/export").json()
        path = Path(answer["path"])
        self.assertEqual(path, downloads / f"recast-swap-audit-{job['id']}.json")
        self.assertEqual(json.loads(path.read_text("utf-8"))["id"], job["id"])
        shown.assert_called_once_with(path)
        self.assertEqual(self.client.post(f"/api/audits/{'0' * 32}/export").status_code, 404)


class AutoConvertTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.client.patch("/api/settings", json={"auto_convert": True})

    def swap(self):
        clip = Path(self.dir.name, "clip.mp4")
        _video(clip)    # the stand-in engine writes no sound
        source = self.upload("sources").json()[0]["id"]
        target = self.upload("targets", "clip.mp4", clip.read_bytes()).json()[0]["id"]
        response = self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}]})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def conversion(self):
        for _ in range(3000):
            jobs = self.client.get("/api/convert/jobs").json()
            if jobs and jobs[0]["state"] in ("done", "error", "cancelled"):
                return jobs[0]
            time.sleep(0.02)
        self.fail(f"no conversion finished: {jobs} swaps {self.client.get('/api/jobs').json()}")

    def results(self):
        return [item["name"] for item in self.client.get("/api/results").json()]

    def audit(self, job_id):
        return self.client.get(f"/api/audits/{job_id}").json()

    def test_only_the_converted_file_is_left(self):
        job = self.swap()
        conversion = self.conversion()
        self.assertEqual(conversion["state"], "done", conversion["message"])
        self.assertTrue(conversion["replaces"].startswith("clip recast "))
        self.assertEqual(self.results(), [conversion["result"]])
        record = self.audit(job["id"])
        self.assertEqual(record["results"], [conversion["result"]])
        self.assertEqual(record["conversion"][0]["source"], conversion["replaces"])
        self.assertTrue(conversion["result"].startswith("clip compressed "))
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}").json()["results"], [conversion["result"]])

    def test_a_bigger_conversion_is_thrown_away(self):
        make = Converter._make

        def bigger(converter, job, folder):
            result, _, vmaf = make(converter, job, folder)
            return result, job.input_bytes + 1, vmaf

        with patch.object(Converter, "_make", bigger):
            job = self.swap()
            conversion = self.conversion()
        self.assertEqual(conversion["state"], "done", conversion["message"])
        self.assertEqual(self.results(), [conversion["replaces"]])
        self.assertTrue(self.audit(job["id"])["conversion"][0]["kept_original"])

    def test_the_swap_stays_when_the_new_file_fails_its_check(self):
        with patch("server.converter.check_replacement", side_effect=RuntimeError("it lost a sound track")):
            self.swap()
            conversion = self.conversion()
        self.assertEqual(conversion["state"], "error")
        self.assertIn("unconverted swap was kept", conversion["message"])
        self.assertEqual(len(self.results()), 1)
        self.assertTrue(self.results()[0].startswith("clip recast "))

    def test_switched_off_it_leaves_the_swap_alone(self):
        self.client.patch("/api/settings", json={"auto_convert": False})
        job = self.wait(self.swap())
        self.assertEqual(job["state"], "done", job["message"])
        time.sleep(0.2)
        self.assertEqual(self.client.get("/api/convert/jobs").json(), [])

    def test_a_replacement_must_keep_picture_and_sound(self):
        whole, silent = Path(self.dir.name, "whole.mp4"), Path(self.dir.name, "silent.mp4")
        _video(whole, audio=True)
        _video(silent)
        check_replacement(whole, whole)
        self.assertEqual((audio_codecs(whole), audio_codecs(silent)), (["aac"], []))
        self.assertGreater(probe_video(whole)["frames"], 0)
        with self.assertRaisesRegex(RuntimeError, "sound"):
            check_replacement(whole, silent)

    def test_a_replacement_keeps_every_sound_track(self):
        output = self.client.app.state.context.saved.output
        plain, name = Path(self.dir.name, "plain.mp4"), "two tracks recast 20270101-000000.mp4"
        _video(plain, audio=True)
        _run("ffmpeg", "-v", "error", "-y", "-i", str(plain), "-map", "0:v", "-map", "0:a", "-map", "0:a",
             "-c", "copy", str(output / name))
        outcomes = []
        self.client.app.state.converter.add_replacement(name, "a", outcomes.append)
        conversion = self.conversion()
        self.assertEqual(conversion["state"], "done", conversion["message"])
        self.assertNotEqual(conversion["result"], name)
        self.assertEqual(self.results(), [conversion["result"]])
        self.assertEqual(audio_codecs(output / conversion["result"]), ["aac", "aac"])
        self.assertEqual(outcomes[0]["source"], name)

    def _old_result(self):
        output = self.client.app.state.context.saved.output
        name = "old recast 20270101-000000.mp4"
        _video(output / name, audio=True)
        return output / name

    def test_stopping_is_too_late_once_the_old_file_is_being_replaced(self):
        old = self._old_result()
        converter = self.client.app.state.converter
        replace, answers = converter._replace, []

        def stop_midway(job, saved, size):
            answers.append(converter.cancel(job.id))
            self.assertFalse(job.cancelled)
            return replace(job, saved, size)

        with patch.object(converter, "_replace", side_effect=stop_midway):
            converter.add_replacement(old.name, "a", lambda outcome: None)
            conversion = self.conversion()
        self.assertEqual(conversion["state"], "done", conversion["message"])
        self.assertEqual(len(answers), 1)
        self.assertFalse(old.exists())

    def test_a_failing_delete_does_not_claim_the_swap_was_the_only_file_kept(self):
        old = self._old_result()
        unlink = Path.unlink

        def refuse(path, *args, **kwargs):
            if path == old:
                raise OSError("the drive went away")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", refuse):
            self.client.app.state.converter.add_replacement(old.name, "a", lambda outcome: None)
            conversion = self.conversion()
        self.assertEqual(conversion["state"], "done", conversion["message"])
        self.assertIn("could not be deleted", conversion["message"])
        self.assertTrue((old.parent / conversion["result"]).is_file())

    def test_night_mode_waits_for_a_running_conversion(self):
        night = Night(self.client.app.state.context)
        with patch.object(self.client.app.state.converter, "busy", return_value=["x"]):
            self.assertEqual(night._activity(), ({"x"}, True))


if __name__ == "__main__":
    unittest.main()
