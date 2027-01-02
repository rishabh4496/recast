"""Stage 4 output verification tests using tiny local FFmpeg videos."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import server.finalize as finalize
from server.finalize import promote, verify_output
from server.media import paths_are_on_different_volumes, save_result
from server.jobs import Job, JobQueue
from server.options import SwapOptions


NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg and ffprobe")
class FinalizeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.source = self.folder / "source.mp4"
        self.output = self.folder / "output.mp4"
        self._ffmpeg(
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=2",
            "-shortest", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", "-movflags", "+faststart",
            str(self.source),
        )
        shutil.copy2(self.source, self.output)

    def tearDown(self):
        self.temp.cleanup()

    def _ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                       check=True, capture_output=True, timeout=30, **NO_WINDOW)

    def verify(self, output=None, expect_audio=True, end=20):
        return verify_output(self.source, output or self.output, 0, end, expect_audio, 10)

    def test_good_file_passes_and_returns_receipt_fields(self):
        report = self.verify()
        self.assertTrue(report["verified"], report["errors"])
        self.assertEqual(report["errors"], [])
        self.assertTrue(report["checks"]["frame_count"])
        self.assertTrue(report["checks"]["tail_decode"])
        self.assertEqual(report["output_bytes"], self.output.stat().st_size)
        self.assertEqual(len(report["sha256"]), 64)
        self.assertGreaterEqual(report["wall_s"], 0)

    def test_many_frames_are_hashed_in_one_pass(self):
        # A long video compares hundreds of frames; FFmpeg refuses a plain `a+b+...` that long.
        long_video = self.folder / "long.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=25:duration=20",
                     "-c:v", "mpeg4", "-q:v", "4", str(long_video))
        wanted = [*range(0, 400, 2), 401, 402, 403, 499, 5000]
        with mock.patch.object(finalize.subprocess, "run", wraps=subprocess.run) as run:
            found = finalize._framemd5(long_video, wanted)
        self.assertEqual(sorted(found), [frame for frame in wanted if frame < 500])
        self.assertEqual(run.call_count, 1)

    def test_missing_frame_hashes_fail_copy_and_seam_checks_without_shifting(self):
        hashes = finalize._FrameHashes()
        hashes.seen["src.mp4"] = {10: None, 11: "h11", 12: "h12", 13: "h13"}
        hashes.seen["out.mp4"] = {10: None, 11: "h11", 12: "h12", 13: "h13"}
        self.assertFalse(finalize._check_seams(
            "src.mp4", "out.mp4", 0, 20,
            {"seams": [12], "copy_ranges": [[10, 14]], "encoded_seam_hashes": {}},
            hashes=hashes,
        ))
        copy_hashes = finalize._FrameHashes()
        copy_hashes.seen["src.mp4"] = {0: "k0", 30: None, 60: "SAME"}
        copy_hashes.seen["out.mp4"] = {0: "k0", 30: "SAME", 60: None}
        src_rows = [{"pts": i, "key": i in (0, 30, 60), "hash": f"h{i}"} for i in range(70)]
        out_rows = [{"pts": i, "key": i in (0, 30, 60), "hash": f"h{i}"} for i in range(70)]
        self.assertFalse(finalize._check_copy_hashes(
            "src.mp4", "out.mp4", 0, {"mode": "copy", "copy_ranges": [[0, 70]]},
            source_packet_data=(1, src_rows), output_packet_data=(1, out_rows), hashes=copy_hashes,
        ))

    def test_truncated_file_fails(self):
        truncated = self.folder / "truncated.mp4"
        contents = self.output.read_bytes()
        truncated.write_bytes(contents[:-max(100, len(contents) // 4)])
        report = self.verify(truncated)
        self.assertFalse(report["verified"])
        self.assertTrue(report["errors"])

    def test_missing_audio_fails_when_source_audio_should_be_kept(self):
        silent = self.folder / "silent.mp4"
        self._ffmpeg("-i", str(self.source), "-map", "0:v:0", "-c:v", "copy", "-an", "-movflags", "+faststart",
                     str(silent))
        report = self.verify(silent, expect_audio=True)
        self.assertFalse(report["verified"])
        self.assertFalse(report["checks"]["audio_present"])
        self.assertTrue(any("no audio stream" in error for error in report["errors"]))

    def test_frame_count_mismatch_fails(self):
        short = self.folder / "short.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=2", "-frames:v", "15",
                     "-an", "-c:v", "mpeg4", "-q:v", "4", "-movflags", "+faststart", str(short))
        report = self.verify(short, expect_audio=False)
        self.assertFalse(report["verified"])
        self.assertFalse(report["checks"]["frame_count"])

    def test_spliced_verification_requires_exact_packet_count_and_checks_pts(self):
        report = verify_output(
            self.source, self.output, 0, 20, True, 10,
            splice={"mode": "copy", "reason": "test", "copy_ranges": [[0, 20]],
                    "encode_ranges": [], "seams": []},
        )
        self.assertTrue(report["verified"], report["errors"])
        self.assertTrue(report["checks"]["packet_count"])
        self.assertTrue(report["checks"]["packet_pts"])
        self.assertTrue(report["checks"]["copy_lossless"])
        self.assertEqual(report["splice"]["mode"], "copy")

        short = self.folder / "spliced-short.mp4"
        self._ffmpeg("-i", str(self.source), "-frames:v", "19", "-c", "copy", "-an", str(short))
        failed = verify_output(self.source, short, 0, 20, False, 10,
                               splice={"mode": "transcode", "copy_ranges": [], "seams": []})
        self.assertFalse(failed["checks"]["packet_count"])

    def test_spliced_ranges_reuse_packet_rows_and_verified_cache(self):
        splice = {
            "mode": "transcode",
            "copy_ranges": [],
            "encode_ranges": [[0, 5], [5, 10], [10, 15], [15, 20]],
            "seams": [],
        }
        packet_rows = finalize._packet_rows
        with mock.patch("server.finalize._packet_rows", wraps=packet_rows) as scan:
            report = verify_output(self.source, self.output, 0, 20, True, 10, splice=splice)

        self.assertTrue(report["verified"], report["errors"])
        scanned_paths = [Path(call.args[0]) for call in scan.call_args_list]
        self.assertEqual(scanned_paths.count(self.source), 1)
        self.assertEqual(scanned_paths.count(self.output), 1)
        self.assertTrue(all(call.kwargs.get("with_hash") is False for call in scan.call_args_list))

        with mock.patch("server.finalize._packet_rows", wraps=packet_rows) as cached_scan:
            cached = verify_output(self.source, self.output, 0, 20, True, 10, splice=splice)

        self.assertTrue(cached["verified"], cached["errors"])
        cached_scan.assert_not_called()
        self.assertTrue((self.folder / "output.mp4.verified.json").is_file())

    def test_one_missing_frame_fails_for_a_short_clip(self):
        source = self.folder / "three-frames.mp4"
        output = self.folder / "two-frames.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.3", "-frames:v", "3",
                     "-an", "-c:v", "mpeg4", "-q:v", "4", str(source))
        self._ffmpeg("-i", str(source), "-frames:v", "2", "-an", "-c:v", "mpeg4", "-q:v", "4", str(output))

        report = verify_output(source, output, 0, 3, False, 10)

        self.assertFalse(report["verified"], report["errors"])
        self.assertFalse(report["checks"]["frame_count"])

    def test_one_to_five_frame_outputs_pass_with_exact_counts(self):
        for count in range(1, 6):
            with self.subTest(frames=count):
                source = self.folder / f"short-source-{count}.mp4"
                output = self.folder / f"short-output-{count}.mp4"
                self._ffmpeg("-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={count / 10}",
                             "-frames:v", str(count), "-an", "-c:v", "mpeg4", "-q:v", "4", str(source))
                shutil.copy2(source, output)

                report = verify_output(source, output, 0, count, False, 10)

                self.assertTrue(report["verified"], report["errors"])
                self.assertTrue(report["checks"]["frame_count"])

    def test_missing_secondary_audio_track_is_reported(self):
        source = self.folder / "two-tracks.mp4"
        output = self.folder / "one-track.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=2",
                     "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2",
                     "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100:duration=2",
                     "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-shortest",
                     "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", str(source))
        self._ffmpeg("-i", str(source), "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", str(output))

        report = verify_output(source, output, 0, 20, True, 10)

        self.assertTrue(report["verified"], report["errors"])
        self.assertIn("the result has 1 sound track(s), the source 2", report["warnings"])

    def test_audio_that_was_not_requested_is_reported(self):
        report = self.verify(expect_audio=False)

        self.assertTrue(report["verified"], report["errors"])
        self.assertTrue(any("sound track" in warning for warning in report["warnings"]))

    def test_long_mkv_and_webm_without_frame_metadata_pass(self):
        for suffix, codec, extra in (
            ("mkv", "libx264", ("-preset", "ultrafast", "-crf", "35")),
            ("webm", "libvpx-vp9", ("-deadline", "realtime", "-cpu-used", "8", "-b:v", "0", "-crf", "45")),
        ):
            with self.subTest(container=suffix):
                source = self.folder / f"long-source.{suffix}"
                output = self.folder / f"long-output.{suffix}"
                self._ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=1:duration=121", "-an",
                             "-c:v", codec, *extra, str(source))
                shutil.copy2(source, output)
                report = verify_output(source, output, 0, 121, False, 1)
                self.assertTrue(report["verified"], report["errors"])
                self.assertTrue(report["checks"]["frame_count"])

    def test_corrupt_middle_of_long_mp4_fails_before_publish(self):
        long_video = self.folder / "long.mp4"
        corrupt = self.folder / "corrupt-long.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=1:duration=121", "-an",
                     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35", "-g", "1",
                     "-keyint_min", "1", "-sc_threshold", "0", str(long_video))
        packets = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
             "-show_entries", "packet=pos,size", "-of", "json", str(long_video)],
            check=True, capture_output=True, text=True, timeout=30, **NO_WINDOW,
        )
        packet = json.loads(packets.stdout)["packets"][60]
        contents = bytearray(long_video.read_bytes())
        offset, size = int(packet["pos"]), int(packet["size"])
        for position in range(offset + size // 3, min(offset + size // 3 + 64, offset + size)):
            contents[position] ^= 0xFF
        corrupt.write_bytes(contents)
        report = verify_output(long_video, corrupt, 0, 121, False, 1)
        self.assertFalse(report["verified"])
        self.assertFalse(report["checks"]["tail_decode"])

    def test_draft_dimensions_use_the_small_render_size(self):
        source = self.folder / "large.mp4"
        draft = self.folder / "draft.mp4"
        self._ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x480:rate=10:duration=2", "-an",
                     "-c:v", "mpeg4", "-q:v", "4", "-movflags", "+faststart", str(source))
        self._ffmpeg("-i", str(source), "-vf", "scale=480:360", "-an", "-c:v", "mpeg4", "-q:v", "4",
                     "-movflags", "+faststart", str(draft))
        report = verify_output(source, draft, 0, 20, False, 10, draft=True)
        self.assertTrue(report["verified"], report["errors"])
        self.assertTrue(report["checks"]["dimensions"])

    def test_corrupted_tail_decode_is_a_hard_failure(self):
        corrupt = self.folder / "corrupt.mp4"
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
             "-show_entries", "packet=pos,size", "-of", "json", str(self.output)],
            check=True, capture_output=True, text=True, timeout=30, **NO_WINDOW,
        )
        packet = json.loads(probe.stdout)["packets"][-1]
        contents = bytearray(self.output.read_bytes())
        offset = int(packet["pos"]) + max(8, int(packet["size"]) // 2)
        contents[offset] ^= 0xFF
        corrupt.write_bytes(contents)
        report = self.verify(corrupt)
        self.assertFalse(report["verified"])
        self.assertFalse(report["checks"]["tail_decode"])
        self.assertTrue(any("final 2 seconds" in error for error in report["errors"]))

    def test_promote_uses_atomic_replace(self):
        temporary = self.folder / "verified.tmp"
        final = self.folder / "published.mp4"
        temporary.write_bytes(b"complete media")
        with mock.patch("server.finalize.os.replace", wraps=os.replace) as replace:
            result = promote(temporary, final)
        replace.assert_called_once_with(temporary, final)
        self.assertEqual(result, final)
        self.assertFalse(temporary.exists())
        self.assertEqual(final.read_bytes(), b"complete media")

    def test_image_job_skips_video_finalization(self):
        class ImageEngine:
            def run(self, items, output_dir, *args, **kwargs):
                path = items[0][0]
                Path(output_dir, f"{path.stem}.png").write_bytes(b"image output")
                return 0

        target = SimpleNamespace(path=self.folder / "photo.png", kind="image", id="image-id", name="photo.png", fps=1)
        target.path.write_bytes(b"image source")
        job = Job([(target, 0, 1, None)], SwapOptions(keep_audio=False), [], [])
        queue = object.__new__(JobQueue)
        queue.engine = ImageEngine()
        queue.store = SimpleNamespace(output=self.folder / "library")
        queue.lock = threading.Condition()
        queue._tell = lambda current: None
        with mock.patch("server.jobs.verify_output") as verify:
            state, message = queue._run(job, self.folder / "work")
        verify.assert_not_called()
        self.assertEqual((state, message), ("done", "Finished"))
        self.assertEqual(len(job.results), 1)
        self.assertNotIn("finalize", job.report)

    def test_job_does_not_publish_failed_verification(self):
        class VideoEngine:
            def run(self, items, output_dir, *args, **kwargs):
                Path(output_dir, f"{items[0][0].stem}.mp4").write_bytes(b"unverified video")
                return 0

        target = SimpleNamespace(path=self.source, kind="video", id="video-id", name="clip.mp4", fps=10)
        job = Job([(target, 0, 20, None)], SwapOptions(keep_audio=True), [], [])
        queue = object.__new__(JobQueue)
        queue.engine = VideoEngine()
        queue.store = SimpleNamespace(output=self.folder / "library")
        queue.lock = threading.Condition()
        queue._tell = lambda current: None
        with self.assertLogs("server.jobs", level="ERROR") as logged:
            state, message = queue._run(job, self.folder / "work")
        self.assertEqual(state, "error")
        self.assertEqual(message, "The result did not pass its checks. Try this file again.")
        self.assertIn("moov atom not found", "\n".join(logged.output))
        self.assertEqual(job.results, [])
        self.assertFalse((self.folder / "library").exists())
        self.assertFalse(job.report["finalize"]["verified"])


class SaveResultTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.source = self.folder / "source.mp4"
        self.source.write_bytes(b"verified output")
        self.target_folder = self.folder / "library"

    def tearDown(self):
        self.temp.cleanup()

    def test_windows_drive_letters_select_copy_even_when_device_ids_match(self):
        original_replace = os.replace
        promotions = []

        def replace(temporary, target):
            promotions.append((Path(temporary), Path(target)))
            return original_replace(temporary, target)

        with mock.patch("server.media.paths_are_on_different_volumes", return_value=True), \
                mock.patch("server.media.os.replace", side_effect=replace):
            result = save_result(self.source, self.target_folder, "result.mp4")

        self.assertEqual(result.read_bytes(), b"verified output")
        self.assertFalse(self.source.exists())
        self.assertEqual(len(promotions), 1)
        temporary, target = promotions[0]
        self.assertNotEqual(temporary, self.source)
        self.assertEqual(temporary.parent, self.target_folder)
        self.assertEqual(target, result)

    def test_windows_drive_letters_override_equal_device_ids(self):
        original_abspath = os.path.abspath

        def abspath(path):
            if Path(path) == self.source:
                return r"F:\jobs\source.mp4"
            if Path(path) == self.target_folder:
                return r"G:\results"
            return original_abspath(path)

        same_device = mock.Mock(st_dev=1)
        with mock.patch("server.media.os.path.abspath", side_effect=abspath), \
                mock.patch("server.media.os.stat", return_value=same_device):
            self.assertTrue(paths_are_on_different_volumes(self.source, self.target_folder))

    def test_default_publish_falls_back_to_copy_after_sharing_violation(self):
        original_replace = os.replace
        source_attempts = []

        def replace(source, target):
            if Path(source) == self.source:
                source_attempts.append(Path(source))
                raise PermissionError(32, "sharing violation", str(source))
            return original_replace(source, target)

        with mock.patch("server.media.os.replace", side_effect=replace), \
                mock.patch("server.media.time.sleep"):
            result = save_result(self.source, self.target_folder, "result.mp4")

        self.assertEqual(result.read_bytes(), b"verified output")
        self.assertFalse(self.source.exists())
        self.assertEqual(len(source_attempts), 4)

    def test_destination_promotion_retries_a_transient_sharing_violation(self):
        source_attempts, temporary_attempts = [], []

        def publish(source, target):
            source = Path(source)
            if source == self.source:
                source_attempts.append(source)
                raise PermissionError(32, "sharing violation", str(source))
            temporary_attempts.append(source)
            if len(temporary_attempts) < 3:
                raise PermissionError(32, "sharing violation", str(source))
            return promote(source, target)

        with mock.patch("server.media.time.sleep"):
            result = save_result(self.source, self.target_folder, "result.mp4", promote=publish)

        self.assertEqual(result.read_bytes(), b"verified output")
        self.assertFalse(self.source.exists())
        self.assertEqual(len(source_attempts), 4)
        self.assertEqual(len(temporary_attempts), 3)

    def test_concurrent_saves_reserve_distinct_names(self):
        second_source = self.folder / "second.mp4"
        second_source.write_bytes(b"second output")
        first_started, release_first = threading.Event(), threading.Event()
        results, failures = [], []

        def publish(source, target):
            if Path(source) == self.source:
                first_started.set()
                if not release_first.wait(5):
                    raise TimeoutError("The test did not release the first publish")
            return promote(source, target)

        def save(source):
            try:
                results.append(save_result(source, self.target_folder, "result.mp4", promote=publish))
            except Exception as exc:
                failures.append(exc)

        first = threading.Thread(target=save, args=(self.source,))
        first.start()
        self.assertTrue(first_started.wait(5))
        second = threading.Thread(target=save, args=(second_source,))
        second.start()
        second.join(5)
        release_first.set()
        first.join(5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual({path.name for path in results}, {"result.mp4", "result (2).mp4"})
        self.assertEqual({path.read_bytes() for path in results}, {b"verified output", b"second output"})

    def test_cross_drive_copy_publishes_even_when_locked_source_cannot_be_removed(self):
        original_stat = os.stat
        original_unlink = Path.unlink
        unlink_attempts = []
        promotions = []

        def stat(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            if Path(path) == self.source.parent:
                values = list(result)
                values[2] = 101
                return os.stat_result(values)
            if Path(path) == self.target_folder:
                values = list(result)
                values[2] = 202
                return os.stat_result(values)
            return result

        def unlink(path, *args, **kwargs):
            if path == self.source:
                unlink_attempts.append(path)
                raise PermissionError(32, "sharing violation", str(path))
            return original_unlink(path, *args, **kwargs)

        def publish(temporary, target):
            promotions.append((Path(temporary), Path(target)))
            return promote(temporary, target)

        with mock.patch("server.media.os.stat", side_effect=stat), \
                mock.patch.object(Path, "unlink", new=unlink), \
                mock.patch("server.media.time.sleep"), \
                self.assertLogs("server.media", level="WARNING") as logged:
            result = save_result(self.source, self.target_folder, "result.mp4", promote=publish)

        self.assertEqual(result, self.target_folder / "result.mp4")
        self.assertEqual(result.read_bytes(), b"verified output")
        self.assertTrue(self.source.exists())
        self.assertEqual(len(unlink_attempts), 5)
        self.assertEqual(len(promotions), 1)
        temporary, target = promotions[0]
        self.assertEqual(temporary.parent, self.target_folder)
        self.assertTrue(temporary.name.startswith(".result.mp4."))
        self.assertEqual(target, result)
        self.assertFalse(temporary.exists())
        self.assertIn("could not remove source", "\n".join(logged.output))

    def test_same_drive_locked_move_falls_back_to_copy_and_promotion(self):
        promotions = []
        source_attempts = []

        def publish(temporary, target):
            temporary, target = Path(temporary), Path(target)
            promotions.append((temporary, target))
            if temporary == self.source:
                source_attempts.append(temporary)
                raise PermissionError(32, "sharing violation", str(temporary))
            return promote(temporary, target)

        with mock.patch("server.media.time.sleep"):
            result = save_result(self.source, self.target_folder, "result.mp4", promote=publish)

        self.assertEqual(result.read_bytes(), b"verified output")
        self.assertFalse(self.source.exists())
        self.assertEqual(len(source_attempts), 4)
        self.assertEqual(len(promotions), 5)
        self.assertTrue(all(target == result for _, target in promotions))
        self.assertEqual(promotions[-1][0].parent, self.target_folder)


if __name__ == "__main__":
    unittest.main()
