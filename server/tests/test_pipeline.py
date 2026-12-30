"""The staged render: what is scanned, what is skipped, and the hand-over between stages."""
import sys
import threading
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import roop.globals  # noqa: E402
from roop import prescan, shots  # noqa: E402
from roop.ProcessMgr import Ahead, Gate  # noqa: E402

from server.stages import Stages  # noqa: E402


class FakeModel:
    """Says a shot ends where the pictures change colour."""

    def get_inputs(self):
        return [type("Input", (), {"name": "input"})()]

    def run(self, _, feed):
        window = feed["input"][0].mean(axis=(1, 2, 3))
        ends = np.zeros(len(window), np.float32)
        ends[:-1] = np.abs(np.diff(window)) > 20
        return [ends[None, :, None]]


def clip(*shots_):
    """[(frames, brightness, has a face)] -> frames that carry their number and face."""
    frames = []
    for length, level, face in shots_:
        for _ in range(length):
            frame = np.full((54, 96, 3), level, np.uint8)
            frame[0, 0] = (len(frames) % 256, len(frames) // 256, 1 if face else 0)
            frames.append(frame)
    return frames


def has_face(frame):
    return bool(frame[0, 0, 2])


class CutsTest(unittest.TestCase):
    def test_cuts_found_across_windows(self):
        for lengths in ([30, 45], [100, 100, 7], [1, 260, 3], [49, 1], [150]):
            frames = clip(*[(n, 40 + 80 * (i % 2), True) for i, n in enumerate(lengths)])
            thumbs = [shots.small(f) for f in frames]
            self.assertEqual(shots.starts(thumbs, FakeModel()), list(np.cumsum(lengths)[:-1]), lengths)

    def test_known_never_changes_afterwards(self):
        frames = clip((70, 40, True), (90, 140, True), (55, 40, True))
        cuts, seen = shots.Cuts(FakeModel()), []
        for frame in frames:
            cuts.add(shots.small(frame))
            seen.append((cuts.known, [c for c in cuts.starts() if c <= cuts.known]))
        cuts.finish()
        for known, then in seen:
            self.assertEqual([c for c in cuts.starts() if c <= known], then)


class ScanTest(unittest.TestCase):
    def scan(self, frames, **kw):
        return prescan.scan(iter(frames), has_face, len(frames), 24, cuts=shots.Cuts(FakeModel()), **kw)

    def test_only_faceless_stretches_are_left_out(self):
        frames = clip((100, 40, True), (200, 140, False), (100, 40, True))
        mask, cuts = self.scan(frames)
        self.assertEqual(cuts, [100, 300])
        self.assertTrue(mask[:100].all() and mask[300:].all())
        self.assertFalse(mask[100:300].any())      # the cut bounds it exactly

    def test_a_face_in_the_middle_of_a_shot_is_kept_with_room_around_it(self):
        frames = clip((300, 40, False))
        for frame in frames[120:180]:
            frame[0, 0, 2] = 1
        mask, _ = self.scan(frames)
        self.assertTrue(mask[120:180].all())
        self.assertFalse(mask[:100].any() or mask[200:].any())

    def test_a_shot_between_two_samples_is_swapped(self):
        mask, _ = self.scan(clip((97, 40, False), (4, 140, True), (99, 40, False)))
        self.assertTrue(mask[97:101].all())

    def test_a_three_frame_appearance_is_never_missed(self):
        for start in range(40, 56):
            frames = clip((120, 40, False))
            for frame in frames[start:start + 3]:
                frame[0, 0, 2] = 1
            mask, _ = self.scan(frames)
            self.assertTrue(mask[start:start + 3].all(), start)

    def test_what_is_decided_early_matches_the_end(self):
        frames = clip((100, 40, True), (170, 140, False), (13, 40, True), (90, 140, False), (60, 40, True))
        told = []
        mask, _ = self.scan(frames, decided=told.append)
        # Stage 1 now publishes at most about once per 250 input frames, plus
        # the mandatory full-mask flush at finish.
        self.assertGreater(len(told), 0)
        self.assertLessEqual(len(told), 3)
        for part in told:
            np.testing.assert_array_equal(part, mask[:len(part)])

    def test_stop(self):
        self.assertIsNone(self.scan(clip((30, 40, True)), stopped=lambda: True))


class HandOverTest(unittest.TestCase):
    def setUp(self):
        self.before = getattr(roop.globals, "processing", False)
        roop.globals.processing = True

    def tearDown(self):
        roop.globals.processing = self.before

    def test_stage_3_stays_behind_stage_2_and_gets_every_record(self):
        ahead, got = Ahead(lead=5, room=8), []

        def make():
            for i in range(100):
                ahead.put(i)
                self.assertLessEqual(ahead.made - ahead.taken, 8)
            ahead.finish()

        thread = threading.Thread(target=make)
        thread.start()
        for i in range(100):
            got.append(ahead.get(i))
        thread.join(5)
        self.assertEqual(got, list(range(100)))
        self.assertIsNone(ahead.get(100))

    def test_stopping_releases_a_waiting_stage(self):
        ahead, gate = Ahead(), Gate()
        roop.globals.processing = False
        self.assertIsNone(ahead.get(0))
        self.assertFalse(gate.skipped(0))       # never decided: swap it

    def test_gate_waits_for_the_answer(self):
        gate, got = Gate(), []
        thread = threading.Thread(target=lambda: got.append(gate.skipped(3)))
        thread.start()
        gate.decided(np.array([True, True, True, False]))
        thread.join(5)
        self.assertEqual(got, [True])

    def test_resume_warmup_frames_before_scan_are_never_skipped(self):
        gate = Gate()
        self.assertFalse(gate.skipped(-1))  # empty mask while the scan is still running
        gate.decided(np.array([False, True, False]))
        self.assertFalse(gate.skipped(-32))


class StagesTest(unittest.TestCase):
    def test_report(self):
        stages = Stages(video=True)
        self.assertTrue(stages.set("scan", "running", 0))
        self.assertFalse(stages.set("scan", "running", 0.5))
        stages.set("swap", "running")
        self.assertEqual(stages.current(), "swap")
        stages.set("scan", "done", 1, "x", {"ranges": 2, "active": 75, "total": 100, "shots": 1})
        report = stages.report(100, 10, {"verified": True, "warnings": ["w"]})
        self.assertEqual((report["skipped_frames_pct"], report["active_frames"], report["effective_fps"],
                          report["verified"], report["warnings"]), (25.0, 75, 10.0, True, ["w"]))

    def test_pictures_have_no_stages(self):
        stages = Stages(video=False)
        self.assertFalse(stages.set("swap", "running"))
        self.assertIsNone(stages.info())



class GpuTurnTest(unittest.TestCase):
    def test_the_shot_model_waits_for_its_turn(self):
        lock, held = threading.Lock(), []

        class Model(FakeModel):
            def run(self, _, feed):
                held.append(lock.locked())
                return super().run(_, feed)

        cuts = shots.Cuts(Model(), turn=lambda: lock)
        for frame in clip((120, 40, True)):
            cuts.add(shots.small(frame))
        cuts.finish()
        self.assertTrue(held and all(held))


if __name__ == "__main__":
    unittest.main()
