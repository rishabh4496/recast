"""XSeg Zero: the mean of two masks, with a steeper edge. No model is loaded here."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from roop.processors import Mask_XSegZero as zero
from roop.ProcessMgr import ProcessMgr


class Fixed:
    """A model that is equally sure about every pixel."""
    def __init__(self, sure):
        self.sure = sure
        self.seen = None

    def get_inputs(self):
        return [type('Input', (), {'name': 'in'})]

    def run(self, _, feed):
        self.seen = feed['in']
        return [np.full((1, 256, 256, 1), self.sure, np.float32)]


def keep(*sure):
    """How much of the original stays when the models are this sure of a face."""
    mask = zero.Mask_XSegZero()
    mask.sessions = [Fixed(s) for s in sure]
    result = mask.Run(np.full((512, 512, 3), 255, np.uint8), '')
    return mask, result


class XSegZero(unittest.TestCase):
    def test_both_models_count_the_same(self):
        self.assertAlmostEqual(float(keep(0.9, 0.1)[1].mean()), 0.5, 5)
        self.assertAlmostEqual(float(keep(0.1, 0.9)[1].mean()), 0.5, 5)

    def test_sure_pixels_are_all_or_nothing(self):
        self.assertEqual(float(keep(1, 0.7)[1].max()), 0)
        self.assertEqual(float(keep(0, 0.3)[1].min()), 1)

    def test_the_edge_stays_soft(self):
        self.assertAlmostEqual(float(keep(0.56, 0.56)[1].mean()), 0.3, 5)

    def test_shape_and_input(self):
        mask, result = keep(1, 1)
        self.assertEqual((result.shape, result.dtype), ((256, 256, 1), np.float32))
        seen = mask.sessions[0].seen
        self.assertEqual((seen.shape, seen.dtype, float(seen.max())), ((1, 256, 256, 3), np.float32, 1.0))

    def test_models_load_once_and_again_after_release(self):
        with mock.patch.object(zero, 'open_model', side_effect=lambda f: Fixed(1)) as opened, \
                mock.patch.object(zero, 'fetch') as fetched:
            mask = zero.Mask_XSegZero()
            mask.Initialize({'devicename': 'cuda'})
            mask.Initialize({'devicename': 'cuda'})
            self.assertEqual([c.args[0] for c in opened.call_args_list], ['xseg.onnx', 'xseg_2.onnx'])
            mask.Initialize({'devicename': 'cpu'})
            mask.Release()
            self.assertEqual(mask.sessions, [])
            mask.Initialize({'devicename': 'cpu'})
            self.assertEqual((opened.call_count, fetched.call_count), (6, 3))

    def test_the_engine_knows_it(self):
        name = zero.Mask_XSegZero.processorname
        self.assertEqual(ProcessMgr.plugins[name], 'Mask_XSegZero')


if __name__ == '__main__':
    unittest.main()
