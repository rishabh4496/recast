"""Fast, hardware-free checks for FFmpeg writer queueing and encoder defaults."""
import os
import sys
import threading
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop.ffmpeg_writer import FFMPEG_VideoWriter, quality_args


class FakeStdin:
    def __init__(self, fail=False):
        self.data = bytearray()
        self.write_types = []
        self.write_objects = []
        self.fail = fail
        self.started = threading.Event()
        self.closed = False

    def write(self, data):
        self.started.set()
        self.write_types.append(type(data))
        self.write_objects.append(getattr(data, "obj", None))
        if self.fail:
            raise BrokenPipeError("fake FFmpeg exit")
        self.data.extend(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, fail=False, stdin=None):
        self.stdin = stdin if stdin is not None else FakeStdin(fail)
        self.stderr = None

    def wait(self):
        return 0


class FfmpegWriterPerfTest(unittest.TestCase):
    def test_nvenc_defaults_are_single_pass_p4_and_software_quality_is_unchanged(self):
        for codec in ("h264_nvenc", "hevc_nvenc"):
            with self.subTest(codec=codec):
                args = quality_args(codec, 21, (1920, 1080))
                self.assertEqual(args[:2], ["-preset", "p4"])
                self.assertIn("-cq", args)
                self.assertEqual(args[args.index("-cq") + 1], "21")
                self.assertNotIn("-multipass", args)
        self.assertEqual(quality_args("libx264", 21), ["-crf", "21"])

    def test_nvenc_pipe_options_and_contiguous_frame_order(self):
        process = FakeProcess()
        captured = {}

        def popen(command, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            return process

        first = np.arange(6 * 8 * 3, dtype=np.uint8).reshape((6, 8, 3))
        backing = np.arange(6 * 16 * 3, dtype=np.uint8).reshape((6, 16, 3))
        second = backing[:, ::2, :]
        with mock.patch("roop.ffmpeg_writer.sp.Popen", side_effect=popen):
            writer = FFMPEG_VideoWriter("unused.mp4", (8, 6), 30, codec="h264_nvenc")
            writer.write_frame(first)
            writer.write_frame(second)
            self.assertEqual(writer.close(), 0)

        command = captured["command"]
        self.assertNotIn("-fflags", command)
        self.assertEqual(command[command.index("-filter_threads") + 1], "2")
        self.assertEqual(command[command.index("-threads") + 1], "2")
        self.assertIn("p4", command)
        self.assertNotIn("fullres", command)
        self.assertEqual(captured["kwargs"]["bufsize"], max(8 * 6 * 3, 1 << 20))
        self.assertEqual(bytes(process.stdin.data), first.tobytes() + np.ascontiguousarray(second).tobytes())
        self.assertTrue(all(kind is memoryview for kind in process.stdin.write_types))
        self.assertIs(process.stdin.write_objects[0], first)
        self.assertTrue(process.stdin.closed)

    def test_write_frame_returns_while_pipe_thread_is_blocked(self):
        class BlockingStdin(FakeStdin):
            def __init__(self):
                super().__init__()
                self.release = threading.Event()

            def write(self, data):
                self.started.set()
                if not self.release.wait(5):
                    raise TimeoutError("test did not release the fake pipe")
                return super().write(data)

        pipe = BlockingStdin()
        process = FakeProcess(stdin=pipe)
        with mock.patch("roop.ffmpeg_writer.sp.Popen", return_value=process):
            writer = FFMPEG_VideoWriter("unused.mp4", (8, 6), 30, codec="libx264")
            producer = threading.Thread(target=writer.write_frame,
                                        args=(np.zeros((6, 8, 3), dtype=np.uint8),))
            producer.start()
            try:
                self.assertTrue(pipe.started.wait(1))
                producer.join(0.5)
                self.assertFalse(producer.is_alive(), "write_frame waited on the pipe write")
                writer.write_frame(np.ones((6, 8, 3), dtype=np.uint8))
                self.assertEqual(writer._frames.maxsize, 8)
            finally:
                pipe.release.set()
                producer.join(1)
                writer.close()

    def test_background_broken_pipe_is_raised_by_close(self):
        process = FakeProcess(fail=True)
        with mock.patch("roop.ffmpeg_writer.sp.Popen", return_value=process):
            writer = FFMPEG_VideoWriter("unused.mp4", (8, 6), 30, codec="libx264")
            writer.write_frame(np.zeros((6, 8, 3), dtype=np.uint8))
            with self.assertRaisesRegex(IOError, "fake FFmpeg exit"):
                writer.close()
        self.assertTrue(process.stdin.closed)


if __name__ == "__main__":
    unittest.main()
