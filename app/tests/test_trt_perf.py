"""CPU-only coverage for TensorRT pool, transfer, graph, and CUDA APIs."""
import contextlib
import importlib.util
import os
import sys
import threading
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from roop import globals as roop_globals
from roop.trt import TensorRTSession, _configure_cuda_graph

_FASTER_SPEC = importlib.util.spec_from_file_location(
    "_trt_perf_faster", Path(__file__).resolve().parents[1] / "roop/faster.py",
)
faster = importlib.util.module_from_spec(_FASTER_SPEC)
_FASTER_SPEC.loader.exec_module(faster)


class FakeStream:
    cuda_stream = 123

    def __init__(self):
        self.waited = []
        self.syncs = 0

    def wait_stream(self, stream):
        self.waited.append(stream)

    def synchronize(self):
        self.syncs += 1


class FakeTensor:
    def __init__(self, array, device, dtype):
        device_type = getattr(device, "type", device)
        self.array = array
        self.device = SimpleNamespace(type=device_type)
        self.dtype = dtype
        self.is_cuda = device_type == "cuda"
        self.copy_flags = []

    @property
    def shape(self):
        return self.array.shape

    def is_contiguous(self):
        return self.array.flags.c_contiguous

    def data_ptr(self):
        return id(self)

    def copy_(self, other, non_blocking=False):
        self.copy_flags.append(non_blocking)
        np.copyto(self.array, other.array, casting="unsafe")
        return self

    def record_stream(self, _stream):
        return None

    def numel(self):
        return self.array.size

    def element_size(self):
        return self.array.dtype.itemsize

    def numpy(self):
        return self.array


class FakeTorch:
    float32 = "float32"
    float16 = "float16"
    int32 = "int32"
    int64 = "int64"
    int8 = "int8"
    uint8 = "uint8"
    bool = "bool"

    def __init__(self):
        self.allocations = []
        stream = FakeStream()
        self.cuda = SimpleNamespace(
            current_stream=lambda _device: stream,
            stream=lambda _stream: contextlib.nullcontext(),
            Stream=lambda device=0: FakeStream(),
        )

    @staticmethod
    def _np_dtype(dtype):
        return np.dtype(dtype)

    def empty(self, shape, *, dtype, device, pin_memory=False):
        array = np.empty(shape, dtype=self._np_dtype(dtype))
        tensor = FakeTensor(array, device, dtype)
        self.allocations.append((tensor, pin_memory))
        return tensor

    @staticmethod
    def from_numpy(array):
        return FakeTensor(array, "cpu", str(array.dtype))


class FakeContext:
    def __init__(self, torch):
        self.torch = torch
        self.addresses = {}
        self.input_shape = None

    def set_input_shape(self, _name, shape):
        self.input_shape = shape
        return True

    def set_tensor_address(self, name, address):
        tensor = next(t for t, _ in self.torch.allocations if t.data_ptr() == address)
        self.addresses[name] = tensor
        return True

    def get_tensor_shape(self, _name):
        return self.input_shape

    def execute_async_v3(self, _stream):
        self.addresses["y"].array[:] = self.addresses["x"].array + 1
        return True


class TensorRTPerfTests(unittest.TestCase):
    def setUp(self):
        self._saved_note = faster.note

    def tearDown(self):
        faster.note = self._saved_note

    def test_pool_size_scales_and_heavy_models_stay_at_two(self):
        with mock.patch.object(roop_globals, "execution_threads", 6, create=True), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RECAST_TRT_POOL_SIZE", None)
            self.assertEqual(faster._pool_size("inswapper_128.onnx"), 2)
            self.assertEqual(faster._pool_size("hyperswap_zero_256.onnx"), 2)
            self.assertEqual(faster._pool_size("alphaface_256.onnx"), 2)
            self.assertEqual(faster._pool_size("1k3d68.onnx"), 1)
            self.assertEqual(faster._pool_size("2d106det.onnx"), 1)
            self.assertEqual(faster._pool_size("gpen-bfr-1024.v2.onnx"), 2)
            self.assertEqual(faster._pool_size("gpen-bfr-512.v2.onnx"), 2)
            self.assertEqual(faster._pool_size("codeformerv0.1.onnx"), 2)
            self.assertEqual(faster._pool_size("gfpganv1.4.onnx"), 2)
            self.assertEqual(faster._pool_size("restoreformer_plus_plus.onnx"), 2)
        with mock.patch.dict(os.environ, {"RECAST_TRT_POOL_SIZE": "3"}):
            self.assertEqual(faster._pool_size("gpen-bfr-1024.onnx"), 3)
        with mock.patch.dict(os.environ, {"RECAST_TRT_POOL_SIZE": "4"}):
            self.assertEqual(faster._pool_size("inswapper_128.onnx"), 4)

    def test_session_passes_derived_pool_size_to_tensor_rt(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".recast-setup-tensorrt.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(roop_globals, "tensorrt_wanted", True, create=True), \
                    mock.patch.object(roop_globals, "execution_threads", 5, create=True), \
                    mock.patch.dict(os.environ, {"RECAST_TRT_PACKAGE_DIR": folder,
                                                 "RECAST_TRT_POOL_SIZE": ""}), \
                    mock.patch("roop.trt.TensorRTSession") as create:
                session = faster.session(
                    "model.onnx", ["CUDAExecutionProvider"], lambda: object(), folder,
                )
        self.assertIsInstance(session, faster._Fallback)
        self.assertEqual(create.call_args.kwargs["pool_size"], 2)
        self.assertTrue(str(create.call_args.kwargs["runtime_cache_path"]).endswith(".rcache"))

    def test_profiles_alias_tracks_input_profiles_both_ways(self):
        session = object.__new__(TensorRTSession)
        profile = {"x": {"min": (1,), "opt": (1,), "max": (1,)}}
        session._input_profiles = profile
        self.assertIs(session._profiles, profile)
        replacement = {"y": {"min": (2,), "opt": (2,), "max": (2,)}}
        session._profiles = replacement
        self.assertIs(session._input_profiles, replacement)

    def test_graph_strategy_is_feature_detected_and_failure_is_non_fatal(self):
        graph_api = SimpleNamespace(WHOLE_GRAPH_CAPTURE="whole")
        allocation_api = SimpleNamespace(STATIC="static")

        class Config:
            def __init__(self):
                self.graph, self.allocation = None, None

            def set_cuda_graph_strategy(self, value):
                self.graph = value

            def set_execution_context_allocation_strategy(self, value):
                self.allocation = value

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RECAST_TRT_CUDA_GRAPHS", None)
            self.assertFalse(_configure_cuda_graph(
                Config(),
                SimpleNamespace(CudaGraphStrategy=graph_api,
                                ExecutionContextAllocationStrategy=allocation_api),
                enabled=True,
            ))

        config = Config()
        with mock.patch.dict(os.environ, {"RECAST_TRT_CUDA_GRAPHS": "1"}):
            self.assertTrue(_configure_cuda_graph(
                config,
                SimpleNamespace(CudaGraphStrategy=graph_api,
                                ExecutionContextAllocationStrategy=allocation_api),
                enabled=True,
            ))
        self.assertEqual((config.graph, config.allocation), ("whole", "static"))

        rejected = Config()
        rejected.set_cuda_graph_strategy = mock.Mock(side_effect=RuntimeError("unsupported model"))
        with mock.patch.dict(os.environ, {"RECAST_TRT_CUDA_GRAPHS": "1"}), \
                mock.patch("roop.trt._warn_cuda_graph_once") as warn:
            self.assertFalse(_configure_cuda_graph(
                rejected, SimpleNamespace(CudaGraphStrategy=graph_api), enabled=True,
            ))
        warn.assert_called_once()
        self.assertFalse(_configure_cuda_graph(
            Config(), SimpleNamespace(CudaGraphStrategy=graph_api), enabled=False,
        ))

    def test_numpy_path_uses_cached_pinned_buffers_and_returns_independent_arrays(self):
        session = object.__new__(TensorRTSession)
        session._torch = FakeTorch()
        session._trt = SimpleNamespace(DataType=SimpleNamespace(FLOAT="float"))
        session._numpy_dtype = lambda _dtype: np.dtype("float32")
        session._torch_dtype = lambda dtype: str(np.dtype(dtype))
        session._engine = SimpleNamespace(get_tensor_dtype=lambda _name: "float")
        session._inputs = [SimpleNamespace(name="x")]
        session._outputs = [SimpleNamespace(name="y")]
        session._input_profiles = {"x": {"min": (2,), "max": (2,)}}
        session._lock = threading.Lock()
        session._stream = FakeStream()
        session._context = FakeContext(session._torch)
        session._buffer_set = {}
        session._pinned_buffers = OrderedDict()
        session._pinned_buffer_bytes = 0
        session._pending_event = None

        first = session._run_numpy_exclusive(None, {"x": np.array([2, 3], dtype=np.float32)})[0]
        first[:] = 99
        second = session._run_numpy_exclusive(None, {"x": np.array([4, 5], dtype=np.float32)})[0]

        np.testing.assert_array_equal(second, [5, 6])
        np.testing.assert_array_equal(first, [99, 99])
        self.assertEqual(len(session._pinned_buffers), 2)
        self.assertEqual(len(session._device_buffers), 2)
        cuda_allocs = [tensor for tensor, _ in session._torch.allocations if tensor.device.type == "cuda"]
        self.assertEqual(len(cuda_allocs), 2)
        self.assertTrue(all(pinned for tensor, pinned in session._torch.allocations
                            if tensor.device.type == "cpu"))
        self.assertIn(True, session._context.addresses["x"].copy_flags)
        host_output = session._pinned_buffers[("output:y", (2,), np.dtype("float32"))]
        self.assertIn(True, host_output.copy_flags)
        for index in range(20):
            session._pinned_host_buffer(f"extra:{index}", (2,), np.dtype("float32"))
        self.assertLessEqual(len(session._pinned_buffers), 16)
        self.assertLessEqual(session._pinned_buffer_bytes, 32 << 20)

    def test_run_cuda_forwards_the_callers_stream_and_fallback_wrapper(self):
        session = object.__new__(TensorRTSession)
        session._run_cuda_queued = mock.Mock(return_value=["cuda-output"])
        stream = object()
        inputs = {"x": object()}
        self.assertEqual(session.run_cuda(["out"], inputs, stream=stream), ["cuda-output"])
        session._run_cuda_queued.assert_called_once_with(
            ["out"], inputs, stream=stream, synchronize=False,
        )

        class Fast:
            supports_concurrent_runs = True

            def run_cuda(self, names, inputs, *, stream=None):
                return [names, inputs, stream]

        wrapper = faster._Fallback(Fast(), lambda: self.fail("CUDA fallback must not run"))
        self.assertEqual(wrapper.run_cuda(["out"], {"x": 1}, stream=stream),
                         [["out"], {"x": 1}, stream])

    def test_gfpgan_keeps_its_weight_normalisation_in_full_precision(self):
        import tempfile

        calls = {}

        def convert(model, **options):
            calls[model.name] = options["op_block_list"]
            return model

        class Model:
            def __init__(self, path):
                self.name = Path(path).stem
                self.graph = SimpleNamespace(node=[], value_info=["stale"])

        float16 = SimpleNamespace(DEFAULT_OP_BLOCK_LIST=[], convert_float_to_float16=convert)
        onnx = SimpleNamespace(load=Model, save=lambda model, path: Path(path).write_bytes(b"graph"))
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(sys.modules, {"onnx": onnx, "onnxconverter_common": SimpleNamespace(float16=float16),
                                              "onnxconverter_common.float16": float16}), \
                mock.patch("roop.trt._repair_mixed_constant_types", return_value=0):
            names = {}
            for name in ("GFPGANv1.4", "other"):
                session = object.__new__(TensorRTSession)
                session.model_path = Path(folder, name + ".onnx")
                session.model_path.write_bytes(name.encode())
                session.cache_dir = Path(folder)
                session.precision = "MIXED"
                session.calibration_data = None
                names[name] = session._prepare_graph()[0].name

        self.assertEqual(sorted(calls["GFPGANv1.4"]), ["Add", "Div", "Pow", "ReduceSum", "Resize", "Sqrt"])
        self.assertEqual(calls["other"], [])
        self.assertIn(".mixed-fp32demod.", names["GFPGANv1.4"])     # a graph cached before this is not used again
        self.assertIn(".mixed.", names["other"])

    def test_gfpgan_mixed_constant_repair_still_works_after_clearing_value_info(self):
        import tempfile
        import numpy as np
        import onnx
        from onnx import TensorProto, helper, numpy_helper

        x = helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 2])
        y = helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 2])
        scale = numpy_helper.from_array(np.array([0.5], dtype=np.float32), name="scale")
        keep = numpy_helper.from_array(np.array([1.0], dtype=np.float32), name="keep")
        graph = helper.make_graph(
            [
                helper.make_node("Cast", ["x"], ["h"], to=TensorProto.FLOAT16),
                helper.make_node("Mul", ["h", "scale"], ["hm"]),
                helper.make_node("Cast", ["hm"], ["hf"], to=TensorProto.FLOAT),
                helper.make_node("Add", ["hf", "keep"], ["y"]),
            ],
            "gfpgan_tiny", [x], [y], [scale, keep],
        )
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
        model.ir_version = 8
        model.graph.value_info.append(helper.make_tensor_value_info("stale", TensorProto.FLOAT, [1, 2]))

        float16 = SimpleNamespace(
            DEFAULT_OP_BLOCK_LIST=[],
            convert_float_to_float16=lambda m, **_: m,
        )
        with tempfile.TemporaryDirectory() as folder,                 mock.patch.dict(sys.modules, {"onnxconverter_common": SimpleNamespace(float16=float16),
                                              "onnxconverter_common.float16": float16}):
            session = object.__new__(TensorRTSession)
            session.model_path = Path(folder, "GFPGANv1.4.onnx")
            onnx.save(model, session.model_path)
            session.cache_dir = Path(folder)
            session.precision = "MIXED"
            session.calibration_data = None
            out_path, _ = session._prepare_graph()
            repaired_model = onnx.load(str(out_path))

        inits = {init.name: init.data_type for init in repaired_model.graph.initializer}
        self.assertEqual(inits["scale"], TensorProto.FLOAT16)
        self.assertEqual(inits["keep"], TensorProto.FLOAT)


if __name__ == "__main__":
    unittest.main()
