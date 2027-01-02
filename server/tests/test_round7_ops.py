"""Round 7 regression tests for models, updates, terminal, and terminal logs."""
import hashlib
import http.client
import os
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import models, terminal_logs, updates
from server.terminal import Terminal
from roop import downloads, model_files


def _asset(name, asset_id, content=b"setup bytes"):
    return {
        "name": name,
        "id": asset_id,
        "size": len(content),
        "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        "url": f"{updates.API_ROOT}/releases/assets/{asset_id}",
    }


def _release(version="0.4.5", assets=()):
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "html_url": f"https://github.com/{updates.OWNER}/{updates.REPOSITORY}/releases/tag/v{version}",
        "body": "Notes",
        "assets": list(assets),
    }


class Round7ModelsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.models_dir = Path(self.temp.name, "models")
        self.models_dir.mkdir()
        self.events = []
        self.app = FastAPI()
        self.engine = SimpleNamespace(
            lock=threading.Lock(),
            core=SimpleNamespace(release_resources=lambda: None),
        )
        self.ctx = SimpleNamespace(
            app=self.app,
            engine=self.engine,
            on_start=[],
            on_stop=[],
            publish=self.events.append,
        )
        models.add_routes(self.ctx)
        self.manager = self.app.state.models
        self.manager.models_dir = self.models_dir
        self.manager.start()
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.manager.close()
        self.temp.cleanup()

    def _wait_for(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition not reached in time")

    def test_empty_exception_message_does_not_kill_download_worker(self):
        calls = []

        def fake_fetch(*files, folder):
            calls.append(files)
            if "GFPGANv1.4.onnx" in files:
                raise RuntimeError("")
            for name in files:
                target = Path(folder, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"ok")

        with mock.patch.object(model_files, "fetch", side_effect=fake_fetch):
            self.client.post("/api/models/enhancers/gfpgan/download")
            self._wait_for(lambda: self.manager.errors.get(("enhancers", "gfpgan")) is not None)
            self.assertTrue(self.manager.thread.is_alive())
            self.client.post("/api/models/enhancers/gpen/download")
            self._wait_for(lambda: (self.models_dir / "GPEN-BFR-512.onnx").is_file())

    def test_clip_delete_blocked_when_vit_weight_is_actively_downloading(self):
        cache = Path(self.temp.name, "clip-cache")
        cache.mkdir()
        (self.models_dir / "CLIP").mkdir()
        (self.models_dir / "CLIP" / "rd64-uni-refined.pth").write_bytes(b"mask")
        vit = cache / "ViT-B-16.pt"
        vit.write_bytes(b"vit")
        with mock.patch.dict(os.environ, {"RECAST_CLIP_CACHE_DIR": str(cache)}), \
                mock.patch.object(downloads, "active_downloads", return_value={str(vit)}):
            response = self.client.delete("/api/models/masks/clip")
        self.assertEqual(response.status_code, 409)
        self.assertTrue((self.models_dir / "CLIP" / "rd64-uni-refined.pth").is_file())

    def test_relocated_fast_cache_clean_removes_local_stale_and_protects_relocated_active_part(self):
        local_fast = self.models_dir / "fast"
        local_fast.mkdir()
        relocated = Path(self.temp.name, "relocated_fast")
        relocated.mkdir()
        stale_local = local_fast / "GPEN-BFR-256.v1-1-1.onnx"
        stale_local.write_bytes(b"local stale")
        colliding_relocated = relocated / "GPEN-BFR-256.v1-1-1.onnx"
        colliding_relocated.write_bytes(b"relocated stale")
        active_part_target = relocated / "GPEN-BFR-256.v2-1-1.onnx"
        active_part = relocated / "GPEN-BFR-256.v2-1-1.onnx.part"
        active_part.write_bytes(b"in progress")

        with mock.patch.object(self.manager, "_fast_models_dir", return_value=relocated), \
                mock.patch.object(downloads, "active_downloads", return_value={str(active_part_target)}):
            info = self.client.get("/api/models").json()
            self.assertEqual(info["leftovers"]["count"], 2)
            cleaned = self.client.post("/api/models/clean").json()
            self.assertEqual(cleaned["leftovers"]["count"], 0)
            self.assertFalse(stale_local.exists())
            self.assertFalse(colliding_relocated.exists())
            self.assertTrue(active_part.is_file())

    def test_delete_permission_error_returns_409_not_500(self):
        target = self.models_dir / "GFPGANv1.4.onnx"
        target.write_bytes(b"model")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("in use")):
            response = self.client.delete("/api/models/enhancers/gfpgan")
        self.assertEqual(response.status_code, 409)
        self.assertTrue(target.is_file())

    def test_cancel_clip_between_fetches_skips_vit_download(self):
        cache = Path(self.temp.name, "clip-cache")
        fetched = []

        def fake_fetch(*files, folder):
            fetched.extend(files)
            if "CLIP/rd64-uni-refined.pth" in files:
                self.manager.cancel(("masks", "clip"))

        with mock.patch.dict(os.environ, {"RECAST_CLIP_CACHE_DIR": str(cache)}), \
                mock.patch.object(model_files, "fetch", side_effect=fake_fetch):
            self.client.post("/api/models/masks/clip/download")
            self._wait_for(lambda: self.manager.active_key is None and ("masks", "clip") not in self.manager.downloads)
        self.assertEqual(fetched, ["CLIP/rd64-uni-refined.pth"])

    def test_download_event_ignores_resolve_oserror(self):
        with mock.patch.object(Path, "resolve", side_effect=OSError("drive removed")):
            self.manager._download_event(str(self.models_dir / "GFPGANv1.4.onnx.part"), 1, 10, "running")


    def test_clean_acquires_manager_lock_around_disk_snapshot(self):
        locked_during_disk = []
        original_disk = self.manager._disk

        def spy_disk(*args, **kwargs):
            # Confirm another thread cannot acquire self.lock while _disk runs from clean()
            def probe():
                got = self.manager.lock.acquire(blocking=False)
                if got:
                    self.manager.lock.release()
                locked_during_disk.append(not got)

            t = threading.Thread(target=probe)
            t.start()
            t.join(2)
            return original_disk(*args, **kwargs)

        with mock.patch.object(self.manager, "_disk", side_effect=spy_disk):
            self.client.post("/api/models/clean")
        self.assertTrue(locked_during_disk)
        self.assertTrue(all(locked_during_disk), locked_during_disk)


class Round7UpdatesTests(unittest.TestCase):
    def test_oversized_download_closes_handle_before_unlink_and_reports_size_error(self):
        class OversizedResponse:
            status = 200
            headers = {}

            def __init__(self):
                self._sent = False

            def read(self, _n):
                if self._sent:
                    return b""
                self._sent = True
                return b"X" * 100

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        opened = 0

        class FakeOpener:
            def open(self, _req, timeout=60):
                nonlocal opened
                opened += 1
                return OversizedResponse()

        item = _asset("Recast-Online-Setup-v1.1.exe", 1, b"X" * 10)
        item["sha256"] = item["digest"].removeprefix("sha256:")
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(updates.urllib.request, "build_opener", return_value=FakeOpener()):
            dest = Path(folder, item["name"])
            with self.assertRaisesRegex(updates.UpdateError, "exceeded"):
                updates.GitHubReleaseClient().download_asset(item, dest, lambda *_: None)
            self.assertEqual(opened, 1)
            self.assertFalse(Path(folder, item["name"] + ".part").exists())

    def test_latest_release_wraps_http_exception_as_update_error(self):
        class DroppingOpener:
            def open(self, _req, timeout=25):
                raise http.client.BadStatusLine("garbage")

        client = updates.GitHubReleaseClient()
        with mock.patch.object(client, "_json_opener", return_value=DroppingOpener()):
            with self.assertRaises(updates.UpdateError):
                client.latest_release()

    def test_checked_asset_rejects_non_dict_and_bool_fields(self):
        with self.assertRaises(updates.UpdateError):
            updates.select_update(_release(assets=["not-a-dict"]), "0.4.4")

        bad_id = _asset("Recast-Online-Setup-v1.1.exe", 1)
        bad_id["id"] = True
        bad_id["url"] = f"{updates.API_ROOT}/releases/assets/True"
        with self.assertRaises(updates.UpdateError):
            updates._checked_asset(bad_id)

        bad_size = _asset("Recast-Online-Setup-v1.1.exe", 1)
        bad_size["size"] = True
        with self.assertRaises(updates.UpdateError):
            updates._checked_asset(bad_size)

        portable_bool = _asset("Recast-Portable-v1.1-win64.7z.001", 1)
        portable_bool["size"] = True
        self.assertIsNone(updates._portable_size(_release("1.1", assets=[portable_bool]), "1.1"))

    def test_download_asset_rejects_unexpected_206_and_invalid_content_range(self):
        class RangeResponse:
            def __init__(self, status, headers, body=b"abc"):
                self.status = status
                self.headers = headers
                self._body = body
                self._done = False

            def read(self, _n):
                if self._done:
                    return b""
                self._done = True
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        item = _asset("Recast-Online-Setup-v1.1.exe", 1, b"abcdef")
        item["sha256"] = item["digest"].removeprefix("sha256:")

        # offset == 0 with HTTP 206 must fail without accepting partial response
        class Opener206:
            def open(self, _req, timeout=60):
                return RangeResponse(206, {"Content-Range": "bytes 0-5/6"}, b"abcdef")

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(updates.urllib.request, "build_opener", return_value=Opener206()):
            with self.assertRaisesRegex(updates.UpdateError, "HTTP 206"):
                updates.GitHubReleaseClient().download_asset(item, Path(folder, item["name"]), lambda *_: None)

        # offset > 0 with inverted Content-Range end < start must drop .part and restart cleanly
        ranges_seen = []

        class OpenerBadRange:
            def open(self, req, timeout=60):
                ranges_seen.append(req.get_header("Range"))
                if req.get_header("Range"):
                    return RangeResponse(206, {"Content-Range": "bytes 3-1/6"}, b"def")
                return RangeResponse(200, {}, b"abcdef")

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(updates.urllib.request, "build_opener", return_value=OpenerBadRange()):
            dest = Path(folder, item["name"])
            partial = dest.with_suffix(dest.suffix + ".part")
            partial.write_bytes(b"abc")
            updates.GitHubReleaseClient().download_asset(item, dest, lambda *_: None)
            self.assertEqual(ranges_seen, ["bytes=3-", None])
            self.assertFalse(partial.exists())
            self.assertEqual(dest.read_bytes(), b"abcdef")

    def test_download_asset_resets_part_when_offset_equals_size(self):
        ranges = []

        class OkResponse:
            status = 200
            headers = {}

            def __init__(self, body):
                self._body = body
                self._sent = False

            def read(self, _n):
                if self._sent:
                    return b""
                self._sent = True
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        body = b"complete"
        item = _asset("Recast-Online-Setup-v1.1.exe", 1, body)
        item["sha256"] = item["digest"].removeprefix("sha256:")

        class RecordingOpener:
            def open(self, req, timeout=60):
                ranges.append(req.get_header("Range"))
                return OkResponse(body)

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(updates.urllib.request, "build_opener", return_value=RecordingOpener()):
            dest = Path(folder, item["name"])
            dest.with_suffix(dest.suffix + ".part").write_bytes(b"X" * len(body))
            updates.GitHubReleaseClient().download_asset(item, dest, lambda *_: None)
            self.assertEqual(ranges, [None])
            self.assertEqual(dest.read_bytes(), body)

    def test_start_download_wraps_mkdir_oserror_as_update_error(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"RECAST_STANDALONE": "1", "RECAST_PORTABLE": "0"}):
            blocker = Path(folder, "updates")
            blocker.write_text("not a dir", encoding="utf-8")
            manager = updates.UpdateManager(Path(folder), "0.4.4", signature_verifier=lambda _p: {"status": "unsigned"})
            manager.update = updates.select_update(_release(assets=[_asset("Recast-Online-Setup-v0.4.5.exe", 1)]), "0.4.4")
            with self.assertRaises(updates.UpdateError):
                manager.start_download()

    def test_version_and_asset_reject_unicode_digits_and_non_patch_base_version(self):
        with self.assertRaises(updates.UpdateError):
            updates.parse_version("\u0661.\u0662")
        bad_full = _asset("Recast-Setup-v0.4.5-from-v0.4.3.exe", 1)
        bad_part = _asset("Recast-Setup-v0.4.5-from-v0.4.3-1.bin", 2)
        with self.assertRaises(updates.UpdateError):
            updates.select_update(_release(assets=[bad_full, bad_part]), "0.4.4")


class Round7TerminalTests(unittest.TestCase):
    def test_download_speed_never_negative_and_waiting_frames_clamped(self):
        terminal = Terminal.__new__(Terminal)
        terminal.downloads = {}
        terminal.notes = SimpleNamespace(add=lambda *_: None)
        terminal.bell = threading.Event()
        with mock.patch("server.terminal.time.time", side_effect=[100.0, 102.0, 101.0]):
            terminal._download("model.onnx", 1000, 2000, "running")
            terminal._download("model.onnx", 100, 2000, "running")
            self.assertGreaterEqual(terminal.downloads["model.onnx"]["speed"], 0)
            terminal._download("model.onnx", 200, 2000, "running")
            self.assertGreaterEqual(terminal.downloads["model.onnx"]["speed"], 0)

    def test_add_jobs_uses_jobs_lock_when_iterating_waiting(self):
        class LockedDeque(deque):
            def __init__(self, lock, items):
                super().__init__(items)
                self.lock = lock

            def __iter__(self):
                if not self.lock.locked():
                    raise RuntimeError("deque iterated without lock")
                return super().__iter__()

        lock = threading.Lock()
        running = SimpleNamespace(
            id="r1", state="running", kind="swap", created=1.0, finished=0.0,
            total=100, done=50, items=[(SimpleNamespace(name="a.mp4", width=10, height=10), 0, 1, ())],
            options=SimpleNamespace(swapper="hyperswap_zero", enhancer="gpen_zero", mask="xseg_zero"),
            stages=None, info=lambda _=False: {
                "state": "running", "done": 50, "total": 100, "message": "ok",
                "fps": 10.0, "elapsed": 5.0, "seconds_left": 5.0, "kept": 0,
            },
        )
        queued = SimpleNamespace(
            id="q1", state="queued", kind="swap", created=2.0, finished=0.0,
            total=10, done=20, items=[(SimpleNamespace(name="b.mp4"), 0, 1, ())],
            info=lambda _=False: {
                "state": "queued", "done": 20, "total": 10, "message": "waiting",
                "fps": 0.0, "elapsed": 0.0, "seconds_left": None, "kept": 0,
            },
        )
        # Note: use a non-reentrant Lock to verify lock acquisition strictly.
        jobs = SimpleNamespace(lock=lock, jobs={"r1": running, "q1": queued},
                               waiting=LockedDeque(lock, [queued]), paused=False)
        terminal = Terminal.__new__(Terminal)
        terminal.ctx = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(editor=None)))
        terminal.watch = None
        terminal.started = 0.0
        terminal.console = SimpleNamespace(live=True, above=lambda *_: None)
        snap = {"job": None, "queue": [], "queue_left": None}
        terminal._add_jobs(snap, jobs)
        self.assertIsNone(snap["queue_left"])

    def test_tail_lines_zero_and_negative_return_empty_list(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "logs").mkdir()
            (root / "logs" / "setup.log").write_text("one\ntwo\nthree\n", encoding="utf-8")
            self.assertEqual(terminal_logs.tail_lines(root, "setup.log", 0), [])
            self.assertEqual(terminal_logs.tail_lines(root, "setup.log", -2), [])

    def test_strip_esc_and_redact_remove_control_chars_and_block_bs_obfuscation(self):
        self.assertEqual(terminal_logs.redact("hello\x07\x08\x00\x1f\x7fworld"), "helloworld")
        obfuscated = terminal_logs.redact("Auth\x08orization: custom SECRET")
        self.assertNotIn("SECRET", obfuscated)
        self.assertIn("[redacted]", obfuscated)
        token_bs = terminal_logs.redact("token\x08=SECRET")
        self.assertNotIn("SECRET", token_bs)
        self.assertIn("[redacted]", token_bs)


if __name__ == "__main__":
    unittest.main()
