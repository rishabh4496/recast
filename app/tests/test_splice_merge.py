"""Small FFmpeg integration checks for Stage 4's segment merger."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.frame_times import key_index
from roop.ffmpeg_writer import FFMPEG_VideoWriter
from roop.splice_merge import encoder_settings, merge, merge_partial
from roop.splice_plan import build_plan, compatibility
from server.finalize import verify_output
from tests.video_fixtures import (make_10bit_hevc, make_cfr_h264, make_full_range_bt601,
                                  make_keyframe_only,
                                  make_mkv, make_open_gop_hevc, make_odd_size, make_rotated,
                                  make_single_keyframe, make_vfr_h264, make_webm)


HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg and ffprobe")
class SpliceMergeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = make_cfr_h264(self.root / "source.mp4", frames=90, fps=30, gop=30, bframes=0, audio=False)

    def tearDown(self):
        self.temp.cleanup()

    def ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", *map(str, args)],
                       check=True, capture_output=True, timeout=60, **NO_WINDOW)

    def count(self, path):
        result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                                 "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
                                check=True, capture_output=True, text=True, timeout=30, **NO_WINDOW)
        return int(result.stdout.strip())

    def framemd5(self, path, first, end):
        result = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                                 f"select='between(n\\,{first}\\,{end - 1})'", "-vsync", "0", "-f", "framemd5", "-"],
                                check=True, capture_output=True, text=True, timeout=60, **NO_WINDOW)
        return [line.rsplit(",", 1)[-1].strip() for line in result.stdout.splitlines()
                if line and not line.startswith("#")]

    def test_copy_and_encoded_segments_join_with_exact_packet_count(self):
        kx = key_index(self.source)
        self.assertIsNotNone(kx)
        self.assertEqual(kx.count, 90)
        mask = np.zeros(90, dtype=bool)
        mask[35:38] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        encoded = plan.encode_segments()[0]
        part = self.root / "encoded.mp4"
        self.ffmpeg("-ss", "1", "-i", self.source, "-frames:v", str(encoded.length), "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-keyint_min", "30",
                    "-sc_threshold", "0", "-pix_fmt", "yuv420p", part)
        settings = encoder_settings(self.source, self.root / "output.mp4", "libx264")
        output = self.root / "output.mp4"
        report, spans = merge(self.source, plan, {encoded.first: part}, output, kx, settings,
                              keep_audio=False, quality=20, work_dir=self.root)
        self.assertEqual(self.count(output), 90)
        self.assertEqual(report.copied_frames + report.encoded_frames, 90)
        self.assertEqual(report.copy_ranges, [(0, 30), (60, 90)])
        self.assertEqual(spans, [(0.0, 3.0)])
        tag_probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=codec_tag_string", "-of", "csv=p=0", str(output)],
                                   check=True, capture_output=True, text=True)
        self.assertEqual(tag_probe.stdout.strip(), report.sample_entry)
        self.assertEqual(self.framemd5(self.source, 0, 30), self.framemd5(output, 0, 30))
        self.assertEqual(self.framemd5(self.source, 60, 90), self.framemd5(output, 60, 90))
        verified = verify_output(self.source, output, 0, 90, False, 30, splice=report.to_json())
        self.assertTrue(verified["verified"], verified["errors"])

    def test_merge_without_audio_restores_text_subtitles(self):
        captions = self.root / "captions.srt"
        captions.write_text("1\n00:00:00,300 --> 00:00:00,900\nkept cue\n", "utf-8")
        source = self.root / "source-with-subs.mp4"
        self.ffmpeg("-i", self.source, "-i", captions, "-map", "0:v:0", "-map", "1:s:0",
                    "-c:v", "copy", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", source)
        kx = key_index(source)
        plan = build_plan(np.zeros(kx.count, dtype=bool), 0, kx.count, kx, 30, "copy", min_copy_s=0)
        output = self.root / "subtitle-merge.mp4"
        settings = encoder_settings(source, output, "libx264")
        merge(source, plan, {}, output, kx, settings, keep_audio=False, quality=20, work_dir=self.root)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_entries",
                                "stream=codec_name", "-of", "default=nw=1:nk=1", str(output)],
                               check=True, capture_output=True, text=True)
        self.assertEqual(probe.stdout.strip(), "mov_text")
        decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-map", "0:s:0",
                                  "-c:s", "srt", "-f", "srt", "pipe:1"], check=True,
                                 capture_output=True, text=True).stdout
        self.assertIn("kept cue", decoded)

    def test_open_gop_cra_is_not_assumed_safe(self):
        path = make_open_gop_hevc(self.root / "open-gop.mp4", frames=120, gop=30)
        kx = key_index(path)
        self.assertIsNotNone(kx)
        self.assertTrue(len(kx.keys) >= len(kx.safe))
        self.assertTrue(set(map(int, kx.safe)).issubset(set(map(int, kx.keys))))
        self.assertEqual(kx.safe.tolist(), [0], "HEVC CRA packets with following RASL pictures are unsafe")

    def test_keyframe_only_and_single_keyframe_fixture_indexes(self):
        every = key_index(make_keyframe_only(self.root / "every-key.mp4", frames=30))
        self.assertEqual(every.count, 30)
        self.assertEqual(len(every.safe), 30)
        single = key_index(make_single_keyframe(self.root / "single-key.mp4", frames=30))
        self.assertEqual(single.safe.tolist(), [0])

    def test_merge_keeps_descriptive_tags_and_drops_location_and_device_tags(self):
        source = self.root / "tagged-source.mp4"
        self.ffmpeg("-i", self.source, "-map", "0:v:0", "-c:v", "copy",
                    "-metadata", "title=Summer clip", "-metadata", "artist=Sample Artist",
                    "-metadata", "location=+12.34+56.78/", "-metadata", "make=Camera maker", source)
        kx = key_index(source)
        plan = build_plan(np.zeros(kx.count, dtype=bool), 0, kx.count, kx, 30, "copy", min_copy_s=0)
        output = self.root / "tagged-output.mp4"
        settings = encoder_settings(source, output, "libx264")
        merge(source, plan, {}, output, kx, settings, keep_audio=True, quality=20, work_dir=self.root)
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(output)],
                              check=True, capture_output=True, text=True)
        tags = {key.casefold(): value for key, value in json.loads(info.stdout)["format"].get("tags", {}).items()}
        self.assertEqual((tags.get("title"), tags.get("artist")), ("Summer clip", "Sample Artist"))
        self.assertFalse([key for key in tags if "location" in key or key == "make"])

    def test_writer_uses_source_full_range_color_settings(self):
        source = make_full_range_bt601(self.root / "full-range.mp4", frames=30)
        settings = encoder_settings(source, self.root / "writer-output.mp4", "libx264")
        capture = cv2.VideoCapture(str(source))
        ok, frame = capture.read()
        capture.release()
        self.assertTrue(ok)
        output = self.root / "writer-output.mp4"
        writer = FFMPEG_VideoWriter(str(output), (frame.shape[1], frame.shape[0]), 30,
                                    codec=settings.codec, crf=20, encoder_settings=settings)
        writer.write_frame(frame)
        writer.write_frame(frame)
        self.assertEqual(writer.close(), 0)
        found = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=pix_fmt,color_range,color_space,color_transfer,color_primaries",
                                "-of", "json", str(output)], check=True, capture_output=True, text=True)
        stream = json.loads(found.stdout)["streams"][0]
        self.assertEqual(stream["color_range"], "pc")
        self.assertEqual(stream["pix_fmt"], "yuvj420p")

    def test_vfr_encoded_piece_is_retimed_to_source_ticks(self):
        source = make_vfr_h264(self.root / "vfr.mp4", frames=90)
        kx = key_index(source)
        self.assertEqual(kx.count, 90)
        mask = np.zeros(90, dtype=bool)
        mask[35:38] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        segment = plan.encode_segments()[0]
        start = float(kx.pts[segment.first] * kx.time_base)
        part = self.root / "vfr-encoded.mp4"
        self.ffmpeg("-ss", f"{start:.9f}", "-i", source, "-frames:v", str(segment.length), "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", part)
        output = self.root / "vfr-output.mp4"
        settings = encoder_settings(source, output, "libx264")
        report, _ = merge(source, plan, {segment.first: part}, output, kx, settings,
                          keep_audio=False, quality=20, work_dir=self.root)
        verified = verify_output(source, output, 0, 90, False, 30, splice=report.to_json())
        self.assertTrue(verified["verified"], verified["errors"])
        self.assertTrue(verified["checks"]["packet_pts"])

    def test_partial_encode_segment_bridges_its_tail_with_native_transcode(self):
        kx = key_index(self.source)
        mask = np.zeros(90, dtype=bool)
        mask[35:38] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        segment = plan.encode_segments()[0]
        partial = self.root / "partial.mp4"
        self.ffmpeg("-ss", "1", "-i", self.source, "-frames:v", "10", "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", partial)
        output = self.root / "partial-joined.mp4"
        settings = encoder_settings(self.source, output, "libx264")
        report = merge_partial(self.source, plan, {segment.first: (partial, 10)}, output, kx, settings,
                               keep_audio=False, quality=20, work_dir=self.root)
        self.assertEqual(self.count(output), 90)
        self.assertEqual(report.copied_frames, 60)
        self.assertEqual(report.encoded_frames, 30)

    def test_partial_save_keeps_the_original_where_a_later_face_segment_was_not_started(self):
        kx = key_index(self.source)
        mask = np.zeros(90, dtype=bool)
        mask[5:8] = mask[65:68] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        first, later = plan.encode_segments()
        partial = self.root / "partial.mp4"
        self.ffmpeg("-i", self.source, "-frames:v", "10", "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", partial)
        output = self.root / "partial-joined.mp4"
        settings = encoder_settings(self.source, output, "libx264")
        merge_partial(self.source, plan, {first.first: (partial, 10)}, output, kx, settings,
                      keep_audio=False, quality=20, work_dir=self.root)
        self.assertEqual(self.count(output), 90)
        with self.assertRaisesRegex(RuntimeError, "60:90"):      # a finished render may not have gaps
            merge(self.source, plan, {first.first: partial}, self.root / "whole.mp4", kx, settings,
                  keep_audio=False, quality=20, work_dir=self.root / "whole")

    def test_partial_save_survives_down_to_the_last_fallback(self):
        kx = key_index(self.source)
        mask = np.zeros(90, dtype=bool)
        mask[5:8] = mask[65:68] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        first, later = plan.encode_segments()
        partial = self.root / "partial.mp4"
        self.ffmpeg("-i", self.source, "-frames:v", "30", "-an",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", partial)
        output = self.root / "legacy-joined.mp4"
        settings = encoder_settings(self.source, output, "libx264")
        with mock.patch("roop.splice_merge._assemble", side_effect=RuntimeError("no")):
            report = merge_partial(self.source, plan, {first.first: partial}, output, kx, settings,
                                   keep_audio=False, quality=20, work_dir=self.root)
        self.assertEqual(report.mode, "legacy")
        self.assertEqual(self.count(output), 90)

    def test_framemd5_piece_handles_more_than_100_frames(self):
        long_video = self.root / "long.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=size=32x32:rate=25:duration=10",
                    "-c:v", "mpeg4", "-q:v", "4", long_video)
        from roop.splice_merge import _framemd5_piece
        frames = list(range(0, 240, 2))
        digests = _framemd5_piece(long_video, frames)
        self.assertEqual(len(digests), len(frames))
        self.assertEqual(_framemd5_piece(long_video, []), [])

    def test_compatibility_copy_and_transcode_gates(self):
        self.assertEqual(compatibility(self.source, self.root / "out.mp4", "libx264")[0], "copy")
        self.assertEqual(compatibility(self.source, self.root / "out.mp4", "libx264", draft=True)[0], "transcode")
        self.assertEqual(compatibility(self.source, self.root / "out.mp4", "libx264", apple_safe=True)[0], "transcode")
        self.assertEqual(compatibility(self.source, self.root / "out.mp4", "libx264", splice_mode="off")[0], "legacy")
        self.assertEqual(compatibility(self.source, self.root / "out.mp4", "libx264", no_face_action="skip")[0], "legacy")
        full = make_full_range_bt601(self.root / "full.mp4", frames=60)
        self.assertEqual(compatibility(full, self.root / "full-out.mp4", "libx264")[0], "copy")
        odd = make_odd_size(self.root / "odd.mp4", frames=30)
        self.assertEqual(compatibility(odd, self.root / "odd-out.mp4", "libx264")[0], "transcode")
        ten = make_10bit_hevc(self.root / "ten.mp4", frames=30)
        self.assertEqual(compatibility(ten, self.root / "ten-out.mp4", "libx265")[0], "transcode")
        hevc = make_open_gop_hevc(self.root / "hevc.mp4", frames=60)
        self.assertEqual(compatibility(hevc, self.root / "hevc-out.mp4", "libx265")[0], "copy")
        mkv = make_mkv(self.root / "source.mkv", frames=60, codec="libx264")
        self.assertEqual(compatibility(mkv, self.root / "out.mkv", "libx264")[0], "copy")
        hevc_mkv = make_mkv(self.root / "source-hevc.mkv", frames=60, codec="libx265")
        self.assertEqual(compatibility(hevc_mkv, self.root / "out-hevc.mkv", "libx265")[0], "copy")
        webm = make_webm(self.root / "source.webm", frames=30)
        self.assertEqual(compatibility(webm, self.root / "out.webm", "libvpx-vp9")[0], "transcode")
        rotated = make_rotated(self.root / "rotated.mp4", frames=30)
        self.assertEqual(compatibility(rotated, self.root / "rotated-out.mp4", "libx264")[0], "transcode")
        rotated_settings = encoder_settings(rotated, self.root / "rotated-out.mp4", "libx264")
        self.assertEqual((rotated_settings.width, rotated_settings.height), (240, 320))
        self.assertEqual(encoder_settings(self.source, self.root / "out.mp4", "libx264").sample_entry_tag, "avc3")

    def test_draft_smart_splice_transcode_keeps_the_draft_dimensions(self):
        source = self.root / "draft-source.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x480:rate=30:duration=1",
                    "-frames:v", "30", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", source)
        kx = key_index(source)
        plan = build_plan(np.zeros(kx.count, dtype=bool), 0, kx.count, kx, 30, "transcode")
        output = self.root / "draft-output.mp4"
        settings = encoder_settings(source, output, "libx264", draft=True)

        merge(source, plan, {}, output, kx, settings, keep_audio=False, quality=20, work_dir=self.root)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=width,height", "-of", "csv=p=0", str(output)],
                               check=True, capture_output=True, text=True)
        self.assertEqual(tuple(map(int, probe.stdout.strip().split(","))), (480, 360))

    def test_hevc_mp4_parameter_set_mismatch_uses_uniform_transcode(self):
        source = self.root / "closed-hevc.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=3", "-an",
                    "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-x265-params", "keyint=30:min-keyint=30:scenecut=0:open-gop=0:log-level=error",
                    "-frames:v", "90", source)
        kx = key_index(source)
        mask = np.zeros(90, dtype=bool)
        mask[35:38] = True
        plan = build_plan(mask, 0, 90, kx, 30, "copy", min_copy_s=0)
        segment = plan.encode_segments()[0]
        part = self.root / "closed-hevc-part.mp4"
        self.ffmpeg("-ss", "1", "-i", source, "-frames:v", str(segment.length), "-an",
                    "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-x265-params", "keyint=30:min-keyint=30:scenecut=0:open-gop=0:log-level=error", part)
        output = self.root / "closed-hevc-output.mp4"
        settings = encoder_settings(source, output, "libx265")
        report, _ = merge(source, plan, {segment.first: part}, output, kx, settings,
                          keep_audio=False, quality=25, work_dir=self.root)
        self.assertEqual(report.mode, "transcode")
        self.assertTrue(report.fallbacks)
        self.assertEqual(self.count(output), 90)
        self.assertEqual(report.sample_entry, "hvc1")
        verified = verify_output(source, output, 0, 90, False, 30, splice=report.to_json())
        self.assertTrue(verified["verified"], verified["errors"])

    def test_compact_expr_avoids_windows_cli_limit_on_100k_cfr_segments(self):
        from roop.splice_merge import _compact_expr
        pts = [243200 + i * 512 for i in range(100_000)]
        expr = _compact_expr(pts)
        self.assertEqual(expr, "243200+N*512")
        self.assertLess(len(expr), 32)
        vfr = [0, 500, 1200, 1700]
        self.assertIn("if(lt(N", _compact_expr(vfr))


if __name__ == "__main__":
    unittest.main()
