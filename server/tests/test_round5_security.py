"""Defensive security regression tests for LAN gate, uploads, playlists, logs, and phone leaks."""
import asyncio
import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import httpx
import numpy as np
from fastapi.testclient import TestClient
from starlette.requests import Request
from websockets.sync.client import connect

from server import converter, media, remote, terminal_logs
from server.app import LocalOnly, _TargetUploadStream, create_app
from server.tests.test_api import LOCAL, PICTURE, FakeEngine


class Round5SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="recast-round5-"))
        self.engine = FakeEngine()
        self.app = create_app(self.engine, self.tmp)
        self.client = TestClient(self.app, base_url=LOCAL)
        self.client.__enter__()
        while self.engine.state == "starting":
            time.sleep(0.01)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pair_phone(self):
        phone = self.app.state.phone_access
        phone.bind_host = "127.0.0.1"
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        phone.port = phone.first_port = port
        self.assertEqual(self.client.put("/api/phone", json={"on": True}).status_code, 200)
        pairing = self.client.post("/api/phone/pairing", json={}).json()
        base = f"https://127.0.0.1:{port}"
        with httpx.Client(verify=False, trust_env=False, timeout=8) as lan:
            res = lan.post(base + "/api/phone/pair", json={"code": pairing["code"], "name": "Phone"})
            self.assertEqual(res.status_code, 200, res.text)
            return base, port, res.json()["token"]

    def test_duplicate_host_and_origin_headers_are_rejected(self):
        async def ok_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        def run(mw, headers, path="/api/status", client=("127.0.0.1", 50000)):
            status = []

            async def inner():
                scope = {
                    "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                    "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode("ascii"),
                    "query_string": b"", "headers": headers, "client": client,
                    "app": mock.Mock(state=mock.Mock(launcher=mock.Mock(begin_write=lambda: True, end_write=lambda: None))),
                }
                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def send(msg):
                    if msg["type"] == "http.response.start":
                        status.append(msg["status"])
                await mw(scope, receive, send)

            asyncio.run(inner())
            return status[0]

        local_mw = LocalOnly(ok_app)
        self.assertEqual(run(local_mw, [(b"host", b"evil.example"), (b"host", b"127.0.0.1:8600")]), 403)
        self.assertEqual(run(local_mw, [(b"host", b"127.0.0.1:8600"), (b"origin", b"http://evil.example"),
                                        (b"origin", b"http://127.0.0.1:8600")]), 403)

        owner = mock.Mock(on=True, find_token=lambda tok: {"id": "d1", "name": "P"} if tok == "t" else None,
                          seen=lambda d: None, socket_opened=lambda i: None, socket_closed=lambda i: None)
        gate = remote.Gate(ok_app, owner)
        self.assertEqual(run(gate, [(b"host", b"192.168.1.10:8601"), (b"authorization", b"Bearer t"),
                                    (b"origin", b"https://evil.example"), (b"origin", b"https://192.168.1.10:8601")],
                             client=("192.168.1.50", 50000)), 403)
        self.assertEqual(run(gate, [(b"host", b"evil.example:8601"), (b"origin", b"https://evil.example:8601")],
                             path="/pair", client=("192.168.1.50", 50000)), 403)

    def test_phone_hides_local_paths_and_backup_events(self):
        self.assertEqual(self.client.post("/api/facesets", json={"name": "Alice"}).status_code, 201)
        base, port, token = self._pair_phone()
        headers = {"Authorization": "Bearer " + token}
        with httpx.Client(verify=False, trust_env=False, timeout=8) as lan:
            self.assertEqual(lan.get(base + "/api/models", headers=headers).json()["models_dir"], "")
            self.assertNotIn("folder", lan.get(base + "/api/facesets", headers=headers).json()[0])

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with connect(f"wss://127.0.0.1:{port}/api/events", ssl=ctx,
                     additional_headers=headers, open_timeout=5) as ws:
            hello = json.loads(ws.recv(timeout=5))
            self.assertNotIn("backup", hello)
            self.assertEqual(self.client.post("/api/backup", json={"parts": ["settings"]}).status_code, 201)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                try:
                    msg = json.loads(ws.recv(timeout=0.3))
                except TimeoutError:
                    break
                self.assertNotEqual(msg.get("type"), "backup")

    def test_target_upload_rejects_disallowed_extension_and_oversize_before_write(self):
        uploads = self.tmp / "up"
        uploads.mkdir()
        body = (b"--b\r\nContent-Disposition: form-data; name=\"files\"; filename=\"x.exe\"\r\n"
                b"Content-Type: application/octet-stream\r\n\r\nMZ1234\r\n--b--\r\n")

        async def recv():
            return {"type": "http.request", "body": body, "more_body": False}

        req = Request({"type": "http", "method": "POST", "path": "/api/targets",
                       "headers": [(b"content-type", b"multipart/form-data; boundary=b")]}, recv)
        with self.assertRaises(Exception) as exc:
            asyncio.run(_TargetUploadStream(uploads, allowed_extensions={".mp4", ".png"}).parse(req))
        self.assertEqual(getattr(exc.exception, "status_code", None), 400)
        self.assertEqual(list(uploads.iterdir()), [])

        big_body = (b"--b\r\nContent-Disposition: form-data; name=\"files\"; filename=\"a.mp4\"\r\n"
                    b"Content-Type: video/mp4\r\n\r\n" + b"0" * 64 + b"\r\n--b--\r\n")

        async def recv_big():
            return {"type": "http.request", "body": big_body, "more_body": False}

        req_big = Request({"type": "http", "method": "POST", "path": "/api/targets",
                           "headers": [(b"content-type", b"multipart/form-data; boundary=b")]}, recv_big)
        with self.assertRaises(Exception) as exc:
            asyncio.run(_TargetUploadStream(uploads, allowed_extensions={".mp4"}, max_file_bytes=32).parse(req_big))
        self.assertEqual(getattr(exc.exception, "status_code", None), 413)
        self.assertEqual(list(uploads.iterdir()), [])

    def test_other_upload_routes_reject_oversize_files_while_streaming(self):
        uploads = self.tmp / "uploads"
        uploads.mkdir(exist_ok=True)
        face_set = self.client.post("/api/facesets", json={"name": "Synthetic"}).json()["id"]

        with mock.patch("server.app.MAX_PICTURE", 16):
            source = self.client.post("/api/sources", files=[("files", ("face.png", b"x" * 17))])
            picture = self.client.post(f"/api/facesets/{face_set}/pictures",
                                       files=[("files", ("face.png", b"x" * 17))])
        with mock.patch("server.app.MAX_FSZ_BYTES", 16):
            faceset = self.client.post("/api/facesets/import", files=[("files", ("set.fsz", b"x" * 17))])

        self.assertEqual((source.status_code, faceset.status_code), (400, 400))
        # A picture that is too large is left out and named; the others still join the set.
        self.assertEqual((picture.status_code, picture.json()["skipped"]), (200, ["face.png"]))
        with mock.patch("server.app.MAX_PICTURE", len(PICTURE)):
            mixed = self.client.post(f"/api/facesets/{face_set}/pictures", files=[
                ("files", ("big.png", PICTURE + b"x" * 2_000_000)), ("files", ("good.png", PICTURE))]).json()
        self.assertEqual((mixed["skipped"], mixed["added"] > 0), (["big.png"], True))
        self.assertEqual(list(uploads.iterdir()), [])
        paths = self.client.get("/api/openapi.json").json()["paths"]
        for path in ("/api/sources", "/api/editor/sounds", "/api/facesets/import",
                     "/api/facesets/{key}/pictures", "/api/facesets/import/many"):
            self.assertIn("requestBody", paths[path]["post"], path)

    def test_result_symlinks_cannot_serve_files_outside_the_output_folder(self):
        output = self.app.state.context.saved.output
        output.mkdir(parents=True, exist_ok=True)
        outside = self.tmp / "private synthetic data.txt"
        outside.write_bytes(b"synthetic private file")
        name = "clip recast 20270101-010101.mp4"
        link = output / name
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            # Some Windows setups disable symlink creation. Simulate the resolved target
            # while keeping a real result-shaped file for the route's other checks.
            link.write_bytes(b"not actually a video")
            real_resolve = Path.resolve

            def resolved(path, *args, **kwargs):
                if path == link:
                    return outside
                return real_resolve(path, *args, **kwargs)

            with mock.patch.object(Path, "resolve", resolved):
                self.assertEqual(self.client.get(f"/api/results/{name}").status_code, 404)
                self.assertEqual(self.client.get("/api/results").json(), [])
        else:
            self.assertEqual(self.client.get(f"/api/results/{name}").status_code, 404)
            self.assertEqual(self.client.get("/api/results").json(), [])

    def test_audio_codecs_passes_input_options_to_ffprobe(self):
        fake = subprocess.CompletedProcess(["ffprobe"], 0, stdout='{"streams": []}', stderr="")
        with mock.patch("server.converter.subprocess.run", return_value=fake) as run_mock:
            self.assertEqual(converter.audio_codecs(self.tmp / "clip.mp4"), [])
        cmd = run_mock.call_args.args[0]
        self.assertIn("-protocol_whitelist", cmd)
        self.assertIn("-format_whitelist", cmd)

    def test_shared_thumb_blocks_ffconcat_playlist(self):
        if not shutil.which("ffprobe"):
            self.skipTest("ffprobe not on PATH")
        with tempfile.TemporaryDirectory(prefix="recast-shared-") as outside:
            shared = Path(outside)
            sibling = shared / ".hidden.avi"
            writer = cv2.VideoWriter(str(sibling), cv2.VideoWriter_fourcc(*"MJPG"), 2.0, (32, 32))
            for _ in range(3):
                writer.write(np.full((32, 32, 3), 120, dtype=np.uint8))
            writer.release()
            (shared / "playlist.mp4").write_text("ffconcat version 1.0\nfile '.hidden.avi'\n", encoding="utf-8")
            created = self.client.post("/api/shared", json={"path": str(shared)})
            self.assertEqual(created.status_code, 200, created.text)
            key = created.json()[0]["id"]
            res = self.client.get(f"/api/shared/{key}/thumb", params={"path": "playlist.mp4"})
            self.assertEqual(res.status_code, 404)

    def test_redact_covers_pem_private_key_and_preserves_step_ids(self):
        self.assertEqual(terminal_logs.redact("STEP-2345"), "STEP-2345")
        self.assertNotIn("ABCD", terminal_logs.redact("pairing code: ABCD-EF23"))
        pem = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0\n-----END PRIVATE KEY-----"
        redacted = terminal_logs.redact(pem)
        self.assertNotIn("MIIEvQ", redacted)
        self.assertIn("[redacted]", redacted)
