import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.paint import SIZE, Paint, draw, match
from roop.ProcessMgr import ProcessMgr
import roop.ProcessMgr as pm

LINE = [(0.25, 0.5), (0.75, 0.5)]


def at(mask, x, y):
    return round(float(mask[int(y * SIZE), int(x * SIZE)]), 2)


class Drawing(unittest.TestCase):
    def test_strokes_land_where_they_were_painted(self):
        keep, new = draw([("original", 0.1, LINE)])
        for x, y, value in ((0.25, 0.5, 1), (0.5, 0.5, 1), (0.5, 0.53, 1), (0.5, 0.58, 0), (0.15, 0.5, 0), (0.5, 0.42, 0)):
            self.assertAlmostEqual(at(keep, x, y), value, delta=0.05, msg=(x, y))
        self.assertEqual(new.max(), 0)
        weight = keep.sum()
        self.assertAlmostEqual((keep.sum(1) @ np.arange(SIZE)) / weight / SIZE, 0.5, delta=0.003)
        self.assertAlmostEqual((keep.sum(0) @ np.arange(SIZE)) / weight / SIZE, 0.5, delta=0.003)
        self.assertAlmostEqual(weight / SIZE ** 2, 0.5 * 0.1 + np.pi * 0.05 ** 2, delta=0.004)

    def test_a_single_dot_is_round(self):
        keep, _ = draw([("original", 0.2, [(0.5, 0.5)])])
        self.assertAlmostEqual(keep.mean(), np.pi * 0.1 ** 2, delta=0.003)

    def test_later_strokes_win(self):
        keep, new = draw([("original", 0.3, LINE), ("swapped", 0.3, [(0.25, 0.5)]), ("erase", 0.3, [(0.75, 0.5)])])
        self.assertEqual([(at(keep, x, 0.5), at(new, x, 0.5)) for x in (0.25, 0.5, 0.75)], [(0, 1), (1, 0), (0, 0)])

    def test_nothing_left_means_no_mask(self):
        self.assertIsNone(draw([]))
        self.assertIsNone(draw([("original", 0.1, LINE), ("erase", 0.5, LINE)]))
        self.assertIsNotNone(draw([("original", 0.1, [(-0.2, 0.5), (1.2, 0.5)])]))

    def test_a_mask_holds_until_the_next_one(self):
        paint = Paint([1, 0], [(20, []), (5, [("original", 0.1, LINE)]), (30, [("swapped", 0.1, LINE)])])
        self.assertEqual([None if (m := paint.at(i)) is None else int(m[1].max()) for i in (0, 4, 5, 19, 20, 29, 30, 999)],
                         [None, None, 0, 0, None, None, 1, 1])


class Matching(unittest.TestCase):
    def test_paint_goes_to_the_most_similar_person(self):
        paints = [Paint([1, 0, 0], []), Paint([0, 1, 0], [])]
        self.assertEqual(match(paints, [[0.2, 1, 0], [1, 0.3, 0], [0, 0, 1]]), {0: 1, 1: 0})
        self.assertEqual(match(paints, [[0, 0, 1], None]), {})
        self.assertEqual(match(paints[:1], [[1, 0.1, 0], [1, 0, 0]]), {1: 0}, "once per picture")

    def test_it_stays_with_a_person_who_turns_away(self):
        turned = [[0.15, 1, 0]]
        self.assertEqual(match([Paint([1, 0, 0], [])], turned), {})
        self.assertEqual(match([Paint([1, 0, 0], [])], turned, {0: 0}), {0: 0})


class Pasting(unittest.TestCase):
    def paste(self, strokes):
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(match_light=0, blend_ratio=1.0)
        self.picture = np.random.default_rng(1).integers(100, 140, (600, 600, 3), dtype=np.uint8)
        matrix = np.array([[0.5, 0, -22], [0, 0.5, -22]])      # the square from 44 to 556, 512 px wide
        return manager.paste_face(np.full((256, 256, 3), 190, np.uint8), None, matrix, self.picture.copy(),
                                  [0, 0, 0, 0, 20, 10], paint=draw(strokes)).astype(int)

    def changed(self, result, x, y):
        x, y = int(44 + x * 512), int(44 + y * 512)
        return np.abs(result - self.picture)[y - 8:y + 8, x - 8:x + 8].mean()

    def test_the_original_shows_through_untouched(self):
        plain, result = self.paste([]), self.paste([("original", 0.2, [(0.5, 0.4)])])
        self.assertEqual(self.changed(result, 0.5, 0.4), 0)
        self.assertGreater(self.changed(plain, 0.5, 0.4), 5)
        far = (slice(330, 500), slice(150, 450))
        np.testing.assert_array_equal(result[far], plain[far], "the rest of the face stays as it was")

    def test_the_new_face_shows_beyond_the_automatic_outline(self):
        corner = (0.08, 0.08)
        self.assertLess(self.changed(self.paste([]), *corner), 1)
        self.assertGreater(self.changed(self.paste([("swapped", 0.1, [corner])]), *corner), 5)

    def test_the_new_face_wins_over_the_automatic_mask(self):
        manager = ProcessMgr(None)
        manager.options = SimpleNamespace(masking_text="")
        original, swapped = np.full((256, 256, 3), 10, np.uint8), np.full((256, 256, 3), 200, np.uint8)
        keep_all = mock.Mock(Run=lambda *a: np.ones((256, 256), np.float32))
        result = manager.process_mask(keep_all, original, swapped, draw([("swapped", 0.2, [(0.5, 0.5)])]))
        self.assertEqual((int(result[128, 128, 0]), int(result[20, 20, 0])), (200, 10))
        np.testing.assert_array_equal(manager.process_mask(keep_all, original, swapped), original)


class Memory(unittest.TestCase):
    def test_masks_that_are_done_are_forgotten(self):
        paint = Paint([1, 0], [(n, [("original", 0.1, LINE)]) for n in range(40)])
        for n in range(40):
            self.assertIsNotNone(paint.at(n))
        self.assertLessEqual(len(paint._drawn), 3)


class Pictures(unittest.TestCase):
    def test_every_picture_gets_its_own_paint(self):
        manager = ProcessMgr(None)
        manager.input_face_datas = [object()]
        manager.options = SimpleNamespace(swap_mode="all", selected_index=0)
        manager._unused_models = lambda: set()
        seen = []
        manager.process_face = lambda index, face, frame: seen.append(face.get("paint")) or frame
        face = {"embedding": np.array([1.0, 0]), "bbox": np.array([0, 0, 9, 9])}

        class Face(dict):
            bbox = face["bbox"]
        frame = np.zeros((20, 20, 3), np.uint8)
        with mock.patch.object(pm, "get_all_faces_auto", side_effect=lambda *a, **k: [Face(face)]):
            manager.process_frame(frame, paints=[Paint([1, 0], [(0, [("original", 0.1, LINE)])])])
            manager.process_frame(frame)
        self.assertIsNotNone(seen[0])
        self.assertIsNone(seen[1])


if __name__ == "__main__":
    unittest.main()
