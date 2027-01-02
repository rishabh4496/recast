"""CPU-only regression tests for redundant detection and recognition work."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from roop import any_angle as aa
from roop import face_track as ft
from roop import face_util


class Face(dict):
    __getattr__ = dict.get


class Detector:
    def __init__(self, score=0.99, points=None):
        self.score = score
        self.points = aa._CROP_TEMPLATE.copy() if points is None else np.asarray(points, float)
        self.calls = 0

    def forward(self, image, threshold):
        self.calls += 1
        points = self.points
        box = np.concatenate([points.min(0) - 12, points.max(0) + 12])
        return [np.array([[self.score]])], [box[None]], [points[None]]

    @staticmethod
    def nms(boxes):
        return [0]


class Recognition:
    def __init__(self):
        self.calls = 0
        self.embedding = np.eye(512, dtype=np.float32)[0]

    def get(self, crop, face):
        self.calls += 1
        face.embedding = self.embedding.copy()


def make_face(x=200, y=200, size=112, embedding=None, score=0.99, pose=None):
    matrix = np.array([[112 / size, 0, 56 - (112 / size) * x],
                       [0, 112 / size, 56 - (112 / size) * y]])
    back = np.linalg.inv(np.vstack([matrix, [0, 0, 1]]))[:2]
    embedding = np.eye(512, dtype=np.float32)[0] if embedding is None else embedding
    result = Face(kps=aa.move(aa.TEMPLATE, back).astype(np.float32), embedding=embedding,
                  normed_embedding=embedding / max(np.linalg.norm(embedding), 1e-6),
                  det_score=score, visible=1.0)
    if pose is not None:
        result.pose = pose
    return result


class TrackingDeduplication(unittest.TestCase):
    def setUp(self):
        self.detector = Detector()
        self.recognition = Recognition()
        self.analyser = SimpleNamespace(
            det_model=self.detector,
            models={'detection': self.detector, 'recognition': self.recognition},
            scanner=None,
            landmarker=None,
        )
        self.analyser.get = lambda frame: []
        self.get_analyser = mock.patch.object(face_util, 'get_face_analyser', return_value=self.analyser)
        self.get_threshold = mock.patch.object(face_util, '_det_threshold', return_value=0.5)
        self.get_analyser.start()
        self.get_threshold.start()
        self.addCleanup(self.get_analyser.stop)
        self.addCleanup(self.get_threshold.stop)

    def research(self, picture, points):
        return face_util.measure_face(picture, points)

    def test_steady_frontal_track_skips_mirror_and_most_arcface_calls(self):
        tracker = ft.Tracker(self.research)
        tracker.add(np.zeros((aa.CROP, aa.CROP, 3), np.uint8), [make_face()])
        total = 12
        for index in range(1, total + 1):
            tracker.add(np.zeros((aa.CROP, aa.CROP, 3), np.uint8), None)

        # One crop detector pass per frame; the mirrored pass would double this.
        self.assertEqual(self.detector.calls, total)
        # The first two frames and the six-frame cadence stay fresh.
        self.assertLess(self.recognition.calls, total // 2)
        self.assertEqual(self.recognition.calls, 3)
        track = tracker.tracks[0]
        self.assertIsNotNone(track.embedding)
        self.assertIsNotNone(track.normed_embedding)

    def test_profile_and_low_confidence_force_fresh_arcface(self):
        cache = {
            'embedding': self.recognition.embedding,
            'normed_embedding': self.recognition.embedding,
            'det_score': 0.99,
        }
        points = aa.TEMPLATE.copy()
        tagged = ft._TrackPoints(points, cache)
        profile = np.array([[48., 50.], [64., 50.], [66., 72.], [50., 92.], [64., 92.]])
        self.detector.points = (profile - 56) * aa.FACE_SCALE + aa.CROP / 2
        face = face_util.measure_face(np.zeros((aa.CROP, aa.CROP, 3), np.uint8), tagged)
        self.assertIsNotNone(face)
        self.assertEqual(self.recognition.calls, 1)
        self.assertFalse(face.get('_recognition_skipped', False))

        self.recognition.calls = 0
        self.detector.points = aa._CROP_TEMPLATE.copy()
        self.detector.score = 0.65
        face = face_util.measure_face(np.zeros((aa.CROP, aa.CROP, 3), np.uint8), tagged)
        self.assertIsNotNone(face)
        self.assertEqual(self.recognition.calls, 1)
        self.assertFalse(face.get('_recognition_skipped', False))

    def test_sudden_area_jump_forces_fresh_arcface(self):
        tagged = ft._TrackPoints(aa.TEMPLATE.copy(), {
            'embedding': self.recognition.embedding,
            'normed_embedding': self.recognition.embedding,
            'det_score': 0.99,
        })
        self.detector.points = (aa._CROP_TEMPLATE - aa.CROP / 2) * 1.2 + aa.CROP / 2
        face = face_util.measure_face(np.zeros((aa.CROP, aa.CROP, 3), np.uint8), tagged)
        self.assertIsNotNone(face)
        self.assertEqual(self.recognition.calls, 1)

    def test_close_tracks_and_recovery_do_not_use_cached_recognition(self):
        tracker = ft.Tracker(self.research)
        tracker.add(None, [make_face(200), make_face(500)])
        first, second = tracker.tracks
        first.acquired = second.acquired = -4
        first.last_recognition = second.last_recognition = 0
        picture = np.zeros((aa.CROP, aa.CROP, 3), np.uint8)
        self.recognition.calls = 0
        tracker._look(first, first.last + 1, picture)
        self.assertEqual(self.recognition.calls, 0)
        # Two expanded face boxes overlap after the tracks converge.
        second.poses[second.last] = ft._pose(make_face(320))
        self.assertFalse(tracker._can_skip_recognition(first, first.last + 1))
        tracker._look(first, first.last + 1, picture)
        self.assertEqual(self.recognition.calls, 1)
        # A gap means recovery and always asks the recognition model again.
        second.poses[second.last] = ft._pose(make_face(500))
        self.assertFalse(tracker._can_skip_recognition(first, first.last + 2))
        tracker._look(first, first.last + 2, picture)
        self.assertEqual(self.recognition.calls, 2)

    def test_cut_and_reset_start_new_track_ids(self):
        tracker = ft.Tracker()
        tracker.add(None, [make_face()])
        first = tracker.tracks[-1]
        second_embedding = np.eye(512, dtype=np.float32)[1]
        tracker.add(None, [make_face(205, embedding=second_embedding)], cut=True)
        self.assertNotEqual(first.number, tracker.tracks[-1].number)
        second = tracker.tracks[-1]
        np.testing.assert_array_equal(second.identity, second_embedding)
        tracker.reset()
        tracker.add(None, [make_face(210)])
        self.assertNotEqual(second.number, tracker.tracks[-1].number)

    def test_two_frame_clip_keeps_each_measured_position(self):
        tracker = ft.Tracker()
        measured = [make_face(200), make_face(250)]
        for face in measured:
            tracker.add(None, [face])

        finished = list(tracker.ready(end=True))

        self.assertEqual(len(finished), 2)
        for (_, outputs), expected in zip(finished, measured):
            self.assertEqual(len(outputs), 1)
            np.testing.assert_allclose(ft._pose(outputs[0][1]), ft._pose(expected), atol=1e-5)

    def test_clear_upright_frame_stops_redundant_turn_scans(self):
        self.detector.calls = 0
        self.detector.points = aa.TEMPLATE * 2 + [100, 100]
        box = np.array([60, 60, 300, 300], dtype=np.float32)
        measured = Face(bbox=box, kps=aa.TEMPLATE * 2 + [100, 100], det_score=0.99)
        self.analyser.det_model = self.detector
        with mock.patch.object(aa, '_measured', return_value=[measured]):
            found = aa.find_faces(self.analyser, np.zeros((640, 640, 3), np.uint8), 0.5)
        self.assertEqual(found, [measured])
        self.assertEqual(self.detector.calls, 1)

    def test_lookahead_cache_cancelled_when_recognition_refreshes_between_frames(self):
        emb_a = np.eye(512, dtype=np.float32)[0]
        emb_b = np.zeros(512, dtype=np.float32)
        emb_b[0], emb_b[1] = 0.8, 0.6

        def research(pic, pts):
            return make_face(200, embedding=emb_b)

        tracker = ft.Tracker(research=research)
        for _ in range(5):
            tracker.add(None, [make_face(200, embedding=emb_a)])
        track = tracker.tracks[0]

        class FakeFuture:
            def __init__(self, value):
                self._value = value
                self.cancelled = False

            def cancel(self):
                self.cancelled = True

            def result(self):
                return self._value

        futures = []

        def submit(fn, pic, pts):
            fut = FakeFuture(make_face(200, embedding=emb_a))
            futures.append((pts, fut))
            return fut

        ahead = tracker.look_ahead(6, None, submit)
        self.assertTrue(hasattr(ahead[track.number][0], '_track_cache'))
        tracker.add(None, [make_face(200, embedding=emb_b)])
        tracker.add(None, None, ahead=ahead)
        self.assertTrue(futures[0][1].cancelled)
        np.testing.assert_allclose(track.faces[6].embedding[:2], emb_b[:2], atol=1e-6)


if __name__ == '__main__':
    unittest.main()
