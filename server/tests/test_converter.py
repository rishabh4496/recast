"""Backend video conversion routes, encoder recipes and worker cleanup."""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.converter import (
    Converter,
    ConvertJob,
    ConvertRequest,
    _target_bitrate,
    build_encoder_args,
    detect_capabilities,
    estimate,
    probe_video,
    select_encoder,
)
from server.remote import phone_route_allowed
from server.settings import AppSettings
from server.tests.test_api import ApiCase


def _run(*args):
    subprocess.run(args, check=True, capture_output=True, timeout=45)


def _video(path: Path, *, height=240, audio=False):
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            f"testsrc=size=320x{height}:rate=12:duration=3"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3"]
    args += ["-map", "0:v:0"]
    if audio:
        args += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "96k"]
    else:
        args += ["-an"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv444p",
             "-t", "3", str(path)]
    _run(*args)


class ConverterRecipesTest(unittest.TestCase):
    def setUp(self):
        self.caps = {"nvenc_av1": True, "nvenc_hevc": True, "nvenc_h264": True,
                     "svtav1": True, "x265": True, "x264": True, "vmaf": True,
                     "gpu_name": "NVIDIA GeForce RTX 4070"}
        self.info = {"width": 321, "height": 241, "fps": 30.0, "duration": 3.0,
                     "bitrate_bps": 900_000, "has_audio": True, "is_hdr": False,
                     "color_primaries": "bt709", "color_transfer": "bt709",
                     "color_space": "bt709", "color_range": "tv"}

    def test_capability_detection_reads_encoders_filters_and_gpu(self):
        def fake_run(args, **kwargs):
            text = (" V..... av1_nvenc AV1\n V....D hevc_nvenc HEVC\n V....D h264_nvenc AVC\n"
                    " V..... libsvtav1 AV1\n V....D libx265 HEVC\n V....D libx264 AVC\n"
                    if args[-1] == "-encoders" else " .. libvmaf VV->V Calculate VMAF\n")
            return SimpleNamespace(returncode=0, stdout=text, stderr="")

        with patch("server.converter.subprocess.run", side_effect=fake_run):
            caps = detect_capabilities(SimpleNamespace(gpu_name="Test GPU"))
        self.assertEqual(caps, {"nvenc_av1": True, "nvenc_hevc": True, "nvenc_h264": True,
                                "svtav1": True, "x265": True, "x264": True,
                                "vmaf": True, "gpu_name": "Test GPU"})

    def test_encoder_recipes_use_correct_formats_tags_filters_and_color(self):
        cases = [("everywhere", "hevc_nvenc", "p010le", "hvc1"),
                 ("smallest", "av1_nvenc", "p010le", "av01"),
                 ("older", "h264_nvenc", "yuv420p", "avc1")]
        for preset, key, pixel, tag in cases:
            spec = select_encoder(preset, self.caps)
            args = build_encoder_args(spec, self.info, 24, smooth_gradients=True, preset=preset)
            self.assertIn(pixel, args)
            self.assertIn(tag, args)
            self.assertIn("+faststart", args)
            self.assertIn("-spatial-aq", args)
            self.assertNotIn("-temporal-aq", args)
            vf = args[args.index("-vf") + 1]
            self.assertIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", vf)
            self.assertIn("hqdn3d=1.2:1.2:3:3,gradfun=1.2:8", vf)
            self.assertNotIn("cas", vf)
            self.assertIn("bt709", args)

        svt = build_encoder_args(select_encoder("smallest", {**self.caps, "nvenc_av1": False}), self.info,
                                 28, preset="smallest")
        x265 = build_encoder_args(select_encoder("everywhere", {**self.caps, "nvenc_hevc": False}), self.info,
                                  23, preset="everywhere")
        self.assertIn("yuv420p10le", svt)
        self.assertIn("av01", svt)
        self.assertIn("yuv420p10le", x265)
        self.assertIn("hvc1", x265)

        av1_spec = select_encoder("smallest", self.caps)
        av1_args = build_encoder_args(av1_spec, self.info, 31, preset="smallest")
        self.assertEqual(av1_spec.profile, "")
        self.assertNotIn("-profile:v", av1_args)

    def test_svtav1_target_size_uses_private_rate_control_parameter(self):
        args = build_encoder_args(select_encoder("smallest", {**self.caps, "nvenc_av1": False}),
                                  self.info, 28, video_bps=750_000, audio_bps=128_000)
        self.assertNotIn("-rc", args)
        self.assertEqual(args[args.index("-svtav1-params") + 1], "tune=0:rc=1")
        self.assertEqual(args[args.index("-b:v") + 1], "750000")

    def test_convert_schemas_match_typescript_keys_and_types(self):
        request = ConvertRequest(source_kind="target", source_id="target-id", target_mb=8.0)
        job = ConvertJob(request, Path("clip.mp4"), "clip", "target-id", 1200)
        job_info = job.info()
        job_types = {
            "id": str, "name": str, "source_kind": str, "source_id": str,
            "preset": str, "goal": str, "target_mb": (int, float),
            "max_shrink": bool, "smooth_gradients": bool, "state": str,
            "stage": str, "message": str, "progress": (int, float),
            "input_bytes": int, "output_bytes": (type(None), int), "vmaf": (type(None), float),
            "encoder": (type(None), str), "chosen_cq": (type(None), int),
            "warning": (type(None), str), "result": (type(None), str), "replaces": (type(None), str),
            "created": (int, float), "elapsed": (int, float),
        }
        self.assertEqual(set(job_info), set(job_types))
        for key, expected in job_types.items():
            if isinstance(expected, type):
                self.assertIs(type(job_info[key]), expected)
            else:
                self.assertIsInstance(job_info[key], expected)
        self.assertIsNone(job_info["output_bytes"])
        self.assertEqual(job_info["stage"], "waiting")

        info = {**self.info, "duration": 3.0, "size_bytes": 1200, "width": 321, "height": 241,
                "fps": 30.0, "codec": "h264", "is_hdr": False}
        estimate_info = estimate(info, request, self.caps)
        estimate_types = {
            "input_bytes": int, "duration": (int, float), "width": int, "height": int,
            "fps": (int, float), "codec": str, "is_hdr": bool, "has_audio": bool,
            "encoder_label": str, "estimated_bytes": int, "estimated_ratio": (int, float),
            "warning": (type(None), str),
        }
        self.assertEqual(set(estimate_info), set(estimate_types))
        for key, expected in estimate_types.items():
            self.assertIsInstance(estimate_info[key], expected)

        capability_types = {"nvenc_av1": bool, "nvenc_hevc": bool, "nvenc_h264": bool,
                            "svtav1": bool, "x265": bool, "x264": bool, "vmaf": bool,
                            "gpu_name": (type(None), str)}
        self.assertEqual(set(self.caps), set(capability_types))
        for key, expected in capability_types.items():
            self.assertIsInstance(self.caps[key], expected)

    def test_hdr_is_preserved_except_for_older_screens(self):
        hdr = {**self.info, "is_hdr": True, "color_primaries": "bt2020",
               "color_transfer": "smpte2084", "color_space": "bt2020nc", "color_range": "pc"}
        preserved = build_encoder_args(select_encoder("everywhere", self.caps), hdr, 27, preset="everywhere")
        self.assertEqual(preserved[preserved.index("-color_primaries") + 1], "bt2020")
        self.assertEqual(preserved[preserved.index("-color_trc") + 1], "smpte2084")
        self.assertEqual(preserved[preserved.index("-colorspace") + 1], "bt2020nc")
        self.assertEqual(preserved[preserved.index("-color_range") + 1], "pc")
        older = build_encoder_args(select_encoder("older", self.caps), hdr, 22, preset="older")
        self.assertEqual(older[older.index("-color_primaries") + 1], "bt709")

    def test_higher_quality_estimate_allows_larger_output_than_auto(self):
        info = {**self.info, "duration": 60.0, "size_bytes": 1024 ** 3,
                "width": 1920, "height": 1080, "codec": "h264", "has_audio": True}
        auto = ConvertRequest(source_kind="target", source_id="clip.mp4", preset="smallest", goal="auto")
        higher = ConvertRequest(source_kind="target", source_id="clip.mp4", preset="smallest",
                                goal="max_quality", max_shrink=True)
        self.assertGreater(estimate(info, higher, self.caps)["estimated_bytes"],
                           estimate(info, auto, self.caps)["estimated_bytes"])

    def test_target_bitrate_reserves_audio_and_container_space(self):
        req = ConvertRequest(source_kind="result", source_id="clip recast 20260101-000000.mp4",
                             goal="target_size", target_mb=1)
        video_bps, audio_bps = _target_bitrate(req, {"duration": 10, "has_audio": True})
        self.assertEqual(audio_bps, 128_000)
        self.assertEqual(video_bps, int((1024 * 1024 * 8 / 10) * 0.985 - 128_000))
        args = build_encoder_args(select_encoder("everywhere", {"nvenc_hevc": False, "x265": True}),
                                  {"width": 320, "height": 240, "fps": 30, "has_audio": True, "audio_count": 2,
                                   "is_hdr": False}, 23, video_bps=video_bps, audio_bps=audio_bps)
        self.assertEqual(args[args.index("-b:a") + 1], "64000")

    def test_conversion_keeps_all_audio_tracks_and_channel_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "multi-audio.mkv", root / "converted.mp4"
            _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=12:duration=3",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                 "-f", "lavfi", "-i", "anullsrc=channel_layout=5.1:sample_rate=48000:duration=3",
                 "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
                 "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn",
                 "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p",
                 "-c:a:0", "aac", "-ac:a:0", "2", "-b:a:0", "96k",
                 "-c:a:1", "pcm_s16le", "-ac:a:1", "6", "-t", "3", str(source))

            info = probe_video(source)
            self.assertEqual(info["audio_count"], 2)
            spec = select_encoder("older", {"nvenc_h264": False, "x264": True})
            args = build_encoder_args(spec, info, 24, preset="older")
            self.assertEqual(args[args.index("-b:a:1") + 1], "384000")
            self.assertNotIn("-b:a:0", args)
            _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), *args, str(output))

            found = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries",
                 "stream=codec_type,codec_name,channels:stream_tags=language", "-of", "json", str(output)],
                check=True, capture_output=True, text=True, timeout=20)
            streams = json.loads(found.stdout)["streams"]
            audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
            self.assertEqual([stream["codec_name"] for stream in audio], ["aac", "aac"])
            self.assertEqual([stream["channels"] for stream in audio], [2, 6])
            self.assertEqual([stream.get("tags", {}).get("language") for stream in audio], ["eng", "jpn"])

    def test_score_result_limits_result_duration_and_uses_shortest_vmaf(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            converter = Converter.__new__(Converter)
            job = ConvertJob(ConvertRequest(source_kind="result", source_id="clip.mp4"),
                             Path("clip.mp4"), "clip", None, 1)
            calls = []

            def fake_run(current_job, args, cwd=None, **kwargs):
                calls.append((args, cwd))
                (folder / "v9.json").write_text(
                    json.dumps({"pooled_metrics": {"vmaf": {"mean": 88.5}}}), encoding="utf-8")

            converter._run = fake_run
            score = converter._score_result(job, folder / "result.mp4", folder / "reference.mkv",
                                            {"fps": 30.0}, folder, 9, 1.25, 2.5)

        self.assertEqual(score, 88.5)
        args, _ = calls[0]
        result_index = args.index(str(folder / "result.mp4"))
        self.assertEqual(args[result_index - 5:result_index],
                         ["-ss", "1.250000", "-t", "2.500000", "-i"])
        graph = args[args.index("-filter_complex") + 1]
        self.assertIn(":n_threads=4:shortest=1", graph)

    def test_score_smooths_reference_only_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            spec = select_encoder("smallest", self.caps)
            graphs = {}
            for smooth in (False, True):
                job = ConvertJob(ConvertRequest(source_kind="result", source_id="clip.mp4",
                                                smooth_gradients=smooth),
                                 Path("clip.mp4"), "clip", None, 1)
                converter = Converter.__new__(Converter)

                def fake_run(current_job, args, cwd=None, **kwargs):
                    (folder / "v2.json").write_text(
                        json.dumps({"pooled_metrics": {"vmaf": {"mean": 95.0}}}), encoding="utf-8")
                    graphs[smooth] = args[args.index("-filter_complex") + 1]

                converter._run = fake_run
                with patch.object(converter, "_encode_with_fallback", return_value=spec):
                    converter._score(job, folder / "reference.mkv", self.info, spec, 28, folder, 2)

        smoothing = "hqdn3d=1.2:1.2:3:3,gradfun=1.2:8"
        self.assertNotIn(smoothing, graphs[False])
        self.assertIn("[1:v]scale=trunc(iw/2)*2:trunc(ih/2)*2," + smoothing, graphs[True])

    def test_a_sample_that_fails_beside_others_runs_again_alone_on_the_same_encoder(self):
        converter = Converter.__new__(Converter)
        converter.lock = threading.RLock()
        converter.publish = lambda job: None
        spec = select_encoder("everywhere", self.caps)
        job = ConvertJob(ConvertRequest(source_kind="result", source_id="clip.mp4"), Path("clip.mp4"), "clip", None, 1)
        refused, calls = set(), []

        def score(current_job, sample, info, current, q, folder, index, video_bps=None, fall_back=True):
            calls.append((index, fall_back))
            if index == 1 and index not in refused:     # no free NVENC session for this one
                refused.add(index)
                raise RuntimeError("OpenEncodeSessionEx failed: out of memory")
            return 99.0, current

        converter._score = score
        q, vmaf, used = converter._tune(job, self.info, spec, Path("unused"), samples=["a", "b", "c"])
        self.assertEqual((used.key, vmaf), (spec.key, 99.0))
        self.assertIn((1, True), calls)
        self.assertTrue(all(not fall_back for index, fall_back in calls if index != 1))

    @unittest.skipUnless(os.name == "nt", "Windows temp path behavior")
    def test_deep_windows_data_uses_short_temp_and_close_removes_it(self):
        with tempfile.TemporaryDirectory() as directory:
            deep_data = str(Path(directory) / ("d" * 190))
            self.assertGreater(len(str(Path(deep_data) / "convert")), 180)
            ctx = SimpleNamespace(data=deep_data, engine=None)
            with patch("server.converter.detect_capabilities", return_value={"vmaf": False}):
                converter = Converter(ctx)
            temp_path = converter.temp
            self.assertLess(len(str(temp_path)), 160)
            self.assertTrue(temp_path.exists())
            converter.close()
            self.assertFalse(temp_path.exists())


class ConverterApiTest(ApiCase):
    def test_converter_profile_settings_default_and_validation(self):
        self.assertEqual(AppSettings().converter_profile, "a")
        self.assertEqual(AppSettings.model_validate({"threads": 3}).converter_profile, "a")
        self.assertEqual(self.client.get("/api/settings").json()["converter_profile"], "a")

        for profile in ("a", "b", "c"):
            response = self.client.patch("/api/settings", json={"converter_profile": profile})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["converter_profile"], profile)

        rejected = self.client.patch("/api/settings", json={"converter_profile": "invalid"})
        self.assertEqual(rejected.status_code, 422)

    def make_target(self, *, height=240, audio=False, name="clip.mp4"):
        folder = Path(self.dir.name) / "synthetic"
        folder.mkdir(exist_ok=True)
        path = folder / name
        _video(path, height=height, audio=audio)
        response = self.client.post("/api/targets", files=[("files", (name, path.read_bytes(), "video/mp4"))])
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()[0], path

    def wait_convert(self, job_id):
        for _ in range(1200):
            response = self.client.get("/api/convert/jobs")
            self.assertEqual(response.status_code, 200)
            job = next(item for item in response.json() if item["id"] == job_id)
            if job["state"] in ("done", "cancelled", "error"):
                return job
            time.sleep(0.05)
        self.fail(f"conversion did not finish: {job}")

    def start_convert(self, target, **options):
        payload = {"source_kind": "target", "source_id": target["id"], **options}
        response = self.client.post("/api/convert/jobs", json=payload)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def test_security_validation_phone_allowlist_and_event_name(self):
        target, _ = self.make_target(name="picture.mp4")
        # A real image target must be refused by conversion.
        image = self.upload("targets", "still.png").json()[0]
        bad = self.client.post("/api/convert/jobs", json={"source_kind": "target", "source_id": image["id"]})
        self.assertEqual(bad.status_code, 422)
        traversal = self.client.post("/api/convert/estimate", json={"source_kind": "result", "source_id": "../outside.mp4"})
        self.assertEqual(traversal.status_code, 404)
        result_image = self.client.app.state.context.saved.output / "still recast 20261230-010101.png"
        result_image.write_bytes(b"image")
        rejected = self.client.post("/api/convert/jobs", json={"source_kind": "result", "source_id": result_image.name})
        self.assertEqual(rejected.status_code, 422)
        missing_size = self.client.post("/api/convert/estimate", json={
            "source_kind": "target", "source_id": target["id"], "goal": "target_size"})
        self.assertEqual(missing_size.status_code, 422)
        routes = [("GET", "/api/convert/capabilities"), ("POST", "/api/convert/estimate"),
                  ("GET", "/api/convert/jobs"), ("POST", "/api/convert/jobs"),
                  ("POST", "/api/convert/jobs/abc/cancel"), ("DELETE", "/api/convert/jobs/abc")]
        for method, path in routes:
            self.assertTrue(phone_route_allowed(method, path), f"{method} {path}")
        ctx, converter = self.client.app.state.context, self.client.app.state.converter
        events = []
        req = ConvertRequest(source_kind="target", source_id=target["id"])
        job = ConvertJob(req, Path("clip.mp4"), "clip", target["id"], 100)
        with patch.object(ctx, "publish", side_effect=events.append):
            converter.publish(job)
        self.assertEqual(events[0]["type"], "convert_job")
        self.assertNotEqual(events[0]["type"], "converting")

    def test_estimate_warning_text_for_size_and_hdr(self):
        target, source = self.make_target(height=240, name="estimate.mp4")
        ctx, converter = self.client.app.state.context, self.client.app.state.converter
        info = {**probe_video(source), "duration": 300.0, "size_bytes": 20 * 1024 * 1024}
        tiny = ConvertRequest(source_kind="target", source_id=target["id"], goal="target_size", target_mb=1.0)
        self.assertIn("may look soft", converter_estimate(converter, info, tiny)["warning"])
        large = ConvertRequest(source_kind="target", source_id=target["id"], goal="target_size",
                               target_mb=21.0)
        self.assertIn("already close to or larger", converter_estimate(converter, info, large)["warning"])
        hdr_info = {**info, "is_hdr": True}
        older = ConvertRequest(source_kind="target", source_id=target["id"], preset="older")
        self.assertIn("Older screens mode", converter_estimate(converter, hdr_info, older)["warning"])

    def test_synthetic_audio_and_odd_video_convert_with_each_preset(self):
        audio, _ = self.make_target(audio=True, name="with-audio.mp4")
        odd, odd_path = self.make_target(height=241, audio=False, name="odd-height.mp4")
        self.assertEqual(probe_video(odd_path)["height"], 241)
        cases = [(audio, {"preset": "everywhere", "goal": "auto"}),
                 (odd, {"preset": "smallest", "goal": "auto", "max_shrink": True}),
                 (odd, {"preset": "older", "goal": "target_size", "target_mb": 1.0})]
        for target, options in cases:
            with self.subTest(preset=options["preset"], goal=options["goal"]):
                job = self.wait_convert(self.start_convert(target, **options)["id"])
                self.assertEqual(job["state"], "done", job)
                self.assertGreater(job["output_bytes"], 0)
                self.assertEqual(job["stage"], "done")
                self.assertIsInstance(job["elapsed"], (int, float))
                self.assertIsInstance(job["encoder"], str)
                if options["goal"] == "target_size":
                    self.assertIsNone(job["chosen_cq"])
                else:
                    self.assertIsInstance(job["chosen_cq"], int)
                self.assertTrue(job["result"].endswith(".mp4"))
                self.assertIsNotNone(job["vmaf"])
                saved = self.client.get("/api/results/" + job["result"])
                self.assertEqual(saved.status_code, 200)
                output_path = self.client.app.state.context.saved.output / job["result"]
                data = output_path.read_bytes()
                self.assertGreater(data.find(b"moov"), -1)
                self.assertLess(data.find(b"moov"), data.find(b"mdat"))
                final = probe_video(output_path)
                self.assertGreater(final["frames"], 0)
                if target["id"] == audio["id"]:
                    self.assertTrue(final["has_audio"])
                else:
                    self.assertEqual(final["width"] % 2, 0)
                    self.assertEqual(final["height"] % 2, 0)

    def test_nvenc_failure_falls_back_to_cpu_encoder(self):
        target, _ = self.make_target(name="fallback.mp4")
        converter = self.client.app.state.converter
        converter.caps.update(nvenc_hevc=True, x265=True, vmaf=False)
        original_run = converter._run
        failed = threading.Event()

        def reject_nvenc(job, args, cwd=None, **kwargs):
            if "hevc_nvenc" in args:
                failed.set()
                raise RuntimeError("mock NVENC failure")
            return original_run(job, args, cwd, **kwargs)

        with patch.object(converter, "_run", side_effect=reject_nvenc):
            job = self.wait_convert(self.start_convert(target, preset="everywhere", goal="target_size", target_mb=1)["id"])
        self.assertTrue(failed.is_set())
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["encoder"], "HEVC 10-bit (CPU)")
        self.assertGreater(job["output_bytes"], 0)

    def test_cancel_cleans_per_job_temp_directory(self):
        target, _ = self.make_target(name="cancel.mp4")
        converter = self.client.app.state.converter
        entered, release = threading.Event(), threading.Event()
        original_run = converter._run

        def paused(job, args, cwd=None, **kwargs):
            entered.set()
            release.wait(10)
            if job.cancelled:
                from server.converter import Stopped
                raise Stopped
            return original_run(job, args, cwd, **kwargs)

        with patch.object(converter, "_run", side_effect=paused):
            accepted = self.start_convert(target, goal="target_size", target_mb=1)
            self.assertTrue(entered.wait(5))
            target_obj = self.client.app.state.context.targets[target["id"]]
            self.assertTrue(converter.uses(target_obj))
            self.assertEqual(self.client.delete(f"/api/targets/{target['id']}").status_code, 409)
            self.assertEqual(self.client.delete(f"/api/convert/jobs/{accepted['id']}").status_code, 409)
            cancelled = self.client.post(f"/api/convert/jobs/{accepted['id']}/cancel")
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            release.set()
            final = self.wait_convert(accepted["id"])
        self.assertEqual(final["state"], "cancelled")
        self.assertEqual(list(converter.temp.iterdir()), [])
        self.assertEqual(self.client.delete(f"/api/convert/jobs/{accepted['id']}").status_code, 204)
        self.assertEqual(self.client.delete(f"/api/convert/jobs/{accepted['id']}").status_code, 404)

    def test_result_cannot_be_deleted_while_its_conversion_is_running(self):
        output = self.client.app.state.context.saved.output
        output.mkdir(parents=True, exist_ok=True)
        name = "clip recast 20270101-010101.mp4"
        source = output / name
        _video(source)
        converter = self.client.app.state.converter
        entered, release = threading.Event(), threading.Event()

        def paused(job, folder):
            entered.set()
            release.wait(5)
            from server.converter import Stopped
            raise Stopped

        with patch.object(converter, "_make", side_effect=paused):
            accepted = self.client.post("/api/convert/jobs", json={
                "source_kind": "result", "source_id": name, "goal": "target_size", "target_mb": 1,
            }).json()
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.client.delete(f"/api/results/{name}").status_code, 409)
            self.assertEqual(self.client.delete("/api/results").status_code, 409)
            self.assertTrue(source.is_file())
            release.set()
            self.assertEqual(self.wait_convert(accepted["id"])["state"], "cancelled")


def converter_estimate(converter, info, request):
    from server.converter import estimate
    return estimate(info, request, converter.caps)


if __name__ == "__main__":
    unittest.main()
