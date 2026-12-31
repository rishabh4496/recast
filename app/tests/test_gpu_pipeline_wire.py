"""CPU and mock checks for the optional GPU pipeline wiring."""
import os
import queue
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
import torch
from skimage.metrics import structural_similarity

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import roop.globals as globals_module
import roop.ProcessMgr as process_module
from roop.ProcessMgr import ProcessMgr, _INNER_LIP_IDX
from roop.processors import Enhance_GPEN, FaceSwapInsightFace, Mask_XSegZero


class MockSession:
    def __init__(self, name, fn):
        self.input_name = name
        self.fn = fn
        self.run_calls = 0
        self.cuda_calls = 0

    def get_inputs(self):
        return [SimpleNamespace(name=self.input_name)]

    def run(self, names, feed):
        self.run_calls += 1
        return [self.fn(feed)]

    def run_cuda(self, names, feed, **kwargs):
        self.cuda_calls += 1
        result = self.fn(feed)
        tensor = next((value for value in feed.values() if torch.is_tensor(value)), None)
        if tensor is not None and not torch.is_tensor(result):
            result = torch.as_tensor(result, device=tensor.device)
        return [result]


class RecordingTracker:
    instances = []

    def __init__(self, *args, **kwargs):
        self.cuts = []
        self.tracks = []
        self.count = 0
        type(self).instances.append(self)

    def skip(self, frames=1):
        self.count += frames

    def add(self, picture, faces, ahead=None, cut=False):
        self.cuts.append(bool(cut))
        self.count += 1

    def ready(self, end=False):
        return []

    def look_ahead(self, *args, **kwargs):
        return {}


class TimedSession:
    """Small equivalent of verify_pipeline.py's TrackedSession wrapper."""
    def __init__(self, raw):
        self.raw = raw
        self.timed_calls = 0

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def _timed(self, method, args, kwargs):
        self.timed_calls += 1
        return method(*args, **kwargs)


def ssim(a, b):
    return structural_similarity(a, b, data_range=255, channel_axis=-1)


class GPUPipelineWire(unittest.TestCase):
    def test_tracker_receives_prescan_and_thumbnail_cut_flags(self):
        manager = ProcessMgr(None)
        manager.mask_start = 0
        manager._prescan_cuts = (1,)
        manager._unused_models = lambda: set()
        manager.find_faces = lambda picture, skip, side_by_side: []
        frames = queue.Queue()
        frames.put(np.zeros((72, 128, 3), np.uint8))
        frames.put(np.zeros((72, 128, 3), np.uint8))
        frames.put(None)
        RecordingTracker.instances.clear()
        with mock.patch.object(process_module, 'Tracker', RecordingTracker), \
                mock.patch.object(globals_module, 'processing', True), \
                mock.patch.object(globals_module, 'autorotate_faces', False):
            manager._follow(frames, lambda tracked, alive: None)
        self.assertEqual(RecordingTracker.instances[-1].cuts, [False, True])

        # The fallback catches a hard change even without prescan metadata.
        manager._prescan_cuts = ()
        frames = queue.Queue()
        frames.put(np.zeros((72, 128, 3), np.uint8))
        frames.put(np.full((72, 128, 3), 255, np.uint8))
        frames.put(None)
        with mock.patch.object(process_module, 'Tracker', RecordingTracker), \
                mock.patch.object(globals_module, 'processing', True), \
                mock.patch.object(globals_module, 'autorotate_faces', False):
            manager._follow(frames, lambda tracked, alive: None)
        self.assertEqual(RecordingTracker.instances[-1].cuts, [False, True])

    def test_inner_mouth_roi_blur_matches_full_frame_reference(self):
        manager = ProcessMgr(None)
        landmarks = np.zeros((106, 2), dtype=np.float32)
        mouth = np.array([[46, 38], [52, 34], [60, 33], [69, 36],
                          [71, 43], [64, 47], [55, 46], [48, 43]], dtype=np.float32)
        indices = _INNER_LIP_IDX
        landmarks[indices] = mouth
        for x_shift, y_shift in ((0, 0), (400, 260)):
            points = landmarks.copy()
            points[indices] += [x_shift, y_shift]
            actual, box = manager.create_inner_mouth_mask_roi(points, (360, 520, 3), 60.0)
            full = np.zeros((360, 520), dtype=np.uint8)
            hull = cv2.convexHull(points[indices].astype(np.int32))
            cv2.fillConvexPoly(full, hull, 255)
            pts = points[indices].astype(np.int32)
            mouth_w = max(1, int(np.ptp(pts[:, 0])))
            mouth_h = max(1, int(np.ptp(pts[:, 1])))
            blur_px = max(1, int(max(1, int(np.sqrt(mouth_w * mouth_h))) * 60.0 / 300))
            full = cv2.GaussianBlur(full.astype(np.float32), (blur_px * 2 + 1, blur_px * 2 + 1), 0)
            full /= full.max()
            x0, y0, x1, y1 = box
            np.testing.assert_allclose(actual, full[y0:y1, x0:x1], atol=1e-7)
            self.assertLess(actual.size, full.size // 10)

    def test_model_run_cuda_helpers_match_cpu_mocks(self):
        rng = np.random.default_rng(144)

        swap = FaceSwapInsightFace.FaceSwapInsightFace()
        swap.name = 'hyperswap'
        swap.scale_in, swap.scale_out = (0.0, 1.0), (0.0, 1.0)
        swap.session = MockSession('target', lambda feed: feed['target'].clone() if torch.is_tensor(feed['target']) else feed['target'].copy())
        source = SimpleNamespace(normed_embedding=np.ones(8, np.float32), embedding=np.ones(8, np.float32))
        tiles = rng.random((1, 3, 128, 128), dtype=np.float32)
        expected_swap = swap.Run(source, None, tiles)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            actual_swap = swap.Run(source, None, torch.from_numpy(tiles)).cpu().numpy()
        self.assertGreaterEqual(ssim(np.moveaxis(expected_swap[0] * 255, 0, -1).astype(np.uint8),
                                     np.moveaxis(actual_swap[0] * 255, 0, -1).astype(np.uint8)), 0.999)
        self.assertEqual(swap.session.cuda_calls, 1)

        raw = MockSession('target', lambda feed: feed['target'].clone())
        tracked = TimedSession(raw)
        swap.session = SimpleNamespace(fast=tracked)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            swap.Run(source, None, torch.from_numpy(tiles))
        self.assertEqual(tracked.timed_calls, 1)

        mask = Mask_XSegZero.Mask_XSegZero()
        mask.sessions = [
            MockSession('in', lambda feed: np.full((feed['in'].shape[0], 256, 256, 1), 0.56, np.float32)),
            MockSession('in', lambda feed: np.full((feed['in'].shape[0], 256, 256, 1), 0.61, np.float32)),
        ]
        picture = rng.integers(0, 256, (128, 128, 3), dtype=np.uint8)
        expected_mask = mask.Run(picture, '')
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            actual_mask = mask.Run(torch.from_numpy(picture.transpose(2, 0, 1)), '')
        np.testing.assert_allclose(expected_mask, actual_mask.numpy(), atol=1e-6)

        gpen = Enhance_GPEN.Enhance_GPEN()
        gpen.model = '256'
        gpen.sessions = {256: MockSession('face', lambda feed: feed['face'].clone() if torch.is_tensor(feed['face']) else feed['face'].copy())}
        crop = rng.integers(0, 256, (256, 256, 3), dtype=np.uint8)
        target = SimpleNamespace(matrix=np.array([[1.0, 0, 0], [0, 1.0, 0]], np.float32))
        expected_gpen, expected_scale = gpen.Run(None, target, crop)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            actual_gpen, actual_scale = gpen.Run(None, target, torch.from_numpy(crop.transpose(2, 0, 1)))
        np.testing.assert_array_equal(expected_gpen, actual_gpen.permute(1, 2, 0).numpy())
        self.assertEqual(expected_scale, actual_scale)
        self.assertEqual(gpen.sessions[256].cuda_calls, 1)

    def test_tensor_roi_paste_matches_cpu_path(self):
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(match_light=0.0, blend_ratio=0.7)
        rng = np.random.default_rng(372)
        face = rng.integers(10, 246, (512, 512, 3), dtype=np.uint8)
        frame = rng.integers(10, 246, (512, 512, 3), dtype=np.uint8)
        matrix = np.eye(2, 3, dtype=np.float64)
        offsets = [0, 0, 0, 0, 20.0, 10.0]
        expected = manager.paste_face(face.copy(), None, matrix, frame.copy(), offsets,
                                       face_landmarks=None, auto_mouth=False)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            actual = manager.paste_face(torch.from_numpy(face.transpose(2, 0, 1)), None,
                                        matrix, frame.copy(), offsets,
                                        face_landmarks=None, auto_mouth=False)
        score = ssim(expected, actual)
        self.assertGreaterEqual(score, 0.99, f"CPU tensor compositor SSIM {score:.8f}")

    def test_process_mask_tensor_matches_cpu_path(self):
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(masking_text='')
        rng = np.random.default_rng(511)
        original = rng.integers(0, 256, (320, 288, 3), dtype=np.uint8)
        swapped = rng.integers(0, 256, (320, 288, 3), dtype=np.uint8)
        mask = np.linspace(0.0, 1.0, 256 * 256, dtype=np.float32).reshape(256, 256, 1)
        processor = SimpleNamespace(Run=lambda frame, keywords: mask)
        expected = manager.process_mask(processor, original, swapped.copy())
        actual = manager.process_mask(
            processor,
            torch.from_numpy(original.transpose(2, 0, 1)),
            torch.from_numpy(swapped.transpose(2, 0, 1).copy()),
        ).permute(1, 2, 0).numpy()
        score = ssim(expected, actual)
        self.assertGreaterEqual(score, 0.99, f"CPU tensor mask SSIM {score:.8f}")

    def test_tensor_roi_paste_prefilters_shrinking_affines(self):
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(match_light=0.0, blend_ratio=0.7)
        rng = np.random.default_rng(991)
        face = rng.integers(0, 256, (512, 512, 3), dtype=np.uint8)
        frame = rng.integers(0, 256, (800, 800, 3), dtype=np.uint8)
        matrix = np.array([[0.25, 0, 156.0], [0, 0.25, 156.0]], dtype=np.float64)
        offsets = [0, 0, 0, 0, 20.0, 10.0]
        expected = manager.paste_face(face.copy(), None, matrix, frame.copy(), offsets,
                                       face_landmarks=None, auto_mouth=False)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            actual = manager.paste_face(torch.from_numpy(face.transpose(2, 0, 1)), None,
                                        matrix, frame.copy(), offsets,
                                        face_landmarks=None, auto_mouth=False)
        score = ssim(expected, actual)
        self.assertGreaterEqual(score, 0.99, f"shrinking tensor compositor SSIM {score:.8f}")

    def test_run_cuda_chunks_four_tiles_when_profile_max_batch_is_one(self):
        swap = FaceSwapInsightFace.FaceSwapInsightFace()
        swap.name = 'hyperswap_zero'
        swap.scale_in, swap.scale_out = (0.5, 0.5), (0.5, 0.5)
        batch_sizes = []

        def single_batch_fn(feed):
            batch_sizes.append(int(feed['target'].shape[0]))
            if feed['target'].shape[0] > 1:
                raise ValueError("shape outside profile max=1")
            return feed['target'].clone()

        sess = MockSession('target', single_batch_fn)
        sess._input_profiles = {
            'target': {'min': (1, 3, 256, 256), 'opt': (1, 3, 256, 256), 'max': (1, 3, 256, 256)},
            'source': {'min': (1, 512), 'opt': (1, 512), 'max': (1, 512)},
        }
        swap.session = sess
        source = SimpleNamespace(normed_embedding=np.ones(512, np.float32),
                                 embedding=np.ones(512, np.float32))
        tiles = torch.rand((4, 3, 256, 256), dtype=torch.float32)
        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True):
            out = swap.Run(source, None, tiles)
        self.assertEqual(tuple(out.shape), (4, 3, 256, 256))
        self.assertEqual(batch_sizes, [1, 1, 1, 1])

    def test_real_face_with_kps_and_steady_runs_models_on_cuda_route(self):
        from roop.any_angle import TEMPLATE
        from roop.steady import Link
        from roop.typing import Face

        rng = np.random.default_rng(808)
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(
            subsample_size=256,
            num_swap_steps=1,
            masking_text='',
            blend_ratio=0.7,
            match_light=0.35,
            restore_original_mouth=False,
            inner_mouth_blend=0.0,
            expression_strength=0.0,
            use_source_bank=False,
            use_3d_recon=False,
            use_frontalization=False,
        )
        source_face = SimpleNamespace(
            normed_embedding=np.ones(16, np.float32),
            embedding=np.ones(16, np.float32),
            mask_offsets=[0, 0, 0, 0, 20.0, 10.0],
        )
        manager.input_face_datas = [SimpleNamespace(faces=[source_face], face_3d=None, face_poses=None)]

        swap = FaceSwapInsightFace.FaceSwapInsightFace()
        swap.name = 'hyperswap_zero'
        swap.model_output_size = 256
        swap.scale_in, swap.scale_out = (0.0, 1.0), (0.0, 1.0)
        swap.session = MockSession('target', lambda feed: feed['target'].clone())

        mask = Mask_XSegZero.Mask_XSegZero()
        mask.sessions = [
            MockSession('in', lambda feed: np.full((feed['in'].shape[0], 256, 256, 1), 0.7, np.float32)),
            MockSession('in', lambda feed: np.full((feed['in'].shape[0], 256, 256, 1), 0.8, np.float32)),
        ]

        gpen = Enhance_GPEN.Enhance_GPEN()
        gpen.model = '256'
        gpen.sessions = {256: MockSession('face', lambda feed: feed['face'].clone())}
        manager.processors = [swap, mask, gpen]

        frame = rng.integers(30, 220, (480, 640, 3), dtype=np.uint8)
        kps = (TEMPLATE * 1.8 + np.array([220.0, 140.0])).astype(np.float32)
        target_face = Face(kps=kps, bbox=np.array([200, 120, 420, 360], np.float32), det_score=0.95)
        target_face['steady'] = Link()

        with mock.patch('roop.gpu_composite.gpu_composite_available', return_value=True), \
                mock.patch.object(torch.cuda, 'is_available', return_value=False):
            out = manager.process_face(0, target_face, frame.copy())
        self.assertEqual(out.shape, frame.shape)
        self.assertEqual(swap.session.cuda_calls, 1)
        self.assertEqual(mask.sessions[0].cuda_calls, 1)
        self.assertEqual(mask.sessions[1].cuda_calls, 1)
        self.assertEqual(gpen.sessions[256].cuda_calls, 1)
        self.assertTrue(target_face['steady']._done.is_set())

    def test_cut_frame_forces_immediate_search_and_blocks_backward_walk(self):
        from roop.any_angle import TEMPLATE
        from roop.face_track import Tracker
        from roop.typing import Face

        manager = ProcessMgr(None)
        manager.mask_start = 0
        manager._prescan_cuts = frozenset({1})
        manager._prescan_cuts_ready = True
        manager._unused_models = lambda: set()
        searched_values = []

        def fake_find_faces(picture, skip, side_by_side):
            searched_values.append(int(picture[0, 0, 0]))
            return []

        manager.find_faces = fake_find_faces
        frames = queue.Queue()
        for val in (10, 20, 30):
            frames.put(np.full((64, 64, 3), val, np.uint8))
        frames.put(None)
        RecordingTracker.instances.clear()
        with mock.patch.object(process_module, 'Tracker', RecordingTracker), \
                mock.patch.object(globals_module, 'processing', True), \
                mock.patch.object(globals_module, 'autorotate_faces', True):
            manager._follow(frames, lambda tracked, alive: None)
        # Frame 0 (number % 4 == 0) and Frame 1 (is_cut == True) must both trigger full-frame searches.
        self.assertEqual(sorted(searched_values), [10, 20])

        # Tracker.reset() must prevent _new_track from walking backwards into pre-cut buffered frames.
        researched_frames = []

        def fake_research(picture, _points):
            researched_frames.append(int(picture[0, 0, 0]))
            f = Face(kps=TEMPLATE.astype(np.float32), bbox=np.array([0, 0, 112, 112], np.float32), det_score=0.9)
            f.embedding = np.ones(8, np.float32)
            return f

        tracker = Tracker(research=fake_research)
        tracker.add(np.full((128, 128, 3), 1, np.uint8), None)
        tracker.add(np.full((128, 128, 3), 2, np.uint8), None)
        f_new = Face(kps=TEMPLATE.astype(np.float32), bbox=np.array([0, 0, 112, 112], np.float32), det_score=0.95)
        f_new.embedding = np.ones(8, np.float32)
        tracker.add(np.full((128, 128, 3), 3, np.uint8), [f_new], cut=True)
        self.assertEqual(researched_frames, [])


if __name__ == '__main__':
    unittest.main()
