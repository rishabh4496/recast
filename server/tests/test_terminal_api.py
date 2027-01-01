import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from server import ROOT, repair, screen
from server.remote import phone_route_allowed
from server.terminal import Terminal
from server.terminal_api import events, frame
from server.terminal_logs import History, LOG_FILES, redact, tail_lines
from server.tests.test_api import ApiCase


def payload(event):
    return json.loads(event.decode().split("\ndata: ", 1)[1])


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def test_tail_redacts_before_control_boundaries(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "logs").mkdir()
            (root / "logs/setup.log").write_bytes(b"start\r\nAuthorization: Bearer \rSECRET\n"
                                                  b"Authorization: Bearer \vSECRET\r\n")
            lines = tail_lines(root, "setup.log", 3)
            self.assertEqual(lines[0], "start")
            self.assertEqual(len(lines), 3)
            self.assertNotIn("SECRET", str(lines))

    def test_signed_links_and_escaped_headers_are_scrubbed_without_hiding_status_codes(self):
        for line in ("?sig=SECRET", "&X-Amz-Signature=SECRET", "X-Amz-Credential=SECRET",
                     "api_key=SECRET", "client_secret: SECRET", "https://user:SECRET@example.org/file",
                     r'{\"authorization\":\"custom SECRET\"}', r'{\"token\":\"SECRET\"}',
                     "code=SECRET", "phone code: ABCD-2345", "ABCD2345"):
            with self.subTest(line=line):
                self.assertIn("[redacted]", redact(line))
                self.assertNotIn("SECRET", redact(line))
        for message in ("exit code: 1", "status code: 404", "STEP-2345"):
            self.assertEqual(redact(message), message)

    async def test_plain_console_same_dashboard_at_two_sizes_and_independent_backlogs(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"RECAST_TERMINAL": "plain"}):
            terminal = Terminal(Path(folder), "test")
            self.assertFalse(terminal.console.live)
            terminal.latest = screen._demo_snaps()["working"]
            launcher = SimpleNamespace(stopping=False)
            terminal.console.history.append("before")
            small = events(terminal, launcher, 72, 12)
            large = events(terminal, launcher, 150, 48)
            for reader, cols, rows in ((small, 72, 12), (large, 150, 48)):
                self.assertEqual(payload(await anext(reader))["lines"][0]["text"], "before")
                view = payload(await anext(reader))
                self.assertEqual((view["cols"], view["rows"]), (cols, rows))
                self.assertEqual(view["frame"], "\r\n".join(screen.compose(terminal.latest, cols, rows,
                                                                          terminal.theme, "true", False)))
            terminal.console.history.append("after", True)
            for reader in (large, small):
                added = payload(await anext(reader))["lines"]
                self.assertEqual([(row["text"], row["stream"]) for row in added], [("after", "err")])
            await large.aclose()
            launcher.stopping = True
            with self.assertRaises(StopAsyncIteration):
                await anext(small)

    def test_frame_scrubs_secrets_before_clipping(self):
        snap = screen._demo_snaps()["error"]
        snap["message"] = "Warning: ghp_secretvalue"
        data = payload(frame(snap, 88, 16, "nebula", False))
        self.assertNotIn("ghp_", data["frame"])
        self.assertIn("[redacted]", data["frame"])

    def test_history_is_bounded_for_a_stalled_reader(self):
        history = History()
        for i in range(3000):
            history.append(f"entry {i}")
        cursor, lines = history.since(0)
        self.assertEqual(len(lines), history.MAX_LINES)
        self.assertEqual(lines[-1]["text"], "entry 2999")
        self.assertEqual(history.since(cursor)[1], [])
        for _ in range(100):
            history.append("!" * 10000)
        self.assertLessEqual(sum(len(row["text"]) for row in history.since(0)[1]), history.MAX_CHARS)


class TerminalApiTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.client.app.state.models.models_dir = Path(self.dir.name, "models")

    def test_capture_across_threads_and_scrub_history_and_files(self):
        logger = logging.getLogger("uvicorn.error")
        handler = logging.StreamHandler(sys.stderr)
        logger.addHandler(handler)
        try:
            def emit():
                print("a worker printed")
                logger.error("Authorization: Bearer abcsecret")
                try:
                    raise ValueError("github_pat_abcdefgh")
                except ValueError:
                    traceback.print_exc()

            thread = threading.Thread(target=emit)
            thread.start()
            thread.join(3)
            self.assertFalse(thread.is_alive())
        finally:
            logger.removeHandler(handler)
        history = self.client.app.state.terminal.console.history.since(0)[1]
        self.assertIn(("out", "a worker printed"), [(item["stream"], item["text"]) for item in history])
        self.assertTrue(any(item["stream"] == "err" and "Traceback" in item["text"] for item in history))
        logs = Path(self.dir.name, "logs")
        for name in LOG_FILES[1:]:
            (logs / name).write_text("skip\n{'Authorization': 'custom abcsecret'}\n"
                                    "https://host/pair#code=ABCD2345\n__Host-recast=secretcookie\n"
                                    "ghp_abcdefgh\n", encoding="utf-8")
        (logs / "other.log").write_text("private", encoding="utf-8")
        files = self.client.get("/api/terminal/logs").json()["files"]
        self.assertEqual({row["name"] for row in files}, set(LOG_FILES))
        for name in LOG_FILES:
            response = self.client.get(f"/api/terminal/logs/{name}?tail=4")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("skip", response.json()["lines"])
            for secret in ("abcsecret", "github_pat_abcdefgh", "ABCD2345", "secretcookie", "ghp_abcdefgh"):
                self.assertNotIn(secret, response.text + str(history))
        self.assertEqual(self.client.get("/api/terminal/logs/other.log").status_code, 404)
        self.assertEqual(self.client.get("/api/terminal/logs/details.log?tail=-1").status_code, 422)

    def test_keys_and_download_listener(self):
        terminal = self.client.app.state.terminal
        self.assertIn(terminal._download, repair.downloads.download_listeners)
        path = str(Path(self.dir.name, "example.onnx"))
        repair.downloads._notify_download(path, 512, 1024, "running")
        try:
            for _ in range(100):
                if terminal.latest and terminal.latest["downloads"]:
                    break
                time.sleep(.01)
            rendered = payload(frame(terminal.latest, 130, 45, terminal.theme, False))["frame"]
            self.assertIn("example.onnx", rendered)
            self.assertIn("50%", rendered)
        finally:
            repair.downloads._notify_download(path, 1024, 1024, "done")
        self.assertFalse(terminal.downloads)
        terminal.ready("http://127.0.0.1:8600")

        def key(value):
            return self.client.post("/api/terminal/key", json={"key": value})

        self.assertEqual(key("x").status_code, 422)
        theme = terminal.theme
        self.assertTrue(key("t").json()["ok"])
        self.assertNotEqual(terminal.theme, theme)
        key("d")
        self.assertTrue(terminal.detailed)
        key("p")
        self.assertTrue(self.client.app.state.jobs.paused)
        with patch("webbrowser.open") as browser, patch("os.startfile", create=True) as folder:
            key("o")
            browser.assert_called_once_with(terminal.url)
            key("r")
            folder.assert_called_once_with(terminal.ctx.saved.output)
            for action in ("open_data", "open_results", "open_browser"):
                self.assertTrue(self.client.post(f"/api/launcher/{action}").json()["ok"])
            self.assertEqual(browser.call_count, 2)
            self.assertEqual([args.args[0] for args in folder.call_args_list[1:]],
                             [terminal.ctx.data, terminal.ctx.saved.output])
        running = SimpleNamespace(id="one", state="running")
        jobs = SimpleNamespace(jobs={"one": running}, cancel=Mock())
        with patch.object(terminal, "_jobs", return_value=jobs):
            self.assertIn("once more", key("s").json()["message"])
            running.id = "two"
            self.assertIn("once more", key("s").json()["message"])
            jobs.cancel.assert_not_called()
            self.assertEqual(key("s").json()["message"], "Stopping")
            jobs.cancel.assert_called_once_with(running)

    def test_launcher_guards(self):
        for verb, path in (("GET", "/api/terminal/stream"), ("GET", "/api/terminal/logs"),
                           ("POST", "/api/terminal/key"), ("POST", "/api/launcher/reset")):
            self.assertFalse(phone_route_allowed(verb, path))
        response = self.client.post("/api/terminal/key", json={"key": "p"}, headers={"Origin": "https://example.org"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/terminal/stream?cols=99999").status_code, 422)
        with patch.dict(os.environ, RECAST_STANDALONE="0"):
            menu = self.client.get("/api/launcher").json()
            self.assertFalse(menu["standalone"])
            self.assertEqual({a["id"] for a in menu["actions"] if not a["enabled"]}, {"reset", "restart"})
            for key in ("reset", "restart"):
                self.assertEqual(self.client.post(f"/api/launcher/{key}").status_code, 403)
            self.assertEqual(self.client.post("/api/launcher/update").status_code, 404)

    def test_reset_only_clears_caches_and_requests_restart(self):
        with patch.dict(os.environ, RECAST_STANDALONE="1"):
            root = Path(self.dir.name)
            for name in ("fast_models", "trt-cache", "output", "models", "projects", "facesets"):
                (root / name).mkdir(exist_ok=True)
                (root / name / "example").touch()
            with self.engine.lock:
                self.assertFalse(self.client.post("/api/launcher/reset").json()["ok"])
            self.assertTrue(self.client.post("/api/launcher/reset").json()["ok"])
            self.assertTrue(self.client.app.state.launcher.restarting)
            self.assertEqual(self.client.post("/api/models/clean").status_code, 409)
            for name in ("fast_models", "trt-cache"):
                self.assertFalse((root / name / "example").exists())
            for name in ("output", "models", "projects", "facesets"):
                self.assertTrue((root / name / "example").is_file())

    def test_repair_is_exclusive_and_returns_before_downloads_finish(self):
        started, finish = threading.Event(), threading.Event()
        def check(models, notice):
            started.set()
            finish.wait(10)
        with patch("server.launcher.repair", side_effect=check):
            try:
                self.assertTrue(self.client.post("/api/launcher/repair").json()["ok"])
                self.assertTrue(started.wait(1))
                self.assertFalse(self.client.post("/api/launcher/repair").json()["ok"])
                self.assertEqual(self.client.get("/api/status").json()["engine"]["state"], "starting")
                for path in ("jobs", "jobs/batch", "edits", "convert/jobs", "facesets/test/capture-angles",
                             "models/clean", "models/swappers/inswapper/download"):
                    with self.subTest(path=path):
                        self.assertEqual(self.client.post("/api/" + path).status_code, 409)
                self.assertEqual(self.client.delete("/api/models/swappers/inswapper").status_code, 409)
                self.assertTrue(self.client.post("/api/terminal/key", json={"key": "d"}).json()["ok"])
                self.assertEqual(self.client.post("/api/night/cancel").status_code, 200)
            finally:
                finish.set()
            for _ in range(100):
                if not self.client.app.state.models.repairing:
                    break
                time.sleep(.01)
            self.assertFalse(self.client.app.state.models.repairing)
            self.assertEqual(self.engine.state, "ready")

    def test_writes_are_refused_while_reset_clears_caches_and_released_on_failure(self):
        entered, finish = threading.Event(), threading.Event()

        def fail(ctx):
            entered.set()
            finish.wait(5)
            raise PermissionError("Cache is locked")

        with patch.dict(os.environ, RECAST_STANDALONE="1"), patch("server.launcher.clear_caches", side_effect=fail):
            worker = threading.Thread(target=self.client.post, args=("/api/launcher/reset",))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.client.post("/api/jobs").status_code, 409)
            finally:
                finish.set()
                worker.join(2)
            self.assertFalse(self.client.app.state.launcher.restarting)
            self.assertEqual(self.client.post("/api/jobs").status_code, 422)

    def test_maintenance_refuses_an_in_flight_write_and_stopping_refuses_new_work(self):
        entered, finish = threading.Event(), threading.Event()

        def pending():
            entered.set()
            finish.wait(5)
            return {}

        state = self.client.app.state
        with patch.dict(os.environ, RECAST_STANDALONE="1"), patch.object(state.models, "clean", side_effect=pending):
            worker = threading.Thread(target=self.client.post, args=("/api/models/clean",))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.client.post("/api/launcher/reset").json()["ok"])
            finally:
                finish.set()
                worker.join(2)
            state.launcher.stopping = True
            self.assertEqual(self.client.post("/api/models/clean").status_code, 409)

    def test_repair_restarting_a_failed_engine_remains_exclusive(self):
        entered, finish = threading.Event(), threading.Event()

        def start():
            entered.set()
            finish.wait(5)
            self.engine.state, self.engine.message = "ready", "Ready"

        self.engine.state = "error"
        with patch("server.launcher.repair"), patch.object(self.engine, "start", side_effect=start):
            try:
                self.assertTrue(self.client.post("/api/launcher/repair").json()["ok"])
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.engine.state, "starting")
                self.assertEqual(self.client.post("/api/models/clean").status_code, 409)
            finally:
                finish.set()
                for _ in range(100):
                    if not self.client.app.state.models.repairing:
                        break
                    time.sleep(.01)


class RepairTests(unittest.TestCase):
    def test_offline_repair_never_uses_the_network(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, RECAST_OFFLINE="1"), \
                patch("urllib.request.urlopen") as network:
            path = Path(temp, "model.onnx")
            path.write_bytes(b"damaged")
            with self.assertRaises(repair.downloads.OfflineModeError):
                repair._replace(path, "wrong", "https://example.org/model.onnx", print)
            self.assertEqual(path.read_bytes(), b"damaged")
            network.assert_not_called()

    def test_failed_download_keeps_previous_file_and_success_is_verified(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, RECAST_OFFLINE="0"):
            path = Path(temp, "model.onnx")
            path.write_bytes(b"damaged")
            expected = sha256(b"new").hexdigest()
            for data in (b"wrong", b"new", None):
                with patch.object(repair.downloads, "conditional_download") as fetch:
                    fetch.side_effect = lambda folder, urls, names: Path(folder, names[0]).write_bytes(data)
                    if data == b"wrong":
                        with self.assertRaises(OSError):
                            repair._replace(path, expected, "url", print)
                        self.assertEqual(path.read_bytes(), b"damaged")
                    else:
                        repair._replace(path, expected, "url", print)
                        self.assertEqual(path.read_bytes(), b"new")
                        self.assertEqual(fetch.call_count, int(data is not None))

    def test_extracted_checksums_match_installer(self):
        manifest = json.loads((ROOT / "packaging/bootstrapper/model-assets.json").read_text("utf-8"))
        self.assertEqual(repair.BUFFALO, {Path(item["path"]).name: item["sha256"]
                                         for item in manifest["postInstall"] if item["path"].startswith("buffalo_l/")})


class BackendProcessTests(unittest.TestCase):
    def test_restart_exits_75_with_stream_open(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder, httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5) as client:
            env = dict(os.environ, RECAST_DATA=folder, RECAST_STANDALONE="1", RECAST_TERMINAL="plain",
                       RECAST_OFFLINE="1", RECAST_MODELS_DIR=folder, RECAST_INITIAL_MODEL_PICKS="")
            code = ("import logging; from server.engine import Engine; "
                    "Engine._start = lambda self: (print('test startup'), "
                    "logging.getLogger('uvicorn.error').error('test uvicorn error: github_pat_secret')); "
                    "import server.__main__")
            process = subprocess.Popen([sys.executable, "-c", code, "--port", str(port)], env=env,
                                       cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if process.poll() is not None:
                        self.fail(process.stdout.read().decode(errors="replace"))
                    try:
                        if client.get("/api/status").json()["engine"]["state"] == "ready":
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(.1)
                with client.stream("GET", "/api/terminal/stream?cols=96&rows=25") as stream:
                    self.assertEqual(stream.status_code, 200)
                    lines = stream.iter_lines()
                    self.assertEqual(next(lines), "event: log")
                    backlog = next(lines)
                    self.assertIn("test startup", backlog)
                    self.assertIn("test uvicorn error", backlog)
                    self.assertNotIn("github_pat_secret", backlog)
                    self.assertEqual(next(lines), "")
                    self.assertEqual(next(lines), "event: frame")
                    self.assertIn("\\u001b[", next(lines))
                    self.assertTrue(client.post("/api/launcher/restart").json()["ok"])
                    self.assertEqual(process.wait(6), 75)
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()
