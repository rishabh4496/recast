"""The optional faster engine (TensorRT RTX) for ONNX models. Off unless the settings ask for it.

Any problem (not installed, not loading, failing while it runs) falls back to the
CUDA session that Recast always used, so a swap keeps working.
"""
import os
import sys
import threading

import roop.globals

# What the engine did with the faster engine at start: "off", "on", or why it stayed on CUDA.
note = "off"


def session(model_path, providers, make_plain, folder):
    """The session for one model: a faster one when it is ready, else make_plain()."""
    global note
    if not roop.globals.tensorrt_wanted:
        return make_plain()
    if not any(_name(p) == "CUDAExecutionProvider" for p in providers):
        return make_plain()
    package_dir = os.environ.get("RECAST_TRT_PACKAGE_DIR", folder)
    runtime_module = os.environ.get("RECAST_TRT_RUNTIME_MODULE", "tensorrt_rtx")
    if not os.path.isfile(os.path.join(package_dir, ".recast-setup-tensorrt.json")):
        note = "not installed"
        return make_plain()
    saved = list(sys.path)
    try:
        from roop.trt import TensorRTSession  # Luna's native session; imported only here
        precision = ("FP32" if os.path.basename(model_path).lower().startswith("inswapper_128")
                     else getattr(roop.globals, "tensorrt_precision", "MIXED"))
        fast = TensorRTSession(model_path, precision=precision, package_dir=package_dir,
                               cache_dir=os.path.join(package_dir, "cache"), runtime_module=runtime_module,
                               input_shapes=_input_shapes(model_path))
    except Exception as exc:
        note = f"could not start: {exc}"
        print(f"[faster] {os.path.basename(model_path)} stays on CUDA: {exc!r}")
        return make_plain()
    finally:
        sys.path[:] = saved  # trt.py puts the folder first on sys.path; its packages must not shadow the app's
    note = "on"
    return _Fallback(fast, make_plain)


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
    if name.startswith("gpen-bfr-256"):
        return {"face": _profile((1, 64, 64, 3), (1, 256, 256, 3), (1, 256, 256, 3))}
    if name.startswith("gpen-bfr-1024"):
        return {"face": _profile((1, 64, 64, 3), (1, 256, 256, 3), (1, 1024, 1024, 3))}
    if name.startswith("gpen-bfr-512"):
        return {"face": _profile((1, 64, 64, 3), (1, 512, 512, 3), (1, 512, 512, 3))}
    if name.startswith(("hyperswap_1a_256", "alphaface_256")):
        return {
            "target": _profile((1, 3, 256, 256), (1, 3, 256, 256), (16, 3, 256, 256)),
            "source": _profile((1, 512), (1, 512), (16, 512)),
        }
    if name.startswith("gfpganv1.4"):
        return {"input": _profile((1, 3, 512, 512), (1, 3, 512, 512), (1, 3, 512, 512))}
    if name.startswith("codeformerv0.1"):
        return {
            "input": _profile((1, 3, 512, 512), (1, 3, 512, 512), (1, 3, 512, 512)),
            "weight": _profile((1,), (1,), (1,)),
        }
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
        self.lock = threading.RLock()

    def run(self, output_names, input_feed):
        global note
        with self.lock:
            if self.fast is not None:
                try:
                    return self.fast.run(output_names, input_feed)
                except Exception as exc:
                    note = f"stopped: {exc}"
                    print(f"[faster] run failed, using CUDA from now on: {exc!r}")
                    self.fast = None
            if self.plain is None:
                self.plain = self.make_plain()
            return self.plain.run(output_names, input_feed)

    def run_with_iobinding(self, binding, run_options=None):
        global note
        with self.lock:
            if self.fast is not None:
                try:
                    return self.fast.run_with_iobinding(binding, run_options)
                except Exception as exc:
                    note = f"stopped: {exc}"
                    print(f"[faster] bound run failed, using CUDA from now on: {exc!r}")
                    self.fast = None
            if self.plain is None:
                self.plain = self.make_plain()
            if hasattr(binding, "inputs") and hasattr(binding, "outputs"):
                binding.outputs = self.plain.run(binding.output_names or None, binding.inputs)
                return None
            return self.plain.run_with_iobinding(binding, run_options)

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
