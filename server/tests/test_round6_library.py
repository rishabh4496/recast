"""Round 6 regressions in the face library and the swap audit: a name cut in the middle of an emoji, and the audit JSON file."""
import json
import unittest
import uuid

from server.tests.test_api import ApiCase


class FacesetNameTests(ApiCase):
    def post_name(self, name):
        # json.dumps escapes a lone surrogate, as the browser does, so the body is plain ASCII on the wire.
        return self.client.post("/api/facesets", content=json.dumps({"name": name}),
                                headers={"content-type": "application/json"})

    def test_a_name_cut_inside_an_emoji_is_a_422_and_not_a_crash(self):
        response = self.post_name("a" * 59 + "\ud83d")
        self.assertEqual(response.status_code, 422)
        self.assertIn("detail", response.json())
        self.assertEqual(self.client.get("/api/facesets").json(), [])

    def test_a_name_of_sixty_characters_with_an_emoji_is_kept(self):
        name = "a" * 58 + "😀"
        response = self.post_name(name)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["name"], name)

    def test_a_name_longer_than_sixty_characters_is_still_refused(self):
        response = self.post_name("b" * 61)
        self.assertEqual(response.status_code, 422)


class SwapAuditFileTests(ApiCase):
    def save_audit(self):
        job = uuid.uuid4().hex
        record = self.client.app.state.audit_store.save({
            "id": job, "created": 1000.0, "started": 1010.0, "finished": 1070.5, "outcome": "done",
            "kind": "swap", "batch": None, "targets": [{"name": "Clip A.mp4", "kind": "video", "start": 0, "end": 10, "frames": 10}],
        })
        return job, record

    def test_the_audit_is_a_json_attachment_with_its_record(self):
        job, record = self.save_audit()
        response = self.client.get(f"/api/audits/{job}/file")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("application/json"))
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn(f"recast-swap-audit-{job}.json", response.headers["content-disposition"])
        self.assertEqual(json.loads(response.content), record)

    def test_a_missing_audit_file_is_a_404(self):
        response = self.client.get(f"/api/audits/{uuid.uuid4().hex}/file")
        self.assertEqual(response.status_code, 404)

    def test_a_malformed_audit_id_is_a_404(self):
        response = self.client.get("/api/audits/not-an-id/file")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
