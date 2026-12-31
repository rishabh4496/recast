"""Baseline selection tests for the real engine verification harness."""
import tempfile
import unittest
from pathlib import Path

from scripts.verify_pipeline import CLIP_NAME, SetupError, baseline_paths


class BaselinePathsTests(unittest.TestCase):
    def test_cuda_run_uses_cuda_results_and_outputs(self):
        baseline = Path(tempfile.gettempdir()) / "recast-baseline"
        result, videos = baseline_paths(baseline, "cuda", 5, 6)

        self.assertEqual(result, baseline / "cuda_results.json")
        self.assertEqual(videos["cold"], baseline / "outputs" / "cuda" / "run-5" / CLIP_NAME)
        self.assertEqual(videos["warm"], baseline / "outputs" / "cuda" / "run-6" / CLIP_NAME)

    def test_tensorrt_run_uses_tensorrt_results_and_outputs(self):
        baseline = Path(tempfile.gettempdir()) / "recast-baseline"
        result, videos = baseline_paths(baseline, "tensorrt", 5, 6)

        self.assertEqual(result, baseline / "tensorrt_results.json")
        self.assertEqual(videos["cold"], baseline / "outputs" / "tensorrt" / "run-5" / CLIP_NAME)
        self.assertEqual(videos["warm"], baseline / "outputs" / "tensorrt" / "run-6" / CLIP_NAME)

    def test_unknown_engine_has_no_baseline(self):
        with self.assertRaisesRegex(SetupError, "Unsupported engine baseline"):
            baseline_paths(Path(tempfile.gettempdir()), "cpu", 5, 6)


if __name__ == "__main__":
    unittest.main()
