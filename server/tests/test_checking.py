"""The search for frames that went wrong, with painted videos and a stand-in for the face detector."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from server.checking import Checker, Stopped

HER, ME = np.array([0, 1, 0, 0.1]), np.array([1, 0, 0, 0.1])
SWAPPED = 0.8 * ME + 0.2 * HER + [0, 0, 0.4, 0]
OLD, NEW, NOBODY = 60, 200, 120       # how bright the painted faces are: hers, a swapped one, and one that is lost


def paint(faces, room=90):
    """A picture with a square for each face: (x, brightness)."""
    frame = np.full((120, 320, 3), room, np.uint8)
    for x, shade in faces:
        cv2.rectangle(frame, (x, 30), (x + 60, 90), (shade,) * 3, -1)
    return frame


def detect(frame):
    """The squares again, with who they are."""
    found, row = [], frame[60, :, 0].astype(int)
    for looks, shade, spread in ((HER, OLD, 12), (SWAPPED, NEW, 34)):
        columns = np.flatnonzero(np.abs(row - shade) < spread)
        for part in np.split(columns, np.flatnonzero(np.diff(columns) > 5) + 1):
            if len(part) > 40:
                found.append(SimpleNamespace(bbox=np.array([part[0], 30, part[-1], 90]), det_score=0.9, embedding=looks))
    return found


class CheckerTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def video(self, frames):
        path = Path(self.folder.name, f"{len(list(Path(self.folder.name).iterdir()))}.avi")
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, frames[0].shape[1::-1])
        for frame in frames:
            writer.write(frame)
        writer.release()
        return SimpleNamespace(path=path, fps=25, frames=len(frames))

    def check(self, new, old, offset=0, swaps_all=True, stop=None):
        checker = Checker(detect, self.video(new), old and self.video(old), offset, [ME], swaps_all, stop or threading.Event(), lambda *_: None)
        found = checker.check()
        self.assertTrue(all(0 < one["score"] <= 1 and one["note"] and one["id"] for one in found))
        return sorted((one["kind"], one["start"], one["end"]) for one in found)

    @staticmethod
    def moving(shades, start=20):
        """A face that wanders to the right."""
        return [paint([(start + number, shade)]) for number, shade in enumerate(shades)]

    def test_a_good_swap_is_not_blamed(self):
        self.assertEqual(self.check(self.moving([NEW + number % 3 for number in range(60)]), self.moving([OLD] * 60)), [])

    def test_exact_ends_of_every_kind(self):
        shades = [NEW] * 80
        shades[10:17], shades[30:33], shades[50], shades[60:62] = [OLD] * 7, [NOBODY] * 3, NEW + 30, [NEW - 30] * 2
        self.assertEqual(self.check(self.moving(shades), self.moving([OLD] * 80)),
                         [("flicker", 50, 51), ("flicker", 60, 62), ("missing", 30, 33), ("unswapped", 10, 17)])

    def test_the_result_may_begin_later_than_the_original(self):
        shades = [NEW] * 40
        shades[20:26] = [OLD] * 6
        old = self.moving([OLD] * 55, start=5)
        self.assertEqual(self.check(self.moving(shades), old, offset=15), [("unswapped", 20, 26)])

    def test_a_new_scene_is_no_jump(self):
        def scenes(shade):
            return [paint([(40, shade)], 20) for _ in range(23)] + [paint([(200, shade)], 160) for _ in range(23)]
        self.assertEqual(self.check(scenes(NEW), scenes(OLD)), [])

    def test_a_flash_in_the_original_is_not_the_swap(self):
        light = [40 if number == 25 else 0 for number in range(50)]
        frames = [[np.clip(paint([(40, shade)]).astype(int) + more, 0, 255).astype(np.uint8) for more in light] for shade in (NEW - 10, OLD)]
        self.assertNotIn("flicker", [kind for kind, *_ in self.check(*frames)])

    def test_people_that_nobody_wanted_to_swap(self):
        new, old = ([paint([(20, shade), (200, OLD)]) for _ in range(40)] for shade in (NEW, OLD))
        self.assertEqual(self.check(new, old, swaps_all=False), [])
        self.assertEqual(self.check(new, old), [("unswapped", 0, 40)])

    def test_without_the_original_only_strong_flashes_are_found(self):
        shades = [NEW] * 60
        shades[30] = NEW - 33
        self.assertEqual(self.check([paint([(40, shade)]) for shade in shades], None), [("flicker", 30, 31)])

    def test_a_short_decode_is_an_error_instead_of_a_complete_scan(self):
        import sys
        import types
        from unittest.mock import patch

        frame = np.zeros((48, 64, 3), np.uint8)

        class ShortVideo:
            def __init__(self, path):
                self.grabs = 0

            def grab(self):
                self.grabs += 1
                return self.grabs == 1

            def retrieve(self):
                return True, frame

            def release(self):
                pass

        colour = types.ModuleType("roop.colour")
        colour.Video = ShortVideo
        checker = Checker(detect, SimpleNamespace(path=Path("missing-tail.avi"), frames=3, fps=25), None, 0, [], True,
                          threading.Event(), lambda *_: None)
        with patch.dict(sys.modules, {"roop.colour": colour}):
            with self.assertRaisesRegex(RuntimeError, "read completely"):
                list(checker.frames())

    def test_stop(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(Stopped):
            self.check(self.moving([NEW] * 10), None, stop=stop)


if __name__ == "__main__":
    unittest.main()
