"""The light of the scene on a new face."""
import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.light import match_light

SIZE = 256
Y, X = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32) / SIZE
MATTE = np.float32((X - .5) ** 2 + (Y - .5) ** 2 < .16)
INSIDE = cv2.erode(MATTE, np.ones((25, 25))) > 0


def portrait(tone=(120, 150, 200), lips=(70, 60, 190), seed=0):
    """Skin with texture, two dark eyes and lips."""
    rng = np.random.default_rng(seed)
    face = np.float32(tone) * np.ones((SIZE, SIZE, 3), np.float32) + rng.normal(0, 6, (SIZE, SIZE, 1)).astype(np.float32)
    for x in (.35, .65):
        face[(X - x) ** 2 + (Y - .4) ** 2 < .003] = 30
    face[((X - .5) / 2) ** 2 + (Y - .7) ** 2 < .002] = lips
    return face


def picture(face):
    return np.clip(face, 0, 255).astype(np.uint8)


def gap(one, other):
    """Broad difference inside the face, in colour values."""
    broad = [cv2.GaussianBlur(p.astype(np.float32), (0, 0), 20) for p in (one, other)]
    return float(np.abs(broad[0] - broad[1])[INSIDE].mean())


class LightTest(unittest.TestCase):
    def test_takes_over_light_and_tone(self):
        for name, light in (("dark", .5), ("warm", np.float32([.6, .9, 1.2])), ("from the side", (.5 + .7 * X)[:, :, None])):
            with self.subTest(name):
                old, new = picture(portrait() * light), picture(portrait(seed=1))
                half, whole = match_light(new, old, MATTE, .5), match_light(new, old, MATTE, 1)
                self.assertLess(gap(whole, old), gap(new, old) * .25)
                self.assertLess(gap(half, old), gap(new, old) * .75)
                self.assertGreater(gap(half, old), gap(whole, old))

    def test_leaves_what_is_right(self):
        face = picture(portrait())
        self.assertLess(np.abs(match_light(face, face, MATTE, 1).astype(int) - face).max(), 3)
        self.assertIs(match_light(face, face // 2, MATTE, 0), face)

    def test_features_and_texture_stay(self):
        """Dark lips, or a beard, of the old face must not shine through."""
        new, old = picture(portrait(lips=(110, 120, 200))), picture(portrait(lips=(20, 20, 60)))
        self.assertLess(np.abs(match_light(new, old, MATTE, 1)[INSIDE].astype(int) - new[INSIDE]).mean(), 5)
        dark = match_light(new, picture(portrait() * .5), MATTE, 1).astype(np.float32)
        spot = np.s_[60:80, 118:138]
        self.assertAlmostEqual(dark[spot].std() / dark[spot].mean(), new[spot].std() / new[spot].mean(), delta=.02)

    def test_film_without_colour(self):
        grey = cv2.cvtColor(cv2.cvtColor(picture(portrait()), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        new = picture(portrait(lips=(40, 30, 220)))
        done = match_light(new, grey, MATTE, 1).astype(int)
        self.assertLess((done.max(2) - done.min(2))[INSIDE].max(), 4)
        old_photo = picture(grey * np.float32([.6, .85, 1.0]))
        done = match_light(new, old_photo, MATTE, 1).astype(np.float32)[INSIDE] + 1
        self.assertLess((done[:, 0] / done[:, 2]).std(), .04, "one tone everywhere")
        colour = match_light(new, picture(portrait()), MATTE, 1).astype(int)
        self.assertGreater((colour.max(2) - colour.min(2))[180, 128], 120, "lips keep their colour in colour films")

    def test_strange_pictures(self):
        new = picture(portrait())
        for name, old, matte in (("black", new * 0, MATTE), ("white", new * 0 + 255, MATTE), ("no face", new, MATTE * 0), ("tiny", new[:9, :9], MATTE[:9, :9]),
                                 ("noise", np.random.default_rng(0).integers(0, 255, new.shape, np.uint8), MATTE)):
            with self.subTest(name):
                face = new[:old.shape[0], :old.shape[1]]
                done = match_light(face, old, matte, 1)
                self.assertEqual((done.shape, done.dtype), (face.shape, np.dtype("uint8")))


if __name__ == "__main__":
    unittest.main()
