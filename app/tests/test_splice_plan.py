"""Planning edge cases for keyframe-aligned Smart-Splice windows."""
import unittest
import os
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.splice_plan import PlanBuilder, build_plan


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.kx = SimpleNamespace(count=120, safe=np.array([0, 30, 60, 90], dtype=np.int64))

    def plan(self, mask, start=0, end=120, safe=None, min_copy_s=0, count=120):
        kx = SimpleNamespace(count=count, safe=np.array(safe if safe is not None else self.kx.safe, dtype=np.int64))
        return build_plan(mask, start, end, kx, 30, "copy", min_copy_s=min_copy_s)

    def assert_invariants(self, plan, mask):
        self.assertEqual(sum(one.length for one in plan.segments), plan.total)
        self.assertEqual(plan.segments[0].first, plan.frame_start)
        self.assertEqual(plan.segments[-1].end, plan.frame_end)
        for left, right in zip(plan.segments, plan.segments[1:]):
            self.assertEqual(left.end, right.first)
        for index, active in enumerate(mask[:plan.total]):
            if active:
                self.assertTrue(plan.is_ai(plan.frame_start + index))

    def test_none_and_all_active(self):
        none = np.zeros(120, dtype=bool)
        plan = self.plan(none)
        self.assertEqual([(s.kind, s.first, s.end) for s in plan.segments], [("copy", 0, 120)])
        self.assert_invariants(plan, none)

        all_active = np.ones(120, dtype=bool)
        plan = self.plan(all_active)
        self.assertEqual([(s.kind, s.first, s.end) for s in plan.segments], [("encode", 0, 120)])
        self.assertEqual(plan.ai_frames, 120)
        self.assert_invariants(plan, all_active)

    def test_three_frame_burst_expands_to_safe_gop(self):
        mask = np.zeros(120, dtype=bool)
        mask[34:37] = True
        plan = self.plan(mask)
        self.assertEqual([(s.kind, s.first, s.end) for s in plan.segments],
                         [("copy", 0, 30), ("encode", 30, 60), ("copy", 60, 120)])
        self.assertEqual(plan.encode_segments()[0].ai, ((34, 37),))
        self.assert_invariants(plan, mask)

    def test_alternating_short_copy_gaps_merge_encode_windows(self):
        mask = np.zeros(120, dtype=bool)
        mask[0:25] = True
        mask[30:55] = True
        plan = self.plan(mask, min_copy_s=1.0)
        self.assertEqual(len(plan.encode_segments()), 1)
        self.assertEqual(plan.encode_segments()[0].first, 0)
        self.assertEqual(plan.encode_segments()[0].end, 60)

    def test_alternating_one_second_on_and_off_merges_short_copy_gap(self):
        mask = np.zeros(120, dtype=bool)
        mask[0:30] = True
        mask[60:90] = True
        plan = self.plan(mask, min_copy_s=2.0)
        self.assertEqual([(s.kind, s.first, s.end) for s in plan.segments],
                         [("encode", 0, 90), ("copy", 90, 120)])

    def test_mid_gop_trim_and_single_keyframe_clip(self):
        plan = self.plan(np.zeros(110, dtype=bool), start=5, end=115)
        self.assertEqual([(s.kind, s.first, s.end) for s in plan.segments],
                         [("encode", 5, 30), ("copy", 30, 90), ("encode", 90, 115)])
        single = self.plan(np.zeros(90, dtype=bool), safe=[0], end=90, count=90)
        self.assertEqual([(s.kind, s.first, s.end) for s in single.segments], [("copy", 0, 90)])
        active = np.zeros(90, dtype=bool)
        active[40] = True
        single = self.plan(active, safe=[0], end=90, count=90)
        self.assertEqual([(s.kind, s.first, s.end) for s in single.segments], [("encode", 0, 90)])

    def test_undecided_tail_is_conservatively_ai(self):
        mask = np.zeros(75, dtype=bool)
        plan = self.plan(mask)
        self.assertTrue(all(plan.is_ai(n) for n in range(75, 120)))
        self.assertEqual(plan.segments[-1].kind, "encode")

    def test_plan_json_round_trip_and_streaming_builder(self):
        mask = np.zeros(120, dtype=bool)
        mask[70:73] = True
        builder = PlanBuilder(0, 120, self.kx, 30, "copy", min_copy_s=0)
        self.assertEqual(builder.feed(mask[:60], 60), [])
        emitted = builder.feed(mask[:100], 100)
        self.assertTrue(emitted)
        plan = builder.finish(mask)
        from roop.splice_plan import Plan
        self.assertEqual(Plan.from_json(plan.to_json()), plan)
        self.assert_invariants(plan, mask)


if __name__ == "__main__":
    unittest.main()
