"""Checkpoint durability checks using a tiny file writer; no media or GPU is used."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roop.parts as parts_module


class _Writer:
    def __init__(self, path):
        self.path = Path(path)

    def write_frame(self, _frame):
        pass

    def close(self):
        self.path.write_bytes(b"completed encoder output")
        return 0


class PartsDurabilityTests(unittest.TestCase):
    def test_media_and_state_are_flushed_before_checkpoint_close_returns(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = np.zeros((2, 2, 3), dtype=np.uint8)
            frame = np.ones((2, 2, 3), dtype=np.uint8)
            parts = parts_module.Parts(temporary, "clip", _Writer)
            try:
                with mock.patch.object(parts_module, "LENGTH", 1), \
                     mock.patch.object(parts_module.os, "fsync", wraps=os.fsync) as flush:
                    parts.add(source, frame, [], time=0.0)
                    parts.close()

                self.assertEqual(flush.call_count, 2)
                self.assertTrue((parts.folder / "0.mp4").is_file())
                self.assertTrue((parts.folder / "state.json").is_file())
                self.assertEqual(parts.frames, 1)
            finally:
                parts.closer.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
