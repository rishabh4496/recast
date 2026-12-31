"""Problem finder and exact frame splice checks using generated media only."""
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from server.problems import _queue_has_work, _why_not
from server.splice import _frame_times, splice_result
from server.tests.test_api import ApiCase, FakeEngine


NO_WINDOW = {"creationflags": 0x08000000} if __import__("os").name == "nt" else {}


def run(args, check=True):
    return subprocess.run(args, check=check, capture_output=True, timeout=45, **NO_WINDOW)


def paint_frames(count=24, size=(192, 128), changed=False):
    width, height = size
    result = []
    for number in range(count):
        frame = np.full((height, width, 3), 82 + number % 4, np.uint8)
        cv2.putText(frame, str(number), (8, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (245, 245, 245), 2)
        if changed:
            cv2.rectangle(frame, (12, 8), (61, 55), (210, 35 + number % 5, 40), -1)
            cv2.putText(frame, str(number), (18, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (250, 250, 250), 2)
        result.append(frame)
    return result


def write_avi(path, frames, fps=25):
    h, w = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))
    if not writer.isOpened():
        raise RuntimeError("OpenCV MJPG writer is unavailable")
    for frame in frames:
        writer.write(frame)
    writer.release()


def write_mp4(path, frames, fps=25):
    raw = Path(path).with_name(Path(path).stem + "-raw.avi")
    write_avi(raw, frames, fps)
    result = run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-an", "-c:v", "libx264",
                  "-preset", "ultrafast", "-crf", "18", "-bf", "2", "-pix_fmt", "yuv420p", str(path)])
    raw.unlink(missing_ok=True)
    return result


def encode_with_beep(source, output, codec, audio_codec="aac", extra=()):
    args = ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-f", "lavfi", "-i",
            "sine=frequency=880:sample_rate=44100:duration=1", "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", codec, *extra, "-c:a", audio_codec, "-shortest", str(output)]
    return run(args, check=False)


def packet_hashes(path):
    answer = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_packets",
                  "-show_data_hash", "sha256", "-show_entries", "packet=data_hash", "-of", "json", str(path)])
    return [packet.get("data_hash") for packet in json.loads(answer.stdout).get("packets", [])]


def decoded_frames(path):
    capture = cv2.VideoCapture(str(path))
    frames = []
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                return frames
            frames.append(frame)
    finally:
        capture.release()


def detect(frame):
    """One face: the painted rectangle is a swapped one, without it is the original."""
    if frame.mean() <= 10:
        return []
    blue, green, _ = frame[42:50, 16:20].reshape(-1, 3).mean(axis=0) if len(frame) > 50 else (0, 0, 0)
    swapped = blue - green > 60
    return [SimpleNamespace(bbox=np.array([10, 10, 60, 60.0]), det_score=0.9, embedding=np.array([0.7, 0.7, 0] if swapped else [0, 0.2, 1]))]


class ScanTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.engine.detect = detect

    def make_video(self, path):
        frames = paint_frames(count=24, size=(120, 80))
        write_mp4(path, frames)
        return frames

    def test_finds_only_the_unmodified_stretch_and_marks_redo_possible(self):
        target_path = Path(self.dir.name, "clip.mp4")
        original = self.make_video(target_path)
        source = self.upload("sources").json()[0]["id"]
        target = self.upload("targets", target_path.name, target_path.read_bytes()).json()[0]["id"]
        started = self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}]})
        self.assertEqual(started.status_code, 202, started.text)
        job = self.wait(started.json())
        name = job["results"][0]
        result_path = Path(self.dir.name, "output", name)
        swapped = paint_frames(count=24, size=(120, 80), changed=True)
        for index in range(8, 13):
            swapped[index] = original[index]
        write_mp4(result_path, swapped)

        answer = self.client.post(f"/api/results/{name}/problems")
        self.assertEqual(answer.status_code, 202, answer.text)
        for _ in range(500):
            scan = self.client.get(f"/api/results/{name}/problems").json()
            if scan["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(scan["state"], "done", scan)
        self.assertTrue(scan["compared"])
        self.assertTrue(scan["can_redo"], scan["why_not"])
        self.assertEqual({problem["kind"] for problem in scan["problems"]}, {"unswapped"})
        problem = scan["problems"][0]
        self.assertEqual((problem["start"], problem["end"]), (8, 13))
        self.assertTrue(problem["note"].startswith("The original face is still showing"))

    def test_clean_result_has_no_findings(self):
        target_path = Path(self.dir.name, "clean.mp4")
        self.make_video(target_path)
        source = self.upload("sources").json()[0]["id"]
        target = self.upload("targets", target_path.name, target_path.read_bytes()).json()[0]["id"]
        job = self.wait(self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}]}).json())
        name = job["results"][0]
        write_mp4(Path(self.dir.name, "output", name), paint_frames(count=24, size=(120, 80), changed=True))
        self.client.post(f"/api/results/{name}/problems")
        for _ in range(500):
            scan = self.client.get(f"/api/results/{name}/problems").json()
            if scan["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(scan["state"], "done", scan)
        self.assertEqual(scan["problems"], [])

    def test_redo_runs_only_the_chosen_stretch_and_keeps_old_result(self):
        running = threading.Event()

        def range_run(items, output_dir, options, face_sets, target_faces, on_progress, draft=False):
            running.set()
            while not self.engine.release.wait(0.01):
                if self.engine._cancel.is_set():
                    self.engine._cancel.clear()
                    return 0
            for path, start, end, fps, _ in items:
                cap = cv2.VideoCapture(str(path))
                width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                raw_output = Path(output_dir, path.stem + "-raw.avi")
                writer = cv2.VideoWriter(str(raw_output), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
                number = 0
                while number < end:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if number >= start:
                        cv2.rectangle(frame, (12, 8), (61, 55), (210, 35, 40), -1)
                        writer.write(frame)
                    number += 1
                writer.release()
                cap.release()
                converted = run(["ffmpeg", "-v", "error", "-y", "-i", str(raw_output), "-an", "-c:v", "libx264",
                                 "-preset", "ultrafast", "-crf", "18", "-bf", "2", "-pix_fmt", "yuv420p",
                                 str(Path(output_dir, path.name))], check=False)
                raw_output.unlink(missing_ok=True)
                if converted.returncode:
                    raise RuntimeError(converted.stderr.decode(errors="replace"))
                on_progress(end - start)
            return 0

        self.engine.run = range_run
        target_path = Path(self.dir.name, "redo.mp4")
        original = self.make_video(target_path)
        source = self.upload("sources").json()[0]["id"]
        target = self.upload("targets", target_path.name, target_path.read_bytes()).json()[0]["id"]
        job = self.wait(self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}]}).json())
        old_name = job["results"][0]
        swapped = paint_frames(count=24, size=(120, 80), changed=True)
        for index in range(8, 13):
            swapped[index] = original[index]
        old_result = Path(self.dir.name, "output", old_name)
        write_mp4(old_result, swapped)
        with_audio = old_result.with_name("with-audio.mp4")
        self.assertEqual(encode_with_beep(old_result, with_audio, "libx264").returncode, 0)
        with_audio.replace(old_result)
        self.client.post(f"/api/results/{old_name}/problems")
        for _ in range(500):
            scan = self.client.get(f"/api/results/{old_name}/problems").json()
            if scan["state"] != "running":
                break
            time.sleep(0.01)
        problem = next(problem for problem in scan["problems"] if problem["kind"] == "unswapped")
        def redo(**changes):
            return self.client.post(f"/api/results/{old_name}/problems/redo", json={
                "ranges": [[problem["start"], problem["end"]]], "options": {**scan["options"], **changes}})
        for skipping in ("skip", "skip_if_other_person"):
            self.assertEqual(redo(no_face=skipping).status_code, 422, "frames would be missing")
        self.client.put("/api/queue", json={"paused": True})
        response = redo(keep_audio=False, video_codec="libx264", video_quality=27)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["kind"], "redo")
        # stopped before it began, then tried again after all
        inputs = Path(self.dir.name, "jobs", response.json()["id"], "inputs")
        self.assertTrue(any(inputs.iterdir()))
        self.client.post(f"/api/jobs/{response.json()['id']}/cancel")
        self.assertFalse(inputs.exists())
        response = self.client.post(f"/api/jobs/{response.json()['id']}/retry")
        self.assertEqual(response.status_code, 202, response.text)
        # paused in the middle: the files it needs must stay
        running.clear()
        self.engine.release.clear()
        self.client.put("/api/queue", json={"paused": False})
        self.assertTrue(running.wait(3))
        self.client.put("/api/queue", json={"paused": True, "now": True})
        for _ in range(300):
            if self.client.get(f"/api/jobs/{response.json()['id']}").json()["message"] == "Paused":
                break
            time.sleep(0.01)
        self.engine.release.set()
        self.client.put("/api/queue", json={"paused": False})
        with mock.patch("server.finalize.verify_output", return_value={
            "verified": False, "errors": ["bad frame count"], "warnings": [], "checks": {},
            "wall_s": 0, "output_bytes": 0, "sha256": None, "splice": None,
        }):
            failed = self.wait(response.json())
        self.assertEqual(failed["state"], "error", failed)
        self.assertEqual(failed["results"], [])
        self.assertFalse(failed["report"]["finalize"]["verified"])
        self.assertEqual(next(stage for stage in failed["stages"] if stage["id"] == "finalize")["state"], "failed")
        retry = self.client.post(f"/api/jobs/{failed['id']}/retry")
        self.assertEqual(retry.status_code, 202, retry.text)
        finished = self.wait(retry.json())
        self.assertEqual(finished["state"], "done", finished["message"])
        self.assertEqual(len(finished["results"]), 1)
        self.assertNotEqual(finished["results"][0], old_name)
        self.assertTrue(finished["report"]["finalize"]["verified"], finished["report"])
        self.assertEqual(next(stage for stage in finished["stages"] if stage["id"] == "finalize")["state"], "done")
        probe = run(["ffprobe", "-v", "error", "-show_streams", "-of", "json",
                     str(Path(self.dir.name, "output", finished["results"][0]))])
        streams = json.loads(probe.stdout)["streams"]
        self.assertFalse(any(stream["codec_type"] == "audio" for stream in streams))
        self.assertEqual(next(stream for stream in streams if stream["codec_type"] == "video")["codec_name"], "h264")
        names = {result["name"] for result in self.client.get("/api/results").json()}
        self.assertIn(old_name, names)
        self.assertIn(finished["results"][0], names)
        new_target = self.client.post(f"/api/results/{finished['results'][0]}/use").json()
        self.assertEqual(new_target["frames"], 24)
        self.client.post(f"/api/results/{finished['results'][0]}/problems")
        for _ in range(500):
            rescanned = self.client.get(f"/api/results/{finished['results'][0]}/problems").json()
            if rescanned["state"] != "running":
                break
            time.sleep(0.01)
        self.assertEqual(rescanned["state"], "done", rescanned)
        self.assertTrue(rescanned["compared"])
        self.assertTrue(rescanned["can_redo"], rescanned["why_not"])

        with mock.patch("server.problems.save_result", side_effect=PermissionError(32, "file in use")):
            publish_failed = redo()
            self.assertEqual(publish_failed.status_code, 202, publish_failed.text)
            publish_failed = self.wait(publish_failed.json())
        self.assertEqual(publish_failed["state"], "error", publish_failed)
        self.assertEqual(publish_failed["results"], [])
        self.assertFalse(publish_failed["can_resume"])
        self.assertTrue(publish_failed["report"]["finalize"]["verified"])
        self.assertEqual(next(stage for stage in publish_failed["stages"] if stage["id"] == "finalize")["state"], "failed")
        self.assertIn("retry this result", publish_failed["message"])
        self.assertNotIn("Carry on", publish_failed["message"])
        publish_retry = self.client.post(f"/api/jobs/{publish_failed['id']}/retry")
        self.assertEqual(publish_retry.status_code, 202, publish_retry.text)
        recovered = self.wait(publish_retry.json())
        self.assertEqual(recovered["state"], "done", recovered["message"])
        self.assertEqual(len(recovered["results"]), 1)

    def test_only_real_drafts_are_called_drafts(self):
        options = SimpleNamespace(no_face="keep")
        job, original = SimpleNamespace(kind="swap", face_sets=[1], options=options), object()
        for name, blocked in (("my draft clip recast 20260101-120000.mp4", False), ("clip draft 20260101-120000.mp4", True)):
            result = SimpleNamespace(kind="video", name=name, frames=5)
            self.assertEqual(bool(_why_not(result, job, original, 0, 5)), blocked, name)

    def test_a_paused_queue_does_not_hold_up_the_check(self):
        waiting = SimpleNamespace(lock=threading.Lock(), waiting=[1], jobs={}, paused=True)
        self.assertFalse(_queue_has_work(SimpleNamespace(jobs=waiting)))
        waiting.paused = False
        self.assertTrue(_queue_has_work(SimpleNamespace(jobs=waiting)))

    def test_photo_gets_a_friendly_422(self):
        source, target = self.ready()
        job = self.wait(self.client.post("/api/jobs", json={"source_ids": [source], "targets": [{"target_id": target}]}).json())
        name = job["results"][0]
        answer = self.client.post(f"/api/results/{name}/problems")
        self.assertEqual(answer.status_code, 422)
        self.assertIn("videos", answer.json()["detail"])


class SpliceTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.raw = self.root / "painted.avi"
        write_avi(self.raw, paint_frames())

    def tearDown(self):
        self.folder.cleanup()

    def replacements(self):
        ranges = [(0, 1), (4, 5), (5, 6), (12, 13), (22, 24)]
        result = []
        for first, end in ranges:
            path = self.root / f"replace-{first}-{end}.avi"
            write_avi(path, paint_frames(end - first, changed=True))
            result.append((first, end, path))
        return ranges, result

    def check_splice(self, old, label):
        ranges, replacements = self.replacements()
        output = self.root / f"joined-{label}{old.suffix}"
        before_times = _frame_times(str(old), 0)
        before_audio = packet_hashes(old)
        splice_result(old, replacements, output)
        after_times = _frame_times(str(output), 0)
        self.assertEqual(len(after_times), len(before_times), label)
        self.assertLess(np.abs((after_times - after_times[0]) - (before_times - before_times[0])).max(), 0.003, label)
        original, joined = decoded_frames(old), decoded_frames(output)
        self.assertEqual(len(joined), len(original), label)
        changed = {frame for first, end in ranges for frame in range(first, end)}
        new = paint_frames(changed=True)
        for i, (one, two) in enumerate(zip(original, joined)):
            if i not in changed:
                self.assertLess(np.abs(one.astype(int) - two).mean(), 1.5, f"{label}: frame {i} has changed")
            else:
                red = two[40:50, 14:20].mean(axis=(0, 1))       # a corner of the rectangle, away from the number
                self.assertGreater(red[0] - red[1], 100, f"{label}: frame {i} is still the old one")
        after_audio = packet_hashes(output)
        self.assertGreater(len(after_audio), len(before_audio) * 0.9, label)
        self.assertTrue(set(after_audio) <= set(before_audio), f"audio packets changed for {label}")
        return output

    def test_h264_b_frames_uneven_times_edges_neighbours_and_single_frame(self):
        regular = self.root / "bframes.mp4"
        result = encode_with_beep(self.raw, regular, "libx264", extra=("-preset", "ultrafast", "-crf", "18", "-bf", "3", "-g", "8"))
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        uneven = self.root / "uneven.mp4"
        result = run(["ffmpeg", "-v", "error", "-y", "-i", str(regular), "-vf",
                      "setpts='if(gte(N,12),(N+5)/(25*TB),N/(25*TB))'", "-fps_mode", "vfr",
                      "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-bf", "3", "-c:a", "copy", str(uneven)], check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.check_splice(uneven, "uneven")

    def test_x265_mkv_and_webm(self):
        cases = [("x265.mp4", "libx265", "aac", ("-preset", "ultrafast", "-x265-params", "log-level=error:bframes=3")),
                 ("h264.mkv", "libx264", "aac", ("-preset", "ultrafast", "-crf", "18", "-bf", "3")),
                 ("vp9.webm", "libvpx-vp9", "libopus", ("-deadline", "realtime", "-cpu-used", "8", "-b:v", "0", "-crf", "27")),
                 ("vp8.webm", "libvpx", "libopus", ("-deadline", "realtime", "-b:v", "2M"))]
        for filename, codec, audio, extra in cases:
            with self.subTest(filename=filename):
                old = self.root / filename
                result = encode_with_beep(self.raw, old, codec, audio, extra)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                self.check_splice(old, Path(filename).stem)

    def test_nvenc_when_a_hardware_encoder_is_available(self):
        old = self.root / "nvenc.mp4"
        result = encode_with_beep(self.raw, old, "h264_nvenc", extra=("-preset", "p1", "-bf", "3"))
        if result.returncode:
            self.skipTest("ffmpeg h264_nvenc is listed but no usable NVIDIA encoder is available")
        self.check_splice(old, "nvenc")


if __name__ == "__main__":
    unittest.main()
