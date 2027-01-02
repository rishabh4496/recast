"""Round 7 regression tests for server/media.py, converter.py, editor.py, hdr.py, and quality.py."""
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
from fastapi import HTTPException

from server import converter, editor, hdr, media, quality


def _synthetic_frame(color=(80, 120, 160), size=(64, 64)):
    return np.full((size[1], size[0], 3), color, dtype=np.uint8)


class ConverterRound7Tests(unittest.TestCase):
    def test_audio_streams_rejects_non_finite_and_negative_durations(self):
        payload = {
            "streams": [
                {"codec_name": "aac", "duration": "nan"},
                {"codec_name": "aac", "duration": "inf"},
                {"codec_name": "aac", "duration": "-2.5"},
                {"codec_name": "aac", "duration": "1.25"},
            ]
        }
        with mock.patch.object(
            converter.subprocess, "run",
            return_value=mock.Mock(returncode=0, stdout=json.dumps(payload)),
        ):
            streams = converter._audio_streams(Path("synthetic.mp4"))
        self.assertEqual([s["duration"] for s in streams], [None, None, None, 1.25])

    def test_check_replacement_rejects_nan_or_inf_audio_duration(self):
        meta = {"width": 64, "height": 64, "fps": 30.0, "duration": 10.0, "frames": 300, "size_bytes": 1000}
        with (
            mock.patch.object(converter, "probe_video", return_value=meta),
            mock.patch.object(converter, "_verify_decodes"),
            mock.patch.object(
                converter, "_audio_streams",
                side_effect=[
                    [{"codec": "aac", "duration": 10.0}],
                    [{"codec": "aac", "duration": float("nan")}],
                ],
            ),
        ):
            with self.assertRaises(RuntimeError):
                converter.check_replacement(Path("src.mp4"), Path("out.mp4"))

        with (
            mock.patch.object(converter, "probe_video", return_value=meta),
            mock.patch.object(converter, "_verify_decodes"),
            mock.patch.object(
                converter, "_audio_streams",
                side_effect=[
                    [{"codec": "aac", "duration": float("inf")}],
                    [{"codec": "aac", "duration": 10.0}],
                ],
            ),
        ):
            with self.assertRaises(RuntimeError):
                converter.check_replacement(Path("src.mp4"), Path("out.mp4"))

    def test_verify_decodes_handles_non_finite_duration(self):
        with mock.patch.object(
            converter.subprocess, "run",
            return_value=mock.Mock(returncode=0, stderr=""),
        ):
            converter._verify_decodes(Path("synthetic.mp4"), float("nan"))
            converter._verify_decodes(Path("synthetic.mp4"), float("inf"))

    def test_probe_video_handles_non_finite_and_malformed_ffprobe_fields(self):
        cases = [
            {
                "streams": [{"codec_type": "video", "avg_frame_rate": "1e400/1", "width": "bad", "height": None}],
                "format": {"duration": "inf"},
            },
            {
                "streams": [{"codec_type": "video", "avg_frame_rate": "30/1", "width": 64, "height": 64},
                            {"codec_type": "audio", "channels": "unknown"}],
                "format": {"duration": "1e-320"},
            },
            {
                "streams": [{"codec_type": "video", "avg_frame_rate": "30/1", "width": 64, "height": 64, "disposition": None}],
                "format": None,
            },
            {"streams": None, "format": {}},
        ]
        for payload in cases[:-1]:
            with self.subTest(payload=payload):
                with mock.patch.object(
                    converter.subprocess, "run",
                    return_value=mock.Mock(returncode=0, stdout=json.dumps(payload)),
                ):
                    info = converter.probe_video(Path("synthetic.mp4"))
                    self.assertTrue(math.isfinite(info["fps"]))
                    self.assertTrue(math.isfinite(info["duration"]))
                    self.assertGreaterEqual(info["frames"], 0)
                    self.assertGreaterEqual(info["bitrate_bps"], 0)
        with mock.patch.object(
            converter.subprocess, "run",
            return_value=mock.Mock(returncode=0, stdout=json.dumps(cases[-1])),
        ):
            with self.assertRaises(RuntimeError):
                converter.probe_video(Path("synthetic.mp4"))

    def test_score_and_score_result_handle_non_finite_or_negative_fps(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "v0.json").write_text(json.dumps({"pooled_metrics": {"vmaf": {"mean": 96.0}}}), "utf-8")
            (root / "v9.json").write_text(json.dumps({"pooled_metrics": {"vmaf": {"mean": 96.0}}}), "utf-8")
            conv = converter.Converter.__new__(converter.Converter)
            conv._run = mock.Mock(return_value=b"")
            conv._encode_with_fallback = mock.Mock(return_value=converter.SPECS["x264"])
            job = SimpleNamespace(request=SimpleNamespace(smooth_gradients=False))
            for bad_fps in (float("nan"), float("inf"), -24.0, 0.0):
                info = {"fps": bad_fps}
                score, _ = conv._score(job, root / "ref.mkv", info, converter.SPECS["x264"], 21, root, 0)
                self.assertEqual(score, 96.0)
                res_score = conv._score_result(job, root / "out.mp4", root / "ref.mkv", info, root, 9, 0.0, 1.0)
                self.assertEqual(res_score, 96.0)

    def test_converter_add_maps_audio_codecs_failure_to_http_error(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "clip.mp4"
            src.write_bytes(b"0" * 16)
            ctx = SimpleNamespace(
                keep=threading.Lock(),
                publish=lambda msg: None,
                result_path=lambda name: src,
            )
            conv = converter.Converter.__new__(converter.Converter)
            conv.ctx = ctx
            conv.caps = {"x265": True, "x264": True}
            conv.jobs = {}
            conv.waiting = mock.Mock()
            conv.lock = threading.RLock()
            conv.closing = False
            req = converter.ConvertRequest(source_kind="result", source_id="clip.mp4")
            good_info = {
                "width": 64, "height": 64, "fps": 30.0, "duration": 2.0, "frames": 60,
                "size_bytes": 16, "bitrate_bps": 64, "codec": "h264", "pix_fmt": "yuv420p",
                "color_space": None, "color_primaries": None, "color_transfer": None,
                "color_range": None, "is_hdr": False, "has_audio": True, "audio_count": 1,
                "audio_channels": [2], "audio_codec": "aac", "audio_bitrate": 0,
            }
            with (
                mock.patch.object(converter, "probe_video", return_value=good_info),
                mock.patch.object(converter, "audio_codecs", side_effect=RuntimeError("ffprobe failed")),
            ):
                with self.assertRaises(HTTPException) as caught:
                    conv.add(req, replaces="clip.mp4")
            self.assertIn(caught.exception.status_code, (404, 422))

    def test_converter_run_joins_stderr_reader_before_closing_on_exception(self):
        conv = converter.Converter.__new__(converter.Converter)
        conv.lock = threading.RLock()
        conv.processes = {}
        reader_closed_error = []

        class SlowStderr:
            def __init__(self):
                self.closed = False
                self._gate = threading.Event()

            def read(self, _size=-1):
                if self.closed:
                    err = ValueError("read of closed file")
                    reader_closed_error.append(err)
                    raise err
                self._gate.wait(timeout=0.15)
                if self.closed:
                    err = ValueError("read of closed file")
                    reader_closed_error.append(err)
                    raise err
                return b""

            def close(self):
                self.closed = True
                self._gate.set()

        class FakeStdout:
            def readline(self):
                return b"out_time_us=1000000\n"

            def close(self):
                pass

        fake_proc = mock.Mock()
        fake_proc.stdout = FakeStdout()
        fake_proc.stderr = SlowStderr()
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0
        fake_proc.wait.return_value = 0
        fake_proc.kill.return_value = None

        job = SimpleNamespace(id="j1", cancelled=False, progress=0.0, _duration=10.0, _total_frames=300)
        conv.publish = mock.Mock(side_effect=RuntimeError("publish exploded"))
        with mock.patch.object(converter.subprocess, "Popen", return_value=fake_proc):
            with self.assertRaisesRegex(RuntimeError, "publish exploded"):
                conv._run(job, ["-i", "in.mp4", "out.mp4"], progress=True)
        # Wait briefly in case the unjoined reader thread fails after close.
        time.sleep(0.05)
        self.assertEqual(reader_closed_error, [])

    def test_subprocess_text_calls_specify_utf8_encoding(self):
        # Verify under PYTHONUTF8=0 that non-cp1252 UTF-8 bytes do not turn stdout/stderr into None.
        code = "\n".join([
            "import subprocess as sp, sys",
            "from server import converter",
            "orig_run = sp.run",
            "calls = []",
            "def spy(cmd, **kw):",
            "    calls.append((cmd[0], kw.get('text'), kw.get('encoding')))",
            "    sub_kw = {k: v for k, v in kw.items() if k in ('capture_output', 'text', 'encoding', 'errors', 'timeout')}",
            "    return orig_run([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(bytes([0xe2,0x82,0x81]))'], **sub_kw)",
            "sp.run = spy",
            "converter.detect_capabilities()",
            "assert calls and all(enc == 'utf-8' for _, is_text, enc in calls if is_text), calls",
        ])
        env = dict(os.environ, PYTHONUTF8="0", PYTHONPATH=os.pathsep.join(sys.path[:2]))
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)


class HdrRound7Tests(unittest.TestCase):
    def setUp(self):
        hdr.start()

    def tearDown(self):
        hdr.start()

    def test_hdr_details_handles_malformed_dv_metadata_and_null_fields(self):
        info = {
            "streams": [
                {
                    "codec_type": "video",
                    "color_transfer": "smpte2084",
                    "side_data_list": [
                        {"side_data_type": "DOVI configuration record", "dv_profile": "unknown", "dv_bl_signal_compatibility_id": "N/A"},
                    ],
                }
            ],
            "format": None,
        }
        is_hdr, transfer, profile, compat, audio_count, _, fmt = hdr._hdr_details(info)
        self.assertTrue(is_hdr)
        self.assertEqual(transfer, "smpte2084")
        self.assertIsNone(profile)
        self.assertIsNone(compat)
        self.assertEqual(audio_count, 0)
        self.assertEqual(fmt, {})

        is_hdr2, _, _, _, _, _, _ = hdr._hdr_details({"streams": None})
        self.assertFalse(is_hdr2)

        is_hdr3, _, _, _, _, _, _ = hdr._hdr_details({"streams": [{"codec_type": "video", "side_data_list": None}]})
        self.assertFalse(is_hdr3)

    def test_lut_file_cleans_up_temp_file_on_write_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with mock.patch.object(hdr.np, "savetxt", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    hdr._lut_file("smpte2084", root / "clip.mov", workspace=root)
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_estimate_bytes_handles_non_finite_duration(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "clip.mov"
            p.write_bytes(b"x" * 100)
            size = hdr._estimate_bytes(p, {"width": 1920, "height": 1080, "duration": "inf"}, {})
            self.assertGreater(size, 0)
            size_nan = hdr._estimate_bytes(p, {"width": 1920, "height": 1080, "duration": "nan"}, {})
            self.assertGreater(size_nan, 0)

    def test_hdr_run_terminates_subprocess_if_progress_callback_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "in.mov"
            src.write_bytes(b"x")
            proc = mock.Mock()
            proc.stdout = iter([b"out_time_us=1000000\n"])
            proc.poll.return_value = None
            proc.wait.return_value = -15
            with (
                mock.patch.object(hdr.subprocess, "Popen", return_value=proc),
                mock.patch.object(hdr, "_command", return_value=["ffmpeg"]),
            ):
                with self.assertRaisesRegex(RuntimeError, "cb failed"):
                    hdr._run(
                        src, root / "out.mp4", "null", 2.0, "t1", "in.mov",
                        lambda _msg: (_ for _ in ()).throw(RuntimeError("cb failed")),
                        0, "copy", root,
                    )
            proc.terminate.assert_called()
            proc.wait.assert_called()

    def test_hdr_run_stop_all_raises_cancelled_without_begin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "in.mov"
            src.write_bytes(b"x")
            proc = mock.Mock()
            proc.poll.return_value = None
            proc.wait.return_value = -15

            def fake_stdout():
                hdr.stop_all()
                return iter([b""])

            proc.stdout = fake_stdout()
            with (
                mock.patch.object(hdr.subprocess, "Popen", return_value=proc),
                mock.patch.object(hdr, "_command", return_value=["ffmpeg"]),
            ):
                with self.assertRaises(hdr.ConversionCancelled):
                    hdr._run(src, root / "out.mp4", "null", 2.0, "t1", "in.mov", None, 0, "copy", root)

    def test_staged_upload_cancel_uses_original_key(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / "source.mov"
            original.write_bytes(b"hdrdata")
            workspace = root / "work"
            hdr.begin(original)
            try:
                fake_info = {
                    "streams": [{"codec_type": "video", "color_transfer": "smpte2084", "width": 64, "height": 64, "duration": "2.0"}],
                    "format": {"duration": "2.0"},
                }
                proc = mock.Mock()
                proc.poll.return_value = None
                proc.wait.return_value = -15
                seen_keys = []

                def fake_popen(cmd, **kw):
                    def gen():
                        with hdr._lock:
                            seen_keys.extend(hdr._processes.keys())
                        hdr.cancel(original)
                        proc.terminate.assert_called()
                        yield b"out_time_us=1000000\n"
                    proc.stdout = gen()
                    return proc

                with (
                    mock.patch.object(hdr, "_probe", return_value=fake_info),
                    mock.patch.object(hdr, "_available_filters", return_value={"lut3d"}),
                    mock.patch.object(hdr.shutil, "which", return_value="ffmpeg"),
                    mock.patch.object(hdr, "_lut_file", return_value=root / "lut.cube"),
                    mock.patch.object(hdr.subprocess, "Popen", side_effect=fake_popen),
                ):
                    with self.assertRaises(hdr.ConversionCancelled):
                        hdr.make_sdr_copy(original, "t1", "source.mov", workspace=workspace)
                self.assertEqual(seen_keys, [os.path.normcase(str(original.resolve()))])
            finally:
                hdr.finish(original)


class EditorRound7Tests(unittest.TestCase):
    def test_probe_sets_timeout_handles_null_json_and_revalidates_on_file_change(self):
        with tempfile.TemporaryDirectory() as folder:
            media_path = Path(folder) / "clip.mp4"
            media_path.write_bytes(b"v1")
            meta1 = {"streams": [{"codec_type": "video", "start_time": "0.0"}], "format": {"duration": "1.0"}}
            meta2 = {"streams": [{"codec_type": "video", "start_time": "0.0"}, {"codec_type": "audio"}], "format": {"duration": "3.0"}}
            editor.probe.cache_clear()
            try:
                with mock.patch.object(
                    editor.subprocess, "run",
                    side_effect=[
                        mock.Mock(stdout=json.dumps(meta1).encode("utf-8")),
                        mock.Mock(stdout=b"0.0\n"),
                    ],
                ) as run1:
                    r1 = editor.probe(str(media_path))
                self.assertFalse(r1["audio"])
                self.assertIsNotNone(run1.call_args_list[0].kwargs.get("timeout"))

                # Modify file size/mtime to simulate replacement at the same path.
                media_path.write_bytes(b"v2-longer-content")
                os.utime(media_path, (time.time() + 10, time.time() + 10))
                with mock.patch.object(
                    editor.subprocess, "run",
                    side_effect=[
                        mock.Mock(stdout=json.dumps(meta2).encode("utf-8")),
                        mock.Mock(stdout=b"0.0\n"),
                    ],
                ):
                    r2 = editor.probe(str(media_path))
                self.assertTrue(r2["audio"])
                self.assertEqual(r2["duration"], 3.0)

                null_path = Path(folder) / "null.mp4"
                null_path.write_bytes(b"n")
                with mock.patch.object(
                    editor.subprocess, "run",
                    side_effect=[
                        mock.Mock(stdout=b'{"streams": null, "format": null}'),
                        mock.Mock(stdout=b""),
                    ],
                ):
                    r3 = editor.probe(str(null_path))
                self.assertEqual(r3["audio_tracks"], 0)
            finally:
                editor.probe.cache_clear()

    def test_probe_handles_ffprobe_timeout_or_oserror(self):
        editor.probe.cache_clear()
        try:
            with mock.patch.object(editor.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 20)):
                r = editor.probe("synthetic-timeout.mp4")
            self.assertEqual(r["audio_tracks"], 0)
            self.assertEqual(r["duration"], 0.0)
        finally:
            editor.probe.cache_clear()

    def test_editor_handles_uppercase_gif_and_webp_extensions(self):
        ed = editor.Editor.__new__(editor.Editor)
        ed.lock = threading.Lock()
        ed.process = None
        captured = {}

        def fake_ffmpeg(_job, args, _progress=None, frames=None):
            captured["args"] = args
            captured["frames"] = frames

        ed._ffmpeg = fake_ffmpeg
        edit = editor.Edit(parts=[editor.Part(target_id="t", start=0, end=2)])
        job = SimpleNamespace(edit=edit, cancelled=False)

        with tempfile.TemporaryDirectory() as folder:
            gif_path = Path(folder) / "ANIM.GIF"
            gif_path.write_bytes(b"GIF")
            target_gif = SimpleNamespace(path=gif_path, fps=10.0, width=32, height=32, frames=4)
            with (
                mock.patch.object(editor, "probe", return_value={"delay": 0.0}),
                mock.patch.object(editor, "real_times", return_value=None),
            ):
                ed._video(job, edit.parts[0], target_gif, Path(folder) / "0.mp4", "null", 10, 2, None)
            vf = captured["args"][captured["args"].index("-vf") + 1]
            self.assertIn("trim=start_frame=0:end_frame=2", vf)

            webp_path = Path(folder) / "ANIM.WEBP"
            webp_path.write_bytes(b"RIFF")
            target_webp = SimpleNamespace(path=webp_path, fps=10.0, width=32, height=32, frames=2)
            fake_frames = [_synthetic_frame(size=(32, 32)), _synthetic_frame(size=(32, 32))]
            fake_capturer = SimpleNamespace(
                _capture_lock=threading.Lock(),
                _awebp_frames=fake_frames,
                _load_animated_webp=lambda _p: None,
            )
            with (
                mock.patch.object(editor, "probe", return_value={"delay": 0.0}),
                mock.patch.dict(sys.modules, {"roop.capturer": fake_capturer}),
                mock.patch("roop.capturer", fake_capturer, create=True),
            ):
                ed._video(job, edit.parts[0], target_webp, Path(folder) / "0.mp4", "null", 10, 2, None)
            self.assertEqual(len(captured["frames"]), 2)

            jpg_out = Path(folder) / "OUT.JPG"
            editor.write_picture(jpg_out, _synthetic_frame(size=(32, 32)), quality=50)
            self.assertTrue(jpg_out.is_file())
            with mock.patch.object(editor.cv2, "imencode", return_value=(True, np.array([1, 2], np.uint8))) as enc:
                editor.write_picture(jpg_out, _synthetic_frame(size=(32, 32)), quality=50)
            self.assertEqual(enc.call_args.args[2], [cv2.IMWRITE_JPEG_QUALITY, 50])

    def test_editor_cancel_ignores_permission_error_from_exiting_process(self):
        ed = editor.Editor.__new__(editor.Editor)
        ed.lock = threading.Lock()
        ed.process = mock.Mock()
        ed.process.kill.side_effect = PermissionError("access denied")
        ed._tell = lambda _job: None
        job = editor.EditJob(
            edit=editor.Edit(parts=[editor.Part(target_id="t", start=0, end=1)]),
            targets={}, music=None, name="clip", state="running",
        )
        ed.cancel(job)
        self.assertTrue(job.cancelled)


class MediaRound7Tests(unittest.TestCase):
    def test_reopen_during_close_wait_does_not_permanently_brick_target(self):
        with tempfile.TemporaryDirectory() as folder:
            video_path = Path(folder) / "clip.mp4"
            video_path.write_bytes(b"fake")
            t1 = media.Target("t1", "clip.mp4", video_path, "video", 32, 32, 5, 10.0)
            path_str = str(video_path)
            gen, epoch = media._begin_read(t1, path_str)

            close_done = threading.Event()
            t1_close = threading.Thread(target=lambda: (t1.close(), close_done.set()))
            t1_close.start()
            # Wait until t1.close() sets closing=True while active_reads==1.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with media._pool_lock:
                    state = media._path_states.get(path_str)
                    if state is not None and state.closing:
                        break
                time.sleep(0.005)

            t2 = media.Target("t2", "clip.mp4", video_path, "video", 32, 32, 5, 10.0)
            media._end_read(path_str)
            self.assertTrue(close_done.wait(timeout=2.0))
            try:
                # After t1 finished closing, t2 must be able to begin a read cleanly.
                g2, e2 = media._begin_read(t2, path_str)
                media._end_read(path_str)
                self.assertGreater(g2, gen)
                self.assertEqual(e2, epoch)
            finally:
                t2.close()

    def test_image_target_frame_raises_media_error_on_empty_or_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            empty = Path(folder) / "empty.png"
            empty.write_bytes(b"")
            t_empty = media.Target("e1", "empty.png", empty, "image", 10, 10, 1, 0)
            with self.assertRaises(media.MediaError):
                t_empty.frame(0)

            missing = Path(folder) / "missing.png"
            t_missing = media.Target("m1", "missing.png", missing, "image", 10, 10, 1, 0)
            with self.assertRaises(media.MediaError):
                t_missing.frame(0)

    def test_open_target_rejects_invalid_fps_before_probing_times_or_frame0(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "badfps.mp4"
            clip.write_bytes(b"x")
            with (
                mock.patch.object(media, "verify_video_format"),
                mock.patch("server.hdr.make_sdr_copy", return_value=(clip, False)),
                mock.patch("roop.capturer.get_video_frame_total", return_value=10),
                mock.patch("roop.utilities.detect_fps", return_value=float("nan")),
                mock.patch("roop.frame_times.player_times") as player_times,
                mock.patch.object(media.Target, "frame") as read_frame,
            ):
                with self.assertRaises(media.MediaError):
                    media.open_target("id1", "badfps.mp4", clip)
                player_times.assert_not_called()
                read_frame.assert_not_called()

    def test_decode_near_keyframe_and_target_length_reject_invalid_numbers(self):
        self.assertIsNone(media._decode_near_keyframe_ffmpeg("clip.mp4", float("nan"), 64, 64))
        self.assertIsNone(media._decode_near_keyframe_ffmpeg("clip.mp4", 0.5, -64, -64))
        t = media.Target("t1", "img.png", Path("img.png"), "image", 10, 10, 10, float("nan"))
        self.assertEqual(t.length(), 0)


class QualityRound7Tests(unittest.TestCase):
    def test_measure_rejects_nan_or_inf_bbox_and_embedding(self):
        frame = _synthetic_frame(size=(100, 100))
        valid_emb = np.ones(8, dtype=np.float32)

        for bad_bbox in (
            [float("nan"), 10, 50, 50],
            [10, float("inf"), 50, 50],
            [float("-inf"), 10, 50, 50],
        ):
            face = SimpleNamespace(bbox=bad_bbox, kps=None, normed_embedding=valid_emb)
            self.assertIsNone(quality.measure(frame, face))

        for bad_emb in (np.array([np.nan, 1.0], np.float32), np.array([], np.float32), None):
            face = SimpleNamespace(bbox=[10, 10, 60, 60], kps=None, normed_embedding=bad_emb, embedding=bad_emb)
            self.assertIsNone(quality.measure(frame, face))

    def test_keep_one_per_view_does_not_keep_blurry_stranger_or_duplicate(self):
        rng = np.random.default_rng(7)
        base = rng.normal(size=16).astype(np.float32)
        base /= np.linalg.norm(base)
        stranger = -base

        def item(vec, sharp, yaw, h):
            return {
                "sharp": sharp, "light": 0.9,
                "light_parts": {"dark": 0.9, "burnt": 0.9, "uneven": 0.9},
                "size": 0.9, "yaw": yaw, "pitch": 0.0, "roll": 0.0,
                "vector": vec, "hash": h,
            }

        result = quality.judge("set1", [
            ("p1", item(base, 0.9, 0.0, 0x0001)),       # good front
            ("p2", item(base, 0.9, 0.0, 0xFFFF)),       # good front (different crop)
            ("p3", item(stranger, 0.05, 30.0, 0x0F0F)), # blurry AND another person, only right view
        ])
        rows = {r["id"]: r for r in result["pictures"]}
        self.assertEqual(rows["p3"]["grade"], "poor")
        self.assertIn("May be another person", rows["p3"]["notes"])
        self.assertTrue(any("maybe another person" in line for line in result["advice"]))


if __name__ == "__main__":
    unittest.main()
