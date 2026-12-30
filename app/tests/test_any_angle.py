"""The maths of faces at any angle and of following them. No models, no GPU.

    app/env/Scripts/python -m unittest tests.test_any_angle      (from the app folder)
"""
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roop.any_angle as aa
from roop import face_track as ft

PICTURE = np.zeros((4, 4, 3), np.uint8)
ANNA, BEN = np.eye(512, dtype=np.float32)[:2]


class Face(dict):
    __getattr__ = dict.get


def face(x, y, turn=0.0, size=100.0, who=ANNA, score=0.9, yaw=0.0):
    """A face with its centre at x, y, turned clockwise by `turn` degrees."""
    back = np.linalg.inv(np.vstack([ft._matrix([x, y, np.radians(turn), np.log(size / 112)]), [0, 0, 1]]))[:2]
    return Face(kps=aa.move(aa.TEMPLATE, back).astype(np.float32), embedding=who, det_score=score, pose=(0, yaw, 0))


class World:
    """Faces that really are there, as {name: function(frame) -> face or None}."""

    def __init__(self, count, **people):
        self.count, self.people = count, people
        self.now = 0

    def at(self, index):
        return [f for f in (p(index) for p in self.people.values()) if f is not None]

    def track(self, searched=lambda i, f: True, researched=lambda i, f: True, every=1, noise=0.0):
        rng = np.random.default_rng(0)
        pictures = [np.full((2, 2, 3), i, np.uint8) for i in range(self.count)]

        def shaken(f):
            return Face(f, kps=f['kps'] + rng.normal(0, noise, (5, 2)).astype(np.float32))

        def research(picture, points):
            index = int(picture[0, 0, 0])
            near = [f for f in self.at(index) if researched(index, f) and aa._same_place(f['kps'], points)]
            return shaken(min(near, key=lambda f: np.hypot(*(f['kps'].mean(0) - points.mean(0))))) if near else None

        tracker, out = ft.Tracker(research), []
        for i, picture in enumerate(pictures):
            tracker.add(picture, [shaken(f) for f in self.at(i) if searched(i, f)] if i % every == 0 else None)
            out += tracker.ready()
        out += tracker.ready(end=True)
        assert [int(p[0, 0, 0]) for p, _ in out] == list(range(self.count)), "every frame once, in order"
        return [found for _, found in out]


class Geometry(unittest.TestCase):
    def test_similarity_recovers_every_turn(self):
        for turn in range(-180, 181, 15):
            f = face(300, 200, turn, 150)
            matrix = aa.similarity(f['kps'], aa.TEMPLATE)
            np.testing.assert_allclose(aa.move(f['kps'], matrix), aa.TEMPLATE, atol=1e-3)
            self.assertAlmostEqual(aa.scale_of(matrix), 112 / 150, places=4)
            self.assertAlmostEqual((aa.roll_of(matrix) + turn + 180) % 360, 180, places=2)

    def test_never_mirrors(self):
        mirrored = aa.TEMPLATE * [-1, 1]
        self.assertGreater(np.linalg.det(aa.similarity(mirrored, aa.TEMPLATE)[:, :2]), 0)

    def test_pose_and_back(self):
        f = face(50, 60, 170, 90)
        np.testing.assert_allclose(ft._matrix(ft._pose(f)), aa.similarity(f['kps'], aa.TEMPLATE), atol=1e-4)

    def test_shrinking_keeps_the_place(self):
        """A blob lands on the same spot whether or not the picture is reduced first."""
        picture = np.zeros((900, 900), np.uint8)
        cv2.circle(picture, (600, 300), 60, 255, -1)
        for scale in (0.9, 0.5, 0.17):
            for turn in (0, 35, 180):
                a = np.radians(turn)
                m = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]) * scale
                m = np.hstack([m, (100 - m @ [600, 300])[:, None]])
                small = aa.warp_shrinking(picture, m, (200, 200)).astype(float)
                y, x = np.mgrid[:200, :200]
                self.assertAlmostEqual((x * small).sum() / small.sum(), 100, delta=0.15)
                self.assertAlmostEqual((y * small).sum() / small.sum(), 100, delta=0.15)

    def test_turned_views_map_back(self):
        """One face in the frame, seen in all four views, ends up in one place."""
        frame = np.zeros((360, 640, 3), np.uint8)
        real = face(400, 150, 90, 80)['kps']

        class Model:
            views = 0

            def forward(self, image, threshold):
                turns, self.views = self.views, self.views + 1
                points = real.astype(float).copy()
                for _ in range(turns):  # a counter-clockwise quarter turn of a 640 px square
                    points = np.column_stack([points[:, 1], 639 - points[:, 0]])
                box = np.concatenate([points.min(0) - 20, points.max(0) + 20])
                return [np.array([[0.9]])], [box[None]], [points[None]]

            def nms(self, boxes):
                return [0]
        strong, weak = aa._scan(Model(), frame, 0, 0.5)
        for _, points in strong + weak:
            np.testing.assert_allclose(points, real, atol=0.6)
        np.testing.assert_allclose(max(strong, key=lambda h: h[0])[1], real, atol=0.6)
        self.assertEqual(len(aa._best_per_place(strong + weak)), 1)


class Measuring(unittest.TestCase):
    """One upright look at a face, with a detector that says what it is told."""

    def look(self, points, mirrored, score=0.9, spread=1):
        def upright(p, flip):
            p = (np.asarray(p, float) - 56) * aa.FACE_SCALE + aa.CROP / 2
            return np.column_stack([aa.CROP - 1 - p[:, 0], p[:, 1]])[[1, 0, 2, 4, 3]] if flip else p

        def forward(image, threshold):
            flip = image[0, 0, 0] == 0      # the marked corner has moved to the other side
            p = mirrored if flip else points
            if p is None:
                return [np.zeros((0, 1))], [np.zeros((0, 4))], [np.zeros((0, 5, 2))]
            p = upright(p, flip)
            middle, half = (p.min(0) + p.max(0)) / 2, np.ptp(p, 0) / 2 * spread
            return [np.array([[score]])], [np.concatenate([middle - half, middle + half])[None]], [p[None]]

        analyser = SimpleNamespace(models={}, det_model=SimpleNamespace(forward=forward, nms=lambda boxes: [0]))
        frame = np.zeros((aa.CROP, aa.CROP, 3), np.uint8)
        frame[:, :100] = 255
        return aa.measure(analyser, frame, aa._CROP_TEMPLATE, 0.5)

    def test_both_views_are_averaged(self):
        found = self.look(aa.TEMPLATE + [2, 0], aa.TEMPLATE - [2, 0])
        np.testing.assert_allclose(found.kps, aa._CROP_TEMPLATE, atol=0.01)
        self.assertEqual(found.visible, 1)

    def test_weak_hit_needs_the_mirrored_view(self):
        self.assertIsNone(self.look(aa.TEMPLATE, None, score=0.45))
        self.assertIsNone(self.look(aa.TEMPLATE, aa.TEMPLATE + [25, 0], score=0.45))
        self.assertIsNotNone(self.look(aa.TEMPLATE, aa.TEMPLATE, score=0.45))
        self.assertIsNotNone(self.look(aa.TEMPLATE, None, score=0.9))

    def test_points_in_a_heap_are_no_face(self):
        self.assertIsNotNone(self.look(aa.TEMPLATE, aa.TEMPLATE, spread=3.5))
        self.assertIsNone(self.look(aa.TEMPLATE, aa.TEMPLATE, spread=9))

    def test_ghost_inside_a_face_is_dropped(self):
        """Measured: a tilted hit on a good one, its points close together."""
        def hit(score, box, points):
            return SimpleNamespace(det_score=score, bbox=np.array(box, float), kps=np.array(points, float))
        ghost = hit(0.93, [123, 148, 456, 521], [[319, 315], [234, 321], [269, 299], [318, 269], [232, 276]])
        real = hit(0.89, [158, 146, 432, 560], [[217, 305], [349, 305], [272, 373], [211, 430], [357, 429]])
        beside = hit(0.7, [420, 150, 700, 560], [[490, 305], [620, 305], [545, 373], [485, 430], [630, 429]])
        kept = aa._one_per_head([real, ghost, beside])
        self.assertEqual([face.det_score for face in kept], [0.89, 0.7])

    def test_a_face_that_fills_the_frame_is_not_lost_to_an_ear(self):
        def hit(score, box):
            x0, y0, x1, y1 = box
            points = (aa.TEMPLATE - 56) / 112 * [x1 - x0, y1 - y0] * 0.6 + [(x0 + x1) / 2, (y0 + y1) / 2]
            return SimpleNamespace(det_score=score, bbox=np.array(box, float), kps=points)
        ear, behind, large = hit(0.44, [20, 627, 166, 803]), hit(0.63, [820, 560, 930, 690]), hit(0.8, [140, 60, 760, 900])
        small_too = hit(0.6, [400, 400, 500, 500])
        frame, looks = np.zeros((1000, 1000, 3), np.uint8), []

        def scan(model, frame, border, threshold, side=aa.SCAN):
            looks.append((border, side))
            return (first if not border else close), []
        with mock.patch.object(aa, "_scan", scan), mock.patch.object(aa, "_measured", lambda a, f, hits, *rest: list(hits)):
            find = lambda: aa.find_faces(SimpleNamespace(det_model=None), frame, 0.5)
            first, close = [ear, behind], [large, small_too]
            self.assertEqual(find(), [large, behind])       # the ear only touches the large face
            self.assertEqual(looks, [(0, aa.SCAN), (aa.CLOSE_UP_BORDER, aa.CLOSE_UP_SCAN)])
            close = [small_too]                             # the second look only counts for large faces
            self.assertEqual(find(), [ear, behind])
            looks.clear()
            first = [large, behind]                         # nothing to look for: no second look
            self.assertEqual(find(), [large, behind])
            self.assertEqual(looks, [(0, aa.SCAN)])

    def test_the_large_detector_looks_once_and_the_other_one_helps_out(self):
        small, large, looks = object(), object(), []
        upright, sideways = SimpleNamespace(bbox=np.array([0, 0, 90, 90.0])), SimpleNamespace(bbox=np.array([9, 0, 99, 90.0]))

        def scan(model, frame, border, threshold, side=aa.SCAN, views=4):
            looks.append((model is large, border, round(threshold, 3), views))
            return seen.get((model is large, border), []), [sideways] if model is small else []
        frame = np.zeros((100, 100, 3), np.uint8)
        with mock.patch.object(aa, "_scan", scan), mock.patch.object(aa, "_measured", lambda a, f, hits, *rest: list(hits)):
            find = lambda lenient=False: aa.find_faces(SimpleNamespace(det_model=small, scanner=large), frame, 0.5, lenient)
            seen = {(True, 0): [upright]}
            self.assertEqual(find(), [upright])
            self.assertEqual(looks, [(True, 0, 0.3, 1)])
            seen, looks[:] = {}, []
            self.assertEqual(find(), [])
            self.assertEqual(looks, [(True, 0, 0.3, 1), (True, aa.CLOSE_UP_BORDER, 0.3, 1)])
            self.assertEqual(find(lenient=True), [sideways])
            self.assertEqual(looks[-1], (False, 0, 0.5, 4))

    def test_cancelled_turn_scan_stops_before_the_next_view(self):
        cancelled = threading.Event()
        calls = []

        def detect(model, image, threshold):
            calls.append(1)
            cancelled.set()
            return []

        with mock.patch.object(aa, "_detect", detect):
            aa._scan(object(), PICTURE, 0, 0.5, views=4, cancelled=cancelled.is_set)
        self.assertEqual(len(calls), 1)

    def test_cancelled_lenient_search_does_not_start_later_scans(self):
        cancelled = threading.Event()
        calls = []

        def scan(*args, **kwargs):
            calls.append((args, kwargs))
            cancelled.set()
            return [], []

        analyser = SimpleNamespace(det_model=object(), scanner=object())
        with mock.patch.object(aa, "_scan", scan):
            faces = aa.find_faces(analyser, PICTURE, 0.5, lenient=True, cancelled=cancelled.is_set)
        self.assertEqual(faces, [])
        self.assertEqual(len(calls), 1)

    def test_swap_ends_where_the_face_does(self):
        def side(eyes, nose):   # eyes this far apart, nose this far in front of them
            return np.array([[56 - eyes / 2, 51.6], [56 + eyes / 2, 51.6], [56 + nose, 71.7], [55, 92.3], [57, 92.3]])
        seen = [aa._visible(side(*pose)) for pose in ((35, 0), (20, 16), (1, 14.5), (-1, 9))]
        self.assertEqual(seen[:3], [1, 1, 1])
        self.assertEqual(seen[3], 0)


class Following(unittest.TestCase):
    def assert_same_person(self, frames, who, expect):
        numbers = set()
        for i in expect:
            found = [(t, f) for t, f in frames[i] if f['embedding'] is who]
            self.assertEqual(len(found), 1, f"frame {i}")
            numbers.add(found[0][0].number)
        self.assertEqual(len(numbers), 1, "one person, one track")

    def test_full_turn_is_one_track(self):
        """Through the jump from 180 to -180 degrees, and placed exactly."""
        world = World(80, anna=lambda i: face(300, 300, i * 9))
        frames = world.track(every=4)
        self.assert_same_person(frames, ANNA, range(80))
        for i, found in enumerate(frames):
            true = aa.similarity(world.at(i)[0]['kps'], aa.TEMPLATE)
            centre = aa.move([[56, 56]], np.linalg.inv(np.vstack([true, [0, 0, 1]]))[:2])
            self.assertLess(np.abs(aa.move(centre, found[0][1]['align']) - 56).max(), 0.5)

    def test_missed_frames_are_bridged(self):
        world = World(60, anna=lambda i: face(100 + 5 * i, 200))
        gone = {20, 21, 40, 41, 42}
        frames = world.track(lambda i, f: i not in gone, lambda i, f: i not in gone)
        self.assert_same_person(frames, ANNA, range(60))
        np.testing.assert_allclose(frames[41][0][1]['kps'], world.at(41)[0]['kps'], atol=1.0)

    def test_long_absence_is_not_painted_over(self):
        away = range(20, 32)
        frames = World(60, anna=lambda i: None if i in away else face(100, 200)).track()
        self.assertEqual([i for i, f in enumerate(frames) if not f], list(away))

    def test_blip_is_ignored(self):
        """Something looks like a face for two frames."""
        frames = World(40, anna=lambda i: face(100, 200),
                       clock=lambda i: face(500, 200, who=BEN) if i in (12, 13) else None).track()
        self.assertTrue(all(len(f) == 1 for f in frames))

    def test_new_face_is_followed_backwards(self):
        """The search only catches it from frame 25 on, it was there from 18."""
        world = World(60, anna=lambda i: face(100, 200) if i >= 18 else None)
        frames = world.track(searched=lambda i, f: i >= 25, every=5)
        self.assertEqual([i for i, f in enumerate(frames) if f], list(range(18, 60)))

    def test_people_who_cross_keep_their_tracks(self):
        world = World(80, anna=lambda i: face(100 + 5 * i, 200, who=ANNA), ben=lambda i: face(500 - 5 * i, 215, who=BEN))
        frames = world.track()
        self.assert_same_person(frames, ANNA, [*range(30), *range(50, 80)])
        self.assert_same_person(frames, BEN, [*range(30), *range(50, 80)])

    def test_another_person_after_a_cut_is_another_track(self):
        frames = World(60, both=lambda i: face(200, 200, who=ANNA if i < 30 else BEN)).track()
        self.assertNotEqual(frames[29][0][0].number, frames[30][0][0].number)
        self.assertIs(frames[29][0][1]['embedding'], ANNA)
        self.assertIs(frames[30][0][1]['embedding'], BEN)

    def test_still_head_is_held_still(self):
        """Measuring noise of 1 % of the face must shrink at least 2.5 times."""
        frames = World(80, anna=lambda i: face(300, 300, 30)).track(noise=1.0)
        raw = World(80, anna=lambda i: face(300, 300, 30))
        rng = np.random.default_rng(1)
        noisy = np.array([ft._pose(Face(kps=f['kps'] + rng.normal(0, 1.0, (5, 2)))) for i in range(80) for f in raw.at(i)])
        held = np.array([ft._pose(Face(kps=aa.move(aa.TEMPLATE, np.linalg.inv(np.vstack([f[0][1]['align'], [0, 0, 1]]))[:2]))) for f in frames])
        shake = lambda poses: np.sqrt((np.diff(poses, 2, axis=0)[5:-5] ** 2).mean(0))
        self.assertTrue((shake(held) < shake(noisy) / 2.5).all(), (shake(held), shake(noisy)))

    def test_quick_movement_is_not_dragged(self):
        """A head that shakes fast must not lag or be flattened out."""
        world = World(80, anna=lambda i: face(300 + 40 * np.sin(i / 2), 300, 25 * np.sin(i / 2.5)))
        frames = world.track()
        off = [np.abs(f[0][1]['kps'] - world.at(i)[0]['kps']).max() for i, f in enumerate(frames)]
        self.assertLess(max(off), 3.0)


class SideProfileAlignment(unittest.TestCase):
    """Profile-aware crop alignment and 68-landmark collapse guards."""

    @staticmethod
    def _profile_kps(side=1.0, eye_span=2.0, mouth_span=1.5, nose_off=14.0):
        mid = 56.0 - side * 2.5
        return np.array([
            [mid - eye_span / 2, 52.0],
            [mid + eye_span / 2, 52.5],
            [mid + side * nose_off, 71.0],
            [mid - mouth_span / 2, 91.0],
            [mid + mouth_span / 2, 91.5],
        ], dtype=np.float64)

    def test_frontal_and_mild_angles_have_zero_profile_offset(self):
        self.assertEqual(aa.profile_offset(aa.TEMPLATE), 0.0)
        # Mild 3/4 turn (~35 deg) stays untouched
        mild = self._profile_kps(side=1.0, eye_span=28.0, mouth_span=23.0, nose_off=5.5)
        self.assertEqual(aa.profile_offset(mild), 0.0)
        self.assertEqual(aa.profile_offset(np.zeros((3, 2))), 0.0)

    def test_deep_profile_offset_is_symmetric_and_bounded(self):
        right = self._profile_kps(side=1.0, eye_span=1.5, mouth_span=1.2, nose_off=14.5)
        # Exact horizontal mirror swaps left/right eyes and mouth corners
        left = np.column_stack([112.0 - right[:, 0], right[:, 1]])[[1, 0, 2, 4, 3]]
        dx_right = aa.profile_offset(right)
        dx_left = aa.profile_offset(left)
        self.assertLess(dx_right, -8.0)
        self.assertGreaterEqual(dx_right, -14.0)
        # ArcFace TEMPLATE itself is slightly asymmetric (~0.2 px), so mirror symmetry holds to < 0.05 px
        self.assertAlmostEqual(dx_right, -dx_left, delta=0.05)

    def test_profile_offset_ramps_smoothly_across_yaw(self):
        values = []
        for frac in np.linspace(0.0, 1.0, 9):
            kps = self._profile_kps(
                side=1.0,
                eye_span=35.0 * (1 - 0.95 * frac),
                mouth_span=29.0 * (1 - 0.95 * frac),
                nose_off=15.0 * frac,
            )
            values.append(aa.profile_offset(kps))
        self.assertEqual(values[0], 0.0)
        self.assertLess(values[-1], -8.0)
        # Monotonically non-increasing as right-profile yaw increases
        self.assertTrue(all(b <= a + 1e-6 for a, b in zip(values, values[1:])), values)

    def test_outline_guard_rejects_outlier_and_profile_collapse(self):
        # Clean frontal 68-pt outline matching found passes
        outline = np.zeros((68, 2), dtype=np.float64)
        outline[:17, 0] = np.linspace(120, 260, 17)
        outline[:17, 1] = 200.0
        outline[36:42] = aa._CROP_TEMPLATE[0]
        outline[42:48] = aa._CROP_TEMPLATE[1]
        outline[30] = aa._CROP_TEMPLATE[2]
        outline[48] = aa._CROP_TEMPLATE[3]
        outline[54] = aa._CROP_TEMPLATE[4]
        self.assertTrue(aa._outline_fits(aa._CROP_TEMPLATE, outline, aa.five_of(outline)))

        # Single-point mouth jump (> 0.22 * 112 * FACE_SCALE) is rejected even if mean is low
        bad_mouth = outline.copy()
        bad_mouth[48, 0] -= 50.0
        self.assertFalse(aa._outline_fits(aa._CROP_TEMPLATE, bad_mouth, aa.five_of(bad_mouth)))

        # Collapsed frontal outline on a deep profile face is rejected
        prof = (self._profile_kps(side=1.0, eye_span=1.5, mouth_span=1.2, nose_off=14.0) - 56) * aa.FACE_SCALE + aa.CROP / 2
        collapsed = outline.copy()
        # Move outline near prof so mean distance is small, but keep wide frontal eye span & low yaw
        shift = prof.mean(0) - aa.five_of(outline).mean(0)
        collapsed += shift
        collapsed[36:42] = prof[0] + [-18.0, 0.0]
        collapsed[42:48] = prof[1] + [18.0, 0.0]
        collapsed[30] = prof[2]
        collapsed[48] = prof[3] + [-14.0, 0.0]
        collapsed[54] = prof[4] + [14.0, 0.0]
        self.assertFalse(aa._outline_fits(prof, collapsed, aa.five_of(collapsed)))

    def test_crop_matrix_shifts_deep_profile_only(self):
        from roop.ProcessMgr import ProcessMgr
        frontal = Face(kps=aa.TEMPLATE.astype(np.float32))
        m_front = ProcessMgr.crop_matrix(frontal, 256)
        expected_front = (aa.similarity(aa.TEMPLATE, aa.TEMPLATE) + [[0, 0, 8], [0, 0, 0]]) * 2.0
        np.testing.assert_allclose(m_front, expected_front, atol=1e-5)

        # Dict with align only (no kps) works without shifting
        align_only = {'align': aa.similarity(aa.TEMPLATE, aa.TEMPLATE)}
        np.testing.assert_allclose(ProcessMgr.crop_matrix(align_only, 256), expected_front, atol=1e-5)

        # Deep right profile shifts crop horizontally by 2 * profile_offset at size=256
        prof_kps = self._profile_kps(side=1.0, eye_span=1.5, mouth_span=1.2, nose_off=14.5).astype(np.float32)
        prof_face = Face(kps=prof_kps)
        m_prof = ProcessMgr.crop_matrix(prof_face, 256)
        base_m = (aa.similarity(prof_kps, aa.TEMPLATE) + [[0, 0, 8], [0, 0, 0]]) * 2.0
        dx = aa.profile_offset(prof_kps)
        self.assertAlmostEqual(m_prof[0, 2] - base_m[0, 2], dx * 2.0, places=5)
        self.assertAlmostEqual(m_prof[1, 2], base_m[1, 2], places=5)


if __name__ == "__main__":
    unittest.main()
