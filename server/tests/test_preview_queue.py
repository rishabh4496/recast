"""Tests for C2 preview cancellation, supersession, multi-client isolation, and batch priority."""
import asyncio
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import uvicorn
from fastapi.testclient import TestClient

from server.app import create_app
from server.engine import Engine

PICTURE = cv2.imencode(".png", np.full((80, 120, 3), 90, np.uint8))[1].tobytes()
LOCAL = "http://127.0.0.1:8600"


class GateFakeEngine(Engine):
    """Fake engine with deterministic blocking gates and event recording."""
    def __init__(self):
        super().__init__()
        self.events = []
        self.events_lock = threading.Lock()
        self.preview_started = threading.Event()
        self.preview_cancel_observed = threading.Event()
        self.preview_release = threading.Event()
        self.preview_release.set()
        self.hold_preview_frames = set()
        self.cooperate_preview_frames = set()
        self.preview_delay_s = 0.0
        self.batch_started = threading.Event()
        self.batch_release = threading.Event()
        self.batch_release.set()
        self.core = SimpleNamespace(
            batch_process_regular=self._fake_batch,
            release_resources=lambda: None,
            ProcessEntry=lambda *args: args,
            process_mgr=SimpleNamespace(num_failed_frames=0),
            live_swap=self._fake_live_swap,
            get_processing_plugins=lambda *args: [],
        )
        self.looks = np.array([1.0, 0, 0])

    def _record(self, event):
        with self.events_lock:
            self.events.append(event)

    def _start(self):
        self.g = SimpleNamespace(
            processing=False, draft=False, output_path="",
            CFG=SimpleNamespace(output_image_format="png", output_video_format="mp4"),
        )
        self.provider = "Fake"

    def _apply(self, options, face_sets, target_faces):
        pass

    def _fake_live_swap(self, frame, opts, paints=(), number=0, stage_timings=None, cancelled=None):
        self._record(f"preview:{number}")
        if number in self.hold_preview_frames:
            self.preview_started.set()
            if number in self.cooperate_preview_frames:
                while not self.preview_release.wait(timeout=0.01):
                    if cancelled is not None and cancelled():
                        self.preview_cancel_observed.set()
                        break
            else:
                self.preview_release.wait(timeout=5)
        if self.preview_delay_s:
            time.sleep(self.preview_delay_s)
        return frame

    def _fake_batch(self, entries, *args, **kwargs):
        self._record("batch")
        self.batch_started.set()
        self.batch_release.wait(timeout=5)

    def detect(self, frame):
        return [SimpleNamespace(bbox=np.array([10, 10, 60, 60.0]), det_score=0.9, embedding=self.looks)]

    def square(self, face):
        return [0.02, 0, -0.2, 0, 0.02, -0.2]

    def _face_set(self, pairs):
        return SimpleNamespace(faces=[f for f, _ in pairs], ref_images=[i for _, i in pairs])


def make_video_bytes(tmp_dir: Path, frames: int = 40) -> bytes:
    path = tmp_dir / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
    for n in range(frames):
        writer.write(np.full((48, 64, 3), 40 + (n * 4) % 180, np.uint8))
    writer.release()
    return path.read_bytes()


class PreviewQueueUnitTest(unittest.TestCase):
    def setUp(self):
        self.engine = GateFakeEngine()
        self.engine.start()
        self.frame = np.full((48, 64, 3), 80, np.uint8)

    def test_preview_takes_priority_over_queued_batch(self):
        self.engine.hold_preview_frames = {0}
        self.engine.preview_release.clear()

        results = {}
        t0 = threading.Thread(target=lambda: results.setdefault("p0", self.engine.preview(self.frame, SimpleNamespace(swapper="hyperswap_zero", mask="none", mask_text="", max_face_distance=0.6, enhancer_blend=0.5, mode="first", swap_steps=1, resolution=128, restore_mouth=False, match_pose=False, source_bank=False, inner_mouth_blend=0.0, expression_strength=0.0, expression="none", match_light=False), [], [], (), 0)))
        t0.start()
        self.assertTrue(self.engine.preview_started.wait(timeout=2))

        batch_opts = SimpleNamespace(video_codec="libx264", mask="none", mask_text="", restore_mouth=False, swap_steps=1, match_pose=False, source_bank=False, swapper="hyperswap_zero", inner_mouth_blend=0.0, expression_strength=0.0, expression="none", steady_video=False, match_light=False)
        tb = threading.Thread(target=lambda: results.setdefault("batch", self.engine.run([(Path("a.mp4"), 0, 10, 25, ())], Path("."), batch_opts, [], [], lambda _: None)))
        tb.start()
        time.sleep(0.05)  # ensure batch ticket is queued behind preview:0

        t1 = threading.Thread(target=lambda: results.setdefault("p1", self.engine.preview(self.frame, SimpleNamespace(swapper="hyperswap_zero", mask="none", mask_text="", max_face_distance=0.6, enhancer_blend=0.5, mode="first", swap_steps=1, resolution=128, restore_mouth=False, match_pose=False, source_bank=False, inner_mouth_blend=0.0, expression_strength=0.0, expression="none", match_light=False), [], [], (), 1)))
        t1.start()
        time.sleep(0.05)  # ensure preview:1 is queued while batch is waiting

        self.engine.preview_release.set()
        for t in (t0, tb, t1):
            t.join(timeout=5)
            self.assertFalse(t.is_alive())

        self.assertEqual(self.engine.events, ["preview:0", "preview:1", "batch"])

    def test_running_batch_is_not_cancelled_by_abandoned_preview(self):
        self.engine.batch_release.clear()
        batch_opts = SimpleNamespace(video_codec="libx264", mask="none", mask_text="", restore_mouth=False, swap_steps=1, match_pose=False, source_bank=False, swapper="hyperswap_zero", inner_mouth_blend=0.0, expression_strength=0.0, expression="none", steady_video=False, match_light=False)
        tb = threading.Thread(target=lambda: self.engine.run([(Path("a.mp4"), 0, 10, 25, ())], Path("."), batch_opts, [], [], lambda _: None))
        tb.start()
        self.assertTrue(self.engine.batch_started.wait(timeout=2))

        ticket = self.engine.submit_preview(("local", "tab-a"))
        self.assertEqual(ticket.state, "queued")
        self.assertTrue(self.engine.cancel_ticket(ticket, "abandoned"))
        self.assertEqual(ticket.state, "cancelled")

        self.engine.batch_release.set()
        tb.join(timeout=5)
        self.assertFalse(tb.is_alive())
        self.assertEqual(self.engine.events, ["batch"])

    def test_waiting_batch_cancel_does_not_leak_turn(self):
        self.engine.hold_preview_frames = {0}
        self.engine.preview_release.clear()
        opts = SimpleNamespace(swapper="hyperswap_zero", mask="none", mask_text="", max_face_distance=0.6, enhancer_blend=0.5, mode="first", swap_steps=1, resolution=128, restore_mouth=False, match_pose=False, source_bank=False, inner_mouth_blend=0.0, expression_strength=0.0, expression="none", match_light=False)
        batch_opts = SimpleNamespace(video_codec="libx264", mask="none", mask_text="", restore_mouth=False, swap_steps=1, match_pose=False, source_bank=False, swapper="hyperswap_zero", inner_mouth_blend=0.0, expression_strength=0.0, expression="none", steady_video=False, match_light=False)

        t0 = threading.Thread(target=lambda: self.engine.preview(self.frame, opts, [], [], (), 0))
        t0.start()
        self.assertTrue(self.engine.preview_started.wait(timeout=2))

        tb = threading.Thread(target=lambda: self.engine.run([(Path("a.mp4"), 0, 10, 25, ())], Path("."), batch_opts, [], [], lambda _: None))
        tb.start()
        time.sleep(0.05)
        self.engine.cancel()
        tb.join(timeout=5)
        self.assertFalse(tb.is_alive())

        self.engine.preview_release.set()
        t0.join(timeout=5)
        self.assertFalse(t0.is_alive())

        self.engine.preview(self.frame, opts, [], [], (), 2)
        self.assertEqual(self.engine.events, ["preview:0", "preview:2"])


class PreviewQueueServerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = GateFakeEngine()
        self.app = create_app(self.engine, self.dir.name)
        inner_app = self.app

        async def device_mw(scope, receive, send):
            if scope["type"] == "http":
                headers = dict(scope.get("headers", ()))
                if headers.get(b"x-test-phone") == b"1":
                    scope = {**scope, "recast.device": {"id": "android-1", "name": "Pixel"}}
            await inner_app(scope, receive, send)

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(device_mw, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started and self.engine.state == "ready":
                break
            time.sleep(0.01)
        self.assertEqual(self.engine.state, "ready")

        with httpx.Client(base_url=self.base, timeout=10) as client:
            self.source_id = client.post("/api/sources", files=[("files", ("me.png", PICTURE))]).json()[0]["id"]
            video = make_video_bytes(Path(self.dir.name), frames=40)
            self.target_id = client.post("/api/targets", files=[("files", ("clip.avi", video))]).json()[0]["id"]

        # Wrap target.frame to prove abandoned/superseded queued previews never decode.
        self.decoded_frames = []
        self.decoded_lock = threading.Lock()
        target = self.app.state.context.targets[self.target_id]
        orig_frame = target.frame

        def tracked_frame(index):
            with self.decoded_lock:
                self.decoded_frames.append(index)
            return orig_frame(index)

        target.frame = tracked_frame

    def tearDown(self):
        self.engine.preview_release.set()
        self.engine.batch_release.set()
        self.server.should_exit = True
        self.thread.join(timeout=5)
        self.sock.close()
        self.dir.cleanup()

    def _body(self, frame: int):
        return {"source_ids": [self.source_id], "target_id": self.target_id, "frame": frame}

    def test_abandoned_queued_preview_never_runs_or_decodes(self):
        async def scenario():
            self.engine.hold_preview_frames = {0}
            self.engine.preview_release.clear()
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                t0 = asyncio.create_task(client.post("/api/preview", json=self._body(0), headers={"X-Recast-Client": "tab-a"}))
                while not self.engine.preview_started.is_set():
                    await asyncio.sleep(0.005)

                # Send a queued request from tab-b and drop the TCP connection before tab-a finishes.
                try:
                    await client.post("/api/preview", json=self._body(1), headers={"X-Recast-Client": "tab-b"}, timeout=0.06)
                    self.fail("expected timeout while preview 0 holds the engine")
                except httpx.ReadTimeout:
                    pass

                # Wait long enough for Uvicorn to deliver http.disconnect and watcher to cancel ticket.
                await asyncio.sleep(0.12)
                self.engine.preview_release.set()
                r0 = await t0
                self.assertEqual(r0.status_code, 200)

        asyncio.run(scenario())
        self.assertEqual(self.engine.events, ["preview:0"])
        self.assertEqual(self.decoded_frames, [0])

    def test_superseded_queued_previews_from_same_client_never_run(self):
        async def scenario():
            self.engine.hold_preview_frames = {0}
            self.engine.preview_release.clear()
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                headers = {"X-Recast-Client": "tab-a"}
                tasks = [asyncio.create_task(client.post("/api/preview", json=self._body(0), headers=headers))]
                while not self.engine.preview_started.is_set():
                    await asyncio.sleep(0.005)

                for frame in range(1, 20):
                    tasks.append(asyncio.create_task(client.post("/api/preview", json=self._body(frame), headers=headers)))
                    await asyncio.sleep(0.005)

                # Intermediate queued requests should already have returned 499 before f0 releases.
                done_early = await asyncio.gather(*tasks[1:19])
                self.assertTrue(all(r.status_code == 499 for r in done_early), [r.status_code for r in done_early])

                self.engine.preview_release.set()
                r0 = await tasks[0]
                r19 = await tasks[19]
                self.assertEqual(r0.status_code, 499, "running f0 was superseded by same client, so encode/response skipped")
                self.assertEqual(r19.status_code, 200)

        asyncio.run(scenario())
        self.assertEqual(self.engine.events, ["preview:0", "preview:19"])
        self.assertEqual(self.decoded_frames, [0, 19])

    def test_superseded_during_decode_skips_gpu_preview(self):
        decode_started = threading.Event()
        decode_release = threading.Event()
        target = self.app.state.context.targets[self.target_id]
        orig_frame = target.frame

        def slow_decode(index):
            if index == 5:
                decode_started.set()
                decode_release.wait(timeout=5)
            return orig_frame(index)

        target.frame = slow_decode

        async def scenario():
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                headers = {"X-Recast-Client": "tab-a"}
                t5 = asyncio.create_task(client.post("/api/preview", json=self._body(5), headers=headers))
                while not decode_started.is_set():
                    await asyncio.sleep(0.005)
                t6 = asyncio.create_task(client.post("/api/preview", json=self._body(6), headers=headers))
                while ("local", "tab-a") not in self.engine._queued_preview:
                    await asyncio.sleep(0.005)
                decode_release.set()
                r5, r6 = await asyncio.gather(t5, t6)
                self.assertEqual((r5.status_code, r6.status_code), (499, 200))

        asyncio.run(scenario())
        self.assertEqual(self.engine.events, ["preview:6"], "f5 was superseded during decode so GPU preview must be skipped")

    def test_superseded_running_preview_cooperates_with_face_work(self):
        async def scenario():
            self.engine.hold_preview_frames = {0}
            self.engine.cooperate_preview_frames = {0}
            self.engine.preview_release.clear()
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                headers = {"X-Recast-Client": "tab-a"}
                old = asyncio.create_task(client.post("/api/preview", json=self._body(0), headers=headers))
                while not self.engine.preview_started.is_set():
                    await asyncio.sleep(0.005)
                latest = asyncio.create_task(client.post("/api/preview", json=self._body(1), headers=headers))
                old_response, latest_response = await asyncio.gather(old, latest)
                self.assertEqual((old_response.status_code, latest_response.status_code), (499, 200))

        asyncio.run(scenario())
        self.assertTrue(self.engine.preview_cancel_observed.is_set())
        self.assertEqual(self.engine.events, ["preview:0", "preview:1"])

    def test_two_tabs_and_phone_do_not_supersede_each_other(self):
        async def scenario():
            self.engine.hold_preview_frames = {0}
            self.engine.preview_release.clear()
            phone_headers = {"X-Recast-Client": "tab-a", "X-Test-Phone": "1"}
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                t_a0 = asyncio.create_task(client.post("/api/preview", json=self._body(0), headers={"X-Recast-Client": "tab-a"}))
                while not self.engine.preview_started.is_set():
                    await asyncio.sleep(0.005)
                t_b = asyncio.create_task(client.post("/api/preview", json=self._body(10), headers={"X-Recast-Client": "tab-b"}))
                while ("local", "tab-b") not in self.engine._queued_preview:
                    await asyncio.sleep(0.005)
                t_phone = asyncio.create_task(client.post("/api/preview", json=self._body(20), headers=phone_headers))
                while ("phone:android-1", "tab-a") not in self.engine._queued_preview:
                    await asyncio.sleep(0.005)
                # Desktop tab-a sends a newer request (f30); must NOT cancel tab-b or phone.
                t_a1 = asyncio.create_task(client.post("/api/preview", json=self._body(30), headers={"X-Recast-Client": "tab-a"}))
                while ("local", "tab-a") not in self.engine._queued_preview:
                    await asyncio.sleep(0.005)
                self.engine.preview_release.set()
                responses = await asyncio.gather(t_a0, t_b, t_phone, t_a1)
                self.assertEqual([r.status_code for r in responses], [499, 200, 200, 200])

        asyncio.run(scenario())
        self.assertEqual(self.engine.events, ["preview:0", "preview:10", "preview:20", "preview:30"])

    def test_anonymous_requests_do_not_supersede_each_other(self):
        async def scenario():
            self.engine.hold_preview_frames = {0}
            self.engine.preview_release.clear()
            async with httpx.AsyncClient(base_url=self.base, timeout=10) as client:
                t0 = asyncio.create_task(client.post("/api/preview", json=self._body(0)))
                while not self.engine.preview_started.is_set():
                    await asyncio.sleep(0.005)
                t1 = asyncio.create_task(client.post("/api/preview", json=self._body(1)))
                await asyncio.sleep(0.01)
                t2 = asyncio.create_task(client.post("/api/preview", json=self._body(2)))
                await asyncio.sleep(0.01)
                self.engine.preview_release.set()
                responses = await asyncio.gather(t0, t1, t2)
                self.assertEqual([r.status_code for r in responses], [200, 200, 200])

        asyncio.run(scenario())
        self.assertEqual(self.engine.events, ["preview:0", "preview:1", "preview:2"])


if __name__ == "__main__":
    unittest.main()
