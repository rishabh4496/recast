"""Engine behaviour that does not need the models: face selection, skipping, and
video jobs that must fail cleanly instead of hanging."""
import os
import shutil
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

os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

import roop.face_util as face_util
import roop.globals as g
import roop.ProcessMgr as pm
import roop.util_ffmpeg as ffmpeg
from roop.any_angle import TEMPLATE
from roop.paint import Paint
from roop.ffmpeg_writer import FFMPEG_VideoWriter

FRAME = np.zeros((200, 200, 3), np.uint8)


class Box(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


def face(x1, y1, x2, y2, embedding=(1.0, 0.0)):
    return Box(bbox=np.array([x1, y1, x2, y2], np.float32),
               kps=np.array([[x1, y1], [x2, y2]], np.float32),
               landmark_2d_106=np.array([[x1, y1]], np.float32),
               landmark_3d_68=np.array([[x1, y1, 7]], np.float32),
               embedding=np.array(embedding))


def manager(mode="all", targets=()):
    m = pm.ProcessMgr(None)
    m.input_face_datas = [object()]
    m.target_face_datas = list(targets)
    m._unused_models = lambda: set()    # would load the models to find out
    m.options = SimpleNamespace(
        swap_mode=mode, selected_index=0, face_distance_threshold=0.5,
        max_num_reuse_frame=15, steady_video=False, subsample_size=128)
    m.process_face = lambda index, f, frame: frame + 1
    return m


class CloseUpFaces(unittest.TestCase):
    def detect(self, wrapper, inner):
        """The stub only sees a face when the picture has a border."""
        def fake(frame):
            pad = (frame.shape[0] - 200) // 2
            return [face(pad + 20, pad + 30, pad + 180, pad + 190)] if pad else []
        with mock.patch.object(face_util, inner, fake):
            return wrapper(FRAME)

    def test_face_is_found_and_mapped_back(self):
        found = self.detect(face_util.get_all_faces, "_detect_upright")
        self.assertEqual(len(found or []), 1)
        self.assertEqual(found[0].bbox.tolist(), [20, 30, 180, 190])
        self.assertEqual(found[0].kps.tolist(), [[20, 30], [180, 190]])
        self.assertEqual(found[0].landmark_3d_68.tolist(), [[20, 30, 7]])


class FaceSelection(unittest.TestCase):
    def setUp(self):
        g.no_face_action = pm.eNoFaceAction.USE_ORIGINAL_FRAME

    def test_missed_faces_are_retried_where_they_were_last_seen(self):
        m = manager()
        m.last_found_bboxes = np.array([[10, 10, 90, 90], [110, 10, 190, 90]], np.float32)
        with mock.patch.object(pm, "get_all_faces_auto", return_value=[]), \
             mock.patch.object(pm, "_detect_face_in_roi", side_effect=lambda f, b: face(*b)):
            _, swapped, _ = m.swap_faces(FRAME)
        self.assertEqual(swapped, 2)

    def run_dissimilar(self, faces, mode="selected"):
        g.no_face_action = pm.eNoFaceAction.SKIP_FRAME_IF_DISSIMILAR
        m = manager(mode, [face(0, 0, 1, 1, (1.0, 0.0))])
        with mock.patch.object(pm, "get_all_faces_auto", return_value=faces):
            return m.process_frame(FRAME)

    def test_skip_if_dissimilar(self):
        self.assertIsNone(self.run_dissimilar([face(0, 0, 9, 9, (0.0, 1.0))]), "other person: drop")
        self.assertIs(self.run_dissimilar([]), FRAME, "nobody there: keep")
        self.assertEqual(self.run_dissimilar([face(0, 0, 9, 9, (1.0, 0.0))]).max(), 1, "match: swap")


class PreviewCancellation(unittest.TestCase):
    def test_preview_cancellation_reaches_face_search(self):
        m = manager()
        stopped = threading.Event()
        m._preview_cancelled = stopped.is_set

        def search(*args, cancelled=None, **kwargs):
            self.assertIsNotNone(cancelled)
            stopped.set()
            self.assertTrue(cancelled())
            return []

        with mock.patch.object(pm, "get_all_faces_auto", side_effect=search):
            self.assertEqual(m.find_faces(FRAME), [])
        self.assertTrue(stopped.is_set())

    def test_cancelled_preview_does_not_finish_swapping_the_old_frame(self):
        m = manager()
        stopped = threading.Event()
        swapped = FRAME + 1

        def scan(*args, **kwargs):
            stopped.set()
            return 1, 1, swapped

        m._preview_cancelled = stopped.is_set
        m.swap_faces = scan
        result = m.process_frame(FRAME)
        self.assertIs(result, FRAME)


class Colours(unittest.TestCase):
    def test_colours_meet_at_the_edge(self):
        size = 512
        y, x = np.mgrid[:size, :size]
        matte = np.clip((200 - np.hypot(x - 256, y - 256)) / 40 + 0.5, 0, 1).astype(np.float32)
        original = np.full((size, size, 3), (120, 140, 180), np.uint8)
        face = np.full((size, size, 3), (100, 130, 200), np.uint8)
        face[200:210, 200:300] = 20         # a detail, which has to stay
        matched = pm.ProcessMgr.match_edges(face, original, matte).astype(int)
        np.testing.assert_allclose(matched[256, 60], original[0, 0], atol=2)
        self.assertGreater(matched[256, 256].min() - matched[205, 250].max(), 60)
        np.testing.assert_array_equal(pm.ProcessMgr.match_edges(face, original, matte * 0), face)


class RenderDecode(unittest.TestCase):
    def test_full_frame_decode_caps_ffmpeg_threads(self):
        opened = []

        class Capture:
            def get(self, prop):
                return 25 if prop == cv2.CAP_PROP_FPS else 0

            def read(self):
                return True, FRAME

            def release(self):
                pass

        def open_video(path, threads=0):
            opened.append(threads)
            return Capture()

        with mock.patch.object(pm, "Video", side_effect=open_video):
            frames = list(pm.ProcessMgr._full_frames("clip.mp4", 0, 1))

        self.assertEqual(opened, [4])
        self.assertEqual(len(frames), 1)
        self.assertIs(frames[0][0], FRAME)

class VideoJobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.clip = str(Path(cls.dir.name, "clip.mp4"))
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x120:d=1:r=20",
                        "-f", "lavfi", "-i", "sine=d=1", "-c:a", "pcm_s16le", "-c:v", "libx264",
                        cls.clip.replace(".mp4", ".mkv")], check=True)
        cls.clip = cls.clip.replace(".mp4", ".mkv")

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def run_video(self, m, faces=(), threads=2, start=0, paints=()):
        g.processing, g.video_encoder, g.video_quality = True, "libx264", 20
        m.find_faces = lambda frame, skip=(), side_by_side=map: list(faces)
        out, error = str(Path(self.dir.name, "out.mp4")), []
        shutil.rmtree(Path(self.dir.name, "parts"), ignore_errors=True)

        def work():
            try:
                m.run_batch_inmem(self.clip, out, start, 20, 20, threads, paints=paints)
            except Exception as exc:
                error.append(exc)
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(8)
        self.assertFalse(t.is_alive(), "the job is hanging")
        return error

    def test_good_video_finishes(self):
        m = manager()
        m.process_frame = lambda f, chosen: f
        self.assertEqual(self.run_video(m), [])

    def steady_video(self, fails=None, threads=4):
        """(errors, the links in the order of the frames, frames whose link had a finished one before it)"""
        m, order, linked, lock = manager(), [], set(), threading.Lock()
        m.options.steady_video = True
        link_faces = m._link_faces
        m._link_faces = lambda *a: [order.append(link) or link for link in link_faces(*a)]

        def process_face(index, f, frame):
            link, number = f['steady'], order.index(f['steady'])
            time.sleep(0.02 * (number % 3 == 0))        # later frames overtake
            if fails and number == 5:
                raise fails
            square = np.full((512, 512, 3), 90, np.uint8)
            with lock:
                before = link.before
            pm.steady(square + 9, square, link)
            if before is not None and before.change is not None:
                linked.add(number)
            return frame
        m.process_face = process_face
        one = face(20, 20, 90, 90)
        one.kps = TEMPLATE.astype(np.float32) * 0.6 + 20
        return self.run_video(m, [one], threads), order, linked

    def test_steady_video_links_every_frame_to_the_one_before(self):
        for threads in (1, 4):
            errors, order, linked = self.steady_video(threads=threads)
            self.assertEqual(errors, [])
            self.assertEqual(len(order), 20)
            self.assertEqual(linked, set(range(1, 20)))
            self.assertTrue(all(link.before is None for link in order), "old frames stay in memory")

    def test_steady_video_goes_on_after_a_gpu_error(self):
        errors, order, linked = self.steady_video(RuntimeError("CUDA out of memory"))
        self.assertEqual(errors, [])
        self.assertEqual(linked, set(range(1, 20)) - {5, 6})

    def test_steady_video_stops_after_a_crash(self):
        self.assertIn("boom", str(self.steady_video(ValueError("boom"))[0]))

    def test_paint_follows_the_person_and_the_frames_of_the_whole_file(self):
        dot = [("original", 0.2, [(0.5, 0.5)])]
        for start in (0, 7):        # 7: only the end of the video gets swapped
            m, seen, lock = manager(), {}, threading.Lock()

            def process_face(index, f, frame):
                with lock:
                    seen.setdefault(int(f.kps[0][0] > 90), []).append(f.get('paint') is not None)
                return frame
            m.process_face = process_face
            left, right = face(5, 5, 60, 60, (1.0, 0.0)), face(95, 5, 150, 60, (0.0, 1.0))
            left.kps = TEMPLATE.astype(np.float32) * 0.5 + 2
            right.kps = left.kps + [95, 0]
            paints = [Paint([0.1, 1.0], [(10, dot), (15, [])])]
            self.assertEqual(self.run_video(m, [left, right], threads=1, start=start, paints=paints), [])
            self.assertEqual(seen[1], [10 <= i < 15 for i in range(start, 20)])
            self.assertFalse(any(seen[0]), "nobody painted on the person on the left")

    def test_steady_video_with_tensorrt_takes_turns(self):
        with mock.patch.object(g, "execution_providers", ["TensorrtExecutionProvider"]):
            self.assertEqual(self.steady_video()[0], [])

    def test_crash_in_a_frame_stops_the_job(self):
        m = manager()
        m.process_frame = mock.Mock(side_effect=ValueError("boom"))
        self.assertIn("boom", str(self.run_video(m)))

    def test_missing_model_stops_the_job(self):
        m = manager()
        m._unused_models = mock.Mock(side_effect=RuntimeError("no model"))
        self.assertIn("no model", str(self.run_video(m)))

    def test_failing_video_writer_stops_the_job(self):
        m = manager()
        m.process_frame = lambda f, chosen: f
        with mock.patch.object(FFMPEG_VideoWriter, "write_frame", side_effect=IOError("disk full")):
            self.assertIn("disk full", str(self.run_video(m)))

    def test_audio_the_container_cannot_hold_is_converted(self):
        silent, final = (str(Path(self.dir.name, n)) for n in ("silent.webm", "final.webm"))
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", self.clip, "-an", "-c:v", "libvpx-vp9", silent], check=True)
        self.assertTrue(ffmpeg.restore_audio(silent, self.clip, [(0, 20 / 25)], final))
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", final],
                               capture_output=True, text=True).stdout.split()
        self.assertEqual(sorted(probe), ["audio", "video"])

    def test_quality_reaches_the_nvidia_encoder(self):
        with mock.patch("roop.ffmpeg_writer.sp.Popen") as popen:
            FFMPEG_VideoWriter("x.mp4", (64, 64), 25, codec="h264_nvenc", crf=33)
        args = popen.call_args[0][0]
        self.assertIn("-cq", args)
        self.assertNotIn("-crf", args)


class NeededModels(unittest.TestCase):
    def test_dmdnet_gets_the_points_it_works_with(self):
        for processors, skipped in (({"gpen": {}}, True), ({"dmdnet": {}}, False)):
            manager = pm.ProcessMgr(None)
            manager.options = SimpleNamespace(processors=processors, restore_original_mouth=False)
            with mock.patch.object(pm, "get_face_analyser", return_value=SimpleNamespace(landmarker=object())):
                self.assertEqual("landmark_2d_106" in manager._unused_models(), skipped)


class Sound(unittest.TestCase):
    def test_dropped_frames_of_the_video_before_are_forgotten(self):
        manager = pm.ProcessMgr(None)
        manager.skipped_frame_indices = [3]
        with mock.patch.object(pm.cv2, "VideoCapture", side_effect=RuntimeError("far enough")):
            with self.assertRaises(RuntimeError):
                manager.run_batch_inmem("b.mp4", "out.mp4", 0, 9, 25)
        self.assertEqual(manager.skipped_frame_indices, [])


class TextMask(unittest.TestCase):
    def test_model_is_found_from_any_folder_and_sees_real_colours(self):
        import torch
        import roop.processors.Mask_Clip2Seg as clip2seg
        seen = []
        model = mock.MagicMock(side_effect=lambda img, words: (seen.append(img), [torch.zeros(1, 1, 256, 256)])[1])
        with mock.patch.object(clip2seg, "CLIPDensePredT", return_value=model), \
                mock.patch.object(clip2seg, "conditional_download"), \
                mock.patch.object(clip2seg.torch, "load") as load:
            mask = clip2seg.Mask_Clip2Seg()
            mask.Initialize({"devicename": "cpu"})
            red = np.zeros((64, 64, 3), np.uint8)
            red[..., 2] = 255       # OpenCV keeps red last
            mask.Run(red, "hair")
        self.assertTrue(os.path.isabs(load.call_args[0][0]))
        self.assertGreater(seen[0][0, 0].mean(), seen[0][0, 2].mean())


def tearDownModule():
    """A job that hangs leaves threads behind that would block the exit."""
    stuck = [t for t in threading.enumerate() if t is not threading.current_thread() and not t.daemon]
    if stuck:
        print(f"FAILED: threads still running: {[t.name for t in stuck]}", file=sys.stderr, flush=True)
        os._exit(1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
