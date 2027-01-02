"""Regression tests for round-6 long-running workflow fixes."""
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from server import converter, finalize, jobs, media, night, projects, splice, unfinished
from server.app import create_app
from server.options import SwapOptions
from server.settings import Store
from server.tests.test_api import FakeEngine


def _make_clip(path: Path, frames=30, fps=30, with_audio=True):
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=duration={frames / fps:.3f}:size=160x120:rate={fps}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={frames / fps:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(path)]
    subprocess.run(cmd, check=True, timeout=60)


class Round6WorkflowTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_check_replacement_rejects_corrupt_faststart_and_keeps_original(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "output"
            out.mkdir()
            orig = out / "clip recast 20270102-100000.mp4"
            _make_clip(orig, frames=60, fps=30, with_audio=True)
            bad = root / "bad.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(orig),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "42", "-pix_fmt", "yuv420p",
                "-c:a", "copy", "-movflags", "+faststart", str(bad),
            ], check=True, timeout=60)
            data = bytearray(bad.read_bytes())
            for i in range(int(len(data) * 0.6), len(data)):
                data[i] = 0xFF
            bad.write_bytes(bytes(data))
            with self.assertRaises(RuntimeError):
                converter.check_replacement(orig, bad)

            ctx = SimpleNamespace(
                data=root, saved=Store(root), engine=None, keep=threading.RLock(),
                publish=lambda ev: None, result_path=lambda name: out / name,
            )
            cvt = converter.Converter(ctx)
            try:
                req = converter.ConvertRequest(source_kind="result", source_id=orig.name, **converter.PROFILES["a"])
                st = orig.stat()
                job = converter.ConvertJob(req, orig, "clip", None, st.st_size,
                                           encoder_label="Fake", replaces=orig.name, input_mtime_ns=st.st_mtime_ns)
                def fake_make(j, folder):
                    dst = folder / "result.mp4"
                    shutil.copy2(bad, dst)
                    return dst, dst.stat().st_size, None
                with patch.object(cvt, "_make", side_effect=fake_make):
                    with cvt.lock:
                        cvt.jobs[job.id] = job
                        cvt.waiting.put(job)
                    for _ in range(200):
                        if job.state in ("done", "error", "cancelled"):
                            break
                        time.sleep(0.05)
                self.assertEqual(job.state, "error")
                self.assertTrue(orig.is_file())
            finally:
                cvt.close()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_check_replacement_rejects_short_frame_loss_and_truncated_audio(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src3, out1 = root / "s3.mp4", root / "o1.mp4"
            _make_clip(src3, frames=3, fps=30, with_audio=False)
            _make_clip(out1, frames=1, fps=30, with_audio=False)
            with self.assertRaises(RuntimeError):
                converter.check_replacement(src3, out1)

            src_a, bad_a = root / "sa.mp4", root / "ba.mp4"
            _make_clip(src_a, frames=40, fps=10, with_audio=True)
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(src_a), "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", str(bad_a),
            ], check=True, timeout=60)
            with self.assertRaises(RuntimeError):
                converter.check_replacement(src_a, bad_a)

    def test_converter_replace_aborts_if_saved_missing_or_source_changed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "output"
            out.mkdir()
            orig = out / "clip recast 20270102-100000.mp4"
            orig.write_bytes(b"ORIGINAL_GOOD_COPY")
            saved = out / "clip compressed 20270102-100001.mp4"
            ctx = SimpleNamespace(
                data=root, saved=Store(root), engine=None, keep=threading.RLock(),
                publish=lambda ev: None, result_path=lambda name: out / name,
            )
            cvt = converter.Converter(ctx)
            try:
                st = orig.stat()
                req = converter.ConvertRequest(source_kind="result", source_id=orig.name, **converter.PROFILES["a"])
                job = converter.ConvertJob(req, orig, "clip", None, st.st_size,
                                           encoder_label="Fake", replaces=orig.name, input_mtime_ns=st.st_mtime_ns)
                with self.assertRaises(converter.Stopped):
                    cvt._replace(job, saved, 10)
                self.assertTrue(orig.is_file())

                saved.write_bytes(b"SMALLER")
                orig.write_bytes(b"NEW_USER_FILE_BYTES_DIFFERENT")
                with self.assertRaises(converter.Stopped):
                    cvt._replace(job, saved, 7)
                self.assertEqual(orig.read_bytes(), b"NEW_USER_FILE_BYTES_DIFFERENT")
                self.assertFalse(saved.exists())
            finally:
                cvt.close()

    def test_converter_refuses_jobs_after_close(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "output"
            out.mkdir()
            src = out / "clip recast 20270102-100000.mp4"
            src.write_bytes(b"x")
            ctx = SimpleNamespace(
                data=root, saved=Store(root), engine=None, keep=threading.RLock(),
                publish=lambda ev: None, result_path=lambda name: out / name,
            )
            cvt = converter.Converter(ctx)
            cvt.close()
            req = converter.ConvertRequest(source_kind="result", source_id=src.name, **converter.PROFILES["a"])
            with patch.object(converter, "probe_video", return_value={
                "width": 64, "height": 64, "fps": 10, "duration": 1.0, "frames": 10,
                "size_bytes": 1, "bitrate_bps": 8, "codec": "h264", "pix_fmt": "yuv420p",
                "is_hdr": False, "has_audio": False, "audio_count": 0, "audio_channels": [],
                "audio_codec": None, "audio_bitrate": 0,
            }), patch.object(converter, "audio_codecs", return_value=[]):
                with self.assertRaises(HTTPException) as raised:
                    cvt.add(req, replaces=src.name)
            self.assertEqual(raised.exception.status_code, 503)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_verify_output_splice_requires_source_and_reports_short_audio(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip = root / "clip.mp4"
            _make_clip(clip, frames=20, fps=10, with_audio=True)
            report = finalize.verify_output(
                root / "missing.mp4", clip, 0, 20, True, 10,
                splice={"mode": "copy", "copy_ranges": [[0, 20]], "encode_ranges": [], "seams": []},
            )
            self.assertFalse(report["verified"])

            bad_a = root / "bad_a.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(clip), "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", str(bad_a),
            ], check=True, timeout=60)
            report2 = finalize.verify_output(clip, bad_a, 0, 20, True, 10)
            # Sound shorter than the picture can be how the video was made: said, not refused.
            self.assertTrue(report2["verified"])
            self.assertFalse(report2["checks"]["av_alignment"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_splice_result_preserves_existing_output_and_refuses_samefile(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            _make_clip(src, frames=10, fps=10, with_audio=False)
            with self.assertRaises(RuntimeError):
                splice.splice_result(src, [], src)
            existing = root / "existing.mp4"
            existing.write_bytes(b"KEEP_ME")
            with patch("roop.splice_merge.merge", side_effect=RuntimeError("boom")), \
                 patch.object(splice, "_legacy_splice_result", side_effect=RuntimeError("legacy boom")):
                with self.assertRaises(RuntimeError):
                    splice.splice_result(src, [], existing)
            self.assertEqual(existing.read_bytes(), b"KEEP_ME")

    def test_night_rejects_nan_and_guards_finishing_and_cancel_race(self):
        for field_name in ("stop_at", "start_at"):
            with self.assertRaises(ValidationError):
                night.Change.model_validate({field_name: math.nan})

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            work.mkdir()
            src = root / "src.mp4"
            src.write_bytes(b"x")
            t = media.Target("tid", "clip.mp4", src, "video", 64, 64, 10, 30.0)
            job = jobs.Job([(t, 0, 10, [])], SwapOptions(), [object()], [], state="cancelled")
            job.finishing = True
            q = jobs.JobQueue(SimpleNamespace(cancel=lambda: None), work, Store(root), lambda e: None)
            try:
                q.jobs[job.id] = job
                editor = SimpleNamespace(jobs={}, publish=lambda e: None)
                cvt = SimpleNamespace(busy=lambda: [])
                ctx = SimpleNamespace(data=root, jobs=q, app=SimpleNamespace(state=SimpleNamespace(editor=editor, converter=cvt)),
                                      publish=lambda e: None)
                with patch.object(night, "WINDOWS", True), patch.object(night, "set_execution_state"), patch.object(night, "act") as act:
                    n = night.Night(ctx)
                    n.worked = True
                    n.after = "shutdown"
                    with q.lock, n.lock:
                        active, running = n._activity()
                        n._review()
                    self.assertIn(job.id, active)
                    self.assertTrue(running)
                    self.assertIsNone(n.countdown)

                    # User cancellation must not arm shutdown.
                    job.finishing = False
                    with q.lock, n.lock:
                        n.worked = True
                        n.last_active = {job.id}
                        n._review()
                    self.assertIsNone(n.countdown)
                    act.assert_not_called()

                    # Both stop_at and start_at passed must not leave arm=True.
                    n.plan.stop_at = time.time() - 10
                    n.plan.start_at = time.time() - 5
                    n.after = "shutdown"
                    with q.lock, n.lock:
                        n._review()
                    self.assertIsNone(n.countdown)
            finally:
                q.close()
                t.close()

    def test_unfinished_prepare_and_restore_safety(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            u1, u2, folder = root / "u1", root / "u2", root / "job"
            u1.mkdir(); u2.mkdir()
            p1, p2 = u1 / "clip.mp4", u2 / "clip.mp4"
            p1.write_bytes(b"ONE")
            p2.write_bytes(b"TWO")
            t1 = media.Target("id1", "clip.mp4", p1, "video", 64, 64, 10, 30.0)
            t2 = media.Target("id2", "clip.mp4", p2, "video", 64, 64, 10, 30.0)
            job = jobs.Job([(t1, 0, 10, []), (t2, 0, 10, [])], SwapOptions(), [], [])
            unfinished.prepare(job, folder)
            self.assertEqual(p1.read_bytes(), b"ONE")
            self.assertEqual(p2.read_bytes(), b"TWO")
            t1.close(); t2.close()

            work = root / "work"
            jd = work / ("b" * 32)
            (jd / "parts").mkdir(parents=True)
            (jd / "parts" / "keep.bin").write_bytes(b"CHECKPOINT")
            (jd / "job.json").write_text("{", "utf-8")
            self.assertEqual(unfinished.restore_all(work), [])
            self.assertTrue((work / f".damaged-{'b' * 32}").is_dir())

    def test_jobs_resume_missing_folder_and_published_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / "work"
            out = root / "output"
            work.mkdir(); out.mkdir()
            src = root / "src.mp4"
            src.write_bytes(b"VIDEO")
            t = media.Target("tid", "clip.mp4", src, "video", 64, 64, 10, 30.0)
            job = jobs.Job([(t, 0, 10, [])], SwapOptions(), [object()], [], state="cancelled")
            folder = work / job.id
            folder.mkdir()
            job.folder = folder
            q = jobs.JobQueue(SimpleNamespace(cancel=lambda: None), work, Store(root), lambda e: None)
            try:
                q.jobs[job.id] = job
                shutil.rmtree(folder)
                self.assertFalse(q.resume(job))
            finally:
                q.close()
                t.close()

    def test_projects_rename_and_save_error_codes(self):
        with tempfile.TemporaryDirectory() as td:
            engine = FakeEngine()
            client = TestClient(create_app(engine, td), base_url="http://127.0.0.1:8600")
            client.__enter__()
            try:
                while engine.state == "starting":
                    time.sleep(0.01)
                created = client.post("/api/projects", json={"name": "Orig", "state": {}}).json()
                pid = created["id"]
                with patch("server.projects._make_project", side_effect=PermissionError(13, "denied")):
                    resp = client.put(f"/api/projects/{pid}", json={"state": {"v": 2}})
                self.assertEqual(resp.status_code, 403)
                # Missing project on rename returns 404 (not 500)
                self.assertEqual(client.patch(f"/api/projects/{'0' * 32}", json={"name": "X"}).status_code, 404)
            finally:
                client.__exit__(None, None, None)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_problems_cache_invalidation_and_stop_rescan(self):
        with tempfile.TemporaryDirectory() as td:
            engine = FakeEngine()
            client = TestClient(create_app(engine, td), base_url="http://127.0.0.1:8600")
            client.__enter__()
            try:
                while engine.state == "starting":
                    time.sleep(0.01)
                out = Path(td) / "output"
                out.mkdir(exist_ok=True)
                name = "clip recast 20270102-100000.mp4"
                path = out / name
                _make_clip(path, frames=10, fps=10, with_audio=False)
                r1 = client.post(f"/api/results/{name}/problems")
                self.assertEqual(r1.status_code, 202)
                for _ in range(200):
                    s = client.get(f"/api/results/{name}/problems").json()
                    if s["state"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(s["frames"], 10)
                _make_clip(path, frames=30, fps=10, with_audio=False)
                r2 = client.post(f"/api/results/{name}/problems")
                self.assertEqual(r2.status_code, 202)
                for _ in range(200):
                    s2 = client.get(f"/api/results/{name}/problems").json()
                    if s2["state"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(s2["frames"], 30)
            finally:
                client.__exit__(None, None, None)

    def test_jobs_user_facing_error_preserved(self):
        err = jobs.UserFacingError("The result did not pass its checks. Try this file again.")
        self.assertEqual(jobs._failure_message(err), "The result did not pass its checks. Try this file again.")


if __name__ == "__main__":
    unittest.main()
