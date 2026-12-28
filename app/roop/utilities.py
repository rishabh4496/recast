import mimetypes
import os
import platform
import ssl
import threading
import urllib.request
import torch
import cv2

from typing import List, Any
from tqdm import tqdm
from scipy.spatial import distance
from datetime import datetime

import roop.template_parser as template_parser

import roop.globals

# monkey patch ssl for mac
if platform.system().lower() == "darwin":
    ssl._create_default_https_context = ssl._create_unverified_context


# https://github.com/facefusion/facefusion/blob/master/facefusion
def detect_fps(target_path: str) -> float:
    # Animated WebP: OpenCV returns 0 FPS — derive from PIL frame durations instead
    if target_path and target_path.lower().endswith('.webp'):
        try:
            from PIL import Image
            with Image.open(target_path) as img:
                n = getattr(img, 'n_frames', 1)
                if n > 1:
                    durations = []
                    for i in range(n):
                        img.seek(i)
                        img.load()  # the duration is only known after this
                        d = img.info.get('duration', None)
                        durations.append(d)
                    print(f"[detect_fps] WebP '{os.path.basename(target_path)}': "
                          f"{n} frames, raw durations (ms) = {durations}")
                    # Treat None or 0 as 100 ms (browsers use ~100 ms as the
                    # effective minimum for animated WebP, similar to GIF).
                    cleaned = [(d if d and d > 0 else 100) for d in durations]
                    avg_ms = sum(cleaned) / len(cleaned)
                    fps = round(1000.0 / avg_ms, 2)
                    print(f"[detect_fps] avg_ms={avg_ms:.1f}, fps={fps}")
                    return fps
        except Exception as exc:
            print(f"[detect_fps] WebP duration read failed: {exc}")
        return 10.0  # safe fallback: 100 ms per frame
    fps = 24.0
    cap = cv2.VideoCapture(target_path)
    if cap.isOpened():
        fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    return fps


def detect_dimensions(target_path: str):
    """Returns (width, height) for images and videos. Returns (0, 0) on failure."""
    if is_image(target_path):
        img = cv2.imread(target_path)
        if img is not None:
            return img.shape[1], img.shape[0]
        return 0, 0
    # Animated WebP: OpenCV VideoCapture returns 0x0 — use PIL instead
    if target_path and target_path.lower().endswith('.webp') and is_animated_webp(target_path):
        try:
            from PIL import Image
            with Image.open(target_path) as img:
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
    return image_path.lower().endswith(("png", "jpg", "jpeg", "webp"))


def has_extension(filepath: str, extensions: List[str]) -> bool:
    return filepath.lower().endswith(tuple(extensions))


def is_animated_webp(image_path: str) -> bool:
    """Return True if the file is an animated (multi-frame) WebP."""
    if not image_path or not image_path.lower().endswith(".webp"):
        return False
    try:
        from PIL import Image
        with Image.open(image_path) as img:
            return getattr(img, "n_frames", 1) > 1
    except Exception:
        return False


def is_animated_gif(image_path: str) -> bool:
    """Return True if the file is an animated (multi-frame) GIF."""
    if not image_path or not image_path.lower().endswith(".gif"):
        return False
    try:
        from PIL import Image
        with Image.open(image_path) as img:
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


def conditional_download(download_directory_path: str, urls: List[str], names: List[str] = None) -> None:
    """Fetch what is missing. `names` are the file names to use instead of the ones in the links."""
    os.makedirs(download_directory_path, exist_ok=True)
    for i, url in enumerate(urls):
        download_file_path = os.path.join(download_directory_path, names[i] if names else os.path.basename(url))
        if not os.path.exists(download_file_path):
            _download_file(url, download_file_path)


def _download_file(url: str, destination: str) -> None:
    """Download to a .part file and rename it only once it is complete, so an
    interrupted download is never mistaken for a finished one."""
    part_path = f"{destination}.part"
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(part_path, "wb") as part:
            total = int(response.headers.get("Content-Length") or 0)
            received = 0
            with tqdm(
                total=total or None,
                desc=f"Downloading {os.path.basename(destination)}",
                unit="B",
                unit_scale=True,
                unit_divisor=1024,
            ) as progress:
                while chunk := response.read(1024 * 1024):
                    part.write(chunk)
                    received += len(chunk)
                    progress.update(len(chunk))
        if total and received != total:
            raise IOError(f"Incomplete download of {url}: got {received} of {total} bytes")
        os.replace(part_path, destination)
    except BaseException:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise


def resolve_relative_path(path: str) -> str:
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


def create_inference_session(model_path: str, sess_options, providers) -> Any:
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