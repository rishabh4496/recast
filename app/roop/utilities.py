import mimetypes
import math
import os
import platform
import shutil
import ssl
import threading
import time

for _thread_env in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ.setdefault(_thread_env, '1')
os.environ.setdefault('KMP_BLOCKTIME', '0')
os.environ.setdefault('OMP_WAIT_POLICY', 'PASSIVE')

import torch
import cv2

from typing import List, Any
from scipy.spatial import distance
from datetime import datetime
from roop.downloads import (DownloadStopped, _active_downloads, _active_downloads_lock, _download_file,
                            _download_locks, _download_locks_guard, active_downloads, conditional_download,
                            download_listeners)

import roop.template_parser as template_parser
from roop.image import open_image

import roop.globals

# monkey patch ssl for mac
if platform.system().lower() == "darwin":
    ssl._create_default_https_context = ssl._create_unverified_context


def configure_cpu_threads() -> None:
    """Bound library worker pools so pipeline workers do not oversubscribe CPUs."""
    try:
        cv2.setNumThreads(1)
    except Exception:
        pass
    try:
        cv2.ocl.setUseOpenCL(False)
    except Exception:
        pass
    try:
        torch.set_num_threads(1)
    except RuntimeError:
        pass  # PyTorch has already started parallel work.
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass  # PyTorch only allows this before its first parallel operation.


def disable_windows_eco_qos() -> None:
    """Opt this process out of Windows execution-speed throttling when available."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        from ctypes import wintypes

        class PowerThrottlingState(ctypes.Structure):
            _fields_ = [
                ('Version', ctypes.c_ulong),
                ('ControlMask', ctypes.c_ulong),
                ('StateMask', ctypes.c_ulong),
            ]

        state = PowerThrottlingState(1, 0x1, 0)
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        get_current_process = kernel32.GetCurrentProcess
        get_current_process.argtypes = []
        get_current_process.restype = wintypes.HANDLE
        set_process_information = kernel32.SetProcessInformation
        set_process_information.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        set_process_information.restype = wintypes.BOOL
        set_process_information(get_current_process(), 4, ctypes.byref(state), ctypes.sizeof(state))
    except Exception:
        pass  # Older Windows releases and nonstandard runtimes may lack the API.


# https://github.com/facefusion/facefusion/blob/master/facefusion
def detect_fps(target_path: str) -> float:
    # Animated WebP: OpenCV returns 0 FPS — derive from PIL frame durations instead
    suffix = target_path.lower() if target_path else ""
    if suffix.endswith(('.webp', '.gif')):
        try:
            fmt = "WEBP" if suffix.endswith('.webp') else "GIF"
            with open_image(target_path, formats=(fmt,)) as img:
                n = getattr(img, 'n_frames', 1)
                if n > 1:
                    durations = []
                    for i in range(n):
                        img.seek(i)
                        img.load()  # the duration is only known after this
                        d = img.info.get('duration', None)
                        durations.append(d)
                    print(f"[detect_fps] {fmt} '{os.path.basename(target_path)}': "
                          f"{n} frames, raw durations (ms) = {durations}")
                    # Treat None or 0 as 100 ms (browsers use ~100 ms as the
                    # effective minimum for animated WebP, similar to GIF).
                    cleaned = [(d if d and d > 0 else 100) for d in durations]
                    avg_ms = sum(cleaned) / len(cleaned)
                    fps = round(1000.0 / avg_ms, 2)
                    print(f"[detect_fps] avg_ms={avg_ms:.1f}, fps={fps}")
                    return fps
        except Exception as exc:
            print(f"[detect_fps] animation duration read failed: {exc}")
        return 10.0  # safe fallback: 100 ms per frame
    fps = 24.0
    cap = cv2.VideoCapture(target_path)
    if cap.isOpened():
        detected = cap.get(cv2.CAP_PROP_FPS)
        if math.isfinite(detected) and detected > 0:
            fps = detected
    cap.release()
    return fps


def detect_dimensions(target_path: str):
    """Returns (width, height) for images and videos. Returns (0, 0) on failure."""
    if is_image(target_path):
        import numpy as np
        try:
            img = cv2.imdecode(np.fromfile(target_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            img = None
        if img is not None:
            return img.shape[1], img.shape[0]
        return 0, 0
    # Animated WebP: OpenCV VideoCapture returns 0x0 — use PIL instead
    if target_path and target_path.lower().endswith('.webp') and is_animated_webp(target_path):
        try:
            with open_image(target_path, formats=("WEBP",)) as img:
                return img.width, img.height
        except Exception:
            return 0, 0
    cap = cv2.VideoCapture(target_path)
    if cap.isOpened():
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        return w, h
    cap.release()
    return 0, 0


def get_destfilename_from_path(
    srcfilepath: str, destfilepath: str, extension: str
) -> str:
    fn, ext = os.path.splitext(os.path.basename(srcfilepath))
    if "." in extension:
        return os.path.join(destfilepath, f"{fn}{extension}")
    return os.path.join(destfilepath, f"{fn}{extension}{ext}")


def replace_template(file_path: str, index: int = 0) -> str:
    fn, ext = os.path.splitext(os.path.basename(file_path))

    # Remove the "__temp" placeholder that was used as a temporary filename
    fn = fn.replace("__temp", "")

    template = roop.globals.CFG.output_template
    replaced_filename = template_parser.parse(
        template, {"index": str(index), "file": fn, "timestamp": datetime.now().strftime('%Y%m%d%H%M%S')}
    )

    return os.path.join(roop.globals.output_path, f"{replaced_filename}{ext}")


def has_image_extension(image_path: str) -> bool:
    return image_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"))


def has_extension(filepath: str, extensions: List[str]) -> bool:
    return filepath.lower().endswith(tuple(extensions))


def is_animated_webp(image_path: str) -> bool:
    """Return True if the file is an animated (multi-frame) WebP."""
    if not image_path or not image_path.lower().endswith(".webp"):
        return False
    try:
        with open_image(image_path, formats=("WEBP",)) as img:
            return getattr(img, "n_frames", 1) > 1
    except Exception:
        return False


def is_animated_gif(image_path: str) -> bool:
    """Return True if the file is an animated (multi-frame) GIF."""
    if not image_path or not image_path.lower().endswith(".gif"):
        return False
    try:
        with open_image(image_path, formats=("GIF",)) as img:
            return getattr(img, "n_frames", 1) > 1
    except Exception:
        return False


def is_image(image_path: str) -> bool:
    if image_path and os.path.isfile(image_path):
        if image_path.lower().endswith(".webp"):
            # Animated webp is not a static image
            return not is_animated_webp(image_path)
        if image_path.lower().endswith(".gif"):
            # Animated gif is not a static image
            return not is_animated_gif(image_path)
        mimetype, _ = mimetypes.guess_type(image_path)
        return bool(mimetype and mimetype.startswith("image/"))
    return False


def is_video(video_path: str) -> bool:
    if video_path and os.path.isfile(video_path):
        mimetype, _ = mimetypes.guess_type(video_path)
        return bool(mimetype and mimetype.startswith("video/"))
    return False


_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROOT_DIR = os.path.dirname(_APP_DIR)


def models_dir() -> str:
    """The model folder, relocated by the standalone launcher when configured."""
    return os.path.abspath(os.environ.get("RECAST_MODELS_DIR") or os.path.join(_APP_DIR, "models"))


def trt_package_dir() -> str:
    """The TensorRT RTX package folder, relocated by standalone installs."""
    return os.path.abspath(os.environ.get("RECAST_TRT_PACKAGE_DIR") or
                           os.path.join(_APP_DIR, "optional", "tensorrt-rtx"))


def _executable_names(name: str):
    name = os.path.basename(name)
    if os.name == "nt" and not name.lower().endswith(".exe"):
        return (name + ".exe", name)
    return (name,)


def ffmpeg_executable(name: str = "ffmpeg") -> str:
    """Find a bundled FFmpeg tool before consulting the system PATH."""
    candidates = _executable_names(name)
    folders = [os.environ.get("RECAST_FFMPEG_DIR"), os.path.join(_ROOT_DIR, "bin")]
    for folder in folders:
        if not folder:
            continue
        for candidate in candidates:
            path = os.path.abspath(os.path.join(folder, candidate))
            if os.path.isfile(path):
                return path
    return shutil.which(name) or name


def ensure_bundled_ffmpeg_on_path():
    """Make bundled FFmpeg discoverable by code that invokes its bare command name."""
    folder = os.environ.get("RECAST_FFMPEG_DIR")
    if not folder:
        bundled = os.path.join(_ROOT_DIR, "bin")
        if not any(os.path.isfile(os.path.join(bundled, name))
                   for name in ("ffmpeg", "ffmpeg.exe")):
            return None
        folder = bundled
    folder = os.path.abspath(folder)
    path = os.environ.get("PATH", "")
    parts = path.split(os.pathsep) if path else []
    normalized = os.path.normcase(os.path.normpath(folder))
    if not any(os.path.normcase(os.path.normpath(part)) == normalized for part in parts if part):
        os.environ["PATH"] = folder + (os.pathsep + path if path else "")
    return folder


def resolve_relative_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    if normalized == "../models" or normalized.startswith("../models/"):
        remainder = normalized[len("../models"):].lstrip("/")
        return os.path.abspath(os.path.join(models_dir(), remainder))
    package = "../optional/tensorrt-rtx"
    if normalized == package or normalized.startswith(package + "/"):
        remainder = normalized[len(package):].lstrip("/")
        return os.path.abspath(os.path.join(trt_package_dir(), remainder))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), path))


class LockedSession:
    """An onnxruntime session that runs one request at a time.

    Workers share the models. Taking turns per model lets different models and
    all processor work overlap, and keeps the graphics memory for a model's
    intermediate results needed only once, however many workers there are.
    """

    def __init__(self, session):
        self._session = session
        self._lock = threading.Lock()

    def __getattr__(self, name):
        return getattr(self._session, name)

    def run(self, *args, **kwargs):
        with self._lock:
            return self._session.run(*args, **kwargs)

    def run_with_iobinding(self, *args, **kwargs):
        with self._lock:
            return self._session.run_with_iobinding(*args, **kwargs)


def _max_batch_for(session, arrays):
    """Best-effort upper batch bound from static input shapes and TRT profiles."""
    limit = None
    try:
        inputs = session.get_inputs()
    except Exception:
        inputs = ()
    for info in inputs or ():
        name = getattr(info, 'name', None)
        if name not in arrays or not arrays[name].ndim:
            continue
        shape = getattr(info, 'shape', None)
        if shape and isinstance(shape[0], int) and shape[0] > 0:
            limit = shape[0] if limit is None else min(limit, shape[0])
    target = getattr(session, 'fast', None) or session
    profiles = getattr(target, '_input_profiles', None)
    if not isinstance(profiles, dict):
        profiles = getattr(target, '_profiles', None)
    if isinstance(profiles, dict):
        for name, profile in profiles.items():
            if name not in arrays or not arrays[name].ndim:
                continue
            hi = (profile or {}).get('max')
            if hi and isinstance(hi[0], int) and hi[0] > 0:
                limit = hi[0] if limit is None else min(limit, hi[0])
    return limit


def _slice_feed(arrays, batch, start, end):
    chunk = {}
    for name, value in arrays.items():
        if value.ndim and value.shape[0] == batch:
            chunk[name] = value[start:end]
        else:
            chunk[name] = value
    return chunk


def run_batch(session, output_names, input_feed):
    """Run a batch, chunking to the session's supported batch limit and retrying batch 1 on failure."""
    import numpy as np

    arrays = {name: np.asarray(value) for name, value in input_feed.items()}
    batch = next((value.shape[0] for value in arrays.values() if value.ndim), 1)
    max_batch = _max_batch_for(session, arrays) if batch > 1 else None
    if max_batch is not None and batch > max_batch:
        outputs = [
            session.run(output_names, _slice_feed(arrays, batch, start, min(start + max_batch, batch)))
            for start in range(0, batch, max_batch)
        ]
        return [np.concatenate([part[index] for part in outputs], axis=0)
                for index in range(len(outputs[0]))]
    try:
        return session.run(output_names, input_feed)
    except Exception:
        if batch <= 1:
            raise
        outputs = [session.run(output_names, _slice_feed(arrays, batch, index, index + 1))
                   for index in range(batch)]
        return [np.concatenate([part[index] for part in outputs], axis=0)
                for index in range(len(outputs[0]))]


def create_inference_session(model_path: str, sess_options, providers) -> Any:
    """The faster engine (TensorRT RTX) when it is on and ready for this model; otherwise the session as before."""
    from roop import faster
    if getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False):
        providers = ['CPUExecutionProvider']
    providers = _configure_cuda_provider_options(providers)
    sess_options = onnx_session_options(sess_options, providers)
    folder = resolve_relative_path('../optional/tensorrt-rtx')
    return faster.session(model_path, providers, lambda: _plain_session(model_path, sess_options, providers), folder)


def _provider_name(provider) -> str:
    return provider[0] if isinstance(provider, tuple) else provider


def _configure_cuda_provider_options(providers):
    """Add the bounded CUDA arena strategy while retaining caller options."""
    if providers is None:
        return providers
    configured = []
    for provider in providers:
        if _provider_name(provider) != 'CUDAExecutionProvider':
            configured.append(provider)
            continue
        options = dict(provider[1]) if isinstance(provider, tuple) and len(provider) > 1 and provider[1] else {}
        options.setdefault('arena_extend_strategy', 'kSameAsRequested')
        configured.append(('CUDAExecutionProvider', options))
    return configured


def onnx_session_options(sess_options=None, providers=None):
    """Set conservative ORT CPU scheduling for GPU-backed sessions."""
    names = {_provider_name(provider) for provider in (providers or ())}
    if not names.intersection({
            'CUDAExecutionProvider', 'TensorrtExecutionProvider',
            'ROCMExecutionProvider', 'DmlExecutionProvider', 'CoreMLExecutionProvider'}):
        return sess_options

    import onnxruntime

    options = sess_options if sess_options is not None else onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    return options


def _plain_session(model_path: str, sess_options, providers) -> Any:
    """Thin wrapper around onnxruntime.InferenceSession that logs when the
    TensorRT execution provider is compiling a fresh engine for a model.
    First use per model/resolution can take several minutes (see README.md
    TensorRT notes); after that, engines are cached in app/models/trt_cache/
    and load in a couple seconds. Without this, that wait looks identical to
    a hang in the terminal.
    """
    import time
    import onnxruntime

    provider_names = [p[0] if isinstance(p, tuple) else p for p in providers]
    using_trt = 'TensorrtExecutionProvider' in provider_names
    model_name = os.path.basename(model_path)

    if using_trt:
        print(f"[TensorRT] Preparing '{model_name}' — if no cached engine exists yet, this can take "
              f"several minutes to compile. Cached afterward in app/models/trt_cache/, please wait...")

    start = time.time()
    session = onnxruntime.InferenceSession(model_path, sess_options, providers=providers)
    elapsed = time.time() - start

    if using_trt:
        if elapsed > 10:
            print(f"[TensorRT] '{model_name}' engine compiled in {elapsed:.0f}s — cached for future runs.")
        else:
            print(f"[TensorRT] '{model_name}' loaded from cached engine ({elapsed:.1f}s).")

    return LockedSession(session)


def get_device() -> str:
    import onnxruntime as ort
    available_providers = ort.get_available_providers()
    print("Available ONNX providers in get_device:", available_providers)  # Debug print

    if getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False):
        return 'cpu'

    if len(roop.globals.execution_providers) < 1:
        if 'CUDAExecutionProvider' in available_providers:
            roop.globals.execution_providers = ['CUDAExecutionProvider']
            print("Forcing CUDAExecutionProvider!")  # Debug
        else:
            roop.globals.execution_providers = ["CPUExecutionProvider"]
            print("No GPU providers available—defaulting to CPU.")  # Debug

    prov = roop.globals.execution_providers[0]
    if "CoreMLExecutionProvider" in prov:
        return "mps"
    if "CUDAExecutionProvider" in prov or "ROCMExecutionProvider" in prov or "TensorrtExecutionProvider" in prov:
        print("Using GPU (cuda/rocm/tensorrt) for acceleration!")  # Debug
        return "cuda"
    if "OpenVINOExecutionProvider" in prov:
        return "mkl"
    print("Falling back to CPU.")  # Debug
    return "cpu"


def str_to_class(module_name, class_name) -> Any:
    from importlib import import_module

    class_ = None
    try:
        module_ = import_module(module_name)
        try:
            class_ = getattr(module_, class_name)()
        except AttributeError:
            print(f"Class {class_name} does not exist")
    except ImportError:
        print(f"Module {module_name} does not exist")
    return class_

        # import webbrowser
        # webbrowser.open(url)


def compute_cosine_distance(emb1, emb2) -> float:
    return distance.cosine(emb1, emb2)

def has_cuda_device():
    return torch.cuda is not None and torch.cuda.is_available()


def print_cuda_info():
    try:
        print(f'Number of CUDA devices: {torch.cuda.device_count()} Currently used Id: {torch.cuda.current_device()} Device Name: {torch.cuda.get_device_name(torch.cuda.current_device())}')
    except:
       print('No CUDA device found!')

print_cuda_info()
