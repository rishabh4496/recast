"""Face sets: a weak picture or a stranger hardly counts, and the result is as long as one embedding."""
import os
import sys
import unittest

import numpy as np
from insightface.app.common import Face

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.FaceSet import FaceSet
from roop.identity import combine, shares

rng = np.random.default_rng(3)
unit = lambda v: v / np.linalg.norm(v)
PERSON, STRANGER = unit(rng.normal(size=512)), unit(rng.normal(size=512))


def seen(person, noise=0.4, length=22):
    """An embedding of a picture of `person`; more noise for a worse picture."""
    return unit(person + noise * unit(rng.normal(size=512))) * length


class Identity(unittest.TestCase):
    def test_a_stranger_hardly_counts_wherever_it_lies(self):
        for place in (0, 2):
            faces = [seen(PERSON) for _ in range(4)]
            faces.insert(place, seen(STRANGER))
            result, share = combine(faces)
            self.assertLess(share[place], 0.01)
            self.assertGreater(unit(result) @ PERSON, unit(np.mean(faces, 0)) @ PERSON + 0.01)

    def test_a_clear_picture_counts_more_but_a_weak_one_still_counts(self):
        share = shares([seen(PERSON), seen(PERSON)], [1, 0.2])
        self.assertGreater(share[0], 0.7)
        self.assertGreater(share[1], 0.05)
        np.testing.assert_allclose(share.sum(), 1)

    def test_equal_pictures_count_alike(self):
        np.testing.assert_allclose(shares([seen(PERSON, 0)] * 4), [0.25] * 4)

    def test_length_is_that_of_one_picture(self):
        result, _ = combine([seen(PERSON, 0.9, 20), seen(PERSON, 0.9, 24)])
        self.assertAlmostEqual(np.linalg.norm(result), 22, delta=0.5)

    def test_two_different_people_give_a_mix(self):
        share = shares([seen(PERSON), seen(STRANGER)])
        np.testing.assert_allclose(share, [0.5, 0.5], atol=0.05)

    def test_odd_numbers_do_no_harm(self):
        result, share = combine([np.zeros(512), seen(PERSON)], [float("nan"), 0])
        self.assertTrue(np.isfinite(result).all() and np.isfinite(share).all())
        opposite, _ = combine([PERSON, -PERSON])
        self.assertTrue(np.isfinite(opposite).all())
        self.assertEqual(shares([seen(PERSON)]).tolist(), [1])

    def test_the_first_face_stands_for_the_set_once(self):
        faces = [Face(embedding=seen(PERSON)) for _ in range(3)]
        first, face_set = faces[0].embedding, FaceSet()
        face_set.faces = faces
        face_set.AverageEmbeddings([1, 1, 1])
        average = faces[0].embedding
        self.assertIs(face_set.embeddings_backup, first)
        self.assertGreater(unit(average) @ PERSON, unit(first) @ PERSON)
        face_set.AverageEmbeddings()
        self.assertIs(faces[0].embedding, average)


if __name__ == '__main__':
    unittest.main()
