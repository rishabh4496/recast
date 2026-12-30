"""CPU-only regression coverage for the Phase C WS-D model paths."""
import os
import queue
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop import faster, fast_models
from roop.processors.Enhance_GPEN import Enhance_GPEN
from roop.processors.FaceSwapInsightFace import FaceSwapInsightFace
from roop.processors.Mask_XSegZero import Mask_XSegZero
from roop.trt import TensorRTSession


class PhaseCWSd(unittest.TestCase):
    def test_transnet_uses_fp32_and_needs_no_dynamic_profile(self):
        self.assertEqual(faster._input_shapes("transnetv2.onnx"), {})
        import tempfile
        import roop.globals

        class Native:
            pass

        with tempfile.TemporaryDirectory() as folder:
            Path(folder, ".recast-setup-tensorrt.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(roop.globals, "tensorrt_wanted", True), \
                    mock.patch.dict(os.environ, {"RECAST_TRT_PACKAGE_DIR": folder}), \
                    mock.patch("roop.trt.TensorRTSession", return_value=Native()) as create:
                session = faster.session("transnetv2.onnx", ["CUDAExecutionProvider"], lambda: None, folder)
        self.assertIsInstance(session, faster._Fallback)
        self.assertEqual(create.call_args.kwargs["precision"], "FP32")
        self.assertEqual(create.call_args.kwargs["input_shapes"], {})

    def test_fallback_runs_pooled_session_concurrently(self):
        barrier = threading.Barrier(2)
        guard = threading.Lock()
        active = 0
        peak = 0

        class Concurrent:
            supports_concurrent_runs = True

            def run(self, names, feed):
                nonlocal active, peak
                with guard:
                    active += 1
                    peak = max(peak, active)
                barrier.wait(timeout=1)
                time.sleep(0.02)
                with guard:
                    active -= 1
                return [feed["x"]]

        session = faster._Fallback(Concurrent(), lambda: self.fail("fallback was not expected"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda value: session.run(None, {"x": value}), (1, 2)))
        self.assertEqual(peak, 2)
        self.assertEqual(results, [[1], [2]])

    def test_fallback_transition_to_plain_is_created_once(self):
        class Broken:
            supports_concurrent_runs = True

            def run(self, *_):
                raise RuntimeError("bad engine")

        class Plain:
            def run(self, names, feed):
                return [feed["x"]]

        created = []
        session = faster._Fallback(Broken(), lambda: (created.append(True) or Plain()))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda value: session.run(None, {"x": value}), range(4)))
        self.assertEqual(len(created), 1)
        self.assertEqual(results, [[0], [1], [2], [3]])
        self.assertIsNone(session.fast)

    def test_pool_has_two_contexts_streams_and_cleans_up(self):
        class Stream:
            def __init__(self):
                self.synced = False

            def synchronize(self):
                self.synced = True

        class CUDA:
            @staticmethod
            def Stream(device=0):
                return Stream()

        class Torch:
            cuda = CUDA()

        class Engine:
            def __init__(self):
                self.contexts = []

            def create_execution_context(self):
                value = object()
                self.contexts.append(value)
                return value

        owner = object.__new__(TensorRTSession)
        owner._engine = Engine()
        owner._runtime_config = None
        owner._torch = Torch()
        owner._pool_owner = owner
        owner._closed = False
        owner._closing = False
        owner._active_runs = 0
        owner._pool_condition = threading.Condition()
        owner._lock = threading.Lock()
        owner._buffer_set = {}
        owner._stream = Stream()
        owner._context = owner._engine.create_execution_context()
        owner._context_pool = queue.Queue(maxsize=2)
        owner._pool_workers = [owner, TensorRTSession.worker_context(owner)]
        guard = threading.Lock()
        active = 0
        peak = 0

        def execute(worker, names, inputs):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with guard:
                active -= 1
            return [worker._context]

        for worker in owner._pool_workers:
            worker._buffer_set = {}
            worker._run_torch_exclusive = lambda names, inputs, w=worker: execute(w, names, inputs)
            owner._context_pool.put(worker)
        self.assertEqual(len(owner._pool_workers), 2)
        self.assertIsNot(owner._pool_workers[0]._context, owner._pool_workers[1]._context)
        self.assertIsNot(owner._pool_workers[0]._stream, owner._pool_workers[1]._stream)
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(lambda _: TensorRTSession.run_torch(owner, None, {}), range(4)))
        self.assertEqual(peak, 2)
        self.assertEqual(len({id(row[0]) for row in outputs}), 2)
        workers = list(owner._pool_workers)
        TensorRTSession.close(owner)
        self.assertTrue(owner._closed)
        self.assertEqual(owner._pool_workers, [])
        self.assertTrue(all(worker._context is None and worker._buffer_set == {} for worker in workers))

    def test_hyperswap_symbolic_batch_and_reshape_safety(self):
        import onnx
        from onnx import TensorProto, helper, numpy_helper

        target = helper.make_tensor_value_info("target", TensorProto.FLOAT, [1, 4])
        source = helper.make_tensor_value_info("source", TensorProto.FLOAT, [1, 2])
        output = helper.make_tensor_value_info("out", TensorProto.FLOAT, [1, 4])
        valid = helper.make_model(helper.make_graph(
            [helper.make_node("Identity", ["target"], ["out"])], "valid", [target, source], [output]),
            opset_imports=[helper.make_opsetid("", 17)])
        rewritten = fast_models._hyperswap_zero_batch(valid)
        self.assertEqual(rewritten.graph.input[0].type.tensor_type.shape.dim[0].dim_param, "tiles")
        self.assertEqual(rewritten.graph.output[0].type.tensor_type.shape.dim[0].dim_param, "tiles")
        onnx.checker.check_model(rewritten)

        shape = numpy_helper.from_array(np.array([1, 4], dtype=np.int64), "hardcoded_batch")
        unsafe = helper.make_model(helper.make_graph(
            [helper.make_node("Reshape", ["target", "hardcoded_batch"], ["out"])],
            "unsafe", [target, source], [output], [shape]), opset_imports=[helper.make_opsetid("", 17)])
        kept = fast_models._hyperswap_zero_batch(unsafe)
        self.assertEqual(kept.graph.input[0].type.tensor_type.shape.dim[0].dim_value, 1)
        self.assertEqual(kept.graph.output[0].type.tensor_type.shape.dim[0].dim_value, 1)

    def test_lean_gpen_rewriter_makes_a_safe_simple_batch_symbolic(self):
        import onnx
        from onnx import TensorProto, helper

        face = helper.make_tensor_value_info("face", TensorProto.UINT8, [1, 8, 8, 3])
        result = helper.make_tensor_value_info("result", TensorProto.FLOAT, [1, 8, 8, 3])
        model = helper.make_model(helper.make_graph(
            [helper.make_node("Cast", ["face"], ["result"], to=TensorProto.FLOAT)],
            "gpen", [face], [result]), opset_imports=[helper.make_opsetid("", 17)])
        rewritten = fast_models._gpen_batch(model)
        self.assertEqual(rewritten.graph.input[0].type.tensor_type.shape.dim[0].dim_param, "faces")
        self.assertEqual(rewritten.graph.output[0].type.tensor_type.shape.dim[0].dim_param, "faces")
        onnx.checker.check_model(rewritten)

    def test_lean_gpen_rewriter_replaces_a_batch_one_reshape_shape(self):
        import onnx
        import onnxruntime
        from onnx import TensorProto, helper, numpy_helper

        face = helper.make_tensor_value_info("face", TensorProto.FLOAT, [1, 4])
        result = helper.make_tensor_value_info("result", TensorProto.FLOAT, [1, 4])
        shape = numpy_helper.from_array(np.array([1, 4], dtype=np.int64), "shape")
        model = helper.make_model(helper.make_graph(
            [helper.make_node("Reshape", ["face", "shape"], ["result"])],
            "gpen", [face], [result], [shape]), opset_imports=[helper.make_opsetid("", 17)])
        rewritten = fast_models._gpen_batch(model)
        self.assertEqual(rewritten.graph.input[0].type.tensor_type.shape.dim[0].dim_param, "faces")
        onnx.checker.check_model(rewritten)
        session = onnxruntime.InferenceSession(rewritten.SerializeToString(), providers=["CPUExecutionProvider"])
        batch = np.arange(8, dtype=np.float32).reshape(2, 4)
        np.testing.assert_array_equal(session.run(None, {"face": batch})[0], batch)

    def test_batch_profiles_cover_hyperswap_xseg_and_rewritten_gpen(self):
        zero = faster._input_shapes("hyperswap_zero_256.v4-123-456.onnx")
        self.assertEqual((zero["target"]["min"][0], zero["target"]["opt"][0], zero["target"]["max"][0]), (1, 1, 1))
        for name in ("xseg.v4-123-456.onnx", "xseg_2.v4-123-456.onnx"):
            profile = faster._input_shapes(name)
            self.assertEqual(next(iter(profile.values()))["max"][0], 4)
        for size in (256, 512, 1024):
            profile = faster._input_shapes(f"GPEN-BFR-{size}.v4-123-456.onnx")["face"]
            self.assertEqual((profile["min"][0], profile["opt"][0], profile["max"][0]), (1, 1, 1))

    def test_gpen_batch_rejects_dynamic_conv_weights(self):
        import onnx
        from onnx import TensorProto, helper, numpy_helper

        face = helper.make_tensor_value_info("face", TensorProto.FLOAT, [1, 2, 4, 4])
        out = helper.make_tensor_value_info("out", TensorProto.FLOAT, [1, 2, 4, 4])
        base_w = numpy_helper.from_array(np.ones((2, 2, 1, 1), dtype=np.float32), "base_w")
        scale = numpy_helper.from_array(np.ones((1, 2, 1, 1), dtype=np.float32), "scale")
        model = helper.make_model(helper.make_graph(
            [
                helper.make_node("Mul", ["base_w", "scale"], ["mod_w"]),
                helper.make_node("Conv", ["face", "mod_w"], ["out"]),
            ],
            "modulated", [face], [out], [base_w, scale],
        ), opset_imports=[helper.make_opsetid("", 17)])
        kept = fast_models._gpen_batch(model)
        self.assertEqual(kept.graph.input[0].type.tensor_type.shape.dim[0].dim_value, 1)
        onnx.checker.check_model(kept)

    def test_run_batch_chunks_by_profile_without_killing_tensorrt(self):
        from roop.utilities import run_batch

        class Fast:
            supports_concurrent_runs = True
            _profiles = {"x": {"min": (1, 2), "opt": (1, 2), "max": (2, 2)}}

            def __init__(self):
                self.batches = []

            def get_inputs(self):
                return [SimpleNamespace(name="x", shape=[None, 2])]

            def run(self, names, feed):
                n = feed["x"].shape[0]
                self.batches.append(n)
                if n > 2:
                    raise ValueError("outside profile")
                return [feed["x"] * 2]

        fast = Fast()
        session = faster._Fallback(fast, lambda: self.fail("must not fall back on chunked batch"))
        data = np.arange(10, dtype=np.float32).reshape(5, 2)
        out = run_batch(session, None, {"x": data})[0]
        np.testing.assert_array_equal(out, data * 2)
        self.assertEqual(fast.batches, [2, 2, 1])
        self.assertIs(session.fast, fast)

    def test_fallback_run_torch_transitions_and_serializes_plain_runs(self):
        class BrokenTorch:
            supports_concurrent_runs = True

            def run_torch(self, *_):
                raise RuntimeError("cuda failure")

        active = 0
        peak = 0
        guard = threading.Lock()

        class SerialPlain:
            def run(self, names, feed):
                nonlocal active, peak
                with guard:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.02)
                with guard:
                    active -= 1
                return [feed["x"]]

        session = faster._Fallback(BrokenTorch(), SerialPlain)
        with self.assertRaises(RuntimeError):
            session.run_torch(None, {})
        self.assertIsNone(session.fast)
        with ThreadPoolExecutor(max_workers=3) as pool:
            res = list(pool.map(lambda v: session.run(None, {"x": v}), (1, 2, 3)))
        self.assertEqual(res, [[1], [2], [3]])
        self.assertEqual(peak, 1)

    def test_swap_batch_matches_single_runs_and_retries_batch_one(self):
        class Input:
            name = "target"
            shape = [None, 3, 2, 2]

        class Session:
            def __init__(self, reject=False):
                self.reject = reject
                self.calls = []

            def get_inputs(self):
                return [Input()]

            def run(self, names, feed):
                value = feed["target"]
                self.calls.append(value.shape[0])
                if self.reject and value.shape[0] > 1:
                    raise RuntimeError("batch unsupported")
                return [value.copy()]

        source = SimpleNamespace(embedding=np.arange(512, dtype=np.float32))
        tiles = np.arange(4 * 3 * 2 * 2, dtype=np.float32).reshape(4, 3, 2, 2) / 100
        expected = tiles.copy()
        processor = FaceSwapInsightFace()
        processor.name = "alphaface"
        processor.scale_in = (0.0, 1.0)
        processor.scale_out = (0.0, 1.0)
        processor.session = Session()
        batched = processor.Run(source, None, tiles)
        np.testing.assert_allclose(batched, expected)
        self.assertEqual(processor.session.calls, [4])
        processor.session = Session(reject=True)
        retried = processor.Run(source, None, tiles)
        np.testing.assert_allclose(retried, expected)
        self.assertEqual(processor.session.calls, [4, 1, 1, 1, 1])

    def test_xseg_batch_equivalence_and_fallback(self):
        class Input:
            name = "xseg_input:0"

        class Session:
            def __init__(self, sure, reject=False):
                self.sure, self.reject = sure, reject
                self.calls = []

            def get_inputs(self):
                return [Input()]

            def run(self, names, feed):
                batch = feed["xseg_input:0"].shape[0]
                self.calls.append(batch)
                if self.reject and batch > 1:
                    raise RuntimeError("batch unsupported")
                return [np.full((batch, 256, 256, 1), self.sure, np.float32)]

        pictures = np.full((3, 256, 256, 3), 255, np.uint8)
        processor = Mask_XSegZero()
        processor.sessions = [Session(0.9), Session(0.1, reject=True)]
        result = processor.Run(pictures, "")
        self.assertEqual(result.shape, (3, 256, 256, 1))
        self.assertAlmostEqual(float(result.mean()), 0.5, places=5)
        self.assertEqual(processor.sessions[0].calls, [3])
        self.assertEqual(processor.sessions[1].calls, [3, 1, 1, 1])

    def test_gpen_batch_equivalence_and_fallback(self):
        class Input:
            name = "face"

        class Session:
            def __init__(self, reject=False):
                self.reject = reject
                self.calls = []

            def get_inputs(self):
                return [Input()]

            def run(self, names, feed):
                batch = feed["face"].shape[0]
                self.calls.append(batch)
                if self.reject and batch > 1:
                    raise RuntimeError("batch unsupported")
                return [feed["face"].astype(np.float32)]

        pictures = np.zeros((2, 256, 256, 3), np.uint8)
        pictures[1].fill(120)
        processor = Enhance_GPEN()
        processor.sessions = {256: Session()}
        result = processor._enhance(pictures, 256, "result")
        np.testing.assert_array_equal(result, pictures)
        self.assertEqual(processor.sessions[256].calls, [2])
        processor.sessions[256] = Session(reject=True)
        result = processor._enhance(pictures, 256, "result")
        np.testing.assert_array_equal(result, pictures)
        self.assertEqual(processor.sessions[256].calls, [2, 1, 1])


if __name__ == "__main__":
    unittest.main()
