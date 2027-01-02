"""Recovery from a damaged, synthetic swap-model cache."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roop.fast_models as fast_models
import roop.processors.FaceSwapInsightFace as swap_module


class SwapModelCacheTests(unittest.TestCase):
    def test_corrupt_embedding_cache_is_rebuilt_from_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = root / "inswapper_128_emap.npy"
            cache.write_bytes(b"not a NumPy cache")
            expected = np.arange(9, dtype=np.float32).reshape(3, 3)

            with mock.patch.object(swap_module, "resolve_relative_path", return_value=str(cache)), \
                 mock.patch.object(fast_models, "_fast_models_dir", return_value=str(root / "fast")), \
                 mock.patch.object(fast_models, "_data_fast_models_path", return_value=str(root / "data")), \
                 mock.patch.object(swap_module.onnx, "load", return_value=SimpleNamespace(
                     graph=SimpleNamespace(initializer=[object()]))), \
                 mock.patch.object(swap_module.onnx.numpy_helper, "to_array", return_value=expected):
                result = swap_module.FaceSwapInsightFace._inswapper_matrix("synthetic-model.onnx")

            np.testing.assert_array_equal(result, expected)
            np.testing.assert_array_equal(np.load(cache), expected)


if __name__ == "__main__":
    unittest.main()
