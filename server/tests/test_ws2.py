"""Regression coverage for Phase B WS-2 security and concurrency fixes."""
import asyncio
import io
import json
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from server import app as app_module, backup, editor, hdr, media, remote, setup, unfinished
from server.app import Hub, allowed
from server.engine import Engine
from server.settings import AppSettings, Store
from server.tests.test_api import ApiCase


class BoundaryTests(unittest.TestCase):
    def test_origin_must_match_local_host_exactly_and_be_http(self):
        self.assertTrue(allowed({"host": "127.0.0.1:8600", "origin": "http://127.0.0.1:8600"}))
        for origin in (
            "https://127.0.0.1:8600", "http://127.0.0.1:8601", "http://evil.localhost:8600",
            "http://user@127.0.0.1:8600", "http://127.0.0.1:8600/path", "http://[::1",
        ):
            try:
                result = allowed({"host": "127.0.0.1:8600", "origin": origin})
            except ValueError:
                result = True
            self.assertFalse(result, origin)
        self.assertFalse(allowed({"host": "evil.localhost:8600"}))


class HubDeliveryTests(unittest.TestCase):
    def test_full_client_queue_keeps_terminal_job_updates(self):
        hub, client = Hub(), asyncio.Queue()
        hub.clients.add(client)
        queued = []
        for index in range(hub.LIMIT):
            event = {"type": "job", "job": {"id": str(index), "state": "running"}}
            queued.append(event)
            client.put_nowait(event)

        terminal = {"type": "job", "job": {"id": "finished", "state": "error"}}
        hub._send(terminal)
        self.assertEqual(client.qsize(), hub.LIMIT)
        self.assertIn(terminal, client._queue)
        self.assertNotIn(queued[0], client._queue)

        hub._send({"type": "job", "job": {"id": "later", "state": "running"}})
        self.assertEqual(client.qsize(), hub.LIMIT)
        self.assertIn(terminal, client._queue)

    def test_full_client_queue_keeps_queue_pause_snapshot(self):
        hub, client = Hub(), asyncio.Queue()
        hub.clients.add(client)
        queued = []
        for index in range(hub.LIMIT):
            event = {"type": "job", "job": {"id": str(index), "state": "running"}}
            queued.append(event)
            client.put_nowait(event)

        paused = {"type": "queue", "queue": {"paused": True, "order": ["queued"]}}
        hub._send(paused)

        self.assertEqual(client.qsize(), hub.LIMIT)
        self.assertIn(paused, client._queue)
        self.assertNotIn(queued[0], client._queue)

    def test_phone_path_allows_percent_but_rejects_encoded_traversal_and_nul(self):
        self.assertEqual(remote._safe_path({"path": "/api/results/50%.mp4", "raw_path": b"/api/results/50%25.mp4"}),
                         "/api/results/50%.mp4")
        for raw, path in (
            (b"/api/results/%2fsecret.mp4", "/api/results//secret.mp4"),
            (b"/api/results/%5csecret.mp4", "/api/results/\\secret.mp4"),
            (b"/api/results/%2e%2e.mp4", "/api/results/..mp4"),
            (b"/api/results/%00.mp4", "/api/results/\x00.mp4"),
            (b"/api/results/../secret.mp4", "/api/results/../secret.mp4"),
        ):
            self.assertIsNone(remote._safe_path({"path": path, "raw_path": raw}), raw)

    def test_page_csp_rejects_non_host_header_characters(self):
        self.assertIn("wss://127.0.0.1:8600", remote._page_csp("127.0.0.1:8600"))
        self.assertIn("connect-src 'self' 'none'", remote._page_csp("127.0.0.1:8600; script-src *"))

    def test_output_folder_rejects_unc_and_data_internals_but_allows_output(self):
        for path in (r"\\server\share", "//server/share", r"\/server\share", r"/\server\share", r"\\?\UNC\server\share"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                AppSettings(output_dir=path)
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            for path in (data / "uploads", data / "jobs", data / "projects", data / "facesets"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    AppSettings.model_validate({"output_dir": str(path)}, context={"data": data})
            self.assertEqual(AppSettings.model_validate({"output_dir": str(data / "output")},
                                                         context={"data": data}).output_dir,
                             str(data / "output"))

    def test_backup_rejects_internal_and_unc_output_before_directory_check(self):
        with tempfile.TemporaryDirectory() as folder:
            data, archive = Path(folder, "data"), Path(folder, "archive")
            (data / "uploads").mkdir(parents=True)
            archive.mkdir()
            settings = archive / "settings.json"
            settings.write_text(json.dumps({"output_dir": str(data / "uploads")}), "utf-8")
            context = SimpleNamespace(data=data, saved=Store(data))
            self.assertTrue(backup._settings_info(context, archive)["damaged"])
            settings.write_text(json.dumps({"output_dir": r"\\server\share"}), "utf-8")
            self.assertTrue(backup._settings_info(context, archive)["damaged"])

    def test_clean_name_drops_unsafe_extensions_and_trailing_dot_space(self):
        self.assertEqual(media.clean_name("movie.mp4:payload")[1], "")
        self.assertEqual(media.clean_name("movie.mp4. ")[1], "")
        self.assertEqual(media.clean_name("movie.MP4"), ("movie", ".mp4"))
        stem, ext = media.clean_name("clip.abcdefghijklmnop")
        self.assertEqual(ext, "")
        self.assertEqual(stem, "clip")
        truncated, _ = media.clean_name("x" * 119 + " y.mp4")
        self.assertFalse(truncated.endswith((" ", ".")))

    def test_tilde_equals_requirement_checks_its_upper_bound(self):
        self.assertTrue(setup._requirement_satisfied("1.4.9", "~=1.4.5"))
        self.assertFalse(setup._requirement_satisfied("1.5.0", "~=1.4.5"))
        self.assertTrue(setup._requirement_satisfied("1.9.0", "~=1.4"))
        self.assertFalse(setup._requirement_satisfied("2.0.0", "~=1.4"))

    def test_ffprobe_and_ffmpeg_inputs_are_protocol_and_format_limited(self):
        completed = SimpleNamespace(stdout=b"{}", returncode=1)
        with patch.object(editor.subprocess, "run", return_value=completed) as run:
            editor.probe("clip.mp4")
            probe_args = run.call_args.args[0]
        with patch.object(hdr.shutil, "which", return_value="ffprobe"), \
                patch.object(hdr.subprocess, "run", return_value=SimpleNamespace(stdout=b"{}")) as run:
            hdr._probe(Path("clip.mp4"))
            hdr_args = run.call_args.args[0]
        for args in (probe_args, hdr_args):
            self.assertIn("-protocol_whitelist", args)
            self.assertIn("file,pipe", args)
            self.assertIn("-format_whitelist", args)
            self.assertLess(args.index("-format_whitelist"), args.index("clip.mp4"))
        args = hdr._command(Path("clip.mp4"), Path("out.mp4"), "null", 0, "copy")
        self.assertIn("-protocol_whitelist", args)
        self.assertIn("-format_whitelist", args)
        self.assertLess(args.index("-protocol_whitelist"), args.index("-i"))
        formats = args[args.index("-format_whitelist") + 1].split(",")
        self.assertFalse({"hls", "concat", "subfile"} & set(formats))
        decode = media._decode_near_keyframe_ffmpeg
        with patch.object(media.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout=b"")) as run:
            decode("clip.mp4", 0.0, 2, 2)
            args = run.call_args.args[0]
        self.assertIn("-protocol_whitelist", args)
        self.assertIn("-format_whitelist", args)
        self.assertLess(args.index("-format_whitelist"), args.index("-i"))

    def test_editor_video_input_is_hardened_while_internal_concat_stays_explicit(self):
        instance = object.__new__(editor.Editor)
        captured = []
        instance._ffmpeg = lambda job, args, *rest: captured.append(args)
        target = SimpleNamespace(path=Path("clip.mp4"), fps=25, width=64, height=48)
        job = SimpleNamespace(edit=SimpleNamespace(format="mp4", quality="high"))
        with patch.object(editor, "probe", return_value={"delay": 0.0, "matrix": "bt709"}), \
                patch.object(editor, "real_times", return_value=None):
            instance._video(job, SimpleNamespace(start=0, end=1), target, Path("out.mp4"), "null", 25, 1, None)
        self.assertIn("-protocol_whitelist", captured[0])
        self.assertIn("-format_whitelist", captured[0])

    def test_finalize_splice_and_roop_ffprobe_calls_restrict_demuxers(self):
        from server import finalize, splice
        from roop import frame_times, util_ffmpeg
        with patch.object(finalize.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="{}", stderr="")) as run:
            finalize._probe("clip.mp4")
            self.assertIn("-format_whitelist", run.call_args.args[0])
            finalize._tail_decode("clip.mp4")
            self.assertIn("-format_whitelist", run.call_args.args[0])
        with patch.object(splice.subprocess, "run", return_value=SimpleNamespace(stdout=b'{"streams":[{}]}')) as run:
            splice._details("clip.mp4")
            self.assertIn("-format_whitelist", run.call_args.args[0])
        with patch.object(frame_times.subprocess, "run", return_value=SimpleNamespace(stdout=b"")) as run:
            frame_times._ffprobe("clip.mp4", "-show_entries", "packet=pts_time")
            self.assertIn("-format_whitelist", run.call_args.args[0])
        with patch.object(util_ffmpeg.subprocess, "run", return_value=SimpleNamespace(stdout=b"")) as run:
            util_ffmpeg._probe("clip.mp4", "format=start_time")
            self.assertIn("-format_whitelist", run.call_args.args[0])

    def test_preview_detector_runtime_error_maps_to_engine_error(self):
        from server.engine import EngineError
        from server.options import SwapOptions
        engine = Engine()
        engine._apply = lambda *args: None
        engine.core = SimpleNamespace(
            get_processing_plugins=lambda *args: [],
            live_swap=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("[ProcessMgr] Face detection failed; aborted")),
        )
        with self.assertLogs("server.engine", level="ERROR") as log:
            with self.assertRaises(EngineError) as caught:
                engine._preview_unlocked(None, SwapOptions(), [], [])
        self.assertEqual(str(caught.exception), "Face detection failed. Try again.")
        self.assertIn("Face detection failed", "\n".join(log.output))

    def test_runtime_messages_do_not_expose_tracebacks_or_developer_instructions(self):
        engine = Engine()
        with self.assertLogs("server.engine", level="ERROR") as log, \
                patch.object(engine, "_start", side_effect=RuntimeError("private stack detail")):
            with self.assertRaises(RuntimeError):
                engine.start()
        self.assertNotIn("private stack detail", engine.message)
        self.assertIn("private stack detail", "\n".join(log.output))
        engine.faces = SimpleNamespace(get_all_faces_any_orientation=lambda frame: None)
        with self.assertRaisesRegex(Exception, "Face detection failed") as caught:
            engine.detect(None)
        self.assertNotIn("server log", str(caught.exception).lower())
        from server import plain
        self.assertIn("frame", plain.GPU_FRAME.lower())
        self.assertNotIn("picture", plain.GPU_FRAME.lower())

    def test_setup_and_faster_children_hide_console_windows(self):
        with tempfile.TemporaryDirectory() as folder:
            process = SimpleNamespace(stdout=io.StringIO("done\n"), wait=lambda: 0)
            with patch.object(setup.subprocess, "Popen", return_value=process) as popen:
                setup._execute(["command"], Path(folder))
            self.assertEqual(popen.call_args.kwargs["creationflags"], 0x08000000)
            from server.faster import Faster
            child = SimpleNamespace(poll=lambda: None)
            with patch("server.faster.subprocess.Popen", return_value=child) as popen:
                Faster(Path(folder)).install()
            self.assertEqual(popen.call_args.kwargs["creationflags"], 0x08000000)


class ApiRegressionTests(ApiCase):
    def wav(self):
        file = io.BytesIO()
        with wave.open(file, "wb") as sound:
            sound.setnchannels(1)
            sound.setsampwidth(2)
            sound.setframerate(8000)
            sound.writeframes(b"\0\0" * 800)
        return file.getvalue()

    def test_sound_upload_extension_count_size_and_download_headers(self):
        with patch.object(app_module, "probe", return_value={"audio": True, "duration": 0.1}):
            blocked = self.client.post("/api/editor/sounds", files=[("files", ("payload.svg", b"<svg>", "image/svg+xml"))])
            self.assertEqual(blocked.status_code, 415, blocked.text)
            with patch.object(app_module, "MAX_EDITOR_SOUNDS", 1):
                too_many = self.client.post("/api/editor/sounds", files=[
                    ("files", ("a.wav", self.wav())), ("files", ("b.wav", self.wav()))])
                self.assertEqual(too_many.status_code, 413, too_many.text)
            with patch.object(app_module, "MAX_SOUND_BYTES", 100), patch.object(app_module, "MAX_SOUNDS_BYTES", 3000):
                too_large_file = self.client.post("/api/editor/sounds", files=[("files", ("a.wav", self.wav()))])
                self.assertEqual(too_large_file.status_code, 413, too_large_file.text)
            with patch.object(app_module, "MAX_SOUND_BYTES", 3000), patch.object(app_module, "MAX_SOUNDS_BYTES", 2500):
                too_large_total = self.client.post("/api/editor/sounds", files=[
                    ("files", ("a.wav", self.wav())), ("files", ("b.wav", self.wav()))])
                self.assertEqual(too_large_total.status_code, 413, too_large_total.text)
            with patch.object(app_module, "MAX_SOUND_BYTES", 3000), patch.object(app_module, "MAX_SOUNDS_BYTES", 3000):
                added = self.client.post("/api/editor/sounds", files=[("files", ("track.wav", self.wav()))])
        self.assertEqual(added.status_code, 201, added.text)
        response = self.client.get(f"/api/editor/sounds/{added.json()[0]['id']}/file")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(response.headers["content-security-policy"], "sandbox")

    def test_sound_upload_stages_atomically_on_partial_failure(self):
        uploads = Path(self.dir.name, "uploads")
        before = set(uploads.iterdir()) if uploads.is_dir() else set()
        with patch.object(app_module, "probe", return_value={"audio": True, "duration": 0.1}):
            response = self.client.post("/api/editor/sounds", files=[
                ("files", ("good.wav", self.wav())),
                ("files", ("bad.svg", b"<svg>", "image/svg+xml")),
            ])
        self.assertEqual(response.status_code, 415)
        after = set(uploads.iterdir()) if uploads.is_dir() else set()
        self.assertEqual(after, before)

    def test_target_file_range_416_releases_target_hold(self):
        target = self.upload("targets").json()[0]
        response = self.client.get(f"/api/targets/{target['id']}/file", headers={"Range": "bytes=999999999-"})
        self.assertEqual(response.status_code, 416)
        self.assertEqual(self.client.delete(f"/api/targets/{target['id']}").status_code, 204)

    def test_result_suffix_is_limited_and_api_files_are_nosniff(self):
        target = self.upload("targets").json()[0]
        response = self.client.get(f"/api/targets/{target['id']}/file")
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
        output = Path(self.dir.name, "output")
        fake = "sample recast 20260101-010101.svg"
        (output / fake).write_text("<script>alert(1)</script>", "utf-8")
        self.assertEqual(self.client.get("/api/results/" + fake).status_code, 404)
        self.assertNotIn(fake, [item["name"] for item in self.client.get("/api/results").json()])

    def test_malformed_origin_is_forbidden_in_http_and_websocket(self):
        response = self.client.get("/api/status", headers={"Origin": "http://[::1"})
        self.assertEqual(response.status_code, 403)
        with self.assertRaises(Exception):
            with self.client.websocket_connect("/api/events", headers={"Origin": "http://[::1"}):
                pass

    def test_faster_install_is_refused_while_engine_is_starting(self):
        self.engine.state = "starting"
        with patch("server.faster.Faster._start") as start:
            response = self.client.post("/api/faster/install")
        self.assertEqual(response.status_code, 409)
        start.assert_not_called()

    def test_job_queue_uses_reads_job_map_under_its_lock(self):
        queue = self.client.app.state.jobs
        lock = queue.lock
        target = SimpleNamespace(id="target")

        class LockedValues(dict):
            def values(self):
                if not lock._is_owned():
                    raise AssertionError("jobs were read without the queue lock")
                return super().values()

        queue.jobs = LockedValues({"job": SimpleNamespace(state="queued", items=[(target, 0, 1, [])])})
        self.assertTrue(queue.uses(target))

    def test_frame_read_holds_target_lifetime_against_delete(self):
        target_id = self.upload("targets").json()[0]["id"]
        target = self.client.app.state.context.targets[target_id]
        original = target.frame
        entered, release = threading.Event(), threading.Event()

        def slow_frame(index):
            entered.set()
            release.wait(3)
            return original(index)

        target.frame = slow_frame
        answer = []

        def read_frame():
            try:
                answer.append(self.client.get(f"/api/targets/{target_id}/frames/0"))
            except Exception as exc:
                answer.append(exc)

        reader = threading.Thread(target=read_frame)
        reader.start()
        self.assertTrue(entered.wait(3))
        try:
            self.assertEqual(self.client.delete(f"/api/targets/{target_id}").status_code, 409)
        finally:
            release.set()
            reader.join(5)
        self.assertEqual(answer[0].status_code, 200)
        self.assertEqual(self.client.delete(f"/api/targets/{target_id}").status_code, 204)

    def test_preview_holds_target_lifetime_while_running(self):
        source, target_id = self.ready()
        target = self.client.app.state.context.targets[target_id]
        original = target.frame
        entered, release = threading.Event(), threading.Event()

        def slow_frame(index):
            entered.set()
            release.wait(3)
            return original(index)

        target.frame = slow_frame
        answer = []

        def preview():
            answer.append(self.client.post("/api/preview", json={"source_ids": [source], "target_id": target_id}))

        worker = threading.Thread(target=preview)
        worker.start()
        self.assertTrue(entered.wait(3))
        try:
            self.assertEqual(self.client.delete(f"/api/targets/{target_id}").status_code, 409)
        finally:
            release.set()
            worker.join(5)
        self.assertEqual(answer[0].status_code, 200, answer[0].text)
        self.assertEqual(self.client.delete(f"/api/targets/{target_id}").status_code, 204)

    def test_settings_validator_blocks_internal_data_paths_when_store_changes(self):
        data = Path(self.dir.name)
        for name in ("uploads", "jobs", "projects", "facesets"):
            (data / name).mkdir(exist_ok=True)
            with self.assertRaises(ValueError):
                self.client.app.state.context.saved.change({"output_dir": str(data / name)})
        self.assertEqual(self.client.app.state.context.saved.change({"output_dir": str(data / "output")}).output_dir,
                         str(data / "output"))

    def test_project_session_cleanup_closes_target_before_removing_upload(self):
        upload = Path(self.dir.name, "uploads", "target")
        upload.mkdir(parents=True)
        image = upload / "target.png"
        image.write_bytes(b"not decoded by project cleanup")
        target = media.Target("target", "target.png", image, "image", 10, 10, 1, 25)
        context = self.client.app.state.context
        context.targets[target.id] = target
        response = self.client.post("/api/projects/new")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(target._closed)
        self.assertFalse(upload.exists())


class UnfinishedPathTests(unittest.TestCase):
    def test_result_lookup_ignores_splice_json_sidecar(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_path = root / "inputs" / "clip.mp4"
            input_path.parent.mkdir()
            input_path.write_bytes(b"source")
            video = root / "clip.mp4"
            report = root / "clip.mp4.splice.json"
            report.write_text('{"mode":"copy"}', "utf-8")
            video.write_bytes(b"render")
            target = SimpleNamespace(path=input_path, kind="video")
            self.assertEqual(unfinished.result_of(target, root), video)

            video.unlink()
            self.assertIsNone(unfinished.result_of(target, root))

    def test_restored_job_filename_cannot_escape_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            job = work / ("a" * 32)
            inputs = job / "inputs"
            inputs.mkdir(parents=True)
            (job / "escape.mp4").write_bytes(b"not a job input")
            info = {
                "id": "a" * 32, "created": time.time(), "batch": "", "kind": "swap", "message": "Stopped",
                "options": {},
                "items": [{"file": "../escape.mp4", "id": "b" * 32, "name": "escape.mp4", "kind": "image",
                           "width": 10, "height": 10, "frames": 1, "fps": 25, "has_audio": False,
                           "hdr": False, "start": 0, "end": 1}],
            }
            from server.options import SwapOptions
            info["options"] = SwapOptions().model_dump(mode="json")
            (job / unfinished.JOB_FILE).write_text(json.dumps(info), "utf-8")
            with self.assertRaises(ValueError):
                unfinished._restore(job)

    def test_restored_job_id_must_match_hex_folder_name(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            job = work / ("a" * 32)
            inputs = job / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "clip.png").write_bytes(b"png")
            from server.options import SwapOptions
            info = {
                "id": "b" * 32, "created": time.time(), "batch": "", "kind": "swap", "message": "Stopped",
                "options": SwapOptions().model_dump(mode="json"),
                "items": [{"file": "clip.png", "id": "c" * 32, "name": "clip.png", "kind": "image",
                           "width": 10, "height": 10, "frames": 1, "fps": 25, "has_audio": False,
                           "hdr": False, "start": 0, "end": 1}],
            }
            (job / unfinished.JOB_FILE).write_text(json.dumps(info), "utf-8")
            with self.assertRaises(ValueError):
                unfinished._restore(job)

