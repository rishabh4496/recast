"""Small real-media checks for the editor API. No models or GPU are involved."""
import hashlib
import json
import subprocess
import tempfile
import threading
import time
import unittest
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from server.editor import Part, Stopped, change_picture, part_size, real_times, whole
from server.media import open_target
from server.tests.test_api import ApiCase


def run(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout


def number_frame(number, width, height):
    frame = np.empty((height, width, 3), np.uint8)
    frame[:] = (48, 112, 176)
    block = width // 16
    for bit in range(16):
        frame[:height // 4, bit * block:(bit + 1) * block] = 255 if number >> bit & 1 else 0
    return frame


class EditorTest(ApiCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_dir = tempfile.TemporaryDirectory()
        root = Path(cls.fixture_dir.name)
        cls.clips = {
            "a.mp4": cls.make_clip(root / "a.mp4", 96, 64, "12", 48, True),
            "tall.mp4": cls.make_clip(root / "tall.mp4", 80, 120, "10", 30, False),
        }
        music = root / "music.m4a"
        run("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
            "sine=frequency=660:sample_rate=48000:duration=0.24", "-c:a", "aac", str(music))
        cls.music = music.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.fixture_dir.cleanup()

    @staticmethod
    def make_clip(path, width, height, rate, count, sound, tags=()):
        duration = count / Fraction(rate)
        command = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                   "-s", f"{width}x{height}", "-r", rate, "-i", "-"]
        if sound:
            command += ["-f", "lavfi", "-i",
                        f"aevalsrc='if(lt(mod(t,1),0.08),0.65*sin(2*PI*880*t),0)':s=48000:d={float(duration)}"]
        command += ["-map", "0:v:0", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10",
                    "-pix_fmt", "yuv420p", *tags]
        if sound:
            command += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"]
        command += [str(path)]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for index in range(count):
                process.stdin.write(number_frame(index, width, height).tobytes())
            process.stdin.close()
            error = process.stderr.read()
            if process.wait():
                raise AssertionError(error.decode(errors="replace"))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stderr.close()
        return path.read_bytes()

    def upload_clip(self, name="a.mp4"):
        response = self.upload("targets", name, self.clips[name])
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()[0]

    def upload_music(self):
        response = self.client.post("/api/editor/sounds", files=[("files", ("music.m4a", self.music))])
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()[0]["id"]

    def start_edit(self, parts, **options):
        response = self.client.post("/api/edits", json={"parts": parts, **options})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def wait_edit(self, job, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            info = next((one for one in self.client.get("/api/edits").json() if one["id"] == job["id"]), None)
            if info and info["state"] in ("done", "cancelled", "error"):
                return info
            time.sleep(0.01)
        self.fail(f"edit did not finish: {job}")

    def result(self, job):
        info = self.wait_edit(job)
        self.assertEqual(info["state"], "done", info)
        response = self.client.get(f"/api/results/{info['result']}")
        self.assertEqual(response.status_code, 200)
        return info["result"], response.content

    @staticmethod
    def video_frames(data, suffix):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"result.{suffix}"
            path.write_bytes(data)
            info = json.loads(run("ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(path)))
            video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
            width, height = video["width"], video["height"]
            raw = run("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                      "-f", "rawvideo", "-pix_fmt", "bgr24", "-")
            frames = np.frombuffer(raw, np.uint8).reshape(-1, height, width, 3)
            return frames, int(video["nb_read_frames"]), info

    @staticmethod
    def number(frame):
        height, width = frame.shape[:2]
        row = height // 8
        return sum((int(frame[row, int((bit + 0.5) * width / 16)].mean() > 127) << bit) for bit in range(16))

    @staticmethod
    def audio(data, suffix):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"result.{suffix}"
            path.write_bytes(data)
            raw = run("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "48000",
                      "-f", "f32le", "-")
            return np.frombuffer(raw, np.float32)

    def test_sizes_round_like_the_page(self):
        video = SimpleNamespace(width=101, height=64)      # 0.5 of 101 is a tie: a half always goes up
        self.assertEqual(part_size(Part(target_id="v", start=0, end=1, crop=(0, 0, 0.5, 1)), video), (51, 64))
        self.assertEqual([2 * whole(side / 2) for side in (1001, 1003, 1921)], [1002, 1004, 1922])

    def test_cut_join_speed_and_exact_part_lengths(self):
        a = self.upload_clip()
        cut = self.start_edit([{"target_id": a["id"], "start": 2, "end": 7},
                               {"target_id": a["id"], "start": 14, "end": 20}])
        _, data = self.result(cut)
        frames, count, _ = self.video_frames(data, "mp4")
        self.assertEqual(count, 11)
        self.assertEqual([self.number(frame) for frame in frames], [2, 3, 4, 5, 6, 14, 15, 16, 17, 18, 19])

        tall = self.upload_clip("tall.mp4")
        joined = self.start_edit([{"target_id": a["id"], "start": 0, "end": 12}, {"target_id": tall["id"]}])
        _, data = self.result(joined)
        frames, count, info = self.video_frames(data, "mp4")
        self.assertEqual(count, 48)
        self.assertEqual((frames.shape[2], frames.shape[1]), (96, 64))
        self.assertEqual(self.number(frames[0]), 0)
        self.assertEqual(self.number(frames[12]), 0, "the second, silent, differently sized clip starts here")
        self.assertTrue(any(stream["codec_type"] == "audio" for stream in info["streams"]))

        for speed, expected in ((0.25, 96), (0.5, 48), (2, 12), (4, 6)):
            with self.subTest(speed=speed):
                job = self.start_edit([{"target_id": a["id"], "start": 0, "end": 24, "speed": speed}])
                _, data = self.result(job)
                frames, count, _ = self.video_frames(data, "mp4")
                self.assertEqual(count, expected)
                self.assertEqual(len(frames), expected)
                values = [self.number(frame) for frame in frames[:8]]
                self.assertEqual(values[:4], [0] * 4 if speed == 0.25 else
                                 ([0, 0, 1, 1] if speed == 0.5 else
                                  ([0, 2, 4, 6] if speed == 2 else [0, 4, 8, 12])))

    def test_sound_alignment_volume_mute_and_music_looping(self):
        a = self.upload_clip()
        parts = [{"target_id": a["id"], "start": start, "end": start + 12} for start in (0, 12, 24)]
        _, data = self.result(self.start_edit(parts))
        samples = self.audio(data, "mp4")
        active = np.abs(samples) > 0.14
        starts, last = [], -100000
        for index in np.flatnonzero(active):
            if index - last > 4800:
                starts.append(index / 48000)
            last = index
        self.assertEqual(len(starts), 3)
        for actual, expected in zip(starts, (0, 1, 2)):
            self.assertLess(abs(actual - expected), 0.03)

        _, normal = self.result(self.start_edit([{"target_id": a["id"], "end": 12}]))
        _, quiet = self.result(self.start_edit([{"target_id": a["id"], "end": 12, "volume": 0.5}]))
        self.assertAlmostEqual(np.sqrt(np.mean(self.audio(quiet, "mp4") ** 2)) /
                               np.sqrt(np.mean(self.audio(normal, "mp4") ** 2)), 0.5, delta=0.12)
        _, muted = self.result(self.start_edit([{"target_id": a["id"], "end": 12}], keep_sound=False))
        self.assertNotIn("audio", [stream["codec_type"] for stream in self.video_frames(muted, "mp4")[2]["streams"]])

        tall = self.upload_clip("tall.mp4")
        sound_id = self.upload_music()
        for loop, threshold in ((True, 0.03), (False, 0.005)):
            with self.subTest(loop=loop):
                _, music = self.result(self.start_edit([{"target_id": tall["id"]}], keep_sound=False,
                                                        music={"sound_id": sound_id, "loop": loop}))
                audio = self.audio(music, "mp4")
                later = np.sqrt(np.mean(audio[int(1.0 * 48000):int(1.2 * 48000)] ** 2))
                if loop:
                    self.assertGreater(later, threshold)
                else:
                    self.assertLess(later, threshold)

    def test_edits_keep_ordinal_audio_tracks_and_silence_missing_tracks(self):
        root = Path(self.fixture_dir.name)

        def make(path, frequencies, stereo=False):
            args = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=96x64:rate=12:duration=1"]
            for frequency in frequencies:
                args += ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=1"]
            args += ["-map", "0:v:0"]
            args += [arg for index in range(len(frequencies)) for arg in ("-map", f"{index + 1}:a:0")]
            args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
            for index in range(len(frequencies)):
                args += [f"-c:a:{index}", "aac"]
                if stereo:
                    args += [f"-ac:a:{index}", "2"]
            args.append(str(path))
            run(*args)

        dual, single = root / "dual-edit.mp4", root / "single-edit.mp4"
        make(dual, (440, 880))
        make(single, (550,), stereo=True)
        first = self.upload("targets", dual.name, dual.read_bytes()).json()[0]
        second = self.upload("targets", single.name, single.read_bytes()).json()[0]
        _, data = self.result(self.start_edit([{"target_id": first["id"], "end": 6},
                                               {"target_id": second["id"], "end": 6}]))
        _, _, info = self.video_frames(data, "mp4")
        audio_streams = [stream for stream in info["streams"] if stream["codec_type"] == "audio"]
        self.assertEqual(len(audio_streams), 2)
        self.assertEqual([stream["channel_layout"] for stream in audio_streams], ["stereo", "stereo"])

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "edited.mp4"
            output.write_bytes(data)

            def rms(track, start, end):
                raw = run("ffmpeg", "-v", "error", "-i", str(output), "-map", f"0:a:{track}", "-ac", "1",
                          "-ar", "48000", "-f", "f32le", "-")
                samples = np.frombuffer(raw, np.float32)
                return float(np.sqrt(np.mean(samples[int(start * 48000):int(end * 48000)] ** 2)))

            self.assertGreater(rms(1, 0.1, 0.4), 0.04)
            self.assertLess(rms(1, 0.6, 0.9), 0.01)
            self.assertGreater(rms(0, 0.6, 0.9), 0.04)

    def test_picture_changes_fit_sizes_and_all_formats(self):
        a = self.upload_clip()
        target_path = Path(self.dir.name, "uploads", a["id"], f"{a['id']}.mp4")
        target = open_target(a["id"], a["name"], target_path)
        cases = [
            {"turn": 90}, {"turn": 180}, {"turn": 270}, {"mirror": True}, {"flip": True},
            {"turn": 90, "mirror": True, "flip": True, "crop": [0.125, 0.125, 0.75, 0.75]},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                part = {"target_id": a["id"], "start": 3, "end": 4, **changes}
                _, data = self.result(self.start_edit([part]))
                frame = self.video_frames(data, "mp4")[0][0]
                expected = change_picture(target.frame(3), Part(target_id=a["id"], **changes))
                self.assertEqual(frame.shape[:2], expected.shape[:2])
                self.assertLess(float(np.abs(frame.astype(np.int16) - expected.astype(np.int16)).mean()), 9)

        for fit in ("bars", "fill"):
            with self.subTest(fit=fit):
                _, data = self.result(self.start_edit([{"target_id": a["id"], "end": 1}], width=64, height=96, fit=fit))
                frame = self.video_frames(data, "mp4")[0][0]
                self.assertEqual(frame.shape[:2], (96, 64))
                bottom = frame[-1, 32].mean()
                self.assertLess(bottom, 5) if fit == "bars" else self.assertGreater(bottom, 30)

        for fmt in ("mp4", "webm", "gif"):
            with self.subTest(format=fmt):
                name, data = self.result(self.start_edit([{"target_id": a["id"], "end": 6}], format=fmt,
                                                          width=64, height=48))
                self.assertTrue(name.endswith(f".{fmt}"))
                self.assertEqual(self.video_frames(data, fmt)[1], 6)
        for fmt in ("png", "jpg", "webp"):
            with self.subTest(photo_format=fmt):
                photo = self.upload("targets", "photo.png").json()[0]
                name, data = self.result(self.start_edit([{"target_id": photo["id"], "turn": 90}], format=fmt))
                decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                self.assertTrue(name.endswith(f".{fmt}"))
                self.assertEqual(decoded.shape[:2], (120, 80))

    def test_animations_keep_every_frame(self):
        pictures = [Image.fromarray(number_frame(index, 96, 64)[:, :, ::-1]) for index in range(8)]
        for name in ("moving.gif", "moving.webp"):
            with self.subTest(name=name):
                data = BytesIO()
                pictures[0].save(data, name[7:], save_all=True, append_images=pictures[1:], loop=0,
                                 duration=[50, 50, 250, 50, 50, 50, 500, 50], **({"lossless": True} if name.endswith("webp") else {}))
                target = self.upload("targets", name, data.getvalue()).json()[0]
                if name.endswith("webp"):
                    self.assertAlmostEqual(target["fps"], 8 / 1.05, 1)
                for start, end in ((0, 8), (2, 6), (7, 8)):
                    _, content = self.result(self.start_edit([{"target_id": target["id"], "start": start, "end": end}]))
                    self.assertEqual([self.number(frame) for frame in self.video_frames(content, "mp4")[0]], list(range(start, end)))

    def test_color_is_preserved_for_tagged_and_untagged_sources(self):
        root = Path(self.fixture_dir.name)
        specs = (("tagged.mp4", 1280, 720, ("-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709")),
                 ("hd-untagged.mp4", 1280, 720, ()), ("small-untagged.mp4", 320, 180, ()))
        for name, width, height, tags in specs:
            source_data = self.make_clip(root / name, width, height, "10", 2, False, tags)
            upload = self.upload("targets", name, source_data).json()[0]
            target = open_target(upload["id"], name, Path(self.dir.name, "uploads", upload["id"],
                                                           f"{upload['id']}.mp4"))
            _, data = self.result(self.start_edit([{"target_id": upload["id"], "end": 1}], width=width, height=height))
            rendered = self.video_frames(data, "mp4")[0][0]
            expected = target.frame(0)
            with self.subTest(name=name):
                self.assertEqual(rendered.shape, expected.shape)
                self.assertLess(float(np.abs(rendered.astype(np.int16) - expected.astype(np.int16)).mean()), 6)

    def test_cancel_while_running_and_waiting_cleans_up_and_queue_recovers(self):
        a = self.upload_clip()
        editor = self.client.app.state.editor
        entered, release = threading.Event(), threading.Event()

        def hold(job, part, target, path, chain, rate, count, progress):
            entered.set()
            while not release.wait(0.01):
                if job.cancelled:
                    raise Stopped()

        with patch.object(editor, "_video", hold):
            running = self.start_edit([{"target_id": a["id"], "end": 48}])
            self.assertTrue(entered.wait(2), "first edit did not reach the renderer")
            waiting = self.start_edit([{"target_id": a["id"], "end": 12}])
            self.assertEqual(self.client.delete(f"/api/targets/{a['id']}").status_code, 409)
            self.client.post(f"/api/edits/{waiting['id']}/cancel")
            self.client.post(f"/api/edits/{running['id']}/cancel")
            release.set()
            self.assertEqual(self.wait_edit(running)["state"], "cancelled")
            self.assertEqual(self.wait_edit(waiting)["state"], "cancelled")

        self.assertEqual(self.client.get("/api/results").json(), [])
        self.assertEqual(list(Path(self.dir.name, "jobs").iterdir()), [])
        self.assertEqual(self.client.delete(f"/api/targets/{a['id']}").status_code, 204)
        next_clip = self.upload_clip()
        _, _ = self.result(self.start_edit([{"target_id": next_clip["id"], "end": 2}]))
        self.assertEqual(list(Path(self.dir.name, "jobs").iterdir()), [])

    def test_a_stop_at_the_last_moment_saves_nothing(self):
        a = self.upload_clip()
        editor = self.client.app.state.editor
        make = editor._make

        def make_and_stop(job, folder):
            result = make(job, folder)
            editor.cancel(job)
            return result

        with patch.object(editor, "_make", make_and_stop):
            self.assertEqual(self.wait_edit(self.start_edit([{"target_id": a["id"], "end": 3}]))["state"], "cancelled")
        self.assertEqual(self.client.get("/api/results").json(), [])

    def test_a_failure_leaves_no_ffmpeg_and_no_files(self):
        a = self.upload_clip()
        editor, started = self.client.app.state.editor, []

        def fail_early(job, args, progress=None, frames=None):
            endless = ["-re", "-f", "lavfi", "-i", "testsrc", str(Path(args[-1]).with_name("busy.mp4"))]
            with editor._started(job, endless, stdout=subprocess.PIPE) as process:
                started.append(process)
                raise OSError("The disk is full")

        with patch.object(editor, "_ffmpeg", fail_early):
            info = self.wait_edit(self.start_edit([{"target_id": a["id"], "end": 3}]))
        self.assertEqual((info["state"], info["message"]), ("error", "The disk is full"))
        self.assertIsNotNone(started[0].returncode)
        self.assertEqual(list(Path(self.dir.name, "jobs").iterdir()), [])
        self.result(self.start_edit([{"target_id": a["id"], "end": 2}]))

    def test_frame_saving_result_reuse_and_input_immutability(self):
        a = self.upload_clip()
        source_path = Path(self.dir.name, "uploads", a["id"], f"{a['id']}.mp4")
        before = hashlib.sha256(source_path.read_bytes()).digest()
        part = {"target_id": a["id"], "start": 2, "end": 3, "turn": 90, "mirror": True}
        photo = self.client.post("/api/editor/frame", json={"part": part, "frame": 2, "to": "photo"})
        self.assertEqual(photo.status_code, 201, photo.text)
        photo_name = photo.json()["result"]
        self.assertEqual(cv2.imdecode(np.frombuffer(self.client.get(f"/api/results/{photo_name}").content,
                                                     np.uint8), cv2.IMREAD_COLOR).shape[:2], (96, 64))
        target = self.client.post("/api/editor/frame", json={"part": part, "frame": 2, "to": "target"})
        self.assertEqual(target.status_code, 201, target.text)
        self.assertEqual(target.json()["target"]["kind"], "image")
        face = self.client.post("/api/editor/frame", json={"part": part, "frame": 2, "to": "face"})
        self.assertEqual(face.status_code, 201, face.text)
        self.assertTrue(face.json()["sources"])

        video_name, _ = self.result(self.start_edit([{"target_id": a["id"], "end": 3}]))
        used = self.client.post(f"/api/results/{video_name}/use")
        self.assertEqual(used.status_code, 201, used.text)
        self.assertEqual(used.json()["kind"], "video")
        reused_name, _ = self.result(self.start_edit([{"target_id": used.json()["id"], "start": 1, "end": 2}]))
        self.assertTrue(reused_name.endswith(".mp4"))
        self.assertEqual(hashlib.sha256(source_path.read_bytes()).digest(), before)

    def test_validation_unknown_files_and_no_sound_upload(self):
        a = self.upload_clip()
        photo = self.upload("targets").json()[0]
        bad = [
            ({"parts": [{"target_id": a["id"], "start": 8, "end": 8}]}, 422),
            ({"parts": [{"target_id": a["id"], "start": 0, "end": 49}]}, 422),
            ({"parts": [{"target_id": photo["id"]}, {"target_id": a["id"]}]}, 422),
            ({"parts": [{"target_id": a["id"]}], "format": "png"}, 422),
            ({"parts": [{"target_id": photo["id"]}], "format": "gif"}, 422),
            ({"parts": [{"target_id": "missing"}]}, 404),
            ({"parts": [{"target_id": a["id"], "crop": [0.9, 0, 0.2, 1]}]}, 422),
            ({"parts": [{"target_id": a["id"]}], "music": {"sound_id": "missing"}}, 404),
        ]
        for body, status in bad:
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/api/edits", json=body).status_code, status)
        self.assertEqual(self.client.post("/api/editor/frame", json={"part": {"target_id": "missing"},
                                                                       "frame": 0}).status_code, 404)
        no_sound = self.client.post("/api/editor/sounds", files=[("files", ("silent.mp4", self.clips["tall.mp4"]))])
        self.assertEqual(no_sound.status_code, 400)

    def test_uneven_frame_timing_cuts_join_and_sound(self):
        root = Path(self.fixture_dir.name)
        cfr_path = root / "a.mp4"
        cfr_target = open_target("cfr", "a.mp4", cfr_path)
        self.assertIsNone(real_times(cfr_target))

        times, t = [], 0.0
        for index in range(40):
            times.append(t)
            t += (1 / 30 if index < 20 else 1 / 15) + (0.4 if index == 10 else 0.0)
        vfr_dir = root / "vfr"
        vfr_dir.mkdir(exist_ok=True)
        for index in range(40):
            cv2.imwrite(str(vfr_dir / f"f{index}.png"), number_frame(index, 96, 64))
        listing = vfr_dir / "list.txt"
        stops = [*times, t]
        listing.write_text("".join(f"file 'f{i}.png'\noption framerate 1000\nduration {stops[i + 1] - stops[i]:.6f}\n"
                                   for i in range(40)), "utf-8")
        samples = np.zeros(int((t + 0.1) * 48000), np.int16)
        for index in (5, 10, 25):
            start = int(times[index] * 48000)
            samples[start:start + 1200] = (np.sin(np.arange(1200) * 0.2) * 22000).astype(np.int16)
        wav = vfr_dir / "sound.wav"
        import wave
        with wave.open(str(wav), "wb") as handle:
            handle.setparams((1, 2, 48000, 0, "NONE", ""))
            handle.writeframes(samples.tobytes())
        vfr = vfr_dir / "vfr.mp4"
        run("ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(wav),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p", "-fps_mode", "vfr",
            "-c:a", "aac", "-b:a", "128k", str(vfr))

        upload = self.upload("targets", "vfr.mp4", vfr.read_bytes()).json()[0]
        target = open_target(upload["id"], "vfr.mp4", Path(self.dir.name, "uploads", upload["id"], f"{upload['id']}.mp4"))
        real = real_times(target)
        self.assertIsNotNone(real)
        self.assertEqual(len(real), 40)

        _, data = self.result(self.start_edit([{"target_id": upload["id"], "start": 0, "end": 40}]))
        numbers = [self.number(frame) for frame in self.video_frames(data, "mp4")[0]]
        self.assertEqual(sorted(set(numbers)), list(range(40)))     # written fast enough for the fastest stretch

        for parts in ([{"target_id": upload["id"], "start": 8, "end": 28}],
                      [{"target_id": upload["id"], "start": 8, "end": 11},
                       {"target_id": upload["id"], "start": 11, "end": 28}]):
            with self.subTest(parts=parts):
                _, data = self.result(self.start_edit(parts))
                frames, count, info = self.video_frames(data, "mp4")
                numbers = [self.number(frame) for frame in frames]
                self.assertEqual(numbers[0], 8)
                self.assertEqual(numbers[-1], 27)
                expected_duration = real[28] - real[8]
                video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
                self.assertAlmostEqual(float(video["duration"]), expected_duration, delta=0.06)
                audio = self.audio(data, "mp4")
                beeps, last = [], -100000
                for index in np.flatnonzero(np.abs(audio) > 0.14):
                    if index - last > 4800:
                        beeps.append(index / 48000)
                    last = index
                self.assertEqual(len(beeps), 2)
                for beep, frame_index in zip(beeps, (10, 25)):
                    shown = numbers.index(frame_index) * float(video["duration"]) / count
                    self.assertLess(abs(beep - shown), 1 / target.fps + 0.005)


if __name__ == "__main__":
    unittest.main()
