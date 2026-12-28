import os
import sys
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.ProcessMgr import ProcessMgr
from roop.steady import Link, steady


def picture(size=512, seed=1):
    noise = np.random.default_rng(seed).integers(0, 255, (size // 16, size // 16, 3), dtype=np.uint8)
    return cv2.resize(noise, (size, size), interpolation=cv2.INTER_CUBIC)


def noisy(original, seed, strength=6, offset=12):
    noise = np.random.default_rng(seed).normal(offset, strength, original.shape)
    return np.clip(original + noise, 0, 255).astype(np.uint8)


def run(originals, faces):
    link, out = None, []
    for original, face in zip(originals, faces):
        link = Link(link)
        out.append(steady(face, original, link))
    return out


class SteadyTest(unittest.TestCase):
    def setUp(self):
        self.still = np.clip(picture(), 40, 200)

    def flicker(self, frames, skip=5):
        return np.mean([cv2.absdiff(a, b).mean() for a, b in zip(frames[skip:], frames[skip + 1:])])

    def test_the_first_frame_is_untouched(self):
        face = noisy(self.still, 0)
        np.testing.assert_array_equal(steady(face, self.still, Link()), face)

    def test_flicker_goes_down_and_the_change_stays(self):
        faces = [noisy(self.still, i) for i in range(12)]
        out = run([self.still] * 12, faces)
        self.assertLess(self.flicker(out), 0.5 * self.flicker(faces))
        self.assertAlmostEqual(float((out[-1].astype(float) - self.still).mean()), 12, delta=1)

    def test_a_passing_change_fades_away_completely(self):
        blip = cv2.add(self.still, np.full_like(self.still, 3))
        out = run([self.still] * 26, [blip] + [self.still] * 25)
        np.testing.assert_array_equal(out[-1], self.still)

    def test_it_follows_motion(self):
        big = np.clip(picture(768), 40, 200)
        mark = np.zeros((768, 768, 1), np.float32)
        cv2.circle(mark, (380, 380), 40, 25, -1)
        cuts = [(slice(100, 612), slice(100 + 4 * i, 612 + 4 * i)) for i in range(10)]
        originals = [big[c] for c in cuts]
        faces = [np.clip(big[c] + mark[c], 0, 255).astype(np.uint8) for c in cuts]
        out = run(originals, faces)
        self.assertLess(cv2.absdiff(out[-1], faces[-1]).mean(), 0.5)

    def test_a_cut_starts_afresh(self):
        other = np.clip(picture(seed=9), 40, 200)
        face = np.clip(other.astype(int) - 25, 0, 255).astype(np.uint8)
        out = run([self.still, self.still, other], [noisy(self.still, 0, offset=25), noisy(self.still, 1, offset=25), face])
        self.assertLess(cv2.absdiff(out[-1], face).mean(), 1)

    def test_a_real_change_comes_through_at_once(self):
        after = self.still.copy()
        after[200:300, 200:300] = np.clip(after[200:300, 200:300].astype(int) + 55, 0, 255)
        out = run([self.still] * 4, [self.still] * 3 + [after])
        self.assertLess(cv2.absdiff(out[-1], after)[220:280, 220:280].mean(), 1)

    def test_the_size_may_change_between_frames(self):
        big = cv2.resize(self.still, (1024, 1024), interpolation=cv2.INTER_CUBIC)
        out = run([self.still, big, self.still], [noisy(self.still, 0), noisy(big, 1), noisy(self.still, 2)])
        self.assertEqual([o.shape[0] for o in out], [512, 1024, 512])

    def test_workers_in_any_order_give_the_same_result(self):
        faces = [noisy(self.still, i) for i in range(12)]
        links = [Link()]
        for _ in faces[1:]:
            links.append(Link(links[-1]))
        with ThreadPoolExecutor(6) as pool:
            out = [f.result(30) for f in [pool.submit(steady, face, self.still, link) for face, link in zip(faces, links)]]
        for a, b in zip(out, run([self.still] * 12, faces)):
            np.testing.assert_array_equal(a, b)
        self.assertTrue(all(link.before is None for link in links))

    def test_a_failed_frame_does_not_block_the_next(self):
        failed = Link()
        after = Link(failed)
        face, out = noisy(self.still, 0), []
        waiting = threading.Thread(target=lambda: out.append(steady(face, self.still, after)), daemon=True)
        waiting.start()
        failed.finish()
        waiting.join(10)
        np.testing.assert_array_equal(out[0], face)


class LinkingTest(unittest.TestCase):
    def test_links_stay_with_the_person_and_the_face_set(self):
        manager = ProcessMgr(None)
        one, two = types.SimpleNamespace(number=1), types.SimpleNamespace(number=2)

        def frame(*wanted):
            faces = {1: {}, 2: {}}
            links = manager._link_faces([(one, faces[1]), (two, faces[2])], ([(s, faces[n]) for s, n in wanted], 2))
            for (_, n), link in zip(wanted, links):
                self.assertIs(faces[n]['steady'], link)
            return links

        first = frame((0, 1), (1, 2))
        second = frame((1, 2), (0, 1))
        self.assertIs(second[0].before, first[1])
        self.assertIs(second[1].before, first[0])
        other_set = frame((1, 1))
        self.assertIsNone(other_set[0].before)
        self.assertEqual(frame(), [])
        self.assertIsNone(frame((1, 1))[0].before)      # not seen in the frame before


if __name__ == '__main__':
    unittest.main()
