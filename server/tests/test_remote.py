"""Phone access through the real TLS listener."""
import asyncio
import base64
import json
import socket
import ssl
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote, urlsplit

import cv2
import httpx
import numpy as np
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed

from server import updates
from server.captures import CaptureJob
from server.remote import PHONE_PATHS, PhoneAccess, _host_allowed, _private_client, phone_route_allowed
from server.tests.test_api import ApiCase


def websocket_connect(*args, **options):
    """Retry rare first-message loss in the threaded, encrypted in-process test client.

    Browsers and phones use their own WebSocket implementations and do not call this helper.
    """
    for _ in range(3):
        try:
            return connect(*args, **{**options, "open_timeout": 2})
        except TimeoutError:
            pass
    return connect(*args, **options)


class PhoneCase(ApiCase):
    def test_models_route_is_statically_allowed_for_phones(self):
        self.assertIn(("GET", r"/api/models"), PHONE_PATHS)

    def test_private_github_update_routes_are_not_exposed_to_phones(self):
        for method, path in (
            ("GET", "/api/updates"),
            ("POST", "/api/updates/check"),
            ("POST", "/api/updates/download"),
            ("POST", "/api/updates/install"),
        ):
            with self.subTest(method=method, path=path):
                self.assertFalse(phone_route_allowed(method, path))

    def test_capture_and_audit_routes_are_allowed_for_phones(self):
        self.assertTrue(phone_route_allowed("POST", "/api/facesets/set-1/capture-angles"))
        self.assertTrue(phone_route_allowed("GET", "/api/facesets/set-1/capture-angles/job-1"))
        self.assertTrue(phone_route_allowed("POST", "/api/facesets/set-1/capture-angles/job-1/cancel"))
        self.assertTrue(phone_route_allowed("GET", "/api/audits"))
        self.assertTrue(phone_route_allowed("GET", "/api/audits/" + "a" * 32))

    def setUp(self):
        super().setUp()
        self.phone = self.client.app.state.phone_access
        self.phone.bind_host = "127.0.0.1"
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self.phone.port = self.phone.first_port = self.port
        self.lan = httpx.Client(verify=False, trust_env=False, timeout=8)

    def tearDown(self):
        self.lan.close()
        super().tearDown()

    @property
    def base(self):
        return f"https://127.0.0.1:{self.phone.port}"

    def enable(self):
        answer = self.client.put("/api/phone", json={"on": True})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertTrue(answer.json()["on"], answer.json())
        return self.lan

    def pair(self, name="My phone"):
        client = self.enable()
        answer = self.client.post("/api/phone/pairing", json={})
        self.assertEqual(answer.status_code, 200, answer.text)
        pairing = answer.json()
        self.assertRegex(pairing["code"], r"^[A-HJKMNP-Z2-9]{8}$")
        self.assertIn("#code=" + pairing["code"], pairing["url"])
        self.assertEqual(urlsplit(pairing["url"]).fragment.split("&")[1],
                         "fp=" + self.phone.fingerprint().replace(":", "").lower())
        self.assertTrue(pairing["qr"].startswith("data:image/png;base64,"))
        png = cv2.imdecode(np.frombuffer(base64.b64decode(pairing["qr"].split(",", 1)[1]), np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertIsNotNone(png)
        self.assertEqual(int(png.min()), 0)
        self.assertEqual(png.shape[0] % 8, 0)
        self.assertTrue(np.all(png[:32, :] == 255))
        response = client.post(self.base + "/api/phone/pair", json={"code": pairing["code"], "name": name})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("__Host-recast=", response.headers.get("set-cookie", ""))
        self.assertIn("httponly", response.headers["set-cookie"].lower())
        self.assertIn("secure", response.headers["set-cookie"].lower())
        cookie_me = client.get(self.base + "/api/phone/me")
        self.assertEqual(cookie_me.json()["device"], response.json()["device"])
        client.cookies.clear()
        return response.json()["token"], response.json()["device"]

    def bearer(self, token):
        return {"Authorization": "Bearer " + token}

    def test_tls_pairing_page_policy_and_local_page_still_work(self):
        client = self.enable()
        local = self.client.get("/api/status")
        self.assertEqual(local.status_code, 200)
        self.assertEqual(self.client.get("/api/phone/me").json()["local"], True)
        page = client.get(self.base + "/")
        if (Path(__file__).resolve().parents[2] / "web" / "dist" / "index.html").is_file():
            self.assertEqual(page.status_code, 200)
            self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
            self.assertIn("wss://127.0.0.1:" + str(self.phone.port), page.headers["content-security-policy"])
            self.assertEqual(page.headers["x-content-type-options"], "nosniff")
            self.assertEqual(page.headers["referrer-policy"], "no-referrer")
            self.assertFalse(any(key.startswith("access-control-") for key in page.headers))
        else:
            self.assertEqual(page.status_code, 404, "the frontend build is not present in this checkout")
        computer = self.client.get("/api/phone/me").json()["computer"]
        self.assertEqual(client.get(self.base + "/api/phone/me").json(), {
            "local": False, "device": None, "computer": computer})
        token, device = self.pair()
        me = client.get(self.base + "/api/phone/me", headers=self.bearer(token))
        self.assertEqual(me.json()["device"], device)
        self.assertFalse(me.json()["local"])

    def test_route_table_is_explicit_and_new_routes_default_to_refused(self):
        token, _ = self.pair()
        routes = self.client.app.routes
        checked = 0
        for route in routes:
            path = getattr(route, "path", "")
            if not path or path == "/" or path.startswith("/assets"):
                continue
            sample = __import__("re").sub(r"\{[^}:]+(?::[^}]+)?\}", "sample", path)
            methods = getattr(route, "methods", None) or ({"GET"} if route.__class__.__name__ == "APIWebSocketRoute" else set())
            for method in methods:
                allowed = phone_route_allowed(method, sample)
                if allowed:
                    if sample != "/api/phone/unpair":
                        response = self.lan.request(method, self.base + sample, headers=self.bearer(token))
                        self.assertNotEqual(response.status_code, 403, f"allowed route rejected: {method} {path}: {response.text}")
                elif path != "/pair":
                    response = self.lan.request(method, self.base + sample, headers=self.bearer(token))
                    self.assertEqual(response.status_code, 403, f"route was not refused: {method} {path}: {response.text}")
                checked += 1
        self.assertGreater(checked, 50)
        self.assertFalse(phone_route_allowed("DELETE", "/api/results"))
        self.assertFalse(phone_route_allowed("PATCH", "/api/settings"))
        self.assertFalse(phone_route_allowed("GET", "/api/phone"))
        self.assertTrue(all(method in {"GET", "POST", "PUT", "PATCH", "DELETE"} for method, _ in PHONE_PATHS))

    def test_gate_blocks_path_method_origin_and_forwarded_header_bypasses(self):
        token, _ = self.pair()
        headers = self.bearer(token)
        for path in ("/api/settings/", "/api//settings", "/API/settings", "/api/%2e%2e/api/settings"):
            response = self.lan.get(self.base + path, headers=headers)
            self.assertEqual(response.status_code, 403, path)
        self.assertEqual(self.lan.head(self.base + "/api/settings", headers=headers).status_code, 403)
        self.assertEqual(self.lan.options(self.base + "/api/settings", headers=headers).status_code, 403)
        self.assertEqual(self.lan.post(self.base + "/api/settings", headers={**headers, "X-HTTP-Method-Override": "GET"}).status_code, 403)
        mismatch = self.lan.get(self.base + "/api/status", headers={**headers, "Origin": "https://elsewhere.example"})
        self.assertEqual(mismatch.status_code, 403)
        self.assertEqual(self.lan.get(self.base + "/api/status", headers={**headers, "X-Forwarded-For": "8.8.8.8"}).status_code, 200)
        denied = self.lan.get(self.base + "/api/settings")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(self.lan.delete(self.base + "/api/results", headers=headers).status_code, 403)
        self.assertEqual(self.lan.post(self.base + "/api/open/results", headers=headers).status_code, 403)
        self.assertFalse(any(key.startswith("access-control-") for key in mismatch.headers))

    def test_failed_codes_are_limited_and_code_is_one_use(self):
        client = self.enable()
        pairing = self.client.post("/api/phone/pairing", json={}).json()
        def attempt(code):
            return client.post(self.base + "/api/phone/pair", json={"code": code, "name": "Phone"})
        for _ in range(10):
            self.assertEqual(attempt("????????").status_code, 401)
        blocked = attempt(pairing["code"])
        self.assertEqual(blocked.status_code, 429, "nobody may go on guessing, not even with the right code")
        self.assertIn("retry-after", blocked.headers)
        self.phone._misses = {"192.168.1.66": self.phone._misses.popitem()[1]}      # it was somebody else
        self.assertEqual(attempt(pairing["code"]).status_code, 200, "a stranger must not end the pairing")
        client.cookies.clear()
        self.assertEqual(attempt(pairing["code"]).status_code, 410)

    def test_removed_phone_is_told_so_and_can_pair_again(self):
        token, device = self.pair()
        self.lan.cookies.set("__Host-recast", token)
        self.assertEqual(self.lan.get(self.base + "/api/status").status_code, 200)
        self.assertEqual(self.client.delete("/api/phone/devices/" + device["id"]).status_code, 200)
        for _ in range(15):     # it may ask as often as it likes, and always hears the same
            self.assertEqual(self.lan.get(self.base + "/api/status").status_code, 401)
        page_status = self.lan.get(self.base + "/pair").status_code
        expected_page_status = 200 if (Path(__file__).resolve().parents[2] / "web" / "dist" / "index.html").is_file() else 404
        self.assertEqual(page_status, expected_page_status)
        self.assertIsNone(self.lan.get(self.base + "/api/phone/me").json()["device"])
        code = self.client.post("/api/phone/pairing", json={}).json()["code"]
        again = self.lan.post(self.base + "/api/phone/pair", json={"code": f" {code[:4].lower()}-{code[4:]}", "name": "Again"})
        self.assertEqual(again.status_code, 200, again.text)

    def test_already_paired_phone_can_pair_again(self):
        token, original = self.pair()
        code = self.client.post("/api/phone/pairing", json={}).json()["code"]
        again = self.lan.post(self.base + "/api/phone/pair", json={"code": code, "name": "Replacement"},
                              headers=self.bearer(token))
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["device"]["id"], original["id"])
        self.assertEqual(len(self.phone.devices), 1)
        self.assertEqual(self.lan.get(self.base + "/api/status", headers=self.bearer(token)).status_code, 401)

    def test_expired_pairing_code_has_a_distinct_response(self):
        client = self.enable()
        pairing = self.client.post("/api/phone/pairing", json={}).json()
        wrong = client.post(self.base + "/api/phone/pair", json={"code": "AAAAAAAA", "name": "Phone"})
        self.assertEqual(wrong.status_code, 401)
        self.phone._misses.clear()
        self.phone.pairing["expires"] = time.time() - 1
        expired = client.post(self.base + "/api/phone/pair", json={"code": pairing["code"], "name": "Phone"})
        self.assertEqual(expired.status_code, 410)
        self.assertEqual(expired.json()["detail"], "That pairing code has expired. Make a new code in Settings → Phone.")

    @patch("server.remote.socket.gethostname", return_value="Rishabh")
    def test_public_fqdn_sharing_the_computer_name_is_rejected(self, _hostname):
        self.assertTrue(_host_allowed("rishabh:8601"))
        self.assertTrue(_host_allowed("rishabh.local:8601"))
        self.assertFalse(_host_allowed("rishabh.attacker.example:8601"))

    def test_phone_capture_result_redacts_faceset_folder(self):
        faceset = self.client.post("/api/facesets", json={"name": "Review"}).json()
        job = CaptureJob(faceset["id"])
        job.state = "done"
        job.result = {"faceset": faceset, "scanned": 1, "added": 1, "views": ["front"],
                      "missing": [], "timed_out": False}
        self.client.app.state.capture_jobs.jobs[job.id] = job

        token, _ = self.pair()
        response = self.lan.get(self.base + f"/api/facesets/{faceset['id']}/capture-angles/{job.id}",
                                headers=self.bearer(token))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("folder", response.json()["result"]["faceset"])

    def test_install_rejects_queued_swap_before_spawning_installer(self):
        queue = self.client.app.state.jobs
        job_id = "round6-review-queued"
        with queue.lock:
            queue.jobs[job_id] = SimpleNamespace(state="queued")
        spawned = []

        def launch(_manager, guard=None):
            with guard():
                spawned.append(True)
            return {"started": True, "filename": "review.exe"}

        try:
            with patch.object(updates.UpdateManager, "launch_installer", launch):
                response = self.client.post("/api/updates/install")
        finally:
            with queue.lock:
                queue.jobs.pop(job_id, None)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(spawned, [])

    def test_phone_settings_redact_output_paths_but_desktop_settings_keep_them(self):
        output = str(self.client.app.state.context.data.parent / "custom-output")
        self.assertEqual(self.client.patch("/api/settings", json={"output_dir": output}).status_code, 200)
        local = self.client.get("/api/settings").json()
        self.assertEqual(local["output_dir"], output)
        token, _ = self.pair()
        phone = self.lan.get(self.base + "/api/settings", headers=self.bearer(token)).json()
        self.assertEqual(phone["output_dir"], "")
        self.assertEqual(phone["output_folder"], "")

    def test_percent_in_result_name_is_allowed_but_encoded_slashes_remain_blocked(self):
        token, _ = self.pair()
        name = "50% recast 20261230-010101.mp4"
        path = self.client.app.state.context.saved.output / name
        path.write_bytes(b"video")
        response = self.lan.get(self.base + "/api/results/" + quote(name, safe=""), headers=self.bearer(token))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
        traversal = self.lan.get(self.base + "/api/results/a%2fb.mp4", headers=self.bearer(token))
        self.assertEqual(traversal.status_code, 403)

    def test_names_with_capitals_spaces_and_other_letters_pass(self):
        token, _ = self.pair()
        for path in ("/api/results/Söhne A recast 20260101-000000.mp4", "/api/jobs/ABC", "/assets/App-DpMkYyLr.js"):
            answer = self.lan.get(self.base + path, headers=self.bearer(token))
            self.assertEqual(answer.status_code, 404, path)     # not 403: the gate lets it through

    def test_stranger_cannot_send_a_large_body(self):
        client = self.enable()
        large = client.post(self.base + "/api/phone/pair", json={"code": "x" * 5000, "name": "Phone"})
        self.assertEqual(large.status_code, 413)
        unknown = client.post(self.base + "/api/phone/pair", content=iter([b"{}"]))     # no length given
        self.assertEqual(unknown.status_code, 413)

    def test_two_turn_ons_at_once_make_one_listener(self):
        bound = []
        real_bind = self.phone._bind

        async def counted():
            bound.append(1)
            await real_bind()

        async def both():
            await asyncio.gather(self.phone.set_enabled(True), self.phone.set_enabled(True))

        with patch.object(self.phone, "_bind", counted):
            self.client.portal.call(both)
        self.assertEqual(len(bound), 1)

    def test_closing_recast_keeps_phone_access_on(self):
        self.enable()
        self.client.portal.call(self.phone.shutdown)
        self.assertTrue(PhoneAccess(self.phone.ctx).on)
        self.client.portal.call(self.phone.stop)
        self.assertFalse(PhoneAccess(self.phone.ctx).on)

    def test_private_address_filter_global_pair_limit_and_twenty_phone_limit(self):
        self.assertTrue(_private_client({"client": ("192.168.1.9", 1)}))
        self.assertTrue(_private_client({"client": ("169.254.2.4", 1)}))
        self.assertTrue(_private_client({"client": ("100.100.1.2", 1)}))
        self.assertFalse(_private_client({"client": ("203.0.113.7", 1)}))
        client = self.enable()
        self.phone._misses = {f"192.168.1.{index}": [time.monotonic()] * 9 for index in range(34)}
        self.assertEqual(client.post(self.base + "/api/phone/pair", json={"code": "????????", "name": "Phone"}).status_code, 429)
        self.phone._misses = {f"192.168.1.{index}": [time.monotonic() - 61] * 9 for index in range(34)}
        self.client.post("/api/phone/pairing", json={})
        self.assertEqual(client.post(self.base + "/api/phone/pair", json={"code": "????????", "name": "Phone"}).status_code, 401)
        self.phone.devices = [{"id": f"{index:032x}", "name": "Phone", "created": time.time(),
                               "last_seen": time.time(), "token_hash": f"{index:064x}"}
                              for index in range(20)]
        self.phone._save()
        pairing = self.client.post("/api/phone/pairing", json={}).json()
        full = client.post(self.base + "/api/phone/pair", json={"code": pairing["code"], "name": "Another phone"})
        self.assertEqual(full.status_code, 409)

    def test_revoke_closes_websocket_and_switch_off_closes_listener(self):
        token, device = self.pair("Kitchen phone")
        ws = websocket_connect(self.base.replace("https", "wss") + "/api/events", ssl=ssl._create_unverified_context(),
                               additional_headers=self.bearer(token), open_timeout=5)
        try:
            hello = ws.recv(timeout=5)
            self.assertIn('"type":"hello"', hello)
            while True:
                event = json.loads(ws.recv(timeout=5))
                if event.get("type") == "phone":
                    self.assertEqual(event, {"type": "phone"})
                    break
            for _ in range(100):
                info = self.client.get("/api/phone").json()
                if info["devices"][0]["online"]:
                    break
                time.sleep(0.01)
            self.assertTrue(info["devices"][0]["online"])
            removed = self.client.delete("/api/phone/devices/" + device["id"])
            self.assertEqual(removed.status_code, 200, removed.text)
            with self.assertRaises(ConnectionClosed):
                while True:
                    ws.recv(timeout=3)
        finally:
            ws.close()
        token2, _ = self.pair("Second phone")
        ws2 = websocket_connect(self.base.replace("https", "wss") + "/api/events", ssl=ssl._create_unverified_context(),
                                additional_headers=self.bearer(token2), open_timeout=5)
        try:
            self.assertIn('"type":"hello"', ws2.recv(timeout=5))
            self.assertEqual(self.client.put("/api/phone", json={"on": False}).json()["on"], False)
            with self.assertRaises(ConnectionClosed):
                while True:
                    ws2.recv(timeout=3)
        finally:
            ws2.close()
        with self.assertRaises(httpx.TransportError):
            self.lan.get(self.base + "/api/")

    def test_restart_keeps_device_and_certificate_fingerprint(self):
        token, _ = self.pair("  My\nphone  ")
        self.assertEqual(self.phone.devices[0]["name"], "My phone")
        fingerprint = self.phone.fingerprint()
        saved_port = self.phone.port
        ctx = self.phone.ctx
        self.phone._save()
        self.client.portal.call(self.phone._stop_listener)
        restored = PhoneAccess(ctx, bind_host="127.0.0.2", first_port=saved_port)
        self.assertTrue(restored.on)
        self.assertEqual(restored.fingerprint(), fingerprint)
        self.assertIsNotNone(restored.find_token(token))
        self.client.portal.call(restored.start)
        try:
            response = self.lan.get(f"https://127.0.0.2:{restored.port}/api/status", headers=self.bearer(token))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(restored.fingerprint(), fingerprint)
        finally:
            self.client.portal.call(restored.stop)


if __name__ == "__main__":
    unittest.main()
