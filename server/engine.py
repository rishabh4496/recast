"""The only module that talks to the swap engine in app/roop.

The engine keeps its settings and models in module globals, so everything here
runs one at a time behind `Engine.lock`.
"""
import io
import lzma
import logging
import mimetypes
import os

for _thread_env in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ.setdefault(_thread_env, '1')
os.environ.setdefault('KMP_BLOCKTIME', '0')
os.environ.setdefault('OMP_WAIT_POLICY', 'PASSIVE')

import shutil
import sys
import threading
import time
import uuid
import zipfile
import zlib
from collections import deque
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .options import ENHANCERS, MASKS, MODES, NO_FACE, SWAPPERS, SwapOptions

APP_DIR = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP_DIR))
os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")  # no update check on every start
mimetypes.add_type("video/x-matroska", ".mkv")  # keep Matroska uploads consistent across Python releases
mimetypes.add_type("video/webm", ".webm")

FACE_MODELS = ["landmark_3d_68", "landmark_2d_106", "detection", "recognition"]
MAX_FACESET_IMAGES = 200
# What a draft leaves out. It shows whether the right faces are found and swapped, not how fine the result gets.
DRAFT = {"enhancer": "none", "resolution": 128, "swap_steps": 1, "video_format": "mp4", "video_codec": "h264_nvenc", "video_quality": 28}
MAX_FACESET_IMAGE_BYTES = 50 * 1024 * 1024
MAX_FACESET_PIXELS = 100_000_000         # all decoded BGR pictures together, about 300 MB


class EngineError(Exception):
    """A problem the user can understand and act on."""


class EngineBusy(EngineError):
    """The engine is working on something else."""


def encodes_on_gpu(path):
    """NVENC refuses pictures that are smaller than about 145 pixels on a side."""
    from roop.ProcessMgr import draft_size
    video = cv2.VideoCapture(str(path))
    try:
        return min(draft_size(max(1, int(video.get(cv2.CAP_PROP_FRAME_WIDTH))), max(1, int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))))) >= 160
    finally:
        video.release()


def encoder_for(codec, paths):
    """NVIDIA's encoder if it can write every one of these videos, else the processor's."""
    from roop.ffmpeg_writer import usable
    for path in paths:
        video = cv2.VideoCapture(str(path))
        try:
            size = (int(video.get(cv2.CAP_PROP_FRAME_WIDTH)), int(video.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        finally:
            video.release()
        if min(size) > 0:       # not a video otherwise
            codec = usable(codec, size)
    return codec


def read_image(data: bytes):
    if not data:
        return None
    from roop.image import ImageTooLargeError, open_image

    try:
        with open_image(io.BytesIO(data)) as picture:
            picture.verify()
    except ImageTooLargeError:
        raise EngineError("This picture is too large") from None
    except Image.DecompressionBombError:
        raise EngineError("This picture is too large") from None
    except (OSError, SyntaxError, ValueError):
        return None
    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None


def _within_limit(files):
    """The pictures, as long as they fit in memory. A small file can hold a very large picture."""
    from roop.image import ImageTooLargeError, open_image

    pixels = 0
    for data in files:
        try:
            with open_image(io.BytesIO(data)) as picture:
                pixels += picture.width * picture.height
        except ImageTooLargeError:
            pixels = MAX_FACESET_PIXELS + 1
        except Image.DecompressionBombError:
            pixels = MAX_FACESET_PIXELS + 1
        except (OSError, SyntaxError, ValueError):
            continue        # face sets may contain notes or stray files alongside pictures
        if pixels > MAX_FACESET_PIXELS:
            raise EngineError("The pictures in this face set are too large")
        yield read_image(data)


def crop_face(frame, face, padding=0.35):
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = face.bbox[:4]
    pad = max(x2 - x1, y2 - y1) * padding
    return frame[max(0, int(y1 - pad)):min(h, int(y2 + pad)), max(0, int(x1 - pad)):min(w, int(x2 + pad))]


class _TurnTicket:
    def __init__(self, kind, client_key=None, on_change=None):
        self.kind = kind              # "preview" or "batch"
        self.client_key = client_key  # (scope_id, client_id) or None
        self.state = "queued"         # queued | granted | cancelled | done
        self.reason = None            # abandoned | superseded | timeout | None
        self.cancelled = threading.Event()
        self.granted = threading.Event()
        self._on_change = on_change

    def _notify(self):
        callback = self._on_change
        if callback is not None:
            try:
                callback()
            except Exception:
                pass


class _BatchCancelled(Exception):
    pass


class Engine:
    def __init__(self):
        self.lock = threading.Lock()
        self._naming = threading.Lock()
        self._sched = threading.Condition()
        self._turn_active = False
        self._preview_queue = deque()
        self._batch_queue = deque()
        self._queued_preview = {}
        self._active_preview = {}
        self._turn_held = threading.local()
        self.state = "starting"  # starting, ready or error
        self.message = "Starting"
        self.provider = None
        self.threads, self.keep_models = 3, True
        self.engine_choice, self.precision, self.faster = "cuda", "mixed", "off"  # the settings choice; what the faster engine did at start
        self.runtime_settings = None  # snapshot of settings used to initialize this engine
        self._cancel = threading.Event()
        self._metrics_live, self._metrics_done = False, {}     # the timings of the batch that runs, or ran last
        self.on_status = None

    def _status(self, text):
        """Publish the current preparation operation to the server and terminal."""
        self.message = str(text or "")
        callback = getattr(self, "on_status", None)
        if callback:
            try:
                callback(self.message)
            except Exception:
                logging.getLogger(__name__).debug("A preparation status callback failed", exc_info=True)

    def _download_status(self, path, received, total, state):
        if state == "running":
            self._status(f"Downloading model weights: {os.path.basename(str(path))}")

    def pipeline_metrics(self):
        """Where the time of the running batch went so far, or of the last one. Read about once a second."""
        if not self._metrics_live:
            return self._metrics_done
        metrics = getattr(getattr(self.core, "process_mgr", None), "pipeline_metrics", None)
        return metrics() if callable(metrics) else {}

    def forget_metrics(self):
        """A new job starts: the timings of the one before are not its own."""
        self._metrics_done = {}

    # ── start ────────────────────────────────────────────────────────────────
    def start(self):
        self._cancel.clear()
        try:
            # Establish process-wide library caps before core initializes ORT models.
            try:
                import roop.utilities as _util
            except ImportError:
                _util = None
            if _util is not None:
                getattr(_util, "configure_cpu_threads", lambda: None)()
                getattr(_util, "disable_windows_eco_qos", lambda: None)()
            with self.lock:
                self.runtime_settings = {
                    "engine_choice": self.engine_choice,
                    "precision": self.precision,
                    "threads": self.threads,
                    "keep_models": self.keep_models,
                }
                self._start()
            self.state, self.message = "ready", "Ready"
        except Exception:
            logging.getLogger(__name__).exception("The engine could not start")
            self.state, self.message = "error", "The engine could not start. Try again."
            raise

    def _start(self):
        runtime = self.runtime_settings or {
            "engine_choice": self.engine_choice, "precision": self.precision,
            "threads": self.threads, "keep_models": self.keep_models,
        }
        self._status("Loading the face processing engine")
        import roop.core as core
        import roop.face_util as face_util
        import roop.globals as g
        import roop.utilities as util
        import roop.downloads as downloads
        from settings import Settings

        self.core, self.faces, self.g, self.util = core, face_util, g, util
        if not shutil.which("ffmpeg"):
            raise EngineError("ffmpeg is not installed")
        g.CFG = Settings(str(APP_DIR / "no-config-file"))  # defaults; the server sends its own options
        g.CFG.output_template = "{file}"
        g.log_level = "error"
        g.max_memory = None
        g.tensorrt_wanted = runtime["engine_choice"] == "tensorrt"
        g.tensorrt_precision = runtime["precision"].upper()
        g.execution_providers = core.decode_execution_providers(["cuda" if util.has_cuda_device() else "cpu"])
        first = g.execution_providers[0]
        self.provider = (first[0] if isinstance(first, tuple) else first).replace("ExecutionProvider", "")
        g.g_desired_face_analysis = list(FACE_MODELS)
        if self._download_status not in downloads.download_listeners:
            downloads.download_listeners.append(self._download_status)
        # `pre_check` downloads the default model set. Its download listener
        # reports each filename and byte count to the terminal; this message
        # identifies the model family while those bars are moving.
        self._status("Checking and downloading face analysis, HyperSwap Zero, XSeg Zero and GPEN Zero weights")
        core.update_status = self._status
        if not core.pre_check():
            raise EngineError("the engine's own check failed")
        self._status("Initializing the InsightFace detector and analysis models")
        analyser = face_util.get_face_analyser()
        from roop import faster
        self._warm_up(analyser)
        self.faster = faster.note

    def _warm_up(self, analyser):
        """Run the default models once before the first job.

        ``create_app`` calls ``start`` from a worker thread, so this can take
        time without holding up the server or the UI. Keep the warmed processor
        set in roop's preview slot: the first batch can take it over instead of
        constructing a second copy of the models.
        """
        runtime = self.runtime_settings or {}
        if not runtime.get("keep_models", self.keep_models):
            return

        manager = None
        try:
            self._status("Warming the InsightFace analysis models")
            # The default path uses detection, recognition, HRFFA, and the
            # scanner. InsightFace also loads two landmark networks that this
            # path does not run, so don't allocate their TensorRT plans here.
            used_face_sessions = [
                (name, model.session) for name, model in analyser.models.items()
                if name in ("detection", "recognition")
            ]
            if analyser.landmarker is not None:
                used_face_sessions.append(("landmarker", analyser.landmarker))
            if analyser.scanner is not None:
                used_face_sessions.append(("scanner", analyser.scanner.session))
            for name, session in used_face_sessions:
                self._check_warm_up_cancelled()
                human = {"detection": "face detector", "recognition": "face recognition model",
                         "landmarker": "face landmark model", "scanner": "shot scanner"}.get(name, name)
                self._status(f"Warming {human} ({name})")
                # Detection runs at the full 640x640 size on the default path.
                # Use the max profile here so its first real frame doesn't need
                # a second TensorRT shape setup after the warm-up.
                self._warm_session(session, profile_name="max" if name == "detection" else "opt")

            from roop.ProcessOptions import ProcessOptions

            options = SwapOptions()
            self._apply(options, [], [])
            manager = self.core.ProcessMgr(None)
            manager.initialize([], [], ProcessOptions(
                self.core.get_processing_plugins(self._mask(options), SWAPPERS[options.swapper][0]),
                options.max_face_distance, options.enhancer_blend, MODES[options.mode], 0,
                options.mask_text, options.swap_steps, options.resolution,
                options.restore_mouth, use_3d_recon=options.match_pose,
                use_source_bank=options.source_bank,
                swap_model=SWAPPERS[options.swapper][0],
                inner_mouth_blend=options.inner_mouth_blend,
                expression_strength=options.expression_strength,
                expression_preset=self._expression(options),
                match_light=options.match_light,
            ), on_status=self._status)

            self._status("Warming the default swap models")
            warmed = set()
            for processor in manager.processors:
                role = {"swap": "swapper", "mask": "mask", "enhance": "enhancer"}.get(
                    getattr(processor, "type", ""))
                model = manager.pipeline_metrics().get("model_names", {}).get(role) if role else None
                model = model or getattr(processor, "processorname", None) or getattr(processor, "type", "processor")
                self._status(f"Compiling or warming {model}")
                for session in self._processor_sessions(processor):
                    if id(session) in warmed:
                        continue
                    self._check_warm_up_cancelled()
                    self._warm_session(session)
                    warmed.add(id(session))

            self._check_warm_up_cancelled()
            # Startup runs only once, before requests can use these globals.
            # Protect the same slot that live previews use so later handover
            # and release remain serialized with them.
            with self.core._preview_lock:
                self.core._preview_process_mgr = manager
            self._status("Default face swap models are ready")
        except BaseException:
            if manager is not None:
                try:
                    manager.release_resources()
                except Exception as cleanup_error:
                    print(f"[engine] Could not release the warm-up processor: {cleanup_error!r}")
            try:
                self.core.release_resources()
            except Exception as cleanup_error:
                print(f"[engine] Could not release warmed models: {cleanup_error!r}")
            raise

    def _check_warm_up_cancelled(self):
        if self._cancel.is_set():
            raise EngineError("Engine warm-up was cancelled")

    @staticmethod
    def _processor_sessions(processor):
        """Return the ONNX sessions owned directly by a processor."""
        found = []
        for value in vars(processor).values():
            if hasattr(value, "get_inputs") and hasattr(value, "run"):
                found.append(value)
            elif isinstance(value, dict):
                found.extend(item for item in value.values()
                             if hasattr(item, "get_inputs") and hasattr(item, "run"))
            elif isinstance(value, (list, tuple)):
                found.extend(item for item in value
                             if hasattr(item, "get_inputs") and hasattr(item, "run"))
        return found

    @staticmethod
    def _warm_session(session, profile_name="opt"):
        """Execute one zero-filled inference using each model's declared shape."""
        types = {
            "tensor(float)": np.float32,
            "tensor(float32)": np.float32,
            "tensor(float16)": np.float16,
            "tensor(double)": np.float64,
            "tensor(int8)": np.int8,
            "tensor(int64)": np.int64,
            "tensor(int32)": np.int32,
            "tensor(uint8)": np.uint8,
            "tensor(bool)": np.bool_,
        }
        native = session
        while True:
            if hasattr(native, "_session"):
                native = native._session
            elif getattr(native, "fast", None) is not None:
                native = native.fast
            else:
                break
        profiles = getattr(native, "_input_profiles", {})
        inputs = {}
        for arg in session.get_inputs():
            dtype = types.get(arg.type)
            if dtype is None:
                raise EngineError(f"Cannot warm model input {arg.name} with type {arg.type}")
            input_profile = profiles.get(arg.name)
            if input_profile:
                shape = input_profile[profile_name]
            else:
                shape = [dim if isinstance(dim, int) and dim > 0 else (1 if axis == 0 else 256)
                         for axis, dim in enumerate(arg.shape)]
            inputs[arg.name] = np.zeros(shape, dtype=dtype)
        if not inputs:
            raise EngineError("Cannot warm a model with no inputs")
        runs = max(1, len(getattr(native, "_pool_workers", ())))
        for _ in range(runs):
            session.run(None, inputs)
        if profile_name == "opt" and profiles:
            max_inputs = {}
            needs_max = False
            for arg in session.get_inputs():
                dtype = types[arg.type]
                spec = profiles.get(arg.name)
                shape = spec["max"] if spec else inputs[arg.name].shape
                if spec and spec["max"] != spec["opt"] and spec["max"][0] == 1:
                    needs_max = True
                max_inputs[arg.name] = np.zeros(shape, dtype=dtype)
            if needs_max:
                for _ in range(runs):
                    session.run(None, max_inputs)
        save_cache = getattr(native, "save_runtime_cache", None)
        if callable(save_cache):
            try:
                save_cache()
            except Exception:
                pass

    def require_ready(self):
        if self.state != "ready":
            raise EngineError(self.message)

    def _grant_next_locked(self):
        if self._turn_active:
            return None
        while self._preview_queue:
            ticket = self._preview_queue.popleft()
            if ticket.client_key is not None and self._queued_preview.get(ticket.client_key) is ticket:
                self._queued_preview.pop(ticket.client_key, None)
            if ticket.cancelled.is_set() or ticket.state != "queued":
                continue
            ticket.state = "granted"
            if ticket.client_key is not None:
                self._active_preview[ticket.client_key] = ticket
            self._turn_active = True
            ticket.granted.set()
            return ticket
        while self._batch_queue:
            ticket = self._batch_queue.popleft()
            if ticket.cancelled.is_set() or ticket.state != "queued":
                continue
            ticket.state = "granted"
            self._turn_active = True
            ticket.granted.set()
            return ticket
        return None

    def submit_preview(self, client_key=None, on_change=None):
        """Queue an interactive preview with priority over batch work.

        A newer preview from the same `client_key` immediately cancels that
        client's earlier queued preview (so it never runs) and marks any
        in-flight preview from the same client cancelled (so it skips later
        decode/encode/GPU steps). Requests from other clients or with
        `client_key=None` are left alone.
        """
        superseded = []
        with self._sched:
            if client_key is not None:
                prev_queued = self._queued_preview.pop(client_key, None)
                if prev_queued is not None and prev_queued.state == "queued":
                    prev_queued.state = "cancelled"
                    prev_queued.reason = "superseded"
                    prev_queued.cancelled.set()
                    try:
                        self._preview_queue.remove(prev_queued)
                    except ValueError:
                        pass
                    superseded.append(prev_queued)
                prev_active = self._active_preview.get(client_key)
                if prev_active is not None and not prev_active.cancelled.is_set():
                    prev_active.reason = "superseded"
                    prev_active.cancelled.set()
            ticket = _TurnTicket("preview", client_key=client_key, on_change=on_change)
            self._preview_queue.append(ticket)
            if client_key is not None:
                self._queued_preview[client_key] = ticket
            granted = self._grant_next_locked()
            self._sched.notify_all()
        for old in superseded:
            old._notify()
        if granted is not None:
            granted._notify()
        return ticket

    def _submit_batch(self):
        with self._sched:
            ticket = _TurnTicket("batch")
            self._batch_queue.append(ticket)
            granted = self._grant_next_locked()
            self._sched.notify_all()
        if granted is not None:
            granted._notify()
        return ticket

    def cancel_ticket(self, ticket, reason="abandoned"):
        """Cancel a ticket. Returns True if it was cancelled while still queued."""
        removed_from_queue = False
        with self._sched:
            if ticket.state == "done":
                return False
            if not ticket.cancelled.is_set():
                ticket.reason = reason
                ticket.cancelled.set()
            if ticket.state == "queued":
                ticket.state = "cancelled"
                if ticket.kind == "preview":
                    try:
                        self._preview_queue.remove(ticket)
                    except ValueError:
                        pass
                    if ticket.client_key is not None and self._queued_preview.get(ticket.client_key) is ticket:
                        self._queued_preview.pop(ticket.client_key, None)
                else:
                    try:
                        self._batch_queue.remove(ticket)
                    except ValueError:
                        pass
                removed_from_queue = True
                self._sched.notify_all()
        if removed_from_queue:
            ticket._notify()
        return removed_from_queue

    def release_ticket(self, ticket):
        """Idempotently drop a queued ticket or release a granted turn."""
        granted = None
        with self._sched:
            if ticket.state in ("done", "cancelled"):
                return
            if ticket.state == "queued":
                ticket.state = "cancelled"
                ticket.cancelled.set()
                if ticket.kind == "preview":
                    try:
                        self._preview_queue.remove(ticket)
                    except ValueError:
                        pass
                    if ticket.client_key is not None and self._queued_preview.get(ticket.client_key) is ticket:
                        self._queued_preview.pop(ticket.client_key, None)
                else:
                    try:
                        self._batch_queue.remove(ticket)
                    except ValueError:
                        pass
            elif ticket.state == "granted":
                ticket.state = "done"
                if ticket.kind == "preview" and ticket.client_key is not None and self._active_preview.get(ticket.client_key) is ticket:
                    self._active_preview.pop(ticket.client_key, None)
                self._turn_active = False
                granted = self._grant_next_locked()
            self._sched.notify_all()
        if granted is not None:
            granted._notify()

    @contextmanager
    def _turn(self, timeout=20):
        """Wait briefly for the engine with preview priority; a running job would take too long."""
        self.require_ready()
        ticket = self.submit_preview(None)
        try:
            deadline = time.monotonic() + timeout
            while not ticket.granted.wait(min(0.05, max(0.0, deadline - time.monotonic()))):
                if ticket.cancelled.is_set():
                    raise EngineBusy("Preview was cancelled.")
                if time.monotonic() >= deadline:
                    self.cancel_ticket(ticket, "timeout")
                    raise EngineBusy("Recast is busy swapping. Wait for the job to finish, or stop it.")
            if ticket.state != "granted" or ticket.cancelled.is_set():
                raise EngineBusy("Preview was cancelled.")
            remaining = max(0.01, deadline - time.monotonic())
            if not self.lock.acquire(timeout=remaining):
                raise EngineBusy("Recast is busy swapping. Wait for the job to finish, or stop it.")
            try:
                yield
            finally:
                self.lock.release()
        finally:
            self.release_ticket(ticket)

    @contextmanager
    def _batch_turn(self):
        """Acquire the engine after any queued previews have run."""
        ticket = self._submit_batch()
        try:
            while not ticket.granted.wait(0.05):
                if self._cancel.is_set():
                    self.cancel_ticket(ticket, "abandoned")
                    raise _BatchCancelled()
            if self._cancel.is_set():
                raise _BatchCancelled()
            with self.lock:
                if self._cancel.is_set():
                    raise _BatchCancelled()
                yield
        finally:
            self.release_ticket(ticket)

    # ── faces ────────────────────────────────────────────────────────────────
    def detect(self, frame):
        faces = self.faces.get_all_faces_any_orientation(frame)
        if faces is None:
            logging.getLogger(__name__).error("Face detection returned no result")
            raise EngineError("Face detection failed. Try again.")
        return faces

    def find_faces(self, frame):
        """[(face, thumbnail)] from left to right."""
        with self._turn():
            return [(face, crop_face(frame, face)) for face in self.detect(frame)]

    def people(self, faces, known):
        """Who is who: an id for each face. `known` is {id: embedding} of the
        people met before in the same file, and learns the new ones."""
        from roop.paint import Paint, match
        with self._naming:      # two requests at once would name the same person twice
            ids = list(known)
            found = match([Paint(known[key], []) for key in ids], [face.embedding for face in faces])
            result = []
            for index, face in enumerate(faces):
                key = ids[found[index]] if index in found else uuid.uuid4().hex
                known[key] = known.get(key, 0) + face.embedding / max(float(np.linalg.norm(face.embedding)), 1e-6)
                result.append(key)
        return result

    def square(self, face):
        """Picture pixels -> the upright square that gets swapped, 0 to 1: a, b, c, d, e, f."""
        from roop.ProcessMgr import ProcessMgr
        return [float(v) for v in ProcessMgr.crop_matrix(face, 1).ravel()]

    def _face_set(self, pairs):
        from roop.FaceSet import FaceSet
        face_set = FaceSet()
        for face, image in pairs:
            face_set.faces.append(face)
            face_set.ref_images.append(image)
        if len(pairs) > 1:
            from .quality import clearness
            face_set.AverageEmbeddings([clearness(image, face) for face, image in pairs])
        return face_set

    def sources_from_image(self, frame):
        """One source per face in the picture: [(face set, thumbnail)]."""
        return [(self._face_set([(face, crop_face(frame, face, 0.5))]), thumb)
                for face, thumb in self.find_faces(frame)]

    def main_face(self, frame):
        """The largest face in a picture, or None."""
        found = [face for face, _ in self.find_faces(frame)]
        return max(found, key=lambda face: (face.bbox[2] - face.bbox[0]) * (face.bbox[3] - face.bbox[1]), default=None)

    def read_faceset(self, file):
        """[(face, picture)] of a .fsz file, a zip of pictures of one person."""
        try:
            with zipfile.ZipFile(file) as archive:
                names = [i for i in archive.infolist() if i.filename.lower().endswith(".png")]
                if len(names) > MAX_FACESET_IMAGES or any(i.file_size > MAX_FACESET_IMAGE_BYTES for i in names):
                    raise EngineError("This faceset is too large")

                def read_picture(info):
                    try:
                        return archive.read(info)
                    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError,
                            EOFError, ValueError, lzma.LZMAError, zlib.error) as error:
                        raise EngineError("A picture in this faceset cannot be read") from error

                frames = _within_limit(read_picture(info) for info in names)
                return self._main_faces(frame for frame in frames if frame is not None)
        except EngineError:
            raise
        except zipfile.BadZipFile:
            raise EngineError("This is not a valid faceset file")

    def _main_faces(self, frames):
        found = ((self.main_face(frame), frame) for frame in frames)
        return [(face, frame) for face, frame in found if face is not None]

    def source_from_faceset(self, path):
        return self._one_source(self.read_faceset(path))

    def source_from_pictures(self, frames):
        return self._one_source(self._main_faces(frames))

    def _one_source(self, pairs):
        return [(self._face_set(pairs), crop_face(pairs[0][1], pairs[0][0]))] if pairs else []

    # ── swapping ─────────────────────────────────────────────────────────────
    def _apply(self, options: SwapOptions, face_sets, target_faces):
        g = self.g
        runtime = self.runtime_settings or {}
        g.execution_threads = runtime.get("threads", self.threads)
        g.keep_models = runtime.get("keep_models", self.keep_models)
        g.selected_enhancer = ENHANCERS[options.enhancer][0]
        g.distance_threshold = options.max_face_distance
        g.blend_ratio = options.enhancer_blend
        g.det_score_threshold = options.detection_threshold
        g.face_swap_mode = MODES[options.mode]
        g.no_face_action = NO_FACE.index(options.no_face)
        g.skip_faceless = options.skip_faceless
        g.splice_mode = options.splice_mode
        g.apple_safe = options.apple_safe
        g.on_stage = getattr(self, 'on_stage', None)
        g.autorotate_faces = options.auto_rotate
        g.subsample_size = options.resolution
        g.skip_audio = not options.keep_audio
        g.video_encoder = options.video_codec
        g.video_quality = options.video_quality
        g.CFG.output_image_format = options.image_format
        g.CFG.output_video_format = options.video_format
        g.on_status = self._status
        g.INPUT_FACESETS = list(face_sets)
        g.TARGET_FACES = list(target_faces)
        for face_set in face_sets:
            for face in face_set.faces:
                face.mask_offsets = options.mask_offsets()

    @staticmethod
    def _mask(options):
        return None if options.mask == "clip" and not options.mask_text.strip() else MASKS[options.mask][0]

    @staticmethod
    def _expression(options):
        return None if options.expression == "none" else options.expression

    def paint(self, embedding, keys):
        """What the user painted on one person. `keys` is [(first frame, [(kind, size, points)])]."""
        from roop.paint import Paint
        return Paint(embedding, keys)

    def _preview_unlocked(self, frame, options: SwapOptions, face_sets, target_faces, paints=(), number=0, stage_timings=None,
                          cancelled=None):
        from roop.ProcessOptions import ProcessOptions
        self._apply(options, face_sets, target_faces)
        try:
            return self.core.live_swap(frame, ProcessOptions(
                self.core.get_processing_plugins(self._mask(options), SWAPPERS[options.swapper][0]), options.max_face_distance,
                options.enhancer_blend, MODES[options.mode], 0, options.mask_text,
                options.swap_steps, options.resolution, options.restore_mouth,
                use_3d_recon=options.match_pose, use_source_bank=options.source_bank, swap_model=SWAPPERS[options.swapper][0],
                inner_mouth_blend=options.inner_mouth_blend,
                expression_strength=options.expression_strength, expression_preset=self._expression(options),
                match_light=options.match_light), paints, number, stage_timings, cancelled=cancelled)
        except RuntimeError as exc:
            if "Face detection failed" in str(exc):
                logging.getLogger(__name__).error("Face detection failed during preview: %s", exc)
                raise EngineError("Face detection failed. Try again.") from None
            raise

    def preview(self, frame, options: SwapOptions, face_sets, target_faces, paints=(), number=0, stage_timings=None,
                cancelled=None):
        if getattr(self._turn_held, "active", False):
            return self._preview_unlocked(frame, options, face_sets, target_faces, paints, number, stage_timings, cancelled)
        with self._turn():
            return self._preview_unlocked(frame, options, face_sets, target_faces, paints, number, stage_timings, cancelled)

    def run(self, items, output_dir, options: SwapOptions, face_sets, target_faces, on_progress, draft=False):
        """Swap whole files. `items` is [(path, start, end, fps, paints)] with `end` exclusive.

        Results land in `output_dir` under the name of their input file. A video goes on
        after the parts that an earlier run left there, see roop/parts.py.
        Returns the number of frames the GPU failed on, which stay unswapped.
        """
        core, g = self.core, self.g
        manager = None
        if draft:
            options = options.model_copy(update=DRAFT)
            if self.provider not in ("CUDA", "Tensorrt") or not all(encodes_on_gpu(path) for path, *_ in items):
                options = options.model_copy(update={"video_codec": "libx264"})
        if options.video_codec.endswith("_nvenc"):
            options = options.model_copy(update={"video_codec": encoder_for(options.video_codec, [p for p, *_ in items])})

        def progress(position, **_):
            nonlocal manager
            manager = core.process_mgr
            if self._cancel.is_set():
                g.processing = False
            on_progress(position[0])

        try:
            with self._batch_turn():
                self._apply(options, face_sets, target_faces)
                # Settings may have changed after startup. _apply restores other
                # runtime settings, so sync the requested thread count here.
                requested_threads = max(1, int(self.threads))
                thread_cap = getattr(core, 'suggest_execution_threads', lambda: 8)()
                if isinstance(thread_cap, int) and thread_cap > 0:
                    requested_threads = min(requested_threads, thread_cap)
                g.execution_threads = requested_threads
                g.output_path, g.draft = str(output_dir), draft
                meter = getattr(getattr(core, "process_mgr", None), "meter", None)
                if meter is not None:
                    meter.reset()
                    core.process_mgr.num_failed_frames = 0
                self._metrics_live = True
                try:
                    core.batch_process_regular(
                        [core.ProcessEntry(str(path), start, end, fps, paints) for path, start, end, fps, paints in items],
                        self._mask(options), options.mask_text, options.restore_mouth,
                        options.swap_steps, progress, 0, use_3d_recon=options.match_pose,
                        use_source_bank=options.source_bank, swap_model=SWAPPERS[options.swapper][0], inner_mouth_blend=options.inner_mouth_blend,
                        expression_strength=options.expression_strength, expression_preset=self._expression(options),
                        steady_video=options.steady_video, match_light=options.match_light)
                except Exception:
                    core.release_resources()  # a failed job may have left the graphics memory full
                    raise
                finally:
                    g.processing = g.draft = False
                    try:
                        self._metrics_done = self.pipeline_metrics()
                    finally:
                        self._metrics_live = False
        except _BatchCancelled:
            return 0
        finally:
            self._cancel.clear()
        return manager.num_failed_frames if manager else 0

    def cancel(self):
        self._cancel.set()
        if hasattr(self, "g"):
            self.g.processing = False
        with self._sched:
            self._sched.notify_all()
