"""Regression checks for CPU caps, ORT setup, and dynamic batch limits."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from roop import utilities


class PerfThreadingTests(unittest.TestCase):
    def test_configure_cpu_threads_caps_opencv_and_torch(self):
        cv2 = SimpleNamespace(setNumThreads=mock.Mock(), ocl=SimpleNamespace(setUseOpenCL=mock.Mock()))
        torch = SimpleNamespace(set_num_threads=mock.Mock(), set_num_interop_threads=mock.Mock())
        with mock.patch.object(utilities, "cv2", cv2), mock.patch.object(utilities, "torch", torch), \
                mock.patch("roop.utilities.os.cpu_count", return_value=12):
            utilities.configure_cpu_threads()
        cv2.setNumThreads.assert_called_once_with(1)
        cv2.ocl.setUseOpenCL.assert_called_once_with(False)
        torch.set_num_threads.assert_called_once_with(3)
        torch.set_num_interop_threads.assert_called_once_with(1)

    def test_gpu_session_options_and_cuda_arena_are_bounded(self):
        import onnxruntime

        providers = utilities._configure_cuda_provider_options([
            ("CUDAExecutionProvider", {"device_id": 2}), "CPUExecutionProvider"])
        self.assertEqual(providers[0], ("CUDAExecutionProvider", {
            "device_id": 2, "arena_extend_strategy": "kSameAsRequested"}))
        self.assertEqual(providers[1], "CPUExecutionProvider")

        options = utilities.onnx_session_options(None, providers)
        self.assertIsInstance(options, onnxruntime.SessionOptions)
        self.assertEqual(options.intra_op_num_threads, 1)
        self.assertEqual(options.inter_op_num_threads, 1)
        self.assertEqual(options.execution_mode, onnxruntime.ExecutionMode.ORT_SEQUENTIAL)
        self.assertEqual(options.get_session_config_entry("session.intra_op.allow_spinning"), "0")

    def test_run_batch_chunks_by_tensor_rt_input_profiles(self):
        class Session:
            _input_profiles = {"x": {"min": (1, 1), "opt": (2, 1), "max": (2, 1)}}

            def __init__(self):
                self.batch_sizes = []

            def get_inputs(self):
                return [SimpleNamespace(name="x", shape=[None, 1])]

            def run(self, output_names, input_feed):
                values = input_feed["x"]
                self.batch_sizes.append(values.shape[0])
                return [values + 1]

        import numpy as np

        session = Session()
        result = utilities.run_batch(session, ["y"], {"x": np.arange(5).reshape(5, 1)})[0]
        self.assertEqual(session.batch_sizes, [2, 2, 1])
        np.testing.assert_array_equal(result, np.arange(5).reshape(5, 1) + 1)

    def test_run_batch_keeps_legacy_profiles_fallback(self):
        class Session:
            _profiles = {"x": {"max": (2, 1)}}

            def __init__(self):
                self.batch_sizes = []

            def get_inputs(self):
                return [SimpleNamespace(name="x", shape=[None, 1])]

            def run(self, output_names, input_feed):
                self.batch_sizes.append(input_feed["x"].shape[0])
                return [input_feed["x"]]

        import numpy as np

        session = Session()
        result = utilities.run_batch(session, ["y"], {"x": np.arange(3).reshape(3, 1)})[0]
        self.assertEqual(session.batch_sizes, [2, 1])
        np.testing.assert_array_equal(result[:, 0], [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
