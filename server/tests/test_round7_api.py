"""Regression tests for round 7 server-api bugs (manager files: app, facesets, remote, files, settings)."""
import asyncio
import io
import json
import math
import os
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

from server import facesets as facesets_module
from server import files as files_module
from server import remote as remote_module
from server import settings as settings_module
from server.app import Hub, create_app
from server.facesets import Facesets
from server.options import SwapOptions
from server.remote import Gate, PhoneAccess
from server.settings import PresetData, Store, write_json
from server.tests.test_api import LOCAL, PICTURE, ApiCase


def _crop(val=120):
    return np.full((16, 16, 3), val, np.uint8)


class FacesetsRound7Test(ApiCase):
    def _make_set(self, name, *pictures, **patch):
        key = self.client.post("/api/facesets", json={"name": name}).json()["id"]
        if pictures:
            files = [("files", (f"{i}.png", data)) for i, data in enumerate(pictures)]
            self.assertEqual(self.client.post(f"/api/facesets/{key}/pictures", files=files).status_code, 200)
        if patch:
            self.assertEqual(self.client.patch(f"/api/facesets/{key}", json=patch).status_code, 200)
        return key

    def test_export_and_import_preserve_favourite_and_note(self):
        key = self._make_set("Anna", PICTURE, tags=["Family"], favourite=True, note="Best studio light")
        fsz = self.client.get(f"/api/facesets/{key}/file").content
        about = json.loads(zipfile.ZipFile(io.BytesIO(fsz)).read("recast.json"))
        self.assertIs(about.get("favourite"), True)
        self.assertEqual(about.get("note"), "Best studio light")

        # Single-route import (/api/facesets/import)
        res = self.client.post("/api/facesets/import", files=[("files", ("Anna.fsz", fsz))])
        self.assertEqual(res.status_code, 201, res.text)
        imported = res.json()[0]
        self.assertIs(imported["favourite"], True)
        self.assertEqual(imported["note"], "Best studio light")
        self.assertEqual(imported["tags"], ["Family"])

        # Bulk-route import (/api/facesets/import/many) from zip export
        bundle = self.client.post("/api/facesets/export", json={"ids": [key]}).content
        res_many = self.client.post("/api/facesets/import/many", files=[("files", ("bundle.zip", bundle))])
        self.assertEqual(res_many.status_code, 201, res_many.text)
        imported_many = res_many.json()["facesets"][0]
        self.assertIs(imported_many["favourite"], True)
        self.assertEqual(imported_many["note"], "Best studio light")

    def test_import_handles_damaged_favourite_and_note(self):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("recast.json", json.dumps({
                "format": "recast-faceset", "version": 2, "name": "Damaged",
                "tags": [], "favourite": "yes", "note": "x" * 700,
            }))
            archive.writestr("001.png", PICTURE)
        res = self.client.post("/api/facesets/import/many", files=[("files", ("Damaged.fsz", packed.getvalue()))])
        self.assertEqual(res.status_code, 201, res.text)
        imported = res.json()["facesets"][0]
        self.assertIs(imported["favourite"], False)
        self.assertEqual(len(imported["note"]), facesets_module.MAX_NOTE)

    def test_fsz_files_closes_spool_on_read_error(self):
        closed = []
        real_temp = tempfile.TemporaryFile

        def tracked_temp(*args, **kwargs):
            handle = real_temp(*args, **kwargs)
            real_close = handle.close

            def close():
                closed.append(True)
                return real_close()

            handle.close = close
            return handle

        class BoomStream:
            def read(self, _n=-1):
                raise OSError("connection dropped")

        with mock.patch.object(facesets_module.tempfile, "TemporaryFile", side_effect=tracked_temp):
            with self.assertRaises(OSError):
                list(facesets_module.fsz_files("bundle.zip", BoomStream()))
        self.assertTrue(closed, "spool TemporaryFile must be closed on read error")

    def test_fsz_files_closes_zip_member_stream(self):
        closed = []
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("one.fsz", b"data")
        packed.seek(0)
        real_open = zipfile.ZipFile.open

        def tracked_open(self_zip, *args, **kwargs):
            member = real_open(self_zip, *args, **kwargs)
            real_close = member.close

            def close():
                closed.append(True)
                return real_close()

            member.close = close
            return member

        with mock.patch.object(zipfile.ZipFile, "open", tracked_open):
            items = list(facesets_module.fsz_files("bundle.zip", packed))
        self.assertEqual(len(items), 1)
        self.assertTrue(closed, "zip member stream must be closed after reading")

    def test_meta_rejects_bool_and_nan_quality(self):
        bad_bool = {"quality": {"score": False, "grade": "poor", "checked": True, "fingerprint": "abc"}}
        bad_nan = {"quality": {"score": float("nan"), "grade": "poor", "checked": 1.0, "fingerprint": "abc"}}
        self.assertIsNone(facesets_module.meta(bad_bool)["quality"])
        self.assertIsNone(facesets_module.meta(bad_nan)["quality"])

    def test_export_and_source_handle_missing_picture_file(self):
        key = self._make_set("Anna", PICTURE)
        store = self.client.app.state.context.facesets
        pic = store.sets[key]["pictures"][0]
        store.file(key, pic).unlink()
        res = self.client.get(f"/api/facesets/{key}/file")
        self.assertEqual(res.status_code, 422, res.text)
        res_pic = self.client.get(f"/api/facesets/{key}/pictures/{pic}")
        self.assertEqual(res_pic.status_code, 404, res_pic.text)
        with self.assertRaises(facesets_module.EngineError):
            store.source(key)

    def test_import_many_enforces_total_upload_limits(self):
        # Two small zip files each holding 1 .fsz should fail once total count exceeds MAX_IMPORT_FILES.
        one_fsz = io.BytesIO()
        with zipfile.ZipFile(one_fsz, "w") as archive:
            archive.writestr("001.png", PICTURE)
        fsz_bytes = one_fsz.getvalue()

        def make_zip(name):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                archive.writestr(name, fsz_bytes)
            buf.seek(0)
            return buf

        class Upload:
            def __init__(self, filename, stream):
                self.filename = filename
                self.file = stream

        store = self.client.app.state.context.facesets
        with mock.patch.object(facesets_module, "MAX_IMPORT_FILES", 1):
            made, failed = store.import_many([Upload("a.zip", make_zip("a.fsz")), Upload("b.zip", make_zip("b.fsz"))])
        self.assertEqual(len(made), 1)
        self.assertEqual(len(failed), 1)

    def test_legacy_import_and_pictures_and_sources_enforce_batch_limit(self):
        one_fsz = io.BytesIO()
        with zipfile.ZipFile(one_fsz, "w") as archive:
            archive.writestr("001.png", PICTURE)
        fsz_bytes = one_fsz.getvalue()
        with mock.patch("server.app.MAX_IMPORT_FILES", 1):
            res = self.client.post("/api/facesets/import", files=[
                ("files", ("a.fsz", fsz_bytes)),
                ("files", ("b.fsz", fsz_bytes)),
            ])
        self.assertIn(res.status_code, (400, 413, 422), res.text)

        key = self._make_set("Target")
        two = [("files", ("a.png", PICTURE)), ("files", ("b.png", PICTURE))]
        with mock.patch("server.app.MAX_BATCH_FILES", 1):
            # The person at the PC may add as many as they like.
            self.assertNotEqual(self.client.post(f"/api/facesets/{key}/pictures", files=two).status_code, 413)
            self.assertNotEqual(self.client.post("/api/sources", files=two).status_code, 413)

        inner = self.client.app.middleware_stack or self.client.app.build_middleware_stack()

        async def as_phone(scope, receive, send):
            scope["recast.phone"] = True
            await inner(scope, receive, send)

        self.client.app.middleware_stack = as_phone
        self.addCleanup(setattr, self.client.app, "middleware_stack", inner)
        with mock.patch("server.app.MAX_BATCH_FILES", 1):
            res_pics = self.client.post(f"/api/facesets/{key}/pictures", files=[
                ("files", ("a.png", PICTURE)),
                ("files", ("b.png", PICTURE)),
            ])
            self.assertIn(res_pics.status_code, (400, 413, 422), res_pics.text)
            res_src = self.client.post("/api/sources", files=[
                ("files", ("a.png", PICTURE)),
                ("files", ("b.png", PICTURE)),
            ])
            self.assertIn(res_src.status_code, (400, 413, 422), res_src.text)


class SettingsRound7Test(ApiCase):
    def test_write_json_cleans_temp_file_on_failure(self):
        target = Path(self.dir.name, "sample.json")
        with mock.patch.object(settings_module.os, "replace", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                write_json(target, {"ok": True})
        leftovers = [p for p in Path(self.dir.name).iterdir() if p.name.startswith(".") or p.suffix == ".tmp"]
        self.assertEqual(leftovers, [])

    def test_put_preset_missing_key_raises_key_error(self):
        store = Store(Path(self.dir.name))
        data = PresetData(name="Test", options=SwapOptions())
        with self.assertRaises(KeyError):
            store.put_preset(data, key="does-not-exist")


class FilesRound7Test(ApiCase):
    def test_share_ideas_survives_inaccessible_output_dir(self):
        real_is_dir = Path.is_dir

        def flaky(self_path):
            if self_path == self.client.app.state.context.saved.output:
                raise OSError("drive disconnected")
            return real_is_dir(self_path)

        with mock.patch.object(Path, "is_dir", flaky):
            res = self.client.get("/api/shared/ideas")
        self.assertEqual(res.status_code, 200, res.text)

    def test_shared_thumb_returns_404_when_file_removed_or_corrupt(self):
        with tempfile.TemporaryDirectory() as outside:
            shared = Path(outside)
            pic = shared / "ok.png"
            pic.write_bytes(PICTURE)
            key = self.client.post("/api/shared", json={"path": str(shared)}).json()[0]["id"]
            with mock.patch("cv2.imdecode", side_effect=cv2.error("boom")):
                res = self.client.get(f"/api/shared/{key}/thumb", params={"path": "ok.png"})
            self.assertEqual(res.status_code, 404, res.text)

            resolved_pic = pic.resolve()
            real_stat = Path.stat
            calls = 0

            def flaky_stat(self_path, *args, **kwargs):
                nonlocal calls
                if self_path == resolved_pic:
                    calls += 1
                    if calls >= 2:
                        raise FileNotFoundError("gone")
                return real_stat(self_path, *args, **kwargs)

            # Force thumb route stat race cleanly by patching open_shared stat too.
            with mock.patch.object(Path, "stat", flaky_stat):
                res2 = self.client.get(f"/api/shared/{key}/thumb", params={"path": "ok.png"})
            self.assertEqual(res2.status_code, 404, res2.text)


class RemoteRound7Test(ApiCase):
    def test_gate_rejects_non_ascii_digit_content_length_without_500(self):
        async def ok_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        owner = mock.Mock(on=True, find_token=lambda _tok: None)
        gate = Gate(ok_app, owner)
        statuses = []

        async def run():
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "https", "path": "/api/phone/pair",
                "raw_path": b"/api/phone/pair", "query_string": b"",
                "headers": [(b"host", b"192.168.1.10:8601"), (b"content-length", b"\xb2")],
                "client": ("192.168.1.50", 50000),
            }

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(msg):
                if msg["type"] == "http.response.start":
                    statuses.append(msg["status"])

            await gate(scope, receive, send)

        asyncio.run(run())
        self.assertEqual(statuses, [413])

    def test_phone_access_survives_damaged_port_and_rejects_bool_or_nan_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "phone.json").write_text(json.dumps({
                "on": False,
                "port": "not-a-port",
                "devices": [
                    {"id": "a", "name": "Bool", "created": True, "last_seen": False, "token_hash": "0" * 64},
                    {"id": "b", "name": "NaN", "created": float("nan"), "last_seen": 1.0, "token_hash": "1" * 64},
                    {"id": "c", "name": "Good", "created": 1.0, "last_seen": 2.0, "token_hash": "2" * 64},
                ],
            }), "utf-8")
            ctx = mock.Mock(data=data, app=mock.Mock(), publish=lambda _e: None)
            service = PhoneAccess(ctx, bind_host="127.0.0.1", first_port=8601)
            self.assertEqual(service.port, 8601)
            self.assertEqual([d["id"] for d in service.devices], ["c"])

    def test_pair_normalizes_ipv4_mapped_ipv6_in_miss_tracking(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = mock.Mock(data=Path(tmp), app=mock.Mock(), publish=lambda _e: None)
            service = PhoneAccess(ctx, bind_host="127.0.0.1", first_port=8601)
            service.on = True
            service.pairing = {"code": "ABCDEFGH", "url": "", "qr": "", "expires": time.time() + 300}
            for i in range(10):
                addr = "192.168.1.5" if i % 2 == 0 else "::ffff:192.168.1.5"
                with self.assertRaises(Exception) as cm:
                    service.pair("ZZZZZZZZ", "Phone", {"client": (addr, 5000)})
                self.assertEqual(getattr(cm.exception, "status_code", None), 401)
            with self.assertRaises(Exception) as cm:
                service.pair("ABCDEFGH", "Phone", {"client": ("::ffff:192.168.1.5", 5000)})
            self.assertEqual(getattr(cm.exception, "status_code", None), 429)


class AppRound7Test(ApiCase):
    def test_open_result_never_deletes_previous_output_dir(self):
        with tempfile.TemporaryDirectory() as external:
            out_a = Path(external, "out_a")
            out_b = Path(external, "out_b")
            out_a.mkdir()
            out_b.mkdir()
            name = "clip recast 20270101-000000.png"
            sentinel = out_a / "important.txt"
            sentinel.write_text("do not delete")
            (out_a / name).write_bytes(PICTURE)
            (out_b / name).write_bytes(PICTURE)
            os.utime(out_b / name, (time.time() + 10, time.time() + 10))

            self.assertEqual(self.client.patch("/api/settings", json={"output_dir": str(out_a)}).status_code, 200)
            self.assertEqual(self.client.get(f"/api/results/{name}/frames/0").status_code, 200)

            self.assertEqual(self.client.patch("/api/settings", json={"output_dir": str(out_b)}).status_code, 200)
            self.assertEqual(self.client.get(f"/api/results/{name}/frames/0").status_code, 200)
            self.assertTrue(out_a.is_dir(), "changing output_dir and viewing same-named result must not delete old output_dir")
            self.assertTrue(sentinel.is_file(), "unrelated files in old output_dir must survive")

    def test_delete_results_continues_past_locked_file(self):
        output = self.client.app.state.context.saved.output
        one = output / "one recast 20270101-000000.png"
        two = output / "two recast 20270101-000000.png"
        one.write_bytes(PICTURE)
        two.write_bytes(PICTURE)
        real_unlink = Path.unlink

        def locked(self_path, *args, **kwargs):
            if self_path == one:
                raise PermissionError("in use")
            return real_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", locked):
            res = self.client.delete("/api/results")
        self.assertEqual(res.status_code, 204, res.text)
        self.assertFalse(two.exists())

    def test_delete_result_locked_returns_409(self):
        output = self.client.app.state.context.saved.output
        one = output / "one recast 20270101-000000.png"
        one.write_bytes(PICTURE)
        real_unlink = Path.unlink

        def locked(self_path, *args, **kwargs):
            if self_path == one:
                raise PermissionError("in use")
            return real_unlink(self_path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", locked):
            res = self.client.delete(f"/api/results/{one.name}")
        self.assertEqual(res.status_code, 409, res.text)

    def test_add_sounds_cleans_up_upload_dir_when_probe_fails(self):
        uploads = Path(self.dir.name, "uploads")
        with mock.patch("server.app.probe", side_effect=RuntimeError("ffprobe crashed")):
            with self.assertRaises(RuntimeError):
                self.client.post("/api/editor/sounds", files=[("files", ("a.wav", b"RIFF0000"))])
        self.assertEqual(list(uploads.iterdir()), [])

    def test_add_sources_cleans_up_partial_upload_on_io_error(self):
        uploads = Path(self.dir.name, "uploads")
        real_open = open

        def boom_open(path, mode="r", *args, **kwargs):
            if "uploads" in str(path) and "w" in mode:
                class BadFile:
                    def __enter__(self):
                        return self
                    def __exit__(self, *_):
                        return False
                    def write(self, _data):
                        raise OSError("disk full")
                return BadFile()
            return real_open(path, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=boom_open):
            with self.assertRaises(OSError):
                self.client.post("/api/sources", files=[("files", ("a.png", PICTURE))])
        self.assertEqual(list(uploads.iterdir()), [])

    def test_storage_handles_file_deleted_mid_scan(self):
        output = self.client.app.state.context.saved.output
        one = output / "one recast 20270101-000000.png"
        one.write_bytes(PICTURE)
        real_stat = Path.stat
        calls = 0

        def flaky(self_path, *args, **kwargs):
            nonlocal calls
            if self_path == one:
                calls += 1
                if calls >= 2:
                    raise FileNotFoundError("vanished")
            return real_stat(self_path, *args, **kwargs)

        with mock.patch.object(Path, "stat", flaky):
            res = self.client.get("/api/storage")
        self.assertEqual(res.status_code, 200, res.text)

    def test_open_folder_missing_returns_404(self):
        missing = Path(self.dir.name, "gone")
        with mock.patch.object(os, "startfile", side_effect=FileNotFoundError("missing"), create=True):
            res = self.client.post("/api/open/results")
        self.assertEqual(res.status_code, 404, res.text)

    def test_hub_publish_ignores_closed_event_loop_race(self):
        hub = Hub()

        class ClosingLoop:
            def is_closed(self):
                return False

            def call_soon_threadsafe(self, *_args):
                raise RuntimeError("Event loop is closed")

        hub.loop = ClosingLoop()
        hub.publish({"type": "status"})

    def test_faceset_toctou_race_returns_404_instead_of_500(self):
        key = self.client.post("/api/facesets", json={"name": "Race"}).json()["id"]
        self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("a.png", PICTURE))])
        store = self.client.app.state.context.facesets
        pic = store.sets[key]["pictures"][0]

        real_remove = store.remove_picture

        def gone_remove(k, p):
            raise ValueError("list.remove(x): x not in list")

        with mock.patch.object(store, "remove_picture", side_effect=gone_remove):
            res = self.client.delete(f"/api/facesets/{key}/pictures/{pic}")
        self.assertEqual(res.status_code, 404, res.text)

        with mock.patch.object(store, "export", side_effect=KeyError(key)):
            res2 = self.client.get(f"/api/facesets/{key}/file")
        self.assertEqual(res2.status_code, 404, res2.text)

    def test_export_facesets_cleans_temp_zip_if_response_fails(self):
        key = self.client.post("/api/facesets", json={"name": "Zip"}).json()["id"]
        self.client.post(f"/api/facesets/{key}/pictures", files=[("files", ("a.png", PICTURE))])
        made = []
        store = self.client.app.state.context.facesets
        real_export = store.export_many

        def tracked(keys):
            path, name = real_export(keys)
            made.append(Path(path))
            return path, name

        with mock.patch.object(store, "export_many", side_effect=tracked):
            with mock.patch("server.app.FileResponse", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    self.client.post("/api/facesets/export", json={"ids": [key]})
        self.assertTrue(made)
        self.assertFalse(made[0].exists())

    def test_preview_checks_frame_bounds_before_acquiring_engine_lock(self):
        src, tgt = self.ready()
        acquired = []
        real_lock = self.engine.lock

        class TrackedLock:
            def acquire(self, *args, **kwargs):
                acquired.append(True)
                return real_lock.acquire(*args, **kwargs)

            def release(self):
                return real_lock.release()

            def __enter__(self):
                acquired.append(True)
                return real_lock.__enter__()

            def __exit__(self, *args):
                return real_lock.__exit__(*args)

        self.engine.lock = TrackedLock()
        try:
            res = self.client.post("/api/preview", json={"target_id": tgt, "source_ids": [src], "frame": 999})
        finally:
            self.engine.lock = real_lock
        self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual(acquired, [], "out-of-range frame must fail before acquiring engine.lock")


if __name__ == "__main__":
    unittest.main()
