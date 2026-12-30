import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from roop.expression_keep import preserve_blinks, preserve_open_mouth, preserve_relief


def _synthetic_lm68(size=256, eye_open=0.32, mouth_open=0.04):
    """Minimal valid 68-pt iBUG landmark layout in `(size, size)` crop space."""
    s = size / 256.0
    lm = np.full((68, 2), [128.0 * s, 128.0 * s], dtype=np.float32)
    # Right eye (36..41) centered at (92, 110)
    ew = 30.0 * s
    eh = ew * eye_open
    cx, cy = 92.0 * s, 110.0 * s
    lm[36] = [cx - ew / 2, cy]
    lm[37] = [cx - ew / 6, cy - eh / 2]
    lm[38] = [cx + ew / 6, cy - eh / 2]
    lm[39] = [cx + ew / 2, cy]
    lm[40] = [cx + ew / 6, cy + eh / 2]
    lm[41] = [cx - ew / 6, cy + eh / 2]
    # Left eye (42..47) centered at (164, 110)
    cx = 164.0 * s
    lm[42] = [cx - ew / 2, cy]
    lm[43] = [cx - ew / 6, cy - eh / 2]
    lm[44] = [cx + ew / 6, cy - eh / 2]
    lm[45] = [cx + ew / 2, cy]
    lm[46] = [cx + ew / 6, cy + eh / 2]
    lm[47] = [cx - ew / 6, cy + eh / 2]
    # Nose (27..35)
    for i, (nx, ny) in enumerate([(128, 108), (128, 120), (128, 132), (128, 144),
                                  (116, 150), (122, 153), (128, 155), (134, 153), (140, 150)]):
        lm[27 + i] = [nx * s, ny * s]
    # Mouth corners (48, 54) and inner lip ring (60..67)
    mw = 56.0 * s
    mh = mw * mouth_open
    mx, my = 128.0 * s, 188.0 * s
    lm[48] = [mx - mw / 2, my]
    lm[54] = [mx + mw / 2, my]
    lm[60] = [mx - mw * 0.40, my]
    lm[61] = [mx - mw * 0.18, my - mh / 2]
    lm[62] = [mx, my - mh / 2]
    lm[63] = [mx + mw * 0.18, my - mh / 2]
    lm[64] = [mx + mw * 0.40, my]
    lm[65] = [mx + mw * 0.18, my + mh / 2]
    lm[66] = [mx, my + mh / 2]
    lm[67] = [mx - mw * 0.18, my + mh / 2]
    return lm


def _synthetic_kps(size=256, profile=False):
    s = size / 256.0
    if profile:
        return np.array([
            [102.0 * s, 110.0 * s],
            [106.0 * s, 112.0 * s],
            [132.0 * s, 146.0 * s],
            [104.0 * s, 188.0 * s],
            [108.0 * s, 190.0 * s],
        ], dtype=np.float32)
    return np.array([
        [92.0 * s, 110.0 * s],
        [164.0 * s, 110.0 * s],
        [128.0 * s, 144.0 * s],
        [100.0 * s, 188.0 * s],
        [156.0 * s, 188.0 * s],
    ], dtype=np.float32)


class ExpressionKeepTests(unittest.TestCase):
    def test_no_landmarks_and_no_kps_is_exact_noop(self):
        matte = np.ones((256, 256), dtype=np.float32)
        orig = np.full((256, 256, 3), 100, dtype=np.uint8)
        fake = np.full((256, 256, 3), 150, dtype=np.uint8)
        self.assertIs(preserve_relief(fake, orig, matte), fake)
        self.assertIs(preserve_blinks(fake, orig, matte), fake)
        self.assertIs(preserve_open_mouth(fake, orig, matte), fake)

    def test_frontal_open_eyes_early_exit_untouched(self):
        matte = np.ones((256, 256), dtype=np.float32)
        orig = np.full((256, 256, 3), 120, dtype=np.uint8)
        fake = np.full((256, 256, 3), 140, dtype=np.uint8)
        lm = _synthetic_lm68(256, eye_open=0.32)
        kps = _synthetic_kps(256, profile=False)
        out = preserve_blinks(fake, orig, matte, lm, kps, profile_dx=0.0)
        self.assertIs(out, fake)

    def test_frontal_blink_restores_closed_lid_independently_per_eye(self):
        for size in (256, 512, 1024):
            s = size / 256.0
            matte = np.ones((size, size), dtype=np.float32)
            orig = np.full((size, size, 3), 125, dtype=np.uint8)
            fake = np.full((size, size, 3), 125, dtype=np.uint8)
            # Closed right eye in orig (dark lash line), hallucinated bright white sclera in fake
            cv2.line(orig, (int(80 * s), int(110 * s)), (int(104 * s), int(110 * s)), (40, 40, 40), max(1, int(2 * s)))
            cv2.ellipse(fake, (int(92 * s), int(110 * s)), (int(12 * s), int(6 * s)), 0, 0, 360, (235, 235, 235), -1)
            # Left eye open in both
            cv2.ellipse(fake, (int(164 * s), int(110 * s)), (int(12 * s), int(6 * s)), 0, 0, 360, (235, 235, 235), -1)
            lm = _synthetic_lm68(size, eye_open=0.32)
            # Close right eye only (wink!)
            lm[37, 1] = lm[41, 1] = 110.0 * s
            lm[38, 1] = lm[40, 1] = 110.0 * s
            kps = _synthetic_kps(size, profile=False)

            out = preserve_blinks(fake, orig, matte, lm, kps, profile_dx=0.0)
            # Right eye bright hallucinated sclera is darkened back toward closed lid
            self.assertLess(float(out[int(110 * s), int(92 * s)].mean()), 130.0)
            # Left eye stays untouched
            np.testing.assert_array_equal(out[int(110 * s), int(164 * s)], fake[int(110 * s), int(164 * s)])

    def test_profile_sclera_hallucination_restores_closed_eye(self):
        for size in (256, 512, 1024):
            s = size / 256.0
            matte = np.ones((size, size), dtype=np.float32)
            orig = np.full((size, size, 3), 120, dtype=np.uint8)
            fake = np.full((size, size, 3), 120, dtype=np.uint8)
            # Closed lid in orig (subtle dark lash line), hallucinated bright sclera + dark pupil in fake
            cv2.line(orig, (int(96 * s), int(110 * s)), (int(108 * s), int(111 * s)), (70, 70, 70), max(1, int(2 * s)))
            cv2.ellipse(fake, (int(102 * s), int(110 * s)), (int(9 * s), int(5 * s)), 0, 0, 360, (230, 230, 230), -1)
            cv2.circle(fake, (int(105 * s), int(110 * s)), max(2, int(3 * s)), (20, 20, 20), -1)
            kps = _synthetic_kps(size, profile=True)

            out = preserve_blinks(fake, orig, matte, None, kps, profile_dx=-12.0)
            # Bright hallucinated sclera around (98*s, 110*s) is restored near closed-lid skin
            self.assertLess(float(out[int(110 * s), int(98 * s)].mean()), 155.0)
            # If fake already matches orig (no hallucination), profile detector returns untouched
            same = preserve_blinks(orig, orig, matte, None, kps, profile_dx=-12.0)
            self.assertIs(same, orig)

    def test_relief_transfers_cheek_fold_while_protecting_nose(self):
        matte = np.ones((256, 256), dtype=np.float32)
        orig = np.full((256, 256, 3), 140, dtype=np.uint8)
        fake = np.full((256, 256, 3), 140, dtype=np.uint8)
        # Draw a nasolabial laugh crease on cheek (x=76, y=155..185) and a nose shadow (x=128, y=130..145)
        cv2.line(orig, (76, 155), (82, 190), (85, 85, 85), 5)
        cv2.line(orig, (128, 125), (128, 150), (85, 85, 85), 5)
        lm = _synthetic_lm68(256)
        kps = _synthetic_kps(256)

        out = preserve_relief(fake, orig, matte, lm, kps, profile_dx=0.0)
        cheek_drop = 140.0 - float(out[172, 79].mean())
        nose_drop = 140.0 - float(out[138, 128].mean())
        self.assertGreater(cheek_drop, 4.0)
        self.assertLess(nose_drop, cheek_drop * 0.65)

    def test_open_mouth_gated_on_opening_and_eroded_from_outer_lips(self):
        matte = np.ones((256, 256), dtype=np.float32)
        orig = np.full((256, 256, 3), 120, dtype=np.uint8)
        fake = np.full((256, 256, 3), 120, dtype=np.uint8)
        # Bright teeth in original mouth center
        cv2.rectangle(orig, (112, 178), (144, 198), (235, 235, 235), -1)
        kps = _synthetic_kps(256)

        # Closed mouth -> untouched
        lm_closed = _synthetic_lm68(256, mouth_open=0.05)
        self.assertIs(preserve_open_mouth(fake, orig, matte, lm_closed, kps, profile_dx=0.0), fake)

        # Wide open mouth -> inner cavity brightens toward original teeth, cheek/outer lip edge untouched
        lm_open = _synthetic_lm68(256, mouth_open=0.35)
        out = preserve_open_mouth(fake, orig, matte, lm_open, kps, profile_dx=0.0)
        self.assertGreater(float(out[188, 128].mean()), 155.0)
        # Profile -> skipped cleanly
        self.assertIs(preserve_open_mouth(fake, orig, matte, lm_open, _synthetic_kps(256, profile=True), profile_dx=-10.0), fake)


if __name__ == '__main__':
    unittest.main()
