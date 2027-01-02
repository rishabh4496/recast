"""Small native TensorRT ONNX session with an ONNX Runtime-like surface.

TensorRT is imported only when a session is constructed, so importing this file
does not make the rest of Recast depend on TensorRT.
"""
from __future__ import annotations

import hashlib
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Mapping


_DLL_HANDLES = []
_DLL_LOCK = threading.Lock()
_BUILD_LOCKS = {}
_BUILD_LOCKS_LOCK = threading.Lock()
_CACHE_SAVE_LOCKS = {}
_CACHE_SAVE_LOCKS_LOCK = threading.Lock()
_CUDA_GRAPH_WARNED = set()
_CUDA_GRAPH_WARN_LOCK = threading.Lock()
_GRAPH_REWRITE_VERSION = 7
_GFPGAN_FP32_OPS = ("Add", "Div", "Pow", "ReduceSum", "Resize", "Sqrt")
_PINNED_CACHE_LIMIT = 32 << 20
_PINNED_CACHE_MAX_ITEMS = 16
_DEVICE_CACHE_LIMIT = 64 << 20
_DEVICE_CACHE_MAX_ITEMS = 16


def _warn_cuda_graph_once(reason):
    with _CUDA_GRAPH_WARN_LOCK:
        if reason in _CUDA_GRAPH_WARNED:
            return
        _CUDA_GRAPH_WARNED.add(reason)
    print(f"[trt] CUDA graph support unavailable; using standard TensorRT execution: {reason}")


def _configure_cuda_graph(runtime_config, trt, *, enabled):
    """Opt into RTX whole-graph capture when explicitly enabled via RECAST_TRT_CUDA_GRAPHS=1."""
    flag = os.environ.get("RECAST_TRT_CUDA_GRAPHS", "0").strip().lower()
    if not enabled or flag not in {"1", "true", "yes", "on"}:
        return False

    try:
        graph_strategy = getattr(trt, "CudaGraphStrategy", None)
        whole_graph = getattr(graph_strategy, "WHOLE_GRAPH_CAPTURE", None)
        if whole_graph is None:
            raise AttributeError("CudaGraphStrategy.WHOLE_GRAPH_CAPTURE is not exposed")

        # Graph capture requires the non-blocking static activation allocation
        # strategy. Older bindings use different method spellings or omit it.
        allocation_strategy = getattr(trt, "ExecutionContextAllocationStrategy", None)
        static_allocation = getattr(allocation_strategy, "STATIC", None)
        allocation_setter = (getattr(runtime_config, "set_execution_context_allocation_strategy", None)
                             or getattr(runtime_config, "setExecutionContextAllocationStrategy", None))
        if static_allocation is not None and callable(allocation_setter):
            result = allocation_setter(static_allocation)
            if result is False:
                raise RuntimeError("runtime config rejected static context allocation")

        graph_setter = (getattr(runtime_config, "set_cuda_graph_strategy", None)
                        or getattr(runtime_config, "setCudaGraphStrategy", None))
        if callable(graph_setter):
            result = graph_setter(whole_graph)
            if result is False:
                raise RuntimeError("runtime config rejected whole-graph capture")
        else:
            runtime_config.cuda_graph_strategy = whole_graph
            configured = getattr(runtime_config, "cuda_graph_strategy", None)
            if configured != whole_graph:
                raise RuntimeError("runtime config did not retain whole-graph capture")
        return True
    except Exception as exc:
        _warn_cuda_graph_once(f"{type(exc).__name__}: {exc}")
        return False


def _file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(8 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _add_dll_dirs(package_dir):
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return
    package_dir = Path(package_dir).resolve()
    with _DLL_LOCK:
        seen = {str(p) for p in getattr(_add_dll_dirs, "_seen", set())}
        paths = {str(p.parent) for p in package_dir.rglob("*.dll")}
        for path in paths - seen:
            _DLL_HANDLES.append(os.add_dll_directory(path))
            seen.add(path)
        _add_dll_dirs._seen = seen


def _runtime_identity(torch):
    gpu = "unknown-gpu"
    driver = "unknown-driver"
    try:
        gpu = torch.cuda.get_device_name(0)
    except Exception:
        pass
    try:
        row = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True, stderr=subprocess.DEVNULL, timeout=3,
        ).splitlines()[0]
        driver = row.strip()
    except Exception:
        pass
    safe = lambda value: re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "unknown"
    return safe(gpu), safe(driver)


def _shape_key(shapes):
    parts = []
    for name, profile in sorted(shapes.items()):
        raw_name = re.sub(r"[^A-Za-z0-9_.=-]+", "_", name)
        if isinstance(profile, Mapping):
            dims = ["x".join(map(str, profile[k])) for k in ("min", "opt", "max")]
            parts.append(f"{raw_name}=min{dims[0]}_opt{dims[1]}_max{dims[2]}")
        else:
            parts.append(f"{raw_name}={'x'.join(map(str, profile))}")
    raw = "-".join(parts)
    return re.sub(r"[^A-Za-z0-9_.=-]+", "_", raw) or "static"


def _repair_mixed_constant_types(model):
    """Match scalar Constant types to their all-half elementwise consumers."""
    import copy
    import onnx
    from onnx import numpy_helper

    dtypes = {value.name: value.data_type for value in model.graph.initializer}
    for value in list(model.graph.input) + list(model.graph.output) + list(model.graph.value_info):
        if value.type.HasField("tensor_type"):
            dtypes[value.name] = value.type.tensor_type.elem_type

    consumers = {}
    for node in model.graph.node:
        for name in node.input:
            consumers.setdefault(name, []).append(node)
        if node.op_type == "Constant":
            tensor = next((attr.t for attr in node.attribute if attr.name == "value"), None)
            if tensor is not None:
                dtypes[node.output[0]] = tensor.data_type

    repaired = 0

    def half_consumers(name):
        result = []
        for consumer in consumers.get(name, []):
            other_types = [dtypes[input_name] for input_name in consumer.input
                           if input_name != name and input_name in dtypes]
            if other_types and all(dtype == onnx.TensorProto.FLOAT16 for dtype in other_types):
                result.append(consumer)
        return result

    def make_half_tensor(tensor, name):
        half = numpy_helper.from_array(numpy_helper.to_array(tensor).astype("float16"), name=name)
        tensor.CopyFrom(half)

    for initializer in list(model.graph.initializer):
        name = initializer.name
        if initializer.data_type != onnx.TensorProto.FLOAT:
            continue
        half_uses = half_consumers(name)
        if not half_uses:
            continue
        all_uses = consumers.get(name, [])
        if len(half_uses) != len(all_uses):
            clone = copy.deepcopy(initializer)
            clone.name = name + "__trt_fp16"
            make_half_tensor(clone, clone.name)
            model.graph.initializer.append(clone)
            for consumer in half_uses:
                for index, input_name in enumerate(consumer.input):
                    if input_name == name:
                        consumer.input[index] = clone.name
            initializer = clone
            name = clone.name
        else:
            make_half_tensor(initializer, name)
        dtypes[name] = onnx.TensorProto.FLOAT16
        repaired += 1

    added_nodes = []
    for node in list(model.graph.node):
        if node.op_type != "Constant" or not node.output:
            continue
        attr = next((attr for attr in node.attribute if attr.name == "value"), None)
        if attr is None or attr.t.data_type != onnx.TensorProto.FLOAT:
            continue
        name = node.output[0]
        half_uses = half_consumers(name)
        if not half_uses:
            continue
        all_uses = consumers.get(name, [])
        if len(half_uses) != len(all_uses):
            clone = copy.deepcopy(node)
            clone.output[0] = name + "__trt_fp16"
            added_nodes.append(clone)
            for consumer in half_uses:
                for index, input_name in enumerate(consumer.input):
                    if input_name == name:
                        consumer.input[index] = clone.output[0]
            name, attr = clone.output[0], next(a for a in clone.attribute if a.name == "value")
        make_half_tensor(attr.t, attr.t.name)
        dtypes[name] = onnx.TensorProto.FLOAT16
        repaired += 1
    model.graph.node.extend(added_nodes)

    for value in model.graph.value_info:
        if value.name in dtypes and dtypes[value.name] == onnx.TensorProto.FLOAT16:
            value.type.tensor_type.elem_type = onnx.TensorProto.FLOAT16
    return repaired


class TensorRTSession:
    """Run a fixed-shape ONNX model in native TensorRT.

    `input_shapes` maps each dynamic input name to a concrete shape. The first
    built engine uses that exact shape as its min/opt/max profile. FP16 and
    MIXED precision are encoded into a converted ONNX graph before TensorRT
    builds the engine. MIXED can use ModelOpt AutoCast when installed with its
    ONNX extras and given representative `.npz` data; otherwise the prototype
    preserves the final backbone half and output head in FP32.
    """

    def __init__(self, model_path, *, precision="FP32", input_shapes=None,
                 calibration_data=None, cache_dir=None, package_dir=None,
                 modelopt_dir=None,
                 workspace_bytes=2 << 30, runtime_module="tensorrt", pool_size=2,
                 runtime_cache_path=None):
        self.model_path = Path(model_path).resolve()
        self.precision = precision.upper()
        if self.precision not in {"FP32", "FP16", "MIXED"}:
            raise ValueError("precision must be FP32, FP16, or MIXED")
        # Keep min/opt/max profile dictionaries intact; `_resolve_input_shapes`
        # validates and normalizes both profiles and exact shapes.
        self.input_shapes = {str(k): v for k, v in (input_shapes or {}).items()}
        self.calibration_data = str(Path(calibration_data).resolve()) if calibration_data else None
        self.cache_dir = Path(cache_dir or self.model_path.parent / ".trt_cache").resolve()
        self.package_dir = str(Path(package_dir).resolve()) if package_dir else None
        self.modelopt_dir = str(Path(modelopt_dir).resolve()) if modelopt_dir else None
        self.workspace_bytes = int(workspace_bytes)
        self.pool_size = max(1, int(pool_size))
        self.runtime_module = runtime_module
        self.runtime_cache_path = Path(runtime_cache_path).resolve() if runtime_cache_path else None
        self._lock = threading.Lock()
        self._init_runtime()

    def _init_runtime(self):
        if self.package_dir:
            _add_dll_dirs(self.package_dir)
            sys.path.insert(0, self.package_dir)
        if self.modelopt_dir:
            sys.path.insert(0, self.modelopt_dir)
        try:
            import torch
            try:
                trt = __import__(self.runtime_module)
            except ModuleNotFoundError:
                if self.runtime_module != "tensorrt_rtx":
                    raise
                trt = __import__("tensorrt_rtx_bindings")
        except Exception as exc:
            raise RuntimeError("Native TensorRT needs its Python bindings and DLLs on sys.path") from exc
        if not torch.cuda.is_available():
            raise RuntimeError("TensorRT inference requires an available CUDA device")
        self._torch = torch
        self._trt = trt
        self._logger = trt.Logger(trt.Logger.WARNING)
        self._runtime = trt.Runtime(self._logger)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._model_for_build, self._graph_path = self._prepare_graph()
        self._input_profiles = self._resolve_input_shapes()
        self._input_shapes = {name: profile["opt"] for name, profile in self._input_profiles.items()}
        source_digest = _file_hash(self.model_path)[:16]
        graph_digest = _file_hash(self._model_for_build)[:12]
        gpu, driver = _runtime_identity(torch)
        trt_version = re.sub(r"[^A-Za-z0-9_.-]+", "_", trt.__version__)
        shapes = _shape_key(self._input_profiles) or "static"
        self.engine_path = self.cache_dir / (
            f"{self.model_path.stem}.{source_digest}.{graph_digest}.{self.precision.lower()}.{shapes}."
            f"trt{trt_version}.{gpu}.drv{driver}.plan"
        )
        with _BUILD_LOCKS_LOCK:
            build_lock = _BUILD_LOCKS.setdefault(str(self.engine_path), threading.Lock())
        with build_lock:
            self.engine_cache_hit = self.engine_path.is_file()
            self.build_seconds = 0.0
            if not self.engine_cache_hit:
                build_started = time.perf_counter()
                self._build()
                self.build_seconds = time.perf_counter() - build_started
        load_started = time.perf_counter()
        self._engine = self._runtime.deserialize_cuda_engine(self.engine_path.read_bytes())
        self.engine_load_seconds = time.perf_counter() - load_started
        if self._engine is None:
            raise RuntimeError(f"TensorRT could not deserialize {self.engine_path}")
        self.runtime_cache_loaded = False
        self._runtime_config = self._runtime_cache = None
        context_started = time.perf_counter()
        if self.runtime_module == "tensorrt_rtx":
            self._runtime_config = self._engine.create_runtime_config()
            self._runtime_cache = self._runtime_config.create_runtime_cache()
            if self.runtime_cache_path and self.runtime_cache_path.is_file():
                self.runtime_cache_loaded = bool(self._runtime_cache.deserialize(self.runtime_cache_path.read_bytes()))
            self._runtime_config.set_runtime_cache(self._runtime_cache)
            profile_count = getattr(self._engine, "num_optimization_profiles", 1)
            graph_eligible = not self._has_dynamic_input_shapes and profile_count == 1
            self._cuda_graph_enabled = _configure_cuda_graph(
                self._runtime_config, trt, enabled=graph_eligible,
            )
            self._context = self._create_execution_context()
        else:
            self._cuda_graph_enabled = False
            self._context = self._create_execution_context()
        self.context_seconds = time.perf_counter() - context_started
        if self._context is None:
            raise RuntimeError("TensorRT could not create an execution context")
        self._stream = torch.cuda.Stream(device=0)
        self._buffer_set = {}
        self._pinned_buffers = OrderedDict()
        self._pinned_buffer_bytes = 0
        self._device_buffers = OrderedDict()
        self._device_buffer_bytes = 0
        self._pending_event = None
        self._inputs = [self._describe(i) for i in range(self._engine.num_io_tensors)
                        if self._engine.get_tensor_mode(self._engine.get_tensor_name(i)) == trt.TensorIOMode.INPUT]
        self._outputs = [self._describe(i) for i in range(self._engine.num_io_tensors)
                         if self._engine.get_tensor_mode(self._engine.get_tensor_name(i)) == trt.TensorIOMode.OUTPUT]
        self._closed = False
        self.supports_concurrent_runs = self.pool_size > 1
        self._pool_owner = self
        self._context_pool = queue.Queue(maxsize=self.pool_size)
        self._pool_condition = threading.Condition()
        self._active_runs = 0
        self._closing = False
        self._pool_workers = [self]
        for _ in range(self.pool_size - 1):
            self._pool_workers.append(self.worker_context())
        for worker in self._pool_workers:
            self._context_pool.put(worker)

    def _create_execution_context(self):
        try:
            context = (self._engine.create_execution_context(self._runtime_config)
                       if self._runtime_config is not None
                       else self._engine.create_execution_context())
            if context is None:
                raise RuntimeError("TensorRT could not create an execution context")
            return context
        except Exception as exc:
            if not getattr(self, "_cuda_graph_enabled", False):
                raise
            _warn_cuda_graph_once(f"context creation rejected graph capture: {type(exc).__name__}: {exc}")
            self._cuda_graph_enabled = False
            standard_config = self._engine.create_runtime_config()
            standard_config.set_runtime_cache(self._runtime_cache)
            self._runtime_config = standard_config
            context = self._engine.create_execution_context(standard_config)
            if context is None:
                raise RuntimeError("TensorRT could not create a standard execution context")
            return context

    def _prepare_graph(self):
        if self.precision == "FP32":
            self.precision_method = "original FP32 graph"
            return self.model_path, None
        if (self.precision in {"MIXED", "FP16"}
                and self.model_path.name.lower().startswith("gpen-bfr-")):
            # A second conversion breaks it. Recast's lean GPEN rewrite already marks convolution weights and
            # activations as FP16 while keeping style normalization in FP32.
            self.precision_method = "existing typed GPEN graph: FP16 convolutions, FP32 style normalization"
            return self.model_path, None
        if (self.precision in {"MIXED", "FP16"}
                and self.model_path.name.lower().startswith(("hyperswap_zero_256", "hyperswap_1a_256"))):
            # These HyperSwap models already contain explicit FP16 parameters and
            # casts; retain those typed regions instead of converting twice.
            self.precision_method = "existing typed HyperSwap graph"
            return self.model_path, None
        if (self.precision == "MIXED"
                and self.model_path.stem.lower().startswith("scrfd_34g_gnkps")):
            # FP16 changes the post-NMS landmark positions by several tenths
            # of a pixel, so this graph stays FP32 to preserve points.
            self.precision_method = "FP32 retained for SCRFD landmark accuracy"
            return self.model_path, None
        import onnx
        from onnxconverter_common.float16 import DEFAULT_OP_BLOCK_LIST, convert_float_to_float16

        tag = "fp16" if self.precision == "FP16" else "mixed"
        # GFPGAN's StyleGAN decoder normalises its weights in arithmetic that half precision cannot hold:
        # TensorRT accepts the graph and returns a flat brown picture. Its own tag drops the graphs cached before.
        gfpgan = self.model_path.stem.lower().startswith("gfpgan")
        if gfpgan:
            tag += "-fp32demod"
        calibration_digest = (_file_hash(self.calibration_data)[:12]
                              if self.calibration_data and Path(self.calibration_data).is_file() else "none")
        graph_path = self.cache_dir / (
            f"{self.model_path.stem}.{tag}.r{_GRAPH_REWRITE_VERSION}."
            f"{_file_hash(self.model_path)[:16]}.{calibration_digest}.onnx"
        )
        method_path = graph_path.with_suffix(".method.txt")
        if not graph_path.is_file():
            model = onnx.load(str(self.model_path))
            converted = None
            self.precision_method = "onnxconverter-common all FP16 internal ops"
            if self.precision == "MIXED" and self.calibration_data and not gfpgan:
                try:
                    from modelopt.onnx.autocast import convert_to_mixed_precision
                    converted = convert_to_mixed_precision(
                        onnx_path=str(self.model_path), low_precision_type="fp16",
                        keep_io_types=True, calibration_data=self.calibration_data,
                        providers=["cpu"],
                    )
                    self.precision_method = "ModelOpt AutoCast with calibration data"
                except Exception as exc:
                    self.precision_method = f"operator block list fallback; ModelOpt unavailable: {type(exc).__name__}"
            if converted is None:
                block_list = []
                node_block_list = []
                if gfpgan:
                    block_list = list(_GFPGAN_FP32_OPS)
                    self.precision_method = "onnxconverter-common; GFPGAN weight normalisation and resizing in FP32"
                elif self.precision == "MIXED":
                    block_list = []
                    if self.model_path.stem.lower().startswith("xseg"):
                        # XSeg expresses instance normalization as a square and
                        # global average. Keeping the pointwise/reduction chain
                        # in FP32 avoids FP16 mask boundary drift while the
                        # convolution-heavy body remains half precision.
                        sensitive = {"Add", "GlobalAveragePool", "Max", "Mul", "Reciprocal", "Sqrt"}
                        node_block_list = [node.name for node in model.graph.node if node.op_type in sensitive]
                        self.precision_method = "onnxconverter-common; XSeg pointwise and normalization ops in FP32"
                    else:
                        block_indices = [
                            int(match.group(1)) for node in model.graph.node
                            if (match := re.search(r"/model/backbone/inner/blocks\.(\d+)/", node.name))
                        ]
                        first_fp32_block = (max(block_indices) + 1) // 2 if block_indices else None
                        for node in model.graph.node:
                            match = re.search(r"/model/backbone/inner/blocks\.(\d+)/", node.name)
                            in_final_backbone_half = (
                                match is not None and int(match.group(1)) >= first_fp32_block
                            )
                            if (in_final_backbone_half or any(
                                    tag in node.name for tag in ("/decoder/", "/coord_head/", "/vis_head/")
                            )):
                                node_block_list.append(node.name)
                        self.precision_method = (
                            "onnxconverter-common with sensitive graph regions in FP32"
                            if node_block_list else "onnxconverter-common all FP16 internal ops"
                        )
                converted = convert_float_to_float16(
                    model, keep_io_types=True, min_positive_val=5.960464477539063e-08,
                    max_finite_val=65504.0,
                    op_block_list=block_list, node_block_list=node_block_list,
                    check_fp16_ready=False,
                )
                if gfpgan:
                    del converted.graph.value_info[:]      # the converter leaves the old types on the ops kept in FP32
                    try:
                        shape_inference = getattr(onnx, "shape_inference", None)
                        if shape_inference is None:
                            from onnx import shape_inference
                        converted = shape_inference.infer_shapes(converted)
                    except Exception:
                        pass
                if self.precision == "MIXED":
                    repaired = _repair_mixed_constant_types(converted)
                    self.precision_method += f"; converted {repaired} scalar constants to matching FP16"
            temp = graph_path.with_suffix(graph_path.suffix + ".part")
            onnx.save(converted, temp)
            os.replace(temp, graph_path)
            method_path.write_text(self.precision_method, encoding="utf-8")
        else:
            self.precision_method = (method_path.read_text(encoding="utf-8")
                                     if method_path.is_file() else "cached converted graph (method unknown)")
        return graph_path, graph_path

    def _resolve_input_shapes(self):
        import onnx
        model = onnx.load(str(self._model_for_build), load_external_data=False)
        initializers = {x.name for x in model.graph.initializer}
        profiles = {}
        self._has_dynamic_input_shapes = False
        for value in model.graph.input:
            if value.name in initializers:
                continue
            dims = []
            for dim in value.type.tensor_type.shape.dim:
                dims.append(dim.dim_value if dim.dim_value > 0 else None)
            self._has_dynamic_input_shapes |= any(x is None for x in dims)
            requested = self.input_shapes.get(value.name)
            # A profile cannot widen a dimension that the ONNX graph fixed.
            if not any(x is None for x in dims):
                exact = tuple(dims)
                profile = {key: exact for key in ("min", "opt", "max")}
            elif isinstance(requested, Mapping):
                try:
                    profile = {key: tuple(map(int, requested[key])) for key in ("min", "opt", "max")}
                except (KeyError, TypeError) as exc:
                    raise ValueError(f"{value.name} profile needs min, opt, and max shapes") from exc
            elif requested is not None:
                exact = tuple(map(int, requested))
                profile = {key: exact for key in ("min", "opt", "max")}
            else:
                raise ValueError(f"Dynamic input {value.name} needs an entry in input_shapes")

            for key, shape in profile.items():
                if len(shape) != len(dims):
                    raise ValueError(f"Wrong rank for {value.name} {key} shape: expected {len(dims)}, got {shape}")
                if any(fixed is not None and fixed != actual for fixed, actual in zip(dims, shape)):
                    raise ValueError(f"Shape {shape} conflicts with static dimensions {dims} for {value.name}")
                if any(actual < 1 for actual in shape):
                    raise ValueError(f"Invalid {key} shape for {value.name}: {shape}")
            if any(not (lo <= opt <= hi) for lo, opt, hi in zip(profile["min"], profile["opt"], profile["max"])):
                raise ValueError(f"Expected min <= opt <= max for {value.name}, got {profile}")
            profiles[value.name] = profile
        unknown = set(self.input_shapes) - set(profiles)
        if unknown:
            raise ValueError(f"Unknown input shape names: {sorted(unknown)}")
        return profiles

    @property
    def _profiles(self):
        """Compatibility alias retained for older callers and regression tests."""
        return self._input_profiles

    @_profiles.setter
    def _profiles(self, value):
        self._input_profiles = value

    def _build(self):
        trt = self._trt
        builder = trt.Builder(self._logger)
        network = builder.create_network()
        parser = trt.OnnxParser(network, self._logger)
        if not parser.parse_from_file(str(self._model_for_build)):
            errors = "\n".join(str(parser.get_error(i)) for i in range(parser.num_errors))
            raise RuntimeError(f"TensorRT ONNX parse failed:\n{errors}")
        config = builder.create_builder_config()
        config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, self.workspace_bytes)
        dynamic = any(-1 in tuple(network.get_input(i).shape) for i in range(network.num_inputs))
        if dynamic:
            profile = builder.create_optimization_profile()
            for i in range(network.num_inputs):
                tensor = network.get_input(i)
                spec = self._input_profiles[tensor.name]
                profile.set_shape(tensor.name, spec["min"], spec["opt"], spec["max"])
            config.add_optimization_profile(profile)
        serialized = builder.build_serialized_network(network, config)
        if serialized is None:
            raise RuntimeError("TensorRT failed to build the engine")
        temp = self.engine_path.with_suffix(self.engine_path.suffix + ".part")
        temp.write_bytes(bytes(serialized))
        os.replace(temp, self.engine_path)

    def _describe(self, index):
        name = self._engine.get_tensor_name(index)
        shape = tuple(self._engine.get_tensor_shape(name))
        dtype = self._engine.get_tensor_dtype(name)
        np_dtype = self._numpy_dtype(dtype)
        return SimpleNamespace(name=name, shape=[None if d < 0 else d for d in shape],
                               type=f"tensor({np_dtype.name})")

    def _numpy_dtype(self, dtype):
        trt = self._trt
        import numpy as np
        return {
            trt.DataType.FLOAT: np.dtype("float32"),
            trt.DataType.HALF: np.dtype("float16"),
            trt.DataType.INT32: np.dtype("int32"),
            trt.DataType.INT64: np.dtype("int64"),
            trt.DataType.INT8: np.dtype("int8"),
            trt.DataType.UINT8: np.dtype("uint8"),
            trt.DataType.BOOL: np.dtype("bool"),
        }[dtype]

    def _torch_dtype(self, dtype):
        import numpy as np
        return {
            np.dtype("float32"): self._torch.float32,
            np.dtype("float16"): self._torch.float16,
            np.dtype("int32"): self._torch.int32,
            np.dtype("int64"): self._torch.int64,
            np.dtype("int8"): self._torch.int8,
            np.dtype("uint8"): self._torch.uint8,
            np.dtype("bool"): self._torch.bool,
        }[dtype]

    def get_inputs(self):
        return list(self._inputs)

    def get_outputs(self):
        return list(self._outputs)

    def get_providers(self):
        return ["TensorRTExecutionProvider"]

    def io_binding(self):
        """ONNX Runtime-compatible CPU binding for callers that use io_binding.

        TensorRT's normal `run_torch` path remains the zero-copy CUDA API. This
        small adapter keeps existing CPU-bound Recast processors working.
        """
        return _TensorRTBinding()

    def run_with_iobinding(self, binding, run_options=None):
        if not isinstance(binding, _TensorRTBinding):
            raise TypeError("TensorRTSession accepts bindings created by io_binding()")
        names = binding.output_names or [item.name for item in self._outputs]
        binding.outputs = self.run(names, binding.inputs)

    def run_torch(self, output_names, inputs: Mapping[str, "torch.Tensor"]):
        """Zero-host-copy CUDA entry point; inputs and outputs are torch tensors."""
        return self._run_cuda_queued(output_names, inputs)

    def run_cuda(self, output_names, inputs: Mapping[str, "torch.Tensor"], *, stream=None):
        """Run on CUDA tensors, optionally enqueueing asynchronously on `stream`.

        When a stream is supplied, inputs are ordered after the current stream
        and outputs are ready for subsequent work enqueued on the supplied stream.
        The execution context is synchronized before that worker is reused.
        """
        return self._run_cuda_queued(
            output_names, inputs, stream=stream, synchronize=stream is None,
        )

    def _run_cuda_queued(self, output_names, inputs, *, stream=None, synchronize=True):
        owner = self._pool_owner
        with owner._pool_condition:
            if owner._closed or owner._closing:
                raise RuntimeError("TensorRT session is closed")
            owner._active_runs += 1
        worker = None
        try:
            worker = owner._context_pool.get()
            return worker._run_torch_exclusive(
                output_names, inputs, stream=stream, synchronize=synchronize,
            )
        finally:
            if worker is not None:
                owner._context_pool.put(worker)
            with owner._pool_condition:
                owner._active_runs -= 1
                owner._pool_condition.notify_all()

    def _run_torch_exclusive(self, output_names, inputs, *, stream=None,
                             synchronize=True, host_inputs=None, copy_outputs_to_host=False):
        torch = self._torch
        if output_names is None or len(output_names) == 0:
            wanted = [item.name for item in self._outputs]
        else:
            wanted = list(output_names)
        by_name = {item.name: item for item in self._inputs}
        if set(inputs) != set(by_name):
            raise ValueError(f"Expected inputs {sorted(by_name)}, got {sorted(inputs)}")
        output_by_name = {item.name: item for item in self._outputs}
        unknown_outputs = set(wanted) - set(output_by_name)
        if unknown_outputs:
            raise ValueError(f"Unknown outputs: {sorted(unknown_outputs)}")
        device = next(iter(inputs.values())).device
        if device.type != "cuda":
            raise ValueError("run_torch expects CUDA tensors")
        with self._lock:
            pending_event = getattr(self, "_pending_event", None)
            if pending_event is not None:
                pending_event.synchronize()
                self._pending_event = None
            graph_active = bool(getattr(self, "_cuda_graph_enabled", False))
            bound_inputs = {}
            device_input_copies = {}
            for name, info in by_name.items():
                tensor = inputs[name]
                if not tensor.is_cuda or tensor.device != device or not tensor.is_contiguous():
                    raise ValueError(f"{name} must be contiguous on one CUDA device")
                shape = tuple(tensor.shape)
                profile = self._input_profiles[name]
                if len(shape) != len(profile["min"]):
                    raise ValueError(f"{name} has rank {len(shape)}; expected {len(profile['min'])}")
                if any(size < low or size > high for size, low, high in
                       zip(shape, profile["min"], profile["max"])):
                    raise ValueError(f"{name} shape {shape} is outside profile {profile}")
                expected_dtype = self._torch_dtype(self._numpy_dtype(self._engine.get_tensor_dtype(name)))
                if tensor.dtype != expected_dtype:
                    raise ValueError(f"{name} has wrong dtype {tensor.dtype}")
                bound_in = (self._device_buffer(f"input:{name}", shape, expected_dtype, device)
                            if graph_active else tensor)
                if bound_in.data_ptr() != tensor.data_ptr() and name not in (host_inputs or {}):
                    device_input_copies[name] = (bound_in, tensor)
                bound_inputs[name] = bound_in
                if not self._context.set_input_shape(name, shape):
                    raise RuntimeError(f"TensorRT rejected input shape for {name}")
                if not self._context.set_tensor_address(name, bound_in.data_ptr()):
                    raise RuntimeError(f"Could not bind input {name}")
            outputs = {}
            caller_outputs = {}
            for info in self._outputs:
                shape = tuple(self._context.get_tensor_shape(info.name))
                if any(dim < 0 for dim in shape):
                    raise RuntimeError(f"Unresolved output shape for {info.name}: {shape}")
                dtype = self._torch_dtype(self._numpy_dtype(self._engine.get_tensor_dtype(info.name)))
                if copy_outputs_to_host or graph_active:
                    tensor = self._device_buffer(f"output:{info.name}", shape, dtype, device)
                else:
                    tensor = torch.empty(shape, dtype=dtype, device=device)
                if not self._context.set_tensor_address(info.name, tensor.data_ptr()):
                    raise RuntimeError(f"Could not bind output {info.name}")
                outputs[info.name] = tensor
                if graph_active and not copy_outputs_to_host:
                    caller_outputs[info.name] = torch.empty(shape, dtype=dtype, device=device)
            host_outputs = {}
            if copy_outputs_to_host:
                for name, tensor in outputs.items():
                    np_dtype = self._numpy_dtype(self._engine.get_tensor_dtype(name))
                    host_outputs[name] = self._pinned_host_buffer(
                        f"output:{name}", tuple(tensor.shape), np_dtype,
                    )
            # Retain the in-flight buffers through synchronization and let the
            # bounded caches own reusable CPU/GPU allocations between calls.
            self._buffer_set = {
                "inputs": dict(inputs), "bound_inputs": bound_inputs,
                "outputs": outputs, "caller_outputs": caller_outputs,
                "host_inputs": host_inputs or {}, "host_outputs": host_outputs,
            }
            enqueued = False
            execution_stream = stream or self._stream
            try:
                caller_stream = torch.cuda.current_stream(device)
                execution_stream.wait_stream(caller_stream)
                with torch.cuda.stream(execution_stream):
                    enqueued = True
                    for name, host_tensor in (host_inputs or {}).items():
                        bound_inputs[name].copy_(host_tensor, non_blocking=True)
                    for bound_in, src_tensor in device_input_copies.values():
                        bound_in.copy_(src_tensor, non_blocking=True)
                    if not self._context.execute_async_v3(execution_stream.cuda_stream):
                        raise RuntimeError("TensorRT enqueue failed")
                    for name, dst_tensor in caller_outputs.items():
                        dst_tensor.copy_(outputs[name], non_blocking=True)
                    for name, host_tensor in host_outputs.items():
                        host_tensor.copy_(outputs[name], non_blocking=True)
                    for tensor in [*inputs.values(), *bound_inputs.values(),
                                   *outputs.values(), *caller_outputs.values()]:
                        tensor.record_stream(execution_stream)
                if synchronize:
                    execution_stream.synchronize()
                else:
                    self._pending_event = torch.cuda.Event()
                    self._pending_event.record(execution_stream)
                if host_outputs:
                    return [host_outputs[name].numpy().copy() for name in wanted]
                if caller_outputs:
                    return [caller_outputs[name] for name in wanted]
                return [outputs[name] for name in wanted]
            except BaseException:
                if enqueued:
                    try:
                        execution_stream.synchronize()
                    except Exception:
                        pass
                self._pending_event = None
                raise
            finally:
                self._buffer_set = {}

    def _pinned_host_buffer(self, name, shape, numpy_dtype):
        """Return a bounded, worker-local pinned CPU tensor for one I/O shape."""
        import numpy as np

        shape = tuple(shape)
        numpy_dtype = np.dtype(numpy_dtype)
        key = (name, shape, numpy_dtype)
        cache = self._pinned_buffers
        cached = cache.get(key)
        if cached is not None:
            cache.move_to_end(key)
            return cached

        tensor = self._torch.empty(
            shape, dtype=self._torch_dtype(numpy_dtype), device="cpu", pin_memory=True,
        )
        size = tensor.numel() * tensor.element_size()
        if size > _PINNED_CACHE_LIMIT:
            return tensor
        while cache and (len(cache) >= _PINNED_CACHE_MAX_ITEMS
                         or self._pinned_buffer_bytes + size > _PINNED_CACHE_LIMIT):
            _, removed = cache.popitem(last=False)
            self._pinned_buffer_bytes -= removed.numel() * removed.element_size()
        cache[key] = tensor
        self._pinned_buffer_bytes += size
        return tensor

    def _device_buffer(self, name, shape, torch_dtype, device="cuda"):
        """Return a bounded, worker-local CUDA tensor with a stable device address."""
        shape = tuple(shape)
        device_key = (getattr(device, "type", str(device)), getattr(device, "index", None))
        key = (name, shape, torch_dtype, device_key)
        cache = getattr(self, "_device_buffers", None)
        if cache is None:
            cache = OrderedDict()
            self._device_buffers = cache
            self._device_buffer_bytes = 0
        cached = cache.get(key)
        if cached is not None:
            cache.move_to_end(key)
            return cached

        tensor = self._torch.empty(shape, dtype=torch_dtype, device=device)
        size = tensor.numel() * tensor.element_size()
        if size > _DEVICE_CACHE_LIMIT:
            return tensor
        while cache and (len(cache) >= _DEVICE_CACHE_MAX_ITEMS
                         or self._device_buffer_bytes + size > _DEVICE_CACHE_LIMIT):
            _, removed = cache.popitem(last=False)
            self._device_buffer_bytes -= removed.numel() * removed.element_size()
        cache[key] = tensor
        self._device_buffer_bytes += size
        return tensor

    def save_runtime_cache(self):
        """Persist TensorRT-RTX's JIT cache after a completed inference."""
        if self._runtime_cache is None or self.runtime_cache_path is None:
            return False
        if not self._runtime_cache.has_unserialized_changes():
            return False
        serialized = self._runtime_cache.serialize()
        if serialized is None:
            return False
        payload = bytes(serialized)
        self.runtime_cache_path.parent.mkdir(parents=True, exist_ok=True)
        key = str(self.runtime_cache_path)
        with _CACHE_SAVE_LOCKS_LOCK:
            lock = _CACHE_SAVE_LOCKS.setdefault(key, threading.Lock())
        with lock:
            temp = self.runtime_cache_path.with_suffix(self.runtime_cache_path.suffix + ".part")
            temp.write_bytes(payload)
            os.replace(temp, self.runtime_cache_path)
        return True

    def run(self, output_names, input_feed):
        owner = self._pool_owner
        with owner._pool_condition:
            if owner._closed or owner._closing:
                raise RuntimeError("TensorRT session is closed")
            owner._active_runs += 1
        worker = None
        try:
            worker = owner._context_pool.get()
            return worker._run_numpy_exclusive(output_names, input_feed)
        finally:
            if worker is not None:
                owner._context_pool.put(worker)
            with owner._pool_condition:
                owner._active_runs -= 1
                owner._pool_condition.notify_all()

    def _run_numpy_exclusive(self, output_names, input_feed):
        import numpy as np

        torch = self._torch
        by_name = {item.name: item for item in self._inputs}
        if set(input_feed) != set(by_name):
            raise ValueError(f"Expected inputs {sorted(by_name)}, got {sorted(input_feed)}")
        torch_inputs, host_inputs = {}, {}
        for name in by_name:
            numpy_dtype = self._numpy_dtype(self._engine.get_tensor_dtype(name))
            value = np.ascontiguousarray(np.asarray(input_feed[name], dtype=numpy_dtype))
            host = self._pinned_host_buffer(f"input:{name}", value.shape, numpy_dtype)
            np.copyto(host.numpy(), value)
            host_inputs[name] = host
            torch_inputs[name] = self._device_buffer(
                f"input:{name}", value.shape, self._torch_dtype(numpy_dtype), "cuda",
            )
        return self._run_torch_exclusive(
            output_names, torch_inputs, synchronize=True, host_inputs=host_inputs,
            copy_outputs_to_host=True,
        )

    def worker_context(self):
        """Return a session with a separate execution context over the same engine."""
        worker = object.__new__(TensorRTSession)
        worker.__dict__ = self.__dict__.copy()
        worker._lock = threading.Lock()
        worker._context = worker._create_execution_context()
        worker._stream = self._torch.cuda.Stream(device=0)
        worker._buffer_set = {}
        worker._pinned_buffers = OrderedDict()
        worker._pinned_buffer_bytes = 0
        worker._device_buffers = OrderedDict()
        worker._device_buffer_bytes = 0
        worker._pending_event = None
        worker._pool_owner = getattr(self, "_pool_owner", self)
        return worker

    def close(self):
        """Synchronize and release this session's per-worker contexts and buffers."""
        owner = self._pool_owner
        if owner is not self:
            return owner.close()
        if getattr(self, "_closed", False):
            return
        with self._pool_condition:
            if self._closed:
                return
            if self._closing:
                while not self._closed:
                    self._pool_condition.wait()
                return
            self._closing = True
            while self._active_runs:
                self._pool_condition.wait()
        workers = list(self._pool_workers)
        for worker in workers:
            with worker._lock:
                pending_event = getattr(worker, "_pending_event", None)
                if pending_event is not None:
                    pending_event.synchronize()
                    worker._pending_event = None
                worker._stream.synchronize()
        while True:
            try:
                self._context_pool.get_nowait()
            except queue.Empty:
                break
        self._pool_workers.clear()
        for worker in workers:
            worker._buffer_set.clear()
            getattr(worker, "_pinned_buffers", {}).clear()
            worker._pinned_buffer_bytes = 0
            getattr(worker, "_device_buffers", {}).clear()
            worker._device_buffer_bytes = 0
            worker._context = None
            worker._stream = None
        with self._pool_condition:
            self._closed = True
            self._pool_condition.notify_all()


class _TensorRTBinding:
    """The CPU input/output part of ONNX Runtime's IOBinding surface."""

    def __init__(self):
        self.inputs = {}
        self.output_names = []
        self.outputs = []

    def bind_cpu_input(self, name, value):
        self.inputs[name] = value

    def bind_output(self, name, device_type=None, device_id=0, element_type=None, shape=None, buffer_ptr=None):
        self.output_names.append(name)

    def copy_outputs_to_cpu(self):
        return self.outputs
