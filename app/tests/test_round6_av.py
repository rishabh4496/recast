"""Focused regression checks for audio and subtitle timing during restore."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from roop import util_ffmpeg


class PacketStartTests(unittest.TestCase):
    def test_picture_delay_uses_first_packet_when_stream_start_is_zero(self):
        def packet_probe(_path, what, streams="", *, read_intervals=None):
            if what == "stream=start_time":
                return ["0.000000"]
            if what == "format=start_time":
                return ["0.000000"]
            if what == "packet=pts_time":
                self.assertEqual(streams, "V:0")
                self.assertEqual(read_intervals, "%+#1")
                return ["0.500000"]
            self.fail(f"unexpected probe: {what}")

        with mock.patch.object(util_ffmpeg, "_probe", side_effect=packet_probe):
            self.assertEqual(util_ffmpeg._picture_delay("synthetic-late.mkv"), 0.5)


if __name__ == "__main__":
    unittest.main()
