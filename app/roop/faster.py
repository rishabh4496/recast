"""The optional faster engine (TensorRT RTX) for ONNX models. Off unless the settings ask for it.

Any problem (not installed, not loading, failing while it runs) falls back to the
CUDA session that Recast always used, so a swap keeps working.
"""
import os
import sys
import tempfile
import threading

import roop.globals

# What the engine did with the faster engine at start: "off", "on", or why it stayed on CUDA.
note = "off"


def trt_cache_dir(package_dir: str) -> str:
    """Choose TensorRT's writable runtime cache, outside a read-only app bundle if needed."""
    override = os.environ.get("RECAST_TRT_CACHE_DIR")
    if override:
        return os.path.abspath(override)
    cache = os.path.join(package_dir, "cache")
    try:
        os.makedirs(cache, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, prefix=".recast-write-test-", delete=True):
            pass
        return os.path.abspath(cache)
    except OSError:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        data = os.environ.get("RECAST_DATA") or os.path.join(root, "data")
        fallback = os.path.join(data, "trt-cache")
        os.makedirs(fallback, exist_ok=True)
        return os.path.abspath(fallback)


def session(model_path, providers, make_plain, folder):
    """The session for one model: a faster one when it is ready, else make_plain()."""
    global note
    if not roop.globals.tensorrt_wanted:
        return make_plain()
    if not any(_name(p) == "CUDAExecutionProvider" for p in providers):
        return make_plain()
    model_name = os.path.basename(model_path).lower()
    if model_name.startswith("transnetv2"):
        # TransNetV2 uses opset-17 ScatterElements(reduction="add"), which TensorRT-RTX 1.8 does not parse.
        return make_plain()
    package_dir = os.environ.get("RECAST_TRT_PACKAGE_DIR", folder)
    runtime_module = os.environ.get("RECAST_TRT_RUNTIME_MODULE", "tensorrt_rtx")
    if not os.path.isfile(os.path.join(package_dir, ".recast-setup-tensorrt.json")):
        note = "not installed"
        return make_plain()
    saved = list(sys.path)
    try:
        from roop.trt import TensorRTSession  # Luna's native session; imported only here
        precision = ("FP32" if model_name.startswith("inswapper_128")
                     else getattr(roop.globals, "tensorrt_precision", "MIXED"))
        pool_size = _pool_size(model_name)
        cache_dir = trt_cache_dir(package_dir)
        os.makedirs(cache_dir, exist_ok=True)
        stem = os.path.splitext(os.path.basename(model_path))[0]
        runtime_cache_path = os.path.join(cache_dir, f"{stem}.{precision.lower()}.rcache")
        fast = TensorRTSession(model_path, precision=precision, package_dir=package_dir,
                               cache_dir=cache_dir, runtime_module=runtime_module,
                               input_shapes=_input_shapes(model_path), pool_size=pool_size,
                               runtime_cache_path=runtime_cache_path)
    except Exception as exc:
        note = f"could not start: {exc}"
        print(f"[faster] {os.path.basename(model_path)} stays on CUDA: {exc!r}")
        return make_plain()
    finally:
        sys.path[:] = saved  # trt.py puts the folder first on sys.path; its packages must not shadow the app's
    note = "on"
    return _Fallback(fast, make_plain)


def _pool_size(model_name):
    """Use double-buffered contexts for active models and 1 for unused landmarks."""
    unused_landmark = model_name.startswith(("1k3d68", "2d106det"))
    default = 1 if unused_landmark else 2
    override = os.environ.get("RECAST_TRT_POOL_SIZE")
    if override is None or not str(override).strip():
        return default
    try:
        return max(1, min(4, int(override)))
    except (TypeError, ValueError):
        return default


def _profile(minimum, optimum, maximum):
    return {"min": minimum, "opt": optimum, "max": maximum}


def _input_shapes(model_path):
    """TensorRT needs explicit profiles for dynamic ONNX dimensions."""
    name = os.path.basename(model_path).lower()
    if "det_10g" in name:
        return {"input.1": _profile((1, 3, 320, 320), (1, 3, 384, 384), (1, 3, 640, 640))}
    if "w600k_r50" in name:
        return {"input.1": _profile((1, 3, 112, 112), (1, 3, 112, 112), (4, 3, 112, 112))}
    if "2d106det" in name or "1k3d68" in name:
        return {"data": _profile((1, 3, 192, 192), (1, 3, 192, 192), (4, 3, 192, 192))}
    if "inswapper_128" in name:
        return {
            "target": _profile((1, 3, 128, 128), (4, 3, 128, 128), (16, 3, 128, 128)),
            "source": _profile((1, 512), (4, 512), (16, 512)),
        }
    if ".v" in name and name.startswith("gpen-bfr-256"):
        return {"face": _profile((1, 64, 64, 3), (1, 256, 256, 3), (1, 256, 256, 3))}
    if ".v" in name and name.startswith("gpen-bfr-1024"):
        return {"face": _profile((1, 64, 64, 3), (1, 256, 256, 3), (1, 1024, 1024, 3))}
    if ".v" in name and name.startswith("gpen-bfr-512"):
        return {"face": _profile((1, 64, 64, 3), (1, 512, 512, 3), (1, 512, 512, 3))}
    if name.startswith(("hyperswap_1a_256", "alphaface_256")):
        return {
            "target": _profile((1, 3, 256, 256), (1, 3, 256, 256), (16, 3, 256, 256)),
            "source": _profile((1, 512), (1, 512), (16, 512)),
        }
    if name.startswith("gfpganv1.4"):
        return {"input": _profile((1, 3, 512, 512), (1, 3, 512, 512), (1, 3, 512, 512))}
    if name.startswith("restoreformer_plus_plus"):
        return {"input": _profile((1, 3, 512, 512), (1, 3, 512, 512), (1, 3, 512, 512))}
    if name.startswith("hyperswap_zero_256"):
        return {
            "source": _profile((1, 512), (1, 512), (1, 512)),
            "target": _profile((1, 3, 256, 256), (1, 3, 256, 256), (1, 3, 256, 256)),
        }
    if "xseg_2" in name:
        return {"input": _profile((1, 256, 256, 3), (1, 256, 256, 3), (4, 256, 256, 3))}
    if "xseg" in name:
        return {"xseg_input:0": _profile((1, 256, 256, 3), (1, 256, 256, 3), (4, 256, 256, 3))}
    return {}


def _name(provider):
    return provider[0] if isinstance(provider, tuple) else provider


class _Fallback:
    """Runs the faster session. On its first failure this model moves to CUDA for good."""

    def __init__(self, fast, make_plain):
        self.fast, self.make_plain, self.plain = fast, make_plain, None
        # The lock protects only the one-time transition and lazy ORT creation.
        # Pooled TensorRT sessions own one execution context per in-flight call.
        self.lock = threading.RLock()
        self.supports_concurrent_runs = bool(getattr(fast, "supports_concurrent_runs", False))

    def _fallback(self, failed, exc, operation):
        global note
        with self.lock:
            if failed is not None and self.fast is failed:
                note = f"stopped: {exc}"
                print(f"[faster] {operation} failed, using CUDA from now on: {exc!r}")
                self.fast = None
                self.supports_concurrent_runs = False
            if self.plain is None:
                self.plain = self.make_plain()
            return self.plain

    def run(self, output_names, input_feed):
        fast = self.fast
        if fast is not None:
            if self.supports_concurrent_runs:
                try:
                    return fast.run(output_names, input_feed)
                except ValueError:
                    raise
                except Exception as exc:
                    with self.lock:
                        plain = self._fallback(fast, exc, "run")
                        return plain.run(output_names, input_feed)
            with self.lock:
                if self.fast is not None:
                    try:
                        return self.fast.run(output_names, input_feed)
                    except ValueError:
                        raise
                    except Exception as exc:
                        plain = self._fallback(self.fast, exc, "run")
                else:
                    plain = self.plain or self._fallback(None, "", "run")
                return plain.run(output_names, input_feed)
        with self.lock:
            plain = self._fallback(None, "", "run")
            return plain.run(output_names, input_feed)

    def run_torch(self, output_names, inputs):
        fast = self.fast
        if fast is None or not callable(getattr(fast, "run_torch", None)):
            raise RuntimeError("TensorRT torch path is unavailable")
        if self.supports_concurrent_runs:
            try:
                return fast.run_torch(output_names, inputs)
            except ValueError:
                raise
            except Exception as exc:
                self._fallback(fast, exc, "torch run")
                raise
        with self.lock:
            fast = self.fast
            if fast is None or not callable(getattr(fast, "run_torch", None)):
                raise RuntimeError("TensorRT torch path is unavailable")
            try:
                return fast.run_torch(output_names, inputs)
            except ValueError:
                raise
            except Exception as exc:
                self._fallback(fast, exc, "torch run")
                raise

    def run_cuda(self, output_names, inputs, *, stream=None):
        fast = self.fast
        if fast is None:
            raise RuntimeError("TensorRT CUDA path is unavailable")
        runner = getattr(fast, "run_cuda", None)
        has_run_cuda = callable(runner)
        if not has_run_cuda:
            if stream is not None:
                raise RuntimeError("TensorRT session does not accept a caller CUDA stream")
            runner = getattr(fast, "run_torch", None)
        if not callable(runner):
            raise RuntimeError("TensorRT CUDA path is unavailable")
        if self.supports_concurrent_runs:
            try:
                if has_run_cuda:
                    return runner(output_names, inputs, stream=stream)
                return runner(output_names, inputs)
            except ValueError:
                raise
            except Exception as exc:
                self._fallback(fast, exc, "CUDA run")
                raise
        with self.lock:
            fast = self.fast
            if fast is None:
                raise RuntimeError("TensorRT CUDA path is unavailable")
            runner = getattr(fast, "run_cuda", None)
            if callable(runner):
                call = lambda: runner(output_names, inputs, stream=stream)
            elif stream is None and callable(getattr(fast, "run_torch", None)):
                call = lambda: fast.run_torch(output_names, inputs)
            else:
                raise RuntimeError("TensorRT CUDA path is unavailable")
            try:
                return call()
            except ValueError:
                raise
            except Exception as exc:
                self._fallback(fast, exc, "CUDA run")
                raise

    def run_with_iobinding(self, binding, run_options=None):
        fast = self.fast
        if fast is not None and self.supports_concurrent_runs:
            try:
                return fast.run_with_iobinding(binding, run_options)
            except ValueError:
                raise
            except Exception as exc:
                with self.lock:
                    plain = self._fallback(fast, exc, "bound run")
                    return self._run_plain_bound(plain, binding, run_options)
        with self.lock:
            if self.fast is not None:
                try:
                    return self.fast.run_with_iobinding(binding, run_options)
                except ValueError:
                    raise
                except Exception as exc:
                    plain = self._fallback(self.fast, exc, "bound run")
            else:
                plain = self.plain or self._fallback(None, "", "bound run")
            return self._run_plain_bound(plain, binding, run_options)

    @staticmethod
    def _run_plain_bound(plain, binding, run_options):
        if hasattr(binding, "inputs") and hasattr(binding, "outputs"):
            binding.outputs = plain.run(binding.output_names or None, binding.inputs)
            return None
        return plain.run_with_iobinding(binding, run_options)

    def close(self):
        with self.lock:
            fast, self.fast = self.fast, None
            self.supports_concurrent_runs = False
        if fast is not None and callable(getattr(fast, "close", None)):
            fast.close()

    def _active(self):
        with self.lock:
            if self.fast is None and self.plain is None:
                self.plain = self.make_plain()
            return self.fast if self.fast is not None else self.plain

    def get_inputs(self):
        return self._active().get_inputs()

    def get_outputs(self):
        return self._active().get_outputs()

    def __getattr__(self, name):
        return getattr(self._active(), name)
