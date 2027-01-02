import os
import hashlib
import inspect
import json
import shutil
import time
import cv2 
import numpy as np
import psutil

from roop.ProcessOptions import ProcessOptions

from roop.colour import Video
from roop.any_angle import TEMPLATE, anyone, move, profile_offset, scale_of, similarity, warp_shrinking
from roop.expression_keep import preserve_blinks, preserve_open_mouth, preserve_relief
from roop.face_track import RESEARCH, SEARCH_EVERY, Tracker
from roop.paint import match as match_paint
from roop.parts import WARM_UP, Parts, fingerprint
from roop import frame_times, prescan, splice_merge, splice_plan, telemetry
from roop.prescan import ranges_of, scan
from roop.shots import Cuts, release as release_shots
from roop.frame_times import go_to
from roop.light import match_light
from roop.steady import Link, steady
from roop.face_util import get_all_faces_auto, get_face_analyser, measure_face, rotate_anticlockwise, rotate_clockwise
from roop.util_ffmpeg import run_ffmpeg
from roop.utilities import compute_cosine_distance, get_device, str_to_class

from typing import Any, List, Callable
from roop.typing import Frame, Face
from bisect import bisect_left
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from threading import Condition, Thread, Lock, local
from types import SimpleNamespace
from collections import deque
from functools import lru_cache
from pathlib import Path
from queue import Full, Queue

# TensorRT is not safe to use from several threads at once: concurrent copies
# corrupt its CUDA context (error 999). Whole frames take turns there. Plain
# CUDA only needs one run at a time per model, see utilities.LockedSession.
_gpu_lock = Lock()
_WORKER_TLS = local()
_PROCESS = psutil.Process(os.getpid())


def _worker_cuda_stream(torch_mod):
    if not torch_mod.cuda.is_available():
        return None
    stream = getattr(_WORKER_TLS, 'cuda_stream', None)
    if stream is None:
        stream = torch_mod.cuda.Stream(device=0)
        _WORKER_TLS.cuda_stream = stream
    return stream


def _trim_cuda_cache_slack(slack_bytes=512 << 20):
    """Release excess unallocated PyTorch CUDA cache blocks during long runs."""
    try:
        import torch
        if torch.cuda.is_available():
            reserved = torch.cuda.memory_reserved()
            allocated = torch.cuda.memory_allocated()
            if reserved - allocated > slack_bytes:
                torch.cuda.empty_cache()
    except Exception:
        pass
SCAN_SHARE = 0.8    # Stage 1 takes less certain hits too: missing a face costs more than a swap too many
RENDER_DECODE_THREADS = 4  # bounded FFmpeg readers leave CPU for face workers and benchmark faster than its full-core default


def _gpu_turn():
    if getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False):
        return nullcontext()
    names = [p[0] if isinstance(p, tuple) else p for p in roop.globals.execution_providers]
    return _gpu_lock if 'TensorrtExecutionProvider' in names else nullcontext()


def _with_posed_embedding(source_face, posed_face):
    """Copy the posed face's available embeddings onto the original face data."""
    import copy

    result = type(source_face)(dict(source_face)) if isinstance(source_face, dict) else copy.copy(source_face)
    for name in ('embedding', 'normed_embedding'):
        if name == 'normed_embedding' and isinstance(getattr(type(result), name, None), property):
            continue
        value = getattr(posed_face, name, None)
        if value is not None:
            if isinstance(result, dict):
                result[name] = value
            else:
                setattr(result, name, value)
    return result


from tqdm import tqdm
from roop.ffmpeg_writer import FFMPEG_VideoWriter
import roop.globals

EDGE_SHIFT = 35     # most a colour (0-255) may move to meet the picture around the face
MET_BEFORE = 0.8    # largest ArcFace cosine distance to somebody from before a stop



# Poor man's enum to be able to compare to int
class eNoFaceAction():
    USE_ORIGINAL_FRAME = 0
    RETRY_ROTATED = 1
    SKIP_FRAME = 2
    SKIP_FRAME_IF_DISSIMILAR = 3
    USE_LAST_SWAPPED = 4



# Inner-lip landmark indices in the insightface 106-point 2-D model.
# Derived from the landmarks106_to_68 map: these are the 106-pt positions
# that correspond to 68-pt inner-lip points 60–67 (the mouth-opening ring).
_INNER_LIP_IDX = [54, 57, 60, 62, 65, 66, 69, 70]


def _detect_face_in_roi(frame: np.ndarray, last_bbox: np.ndarray):
    """When full-frame detection misses, crop last-known face region and retry.

    Remaps the detected face's 2-D coordinates back to full-frame space so the
    result can be used in process_face() without any special casing.
    Returns a Face object in full-frame coords, or None.
    """
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = last_bbox.astype(int)
    face_w = max(1, x2 - x1)
    face_h = max(1, y2 - y1)
    pad = int(max(face_w, face_h) * 0.5)          # 50 % padding on each side

    rx1 = max(0, x1 - pad)
    ry1 = max(0, y1 - pad)
    rx2 = min(w, x2 + pad)
    ry2 = min(h, y2 + pad)

    crop = frame[ry1:ry2, rx1:rx2]
    if crop.size == 0 or crop.shape[0] < 32 or crop.shape[1] < 32:
        return None

    # Upscale small crops so the detector can resolve them
    crop_size = max(rx2 - rx1, ry2 - ry1)
    scale = max(1.0, 320.0 / crop_size)
    if scale > 1.1:
        new_w = int((rx2 - rx1) * scale)
        new_h = int((ry2 - ry1) * scale)
        crop = cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    else:
        scale = 1.0

    try:
        faces = get_face_analyser().get(crop)
        if not faces:
            return None
        face = min(faces, key=lambda f: f.bbox[0])
    except Exception:
        return None

    # Remap all 2-D coordinates from (scaled) crop space to full-frame space
    def _remap2d(pts):
        if pts is None:
            return None
        pts = pts.copy().astype(np.float32)
        pts[:, 0] = pts[:, 0] / scale + rx1
        pts[:, 1] = pts[:, 1] / scale + ry1
        return pts

    face.bbox = face.bbox.copy().astype(np.float32)
    face.bbox[0] = face.bbox[0] / scale + rx1
    face.bbox[1] = face.bbox[1] / scale + ry1
    face.bbox[2] = face.bbox[2] / scale + rx1
    face.bbox[3] = face.bbox[3] / scale + ry1

    if face.kps is not None:
        face.kps = _remap2d(face.kps)
    if getattr(face, 'landmark_2d_106', None) is not None:
        face.landmark_2d_106 = _remap2d(face.landmark_2d_106)
    if getattr(face, 'landmark_3d_68', None) is not None:
        lm3d = face.landmark_3d_68.copy().astype(np.float32)
        lm3d[:, 0] = lm3d[:, 0] / scale + rx1
        lm3d[:, 1] = lm3d[:, 1] / scale + ry1
        lm3d[:, 2] = lm3d[:, 2] / scale          # depth scales with image scale
        face.landmark_3d_68 = lm3d

    return face


REUSE_LAST = object()   # 'show the last swapped frame again', known only when writing in order


def _boxes_overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


class Gate:
    """Stage 1's answers, handed to the later stages as they become certain."""

    def __init__(self):
        self.mask = np.zeros(0, bool)
        self.done = False
        self.changed = Condition()

    def decided(self, mask):
        with self.changed:
            self.mask = mask
            self.changed.notify_all()

    def finish(self):
        with self.changed:
            self.done = True
            self.changed.notify_all()

    def skipped(self, position):
        """Whether nobody is in this frame. Waits until Stage 1 knows; a frame
        it never decides is swapped."""
        # Resume starts tracking a few checkpointed frames before mask_start to
        # warm the tracker back up. Those frames predate the scan and must not
        # index the mask from its end (or raise while the mask is still empty).
        if position < 0:
            return False
        with self.changed:
            while position >= len(self.mask) and not self.done and roop.globals.processing:
                self.changed.wait(0.2)
            return position < len(self.mask) and not self.mask[position]


class Ahead:
    """What Stage 2 found, frame by frame, handed to Stage 3 while Stage 2 is
    still reading on. Stage 3 stays `lead` frames behind, so who a person is has
    been decided from that much more than what it is swapping, and Stage 2 waits
    when it is `room` frames in front, which bounds the memory."""

    def __init__(self, lead=48, room=192):
        self.lead, self.room = lead, max(room, lead + 1)
        self.records = {}
        self.made = self.taken = 0
        self.done = False
        self.changed = Condition()

    def put(self, record):
        with self.changed:
            while self.made - self.taken >= self.room and roop.globals.processing:
                self.changed.wait(0.2)
            if self.made >= self.taken:
                self.records[self.made] = record
            self.made += 1
            self.changed.notify_all()

    def discard(self, index):
        """Advance past a faceless frame without waiting for its Stage 2 record."""
        with self.changed:
            self.records.pop(index, None)
            self.taken = max(self.taken, index + 1)
            self.changed.notify_all()

    def finish(self):
        with self.changed:
            self.done = True
            self.changed.notify_all()

    def get(self, index):
        """The record of frame `index`, None if there will be none."""
        with self.changed:
            while not self.done and self.made <= index + self.lead and roop.globals.processing:
                self.changed.wait(0.2)
            self.taken = index + 1
            self.changed.notify_all()
            return self.records.pop(index, None)


def draft_size(width, height):
    """Half the size, in even numbers, but not so small that faces get lost."""
    scale = min(1, max(0.5, 360 / min(width, height)))
    return tuple(max(2, 2 * round(side * scale / 2)) for side in (width, height))


def create_queue(temp_frame_paths: List[str]) -> Queue:
    queue: Queue = Queue()
    for index, frame_path in enumerate(temp_frame_paths):
        queue.put((index, frame_path))
    return queue


def pick_queue(queue: Queue, queue_per_future: int) -> list:
    queues = []
    for _ in range(queue_per_future):
        if not queue.empty():
            queues.append(queue.get())
    return queues



class ProcessMgr():
    plugins = {
        'faceswap'          : 'FaceSwapInsightFace',
        'mask_clip2seg'     : 'Mask_Clip2Seg',
        'mask_xseg'         : 'Mask_XSeg',
        'mask_xseg_zero'    : 'Mask_XSegZero',
        'codeformer'        : 'Enhance_CodeFormer',
        'gfpgan'            : 'Enhance_GFPGAN',
        'dmdnet'            : 'Enhance_DMDNet',
        'gpen'              : 'Enhance_GPEN',
        'restoreformer++'   : 'Enhance_RestoreFormerPPlus',
    }

    def __init__(self, progress):
        # FIX: All mutable state as instance attributes (previously class-level,
        # which caused processor/model references to persist across ProcessMgr instances
        # and prevented VRAM from being released between runs).
        self.input_face_datas = []
        self.target_face_datas = []
        self.processors = []
        self.options = None
        self.num_threads = 1
        self.current_index = 0
        self.lock = Lock()
        self.frames_before = 0          # frames of the files that came earlier in this batch
        self.met_before = []            # who was followed when a stopped video ended, see roop/parts.py
        self.progress_gradio = None
        self.total_frames = 0
        self.num_frames_no_face = 0
        self.last_swapped_frame = None
        self.last_found_bboxes = None  # np.ndarray of shape (N, 4) — last detected face bboxes
        self.expression_driving_data = None  # cached output of ExpressionReenactor.prepare_preset()
        self.skipped_frame_indices = []  # 0-based indices of frames dropped by SKIP_FRAME action
        self.first_track = None         # the person 'first' mode stays with in a video
        self.last_links = {}            # (track, face set) -> steady.Link of the latest frame
        self.num_failed_frames = 0      # frames written unswapped because of a GPU error
        self.worker_error = None        # first exception raised in a video worker thread
        self.scanned = []               # what Stage 1 found, per video
        self.gate, self.mask_start = None, 0
        self._face_pool = None          # shared by _swap_chosen during a video job
        self._preview_stage_timings = None
        self._preview_cancelled = None
        self._preview_timing_lock = Lock()
        self.meter = telemetry.Meter()      # where the time goes, see roop/telemetry.py
        self._model_names = {}
        self.last_splice_report = None
        self._active_plan = None
        self._prescan_cuts = frozenset() # absolute source-frame indices
        self._prescan_cuts_ready = False
        self._shot_cuts_tracker = None   # live TransNet cuts while a scan is running
        self._shot_cuts_origin = 0
        self._scan_completed = False
        self._progress_offset = 0
        self._segment_state_root = None
        self.stage_decode_counts = {"scan": 0, "prepass": 0, "swap": 0}

        if progress is not None:
            self.progress_gradio = progress

    def _add_preview_time(self, stage, elapsed):
        if self._preview_stage_timings is not None:
            with self._preview_timing_lock:
                self._preview_stage_timings[stage] = self._preview_stage_timings.get(stage, 0.0) + elapsed

    def _pipeline_start(self, stage):
        """(token, started) for `_pipeline_finish`. Cheap enough for every model call."""
        return self.meter.start(stage)

    def _pipeline_finish(self, token, stage, started, preview_stage=None):
        elapsed = self.meter.finish(stage, token, started)
        if self._preview_stage_timings is not None:
            self._add_preview_time(preview_stage or stage, elapsed / 1e9)

    def pipeline_metrics(self):
        """Where the time went so far. Reading costs a little, recording next to nothing: ask about once a second."""
        cells, running = self.meter.snapshot()
        stats = telemetry.describe(cells)
        models = {name: stats[name] for name in telemetry.MODELS if name in stats}
        return {
            "model_timings_ms": {name: one["ms"] for name, one in models.items()},
            "model_calls": {name: one["calls"] for name, one in models.items()},
            "active_step": running,
            "model_names": dict(self._model_names),
            "model_stats": models,
            "pipeline": {name: one for name, one in stats.items() if name not in telemetry.MODELS},
            "failed_frames": self.num_failed_frames,
        }

    def reuseOldProcessor(self, name:str):
        for p in self.processors:
            if p.processorname == name:
                return p
        return None


    def _emit_status(self, text, callback=None):
        tell = callback or getattr(roop.globals, "on_status", None)
        if callable(tell):
            try:
                tell(str(text))
            except Exception as exc:
                print(f"[ProcessMgr] Status callback failed: {exc}")

    @staticmethod
    def _processor_display_name(key, settings):
        model = settings.get("model") if isinstance(settings, dict) else None
        model = str(model or key)
        friendly = {
            "hyperswap_zero": "HyperSwap Zero", "hyperswap": "HyperSwap", "inswapper": "InSwapper",
            "alphaface": "AlphaFace", "zero": "GPEN Zero", "256": "GPEN 256", "512": "GPEN 512",
            "1024": "GPEN 1024", "gpen_zero": "GPEN Zero", "xseg_zero": "XSeg Zero",
            "mask_xseg_zero": "XSeg Zero", "mask_xseg": "XSeg", "mask_clip2seg": "CLIP",
            "xseg": "XSeg", "clip": "CLIP", "gfpgan": "GFPGAN", "codeformer": "CodeFormer",
            "dmdnet": "DMDNet", "restoreformer++": "RestoreFormer",
        }
        return friendly.get(model.lower(), model.replace("_", " ").title())

    def initialize(self, input_faces, target_faces, options, on_status=None):
        self.input_face_datas = input_faces
        self.target_face_datas = target_faces
        self.num_frames_no_face = 0
        self.last_swapped_frame = None
        self.last_found_bboxes = None
        self.expression_driving_data = None
        self.skipped_frame_indices = []
        self.num_failed_frames = 0
        self.worker_error = None
        self.scanned = []
        self.first_track = None
        self.options = options
        self.meter.reset()
        devicename = get_device()

        roop.globals.g_desired_face_analysis = ["landmark_3d_68", "landmark_2d_106", "detection", "recognition"]
        self._emit_status("Initializing InsightFace detector and analysis model (buffalo_l)", on_status)
        get_face_analyser()

        for p in self.processors:
            newp = next((x for x in options.processors.keys() if x == p.processorname), None)
            if newp is None:
                p.Release()
                del p

        newprocessors = []
        for key, extoption in options.processors.items():
            display_name = self._processor_display_name(key, extoption)
            self._emit_status(f"Initializing {display_name} ({key})", on_status)
            p = self.reuseOldProcessor(key)
            if p is None:
                classname = self.plugins[key]
                module = 'roop.processors.' + classname
                p = str_to_class(module, classname)
            if p is not None:
                extoption.update({"devicename": devicename})
                p.Initialize(extoption)
                newprocessors.append(p)
            else:
                print(f"Not using {module}")
        self.processors = newprocessors
        names = {"analysis": "InsightFace buffalo_l", "scan": "InsightFace detector"}
        for key, settings in options.processors.items():
            display = self._processor_display_name(key, settings)
            if key == "faceswap":
                names["swapper"] = display
            elif key.startswith("mask_"):
                names["mask"] = display
            elif key in {"gpen", "gfpgan", "codeformer", "dmdnet", "restoreformer++"}:
                names["enhancer"] = display
        names["composite"] = "Face compositor"
        self._model_names = names
        self._emit_status("Selected face swap models are initialized", on_status)

        # ── Pose-aware source crop warping ───────────────────────────────────
        # Cache a 512-px align_crop of each source face for use each frame.
        # No network inference at this stage — the crop is stored as face_3d.
        if getattr(self.options, 'use_3d_recon', False):
            try:
                from roop.face_util import align_crop, get_first_face
                for fs in self.input_face_datas:
                    if fs.face_3d is not None:
                        continue   # already cached from a previous run
                    src_img = fs.ref_images[0] if fs.ref_images else None
                    if src_img is None:
                        continue
                    src_face = get_first_face(src_img)
                    if src_face is None or not hasattr(src_face, 'kps') or src_face.kps is None:
                        continue
                    src_crop, src_M = align_crop(src_img, src_face.kps, 512)
                    # Store the crop, the source → crop affine M, and the 3D landmarks
                    src_lm68 = None
                    if hasattr(src_face, 'landmark_3d_68') and src_face.landmark_3d_68 is not None:
                        src_lm68 = src_face.landmark_3d_68[:, :2].astype(np.float32)
                    fs.face_3d = {'src_crop': src_crop, 'src_M': src_M, 'src_lm68': src_lm68}
            except Exception as e:
                print(f"[ProcessMgr] Pose-aware source cache failed: {e}")

        # ── Expression warp: pre-process driving data (preset) ───────────────
        # Runs once per batch/preview so face detection is not repeated per frame.
        self.expression_driving_data = None
        expr_str    = getattr(options, 'expression_strength', 0.0)
        expr_preset = getattr(options, 'expression_preset', None)
        if expr_str > 0.0 and expr_preset and expr_preset != 'None':
            try:
                from roop.expression_reenact import ExpressionReenactor
                reenactor = ExpressionReenactor.instance()
                self.expression_driving_data = reenactor.prepare_preset(expr_preset)
                if self.expression_driving_data is None:
                    print(f"[ProcessMgr] Expression preset '{expr_preset}' not found — warp disabled.")
            except Exception as e:
                print(f"[ProcessMgr] Expression driving prep failed: {e}")

        # ── Multi-angle source bank: precompute per-face poses ────────────────
        # For each face in every FaceSet, estimate its head yaw/pitch from
        # landmark_3d_68 so process_face() can select the closest-angle source.
        if getattr(self.options, 'use_source_bank', False):
            try:
                import math as _math
                from roop.face_3d_recon import estimate_pose, decompose_yaw_pitch
                for fs in self.input_face_datas:
                    if len(fs.faces) < 2:
                        # Single-face facesets don't need pose selection
                        fs.face_poses = None
                        continue
                    poses = []
                    for face in fs.faces:
                        yaw_d = pitch_d = None
                        if (hasattr(face, 'landmark_3d_68')
                                and face.landmark_3d_68 is not None):
                            try:
                                lm = face.landmark_3d_68[:, :2].astype(np.float32)
                                img_size = max(fs.ref_images[0].shape[:2]) if getattr(fs, 'ref_images', None) and fs.ref_images[0] is not None else 512
                                rvec, _ = estimate_pose(lm, img_size)
                                y, p = decompose_yaw_pitch(rvec)
                                yaw_d = _math.degrees(y)
                                pitch_d = _math.degrees(p)
                            except Exception:
                                pass
                        poses.append((yaw_d, pitch_d))
                    fs.face_poses = poses
                    valid = [(y, p) for (y, p) in poses if y is not None]
                    print(f"[SourceBank] FaceSet with {len(fs.faces)} faces — "
                          f"poses: {[(f'{y:.1f}°', f'{p:.1f}°') for y,p in valid]}")
            except Exception as e:
                print(f"[ProcessMgr] Source bank pose precomputation failed: {e}")


    def run_batch(self, source_files, target_files, threads:int = 1, paints=None):
        """Swap pictures. `paints` holds the painted masks per source file."""
        progress_bar_format = '{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}{postfix}]'
        self.total_frames = len(source_files)
        self.num_threads = threads
        with tqdm(total=self.total_frames, desc='Processing', unit='frame', dynamic_ncols=True, bar_format=progress_bar_format) as progress:
            with ThreadPoolExecutor(max_workers=threads) as executor:
                futures = []
                queue = create_queue(source_files)
                queue_per_future = max(len(source_files) // threads, 1)
                while not queue.empty():
                    future = executor.submit(self.process_frames, source_files, target_files, pick_queue(queue, queue_per_future), lambda: self.update_progress(progress), paints or {})
                    futures.append(future)
                for future in as_completed(futures):
                    future.result()


    def process_frames(self, source_files: List[str], target_files: List[str], current_files, update: Callable[[], None], paints) -> None:
        path_indices = {}
        for index, path in enumerate(source_files):
            path_indices.setdefault(path, deque()).append(index)
        for item in current_files:
            if not roop.globals.processing:
                return
            if isinstance(item, tuple):
                i, f = item
            else:
                f = item
                i = path_indices[f].popleft()
            decode_error = None
            alpha = None
            try:
                encoded = np.fromfile(f, dtype=np.uint8)
                temp_frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
                if temp_frame is not None and os.path.splitext(os.fspath(f))[1].lower() in {'.png', '.webp', '.tif', '.tiff'}:
                    unchanged = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED)
                    if unchanged is not None and unchanged.ndim == 3 and unchanged.shape[2] == 4:
                        alpha = unchanged[:, :, 3].copy()
                        if alpha.dtype != np.uint8:
                            alpha = np.right_shift(alpha, 8).astype(np.uint8)
            except Exception as exc:
                temp_frame, decode_error = None, exc
            if temp_frame is None:
                detail = f': {decode_error!r}' if decode_error else ''
                print(f'[ProcessMgr] Could not decode image {f!r}{detail}')
                with self.lock:
                    self.num_failed_frames += 1
            else:
                try:
                    self.last_found_bboxes = None
                    self.last_swapped_frame = None
                    self.num_frames_no_face = 0
                    with self.meter.turn(_gpu_turn()):
                        resimg = self.process_frame(temp_frame, paints=paints.get(f, ()))
                except RuntimeError as exc:
                    # Catch per-frame GPU failures (CUDA error 999, OOM, etc.) so a
                    # single bad frame does not abort the entire batch.  Write the
                    # unprocessed original frame instead so the output is continuous.
                    err_str = str(exc)
                    if 'CUDA' in err_str or 'cuda' in err_str or 'onnxruntime' in err_str.lower():
                        print(f'[ProcessMgr] GPU error on {f} — writing original frame: {err_str[:200]}')
                        with self.lock:
                            self.num_failed_frames += 1
                        resimg = temp_frame   # fall back to unmodified frame
                    else:
                        raise   # non-GPU errors propagate normally
                if resimg is None:
                    # Frame skipped (SKIP_FRAME action) — record index so audio
                    # can be trimmed to match the shorter output video.
                    with self.lock:
                        self.skipped_frame_indices.append(i)
                else:
                    write_error = None
                    try:
                        extension = os.path.splitext(os.fspath(target_files[i]))[1].lower()
                        if alpha is not None and extension in {'.png', '.webp', '.tif', '.tiff'}:
                            if alpha.shape != resimg.shape[:2]:     # a processor may change the picture's size
                                alpha = cv2.resize(alpha, (resimg.shape[1], resimg.shape[0]), interpolation=cv2.INTER_LINEAR)
                            resimg = np.dstack((resimg, alpha))
                        if os.fspath(target_files[i]).isascii():
                            written = cv2.imwrite(target_files[i], resimg)
                        else:       # OpenCV writes such a name as another one on Windows
                            written, encoded = cv2.imencode(os.path.splitext(target_files[i])[1] or '.png', resimg)
                            if written:
                                encoded.tofile(target_files[i])
                    except Exception as exc:
                        written, write_error = False, exc
                    if not written:
                        detail = f': {write_error!r}' if write_error else ''
                        print(f'[ProcessMgr] Could not write image {target_files[i]!r}{detail}')
                        with self.lock:
                            self.num_failed_frames += 1
            if update:
                update()


    def _read_frames(self, source_video, frame_start, frame_end, out, times, counted_from=None, colour=True, stage=None):
        """Decode into the queue `out`, ending with None, and note in `times` when each frame is shown."""
        try:
            key_index = getattr(self, "_active_key_index", None)
            iterator = (self._frames(source_video, frame_start, frame_end, counted_from)
                        if colour and key_index is None else
                        self._frames(source_video, frame_start, frame_end, counted_from,
                                     colour=colour, key_index=key_index))
            kind = {"swap": "decode", "prepass": "decode_search"}.get(stage)
            mark = telemetry.now()
            for frame, time in iterator:
                decoded = telemetry.now()
                if kind:
                    self.meter.add(kind, decoded - mark)
                if stage in self.stage_decode_counts:
                    with self.lock:
                        self.stage_decode_counts[stage] += 1
                times.append(time)
                while roop.globals.processing:
                    try:
                        out.put(frame, timeout=0.2)
                        break
                    except Full:
                        continue
                else:
                    break
                mark = telemetry.now()
                if stage == "swap":     # the decoder was ahead and had to wait for room
                    self.meter.add("full_queue", mark - decoded)
        except Exception as exc:
            self._fail(exc)
        out.put(None)


    @classmethod
    def _frames(cls, source_video, frame_start, frame_end, counted_from=None, colour=True, key_index=None):
        """Each frame with its time in seconds, at half its size for a draft."""
        for frame, time in cls._full_frames(source_video, frame_start, frame_end, counted_from,
                                            colour=colour, key_index=key_index):
            if roop.globals.draft:
                frame = cv2.resize(frame, draft_size(frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_AREA)
            yield frame, time


    @staticmethod
    def _full_frames(source_video, frame_start, frame_end, counted_from=None, colour=True, key_index=None):
        """Each frame with its time in seconds. `counted_from`: get to `frame_start` by reading every frame since this one, not by a jump."""
        if source_video.lower().endswith('.webp'):  # animated, OpenCV cannot decode it
            import roop.capturer as capturer
            with capturer._capture_lock:    # a preview may load another file
                capturer._load_animated_webp(source_video)
                frames = capturer._awebp_frames or []
                times = capturer._awebp_times or []
            end = frame_end if frame_end > frame_start else len(frames)
            for index in range(frame_start, min(end, len(frames))):
                yield frames[index], times[index] if index < len(times) else None
            return
        if source_video.lower().endswith('.gif'):
            from roop.image import open_image
            with open_image(source_video, formats=("GIF",)) as img:
                total = getattr(img, "n_frames", 1)
                end = frame_end if frame_end > frame_start else total
                at = 0.0
                for index in range(min(end, total)):
                    img.seek(index)
                    img.load()
                    duration = img.info.get("duration")
                    duration = duration if isinstance(duration, (int, float)) and duration > 0 else 100
                    if index >= frame_start:
                        rgb = np.asarray(img.convert("RGB"))
                        yield cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), at
                    at += duration / 1000.0
            return
        cap = (Video(source_video, RENDER_DECODE_THREADS) if colour else
               Video(source_video, RENDER_DECODE_THREADS, colour=False))
        try:
            try:
                reported_fps = float(cap.get(cv2.CAP_PROP_FPS))
            except (TypeError, ValueError):
                reported_fps = 0.0
            if not np.isfinite(reported_fps) or reported_fps <= 0:
                reported_fps = 25.0
            length = 1 / reported_fps
            time, timed = None, not source_video.lower().endswith('.gif')    # a new GIF gets an even pace
            number = frame_start if counted_from is None else counted_from
            if number > 0:
                go_to(cap, number, source_video, frame_end - 1)
            while number < frame_start and roop.globals.processing and cap.grab():
                number += 1
            while frame_end <= frame_start or number < frame_end:
                ret, frame = cap.read()
                if not ret:
                    return
                if number == frame_start and key_index is not None and number < key_index.count:
                    expected = float(key_index.pts[number] * key_index.time_base)
                    shown = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                    tolerance = 0.5 / (cap.get(cv2.CAP_PROP_FPS) or 25)
                    if abs(shown - expected) > tolerance:
                        # OpenCV can land on the next GOP. Retry from the closest
                        # indexed safe random-access point and advance sequentially.
                        safe = [int(index) for index in key_index.safe if int(index) <= number]
                        anchor = safe[-1] if safe else 0
                        cap.set(cv2.CAP_PROP_POS_FRAMES, anchor)
                        for _ in range(anchor, number + 1):
                            ret, frame = cap.read()
                            if not ret:
                                return
                        shown = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                        if abs(shown - expected) > tolerance:
                            raise RuntimeError(f"Video seek did not reach frame {number}: {shown:.6f}s vs {expected:.6f}s")
                if timed:       # phones and screen recorders do not take pictures at an even pace
                    shown = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                    if time is None:
                        time = shown if shown > 0 else number * length
                    elif shown > time:
                        time = shown
                    else:       # two frames at once, or a file without times
                        time += 0.001 if time - shown < 0.005 else length
                yield frame, time
                number += 1
        finally:
            cap.release()


    def _fail(self, exc):
        """Remember the first error and wind the job down. Whoever fails goes on
        emptying its queue, or the other threads would wait for it forever."""
        with self.lock:
            if self.worker_error is None:
                self.worker_error = exc
        roop.globals.processing = False


    def _process_video_frame(self, frame, chosen):
        """The finished picture, None to drop the frame, or REUSE_LAST."""
        if not roop.globals.processing:
            return frame
        try:
            with self.meter.turn(_gpu_turn()):
                started = telemetry.now()
                try:
                    return self.process_frame(frame, chosen)
                finally:
                    self.meter.add("frame", telemetry.now() - started)
        except Exception as exc:
            err_str = str(exc)
            if isinstance(exc, RuntimeError) and ('CUDA' in err_str or 'cuda' in err_str or 'onnxruntime' in err_str.lower()):
                print(f'[ProcessMgr] GPU error, keeping the original frame: {err_str[:200]}')
                with self.lock:
                    self.num_failed_frames += 1
            else:
                self._fail(exc)
            return frame


    def _write_frames(self, results, times, parts, warm_up, progress):
        """Write finished frames in order. `results` holds (future, who was followed), then None,
        and `times` when they are shown.
        The first `warm_up` frames have been written before the video was stopped."""
        last, reused = None, 0
        failed = self.num_failed_frames - parts.failed()
        while True:
            asked = telemetry.now()
            result = results.get()
            if result is None:
                break
            source, frame = result[0].result()
            self.meter.add("wait_swap", telemetry.now() - asked)
            time = times.popleft()
            if frame is REUSE_LAST:
                reused += 1
                frame = last if last is not None and reused <= self.options.max_num_reuse_frame else source
            elif frame is not source:
                last, reused = frame, 0
            if warm_up > 0:
                warm_up -= 1
                continue
            if self.worker_error is None and roop.globals.processing:
                try:
                    handed = telemetry.now()
                    parts.add(source, frame, result[1], self.num_failed_frames - failed, time)
                    self.meter.add("write", telemetry.now() - handed)
                    if getattr(parts, "count", 1) == 0:
                        _trim_cuda_cache_slack()
                    if (self._active_plan is not None and self._segment_state_root is not None
                            and getattr(parts, "count", 1) == 0 and getattr(parts, "closing", None)):
                        # Parts checkpoints asynchronously at LENGTH boundaries.
                        # Wait for the just-closed part before publishing its
                        # contiguous prefix in the top-level compatibility state.
                        parts.closing[-1].result()
                        total = self._active_plan.frame_end - self._active_plan.frame_start
                        self._write_segment_state(
                            self._segment_state_root,
                            min(total, self._progress_offset + parts.frames))
                except Exception as exc:
                    self._fail(exc)
            progress()


    def _skipped(self, number):
        """Whether Stage 1 found nobody in this frame of the file."""
        return self.gate is not None and self.gate.skipped(number - self.mask_start)


    def _follow(self, frames, emit, first=0):
        """Stage 2: find the faces in the frames of the queue `frames` and follow
        them. `emit([(track, face)], tracks alive)` is called once per frame, in
        order. `first` is the number of the first frame in the whole file."""
        turned = getattr(roop.globals, 'autorotate_faces', False)
        searches, number = deque(), max(0, first - self.mask_start)
        frame = ()      # until the first one arrives
        previous_thumb = None
        serial = _gpu_turn() is _gpu_lock

        def look(frame):
            with self.meter.turn(_gpu_turn()):
                token, started = self._pipeline_start("analysis")
                try:
                    return self.find_faces(frame, skip, side_by_side=map if serial else followers.map)
                finally:
                    self._pipeline_finish(token, "analysis", started)

        def kick_ahead():
            if serial or not turned:
                return
            after_cut = bool(getattr(tracker, '_explicit_cut', False))
            for fidx, pic, found, ahead, is_cut in searches:
                if is_cut:
                    after_cut = True
                    continue
                if found is None and not after_cut:
                    tracker.look_ahead(fidx, pic, followers.submit, ahead)

        def hand_over(end=False):
            for _, tracked in tracker.ready(end):
                emit(tracked, tuple(tracker.tracks))

        def take():
            _, picture, found, ahead, is_cut = searches.popleft()
            tracker.threshold = getattr(roop.globals, 'det_score_threshold', 0.5)
            tracker.add(picture, found.result() if found else None, ahead, cut=is_cut)
            kick_ahead()
            hand_over()

        with ThreadPoolExecutor(2, thread_name_prefix='find') as finders, \
             ThreadPoolExecutor(6, thread_name_prefix='follow') as followers:
            try:
                skip = self._unused_models()
                def measure_tracked(picture, points):
                    token, started = self._pipeline_start("analysis")
                    try:
                        return measure_face(picture, points, RESEARCH, skip)
                    finally:
                        self._pipeline_finish(token, "analysis", started)

                tracker = Tracker(measure_tracked if turned else None,
                                  getattr(roop.globals, 'det_score_threshold', 0.5),
                                  side_by_side=map if serial else followers.map)
                tracker.skip(max(0, first - self.mask_start))
                while True:
                    frame = frames.get()
                    if frame is None or not roop.globals.processing:
                        if frame is None:
                            break
                        continue
                    frame_index = self.mask_start + number
                    skipped = self._skipped(frame_index)
                    prescan_cuts = getattr(self, '_prescan_cuts', frozenset())
                    is_cut = frame_index in prescan_cuts
                    transnet_covered = bool(getattr(self, '_prescan_cuts_ready', False)) or bool(prescan_cuts)
                    live_cuts = getattr(self, '_shot_cuts_tracker', None)
                    if live_cuts is not None:
                        live_index = frame_index - getattr(self, '_shot_cuts_origin', self.mask_start)
                        starts = getattr(live_cuts, '_starts', ())
                        pos = bisect_left(starts, live_index)
                        if not is_cut and pos < len(starts) and starts[pos] == live_index:
                            is_cut = True
                        if 0 <= live_index < getattr(live_cuts, 'known', 0):
                            transnet_covered = True

                    # Only use a thumbnail luma-jump fallback when TransNetV2
                    # has not already covered this frame.
                    if not transnet_covered:
                        thumb = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
                        if thumb.ndim == 3:
                            thumb = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY)
                        if previous_thumb is not None and not is_cut:
                            is_cut = float(cv2.absdiff(thumb, previous_thumb).mean()) > 38.0
                        previous_thumb = thumb
                    else:
                        previous_thumb = None

                    if skipped:
                        while searches and roop.globals.processing:     # finish those held back
                            take()
                        hand_over(end=True)
                        if is_cut:
                            tracker.cut()
                        tracker.skip()
                        number += 1
                        emit([], ())
                        continue
                    # Upright detection cannot follow a face, so it looks every time;
                    # cuts also force a fresh search on the first frame of the new shot.
                    due = (not turned or is_cut or getattr(tracker, '_explicit_cut', False)
                           or number % SEARCH_EVERY == 0)
                    ahead = {}
                    searches.append((number, frame, finders.submit(look, frame) if due else None, ahead, is_cut))
                    number += 1
                    kick_ahead()
                    while len(searches) > 3 and roop.globals.processing:
                        take()
                while searches and roop.globals.processing:
                    take()
                if roop.globals.processing:
                    hand_over(end=True)
            except Exception as exc:
                self._fail(exc)
                while frame is not None:
                    frame = frames.get()
            finally:
                for _, _, found, ahead, _ in searches:
                    if found is not None:
                        found.cancel()
                    for _, future in ahead.values():
                        future.cancel()


    def _prepass(self, source_video, begin, frame_end, counted_from, ahead):
        """Stage 2 over everything that is still to swap, into `ahead`: per frame
        [(track, face)] and the tracks alive."""
        self._stage('prepass', 'running', 0, done=0, total=frame_end - begin)
        total = max(1, frame_end - begin)
        frames, people, faces = Queue(4), set(), 0

        def emit(tracked, alive):
            nonlocal faces
            faces += len(tracked)
            people.update(track.number for track, _ in tracked)
            next_made = ahead.made + 1
            waiting = ahead.made - ahead.taken >= ahead.room
            if next_made == 1 or next_made % 10 == 0 or waiting:
                reported = ahead.made if waiting else next_made
                detail = (f'Tracked {reported:,} / {total:,} frames ({max(0, total - reported):,} left) · '
                          f'{len(people):,} people, {faces:,} faces')
                if waiting:
                    detail += ' (waiting for swap to catch up)'
                self._stage('prepass', 'running', min(1, reported / total), detail,
                            done=reported, total=total)
            ahead.put((tracked, alive))

        reader = Thread(target=self._read_frames,
                        args=(source_video, begin, frame_end, frames, deque(), counted_from),
                        kwargs={"colour": False, "stage": "prepass"})
        try:
            reader.start()
            self._follow(frames, emit, begin)
            reader.join()
            if roop.globals.processing:
                self._stage('prepass', 'done', 1,
                            f'Tracked {ahead.made:,} / {total:,} frames ({max(0, total - ahead.made):,} left) · '
                            f'{len(people):,} people, {faces:,} faces', done=ahead.made, total=total)
        except Exception as exc:
            self._fail(exc)
        finally:
            ahead.finish()


    def _swap_frames(self, frames, results, records, threads, paints=(), first=0, new=0):
        """Stage 3: hand each frame with what Stage 2 found in it to a swap
        worker. `first` is the number of the first frame in the whole file, and
        the frames before `new` were swapped earlier, by a job that was stopped."""
        handed = first
        self.last_links = {}
        frame = ()      # until the first one arrives
        serial = _gpu_turn() is _gpu_lock

        def swap(frame, chosen, links):
            try:
                return frame, self._process_video_frame(frame, chosen)
            finally:
                for link in links:
                    link.finish()

        if self.options.steady_video and serial:
            threads = 1     # a frame waits for the one before, which could not get its turn
        with ThreadPoolExecutor(max(3, threads * 3), thread_name_prefix='face') as face_pool, \
             ThreadPoolExecutor(threads, thread_name_prefix='swap') as swappers:
            self._face_pool = None if serial else face_pool
            try:
                while True:
                    asked = telemetry.now()
                    frame = frames.get()
                    if frame is None:
                        break
                    self.meter.add("wait_decode", telemetry.now() - asked)
                    if not roop.globals.processing:
                        continue
                    if records is None:     # nobody to swap with
                        results.put((swappers.submit(swap, frame, [], []), []))
                        continue
                    if handed >= new:
                        self.met_before = []
                    if self._skipped(handed):
                        handed += 1
                        self.last_links = {}
                        if records is not None:
                            records.discard(handed - first - 1)
                        done = Future()
                        done.set_result((frame, frame))
                        results.put((done, []))
                        continue
                    asked = telemetry.now()
                    record = records.get(handed - first)
                    self.meter.add("wait_tracking", telemetry.now() - asked)
                    if record is None:
                        if roop.globals.processing:
                            raise RuntimeError('The video gave more frames than when it was first read')
                        continue
                    tracked, alive = record
                    chosen = self._choose_tracked(tracked, SimpleNamespace(tracks=alive))
                    if paints:
                        self._paint_tracked(tracked, paints, handed)
                    handed += 1
                    links = self._link_faces(tracked, chosen) if self.options.steady_video else []
                    people = [(track.identity, track.choice, track is self.first_track) for track, _ in tracked]
                    job = swappers.submit(swap, frame, chosen, links)
                    asked = telemetry.now()
                    results.put((job, people))
                    self.meter.add("wait_workers", telemetry.now() - asked)
            except Exception as exc:
                self._fail(exc)
                while frame is not None:
                    frame = frames.get()
            finally:
                self.last_links = {}
                results.put(None)
        self._face_pool = None


    @staticmethod
    def _atomic_json(path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".new")
        temporary.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, path)


    class _SpliceScanStream:
        """Background Stage 1 prescan feeding finalised segments to Stage 2/3."""

        def __init__(self, *, frame_start, frame_end, mode, reason, gate, resume_count, total_frames, start_fn):
            self.frame_start = int(frame_start)
            self.frame_end = int(frame_end)
            self.mode = mode
            self.reason = reason
            self.gate = gate
            self.resume_count = int(resume_count)
            self.total_frames = int(total_frames)
            self._start_fn = start_fn
            self._cond = Condition()
            self._queue = deque()
            self._done = False
            self.plan = None
            self.error = None
            self._thread = None

        def push(self, segments):
            if not segments:
                return
            with self._cond:
                self._queue.extend(segments)
                self._cond.notify_all()

        def finish(self, plan=None, tail_segments=(), error=None):
            with self._cond:
                if tail_segments:
                    self._queue.extend(tail_segments)
                if plan is not None:
                    self.plan = plan
                if error is not None and self.error is None:
                    self.error = error
                self._done = True
                self._cond.notify_all()

        def start(self):
            if self._thread is None:
                self._thread = Thread(target=self._start_fn, args=(self, True), name="splice-scan", daemon=True)
                self._thread.start()

        def run_sync(self):
            self._start_fn(self, False)

        def iter_segments(self, stopped):
            while True:
                with self._cond:
                    while not self._queue and not self._done and not stopped():
                        self._cond.wait(0.2)
                    if stopped() or self.error is not None:
                        return
                    if self._queue:
                        segment = self._queue.popleft()
                    else:
                        return
                yield segment

        def join(self):
            if self._thread is not None:
                self._thread.join()


    def _is_stopped(self) -> bool:
        if not roop.globals.processing:
            return True
        check = getattr(self, "is_cancelled", None) or getattr(roop.globals, "is_cancelled", None)
        if callable(check):
            if check():
                roop.globals.processing = False
                return True
            return False
        if check:
            roop.globals.processing = False
            return True
        return False


    @staticmethod
    def _plan_ai_mask(plan) -> np.ndarray:
        total = max(0, int(plan.frame_end) - int(plan.frame_start))
        if hasattr(plan, "encode_segments"):
            ai_mask = np.zeros(total, dtype=bool)
            for seg in plan.encode_segments():
                for a, b in seg.ai:
                    lo = max(0, int(a) - int(plan.frame_start))
                    hi = min(total, int(b) - int(plan.frame_start))
                    if lo < hi:
                        ai_mask[lo:hi] = True
            return ai_mask
        return np.asarray([plan.is_ai(index) for index in range(plan.frame_start, plan.frame_end)], dtype=bool)


    def _clear_splice_context(self):
        self._active_plan = None
        self._active_key_index = None
        self._segment_state_root = None
        self.gate = None
        self._prescan_cuts = frozenset()
        self._prescan_cuts_ready = False
        self._shot_cuts_tracker = None
        self._shot_cuts_origin = 0
        self._scan_running = False
        self._progress_offset = 0


    def _scan_settings_digest(self, fps, encoder) -> str:
        """Hash scan-relevant options and encoder settings so changed reruns invalidate stale prefixes."""
        h = hashlib.sha256()
        opts = self.options
        parts = [
            f"fps={round(float(fps or 0.0), 4)}",
            f"swap_mode={getattr(opts, 'swap_mode', '')}",
            f"selected={getattr(opts, 'selected_index', 0)}",
            f"dist={round(float(getattr(opts, 'face_distance_threshold', 0.0) or 0.0), 4)}",
            f"det={round(float(getattr(roop.globals, 'det_score_threshold', 0.5) or 0.5), 4)}",
            f"auto={bool(getattr(roop.globals, 'autorotate_faces', True))}",
            f"no_face={getattr(roop.globals, 'no_face_action', '')}",
            f"draft={bool(getattr(roop.globals, 'draft', False))}",
            f"splice={getattr(opts, 'splice_mode', getattr(roop.globals, 'splice_mode', 'auto'))}",
            f"enc={getattr(roop.globals, 'video_encoder', '')}:{getattr(roop.globals, 'video_quality', '')}",
            f"enc_fam={getattr(encoder, 'codec_family', '') if encoder is not None else ''}",
        ]
        h.update("|".join(parts).encode("utf-8"))
        for target in (getattr(self, "target_face_datas", None) or ()):
            emb = getattr(target, "normed_embedding", None)
            if emb is None and isinstance(target, dict):
                emb = target.get("normed_embedding")
            if emb is None:
                emb = getattr(target, "embedding", None)
            if emb is not None:
                h.update(np.asarray(emb, dtype=np.float32).tobytes())
        return h.hexdigest()

    def _splice_plan(self, source_video, target_video, frame_start, frame_end, fps, kx, *, stream=False):
        """Return a persisted, newly built, or streaming plan; stub interfaces cleanly select legacy mode."""
        self._prescan_cuts = frozenset()
        self._prescan_cuts_ready = False
        self._shot_cuts_tracker = None
        if (kx is None or kx.count <= 0 or not self._may_skip_faceless()
                or roop.globals.no_face_action not in (eNoFaceAction.USE_ORIGINAL_FRAME, eNoFaceAction.RETRY_ROTATED)
                or source_video.lower().endswith((".gif", ".webp"))):
            return None
        mode_setting = getattr(self.options, "splice_mode", getattr(roop.globals, "splice_mode", "auto"))
        apple_safe = bool(getattr(self.options, "apple_safe", getattr(roop.globals, "apple_safe", False)))
        try:
            mode, reason = splice_plan.compatibility(
                source_video, target_video, roop.globals.video_encoder,
                draft=bool(roop.globals.draft), splice_mode=mode_setting,
                no_face_action=roop.globals.no_face_action,
                skip_faceless=bool(getattr(roop.globals, "skip_faceless", False)),
                apple_safe=apple_safe)
        except NotImplementedError:
            return None
        if mode not in ("copy", "transcode"):
            return None

        root = Path(os.path.dirname(target_video)) / "parts" / Path(source_video).stem
        plan_path = root / "plan.json"
        progress_path = root / prescan.SCAN_PROGRESS_FILE
        try:
            source_info = prescan.source_fingerprint(source_video)
        except OSError:
            return None

        try:
            encoder = splice_merge.encoder_settings(
                source_video, target_video, roop.globals.video_encoder,
                quality=roop.globals.video_quality, draft=bool(roop.globals.draft),
                apple_safe=apple_safe)
        except NotImplementedError:
            encoder = None

        safe_bytes = np.asarray(kx.safe, dtype=np.int64).tobytes()
        safe_keys_digest = hashlib.sha256(safe_bytes).hexdigest()
        settings_digest = self._scan_settings_digest(fps, encoder)
        total_frames = max(0, frame_end - frame_start)

        resume_mask, resume_cuts = np.zeros(0, dtype=bool), []
        saved_valid = False
        try:
            saved = json.loads(plan_path.read_text("utf-8"))
            if not isinstance(saved, dict):
                raise ValueError("plan.json must be an object")
            digest_ok = saved.get("safe_keys_digest") in (None, "", safe_keys_digest)
            settings_ok = saved.get("settings_digest") in (None, "", settings_digest)
            valid = (saved.get("version") == 2 and saved.get("source") == source_info
                     and saved.get("frame_start") == frame_start and saved.get("frame_end") == frame_end
                     and saved.get("mode") == mode and digest_ok and settings_ok)
            if valid:
                decided = min(total_frames, max(0, int(saved.get("decided_until", 0))))
                saved_valid = (decided >= total_frames
                               or (decided > 0 and saved.get("mask_rle") is not None))
                plan_data = saved.get("plan") or saved
                if decided >= total_frames:
                    plan = splice_plan.Plan.from_json(plan_data)
                    if encoder is None and saved.get("encoder"):
                        encoder = splice_merge.EncoderSettings.from_json(saved["encoder"])
                    if encoder is not None:
                        self._prescan_cuts = frozenset(
                            frame_start + int(cut) for cut in (saved.get("cuts") or ())
                            if 0 < int(cut) < total_frames)
                        self._prescan_cuts_ready = True
                        self._stage("scan", "skipped", detail="Reused the saved segment plan")
                        return plan, encoder
                elif decided and saved.get("mask_rle") is not None:
                    resume_mask = splice_plan.decode_rle(saved["mask_rle"], decided)
                    resume_cuts = [int(c) for c in (saved.get("cuts") or ()) if 0 < int(c) <= decided]
        except (OSError, ValueError, TypeError, KeyError):
            saved_valid = False
            resume_mask, resume_cuts = np.zeros(0, dtype=bool), []

        saved_progress = prescan.load_scan_progress(
            progress_path, source=source_info, frame_start=frame_start, frame_end=frame_end,
            mode=mode, safe_keys_digest=safe_keys_digest,
            settings_digest=settings_digest, fps=fps)
        if saved_progress is not None:
            saved_valid = True
            if saved_progress.decided_until > len(resume_mask):
                resume_mask = saved_progress.mask
                resume_cuts = list(saved_progress.cuts)

        self._prescan_cuts = frozenset(
            frame_start + int(cut) for cut in resume_cuts if 0 < int(cut) < total_frames)

        if not saved_valid:
            # Segment checkpoints and partial scan prefixes belong to the exact
            # source and range signature. A mismatch must restart cleanly.
            for child in root.glob("seg-*"):
                shutil.rmtree(child, ignore_errors=True)
            progress_path.unlink(missing_ok=True)
            plan_path.unlink(missing_ok=True)
            if (root / "state.json").exists():
                self._write_segment_state(root, 0)

        if encoder is None:
            return None

        gate = Gate()
        builder = (splice_plan.PlanBuilder(frame_start, frame_end, kx, fps, mode, reason=reason)
                   if stream else None)

        def scan_worker(active_stream, in_background):
            cur_resume_mask = resume_mask.copy()
            cur_resume_cuts = list(resume_cuts)
            latest_mask = cur_resume_mask
            latest_cuts = cur_resume_cuts
            # Back up by TransNetV2's left-context window (25 frames) on long-video
            # resumes (>=50 decided frames) so shot-cut inference sees real preceding frames.
            context_frames = 25 if len(cur_resume_mask) >= 50 else 0
            scan_start = frame_start + len(cur_resume_mask) - context_frames
            decoded_tail = [0]

            def persist_prefix(combined_mask, combined_cuts):
                nonlocal latest_mask, latest_cuts
                prescan.save_scan_progress(progress_path, prescan.ScanProgress(
                    source=source_info, frame_start=frame_start, frame_end=frame_end,
                    decided_until=len(combined_mask), mask=combined_mask, cuts=combined_cuts,
                    mode=mode, safe_keys_digest=safe_keys_digest,
                    settings_digest=settings_digest, fps=fps))
                latest_mask, latest_cuts = combined_mask, combined_cuts
                gate.decided(combined_mask)
                if builder is not None and mode == "copy":
                    active_stream.push(builder.feed(combined_mask, frame_start + len(combined_mask)))

            try:
                if len(cur_resume_mask) < total_frames:
                    cuts_tracker = [Cuts(turn=_gpu_turn)]
                    self._shot_cuts_tracker = cuts_tracker[0]
                    self._shot_cuts_origin = scan_start

                    def on_progress(done, _total):
                        fresh_done = max(0, int(done) - context_frames)
                        decoded_tail[0] = max(decoded_tail[0], fresh_done)
                        overall_done = min(total_frames, len(cur_resume_mask) + fresh_done)
                        self._stage(
                            "scan", "running", overall_done / max(total_frames, 1),
                            f"Scanned {overall_done:,} / {total_frames:,} frames ({max(0, total_frames - overall_done):,} left)",
                            done=overall_done, total=total_frames)

                    def on_decided(tail_prefix):
                        raw_tail = np.asarray(tail_prefix, dtype=bool).reshape(-1)
                        if len(raw_tail) <= context_frames:
                            return
                        tail_arr = raw_tail[context_frames:]
                        combined_mask = (np.concatenate((cur_resume_mask, tail_arr))
                                         if len(cur_resume_mask) else tail_arr.copy())[:total_frames]
                        if len(combined_mask) <= len(latest_mask):
                            return
                        tail_cuts = [len(cur_resume_mask) + int(c) - context_frames
                                     for c in cuts_tracker[0].starts()
                                     if context_frames < int(c) <= len(raw_tail)]
                        persist_prefix(combined_mask, cur_resume_cuts + tail_cuts)

                    scan_result = None
                    fallback_needed = False
                    try:
                        scan_result = prescan.scan_video(
                            source_video, scan_start, frame_end, fps, self._face_probe(),
                            stopped=self._is_stopped, progress=on_progress,
                            cuts=cuts_tracker[0], decided=on_decided)
                    except NotImplementedError:
                        fallback_needed = True

                    if fallback_needed or (scan_result is None and not self._is_stopped()):
                        cur_resume_mask, cur_resume_cuts = latest_mask, latest_cuts
                        context_frames = 25 if len(cur_resume_mask) >= 50 else 0
                        scan_start = frame_start + len(cur_resume_mask) - context_frames
                        cuts_tracker[0] = Cuts(turn=_gpu_turn)
                        self._shot_cuts_tracker = cuts_tracker[0]
                        self._shot_cuts_origin = scan_start
                        found = prescan.scan(
                            (frame for frame, _ in self._frames(source_video, scan_start, frame_end, colour=False)),
                            self._face_probe(), frame_end - scan_start, fps,
                            stopped=self._is_stopped, progress=on_progress,
                            cuts=cuts_tracker[0], decided=on_decided)
                        if found is not None:
                            f_mask, f_cuts = found
                            scan_result = prescan.ScanResult(np.asarray(f_mask, dtype=bool), list(f_cuts), {})

                    if scan_result is None:
                        with self.lock:
                            self.stage_decode_counts["scan"] = max(
                                self.stage_decode_counts.get("scan", 0),
                                decoded_tail[0],
                                max(0, len(latest_mask) - len(resume_mask)))
                        active_stream.finish()
                        return

                    raw_tail_mask = np.asarray(scan_result.mask, dtype=bool).reshape(-1)
                    tail_mask = raw_tail_mask[context_frames:]
                    mask = (np.concatenate((cur_resume_mask, tail_mask))
                            if len(cur_resume_mask) else tail_mask)
                    if total_frames:
                        mask = mask[:total_frames]
                    with self.lock:
                        self.stage_decode_counts["scan"] = (
                            len(tail_mask) + max(0, len(cur_resume_mask) - len(resume_mask)))
                    cuts = cur_resume_cuts + [
                        len(cur_resume_mask) + int(cut) - context_frames
                        for cut in scan_result.cuts if int(cut) > context_frames
                    ]
                    self._prescan_cuts = frozenset(frame_start + int(cut) for cut in cuts)
                    self._prescan_cuts_ready = True
                else:
                    mask = cur_resume_mask[:total_frames]
                    cuts = list(cur_resume_cuts)
                    self._prescan_cuts = frozenset(frame_start + int(cut) for cut in cuts)
                    self._prescan_cuts_ready = True
                    with self.lock:
                        self.stage_decode_counts["scan"] = 0

                if len(mask) > len(latest_mask):
                    prescan.save_scan_progress(progress_path, prescan.ScanProgress(
                        source=source_info, frame_start=frame_start, frame_end=frame_end,
                        decided_until=len(mask), mask=mask, cuts=cuts,
                        mode=mode, safe_keys_digest=safe_keys_digest,
                        settings_digest=settings_digest, fps=fps))
                    latest_mask, latest_cuts = mask, cuts

                if self._is_stopped():
                    active_stream.finish()
                    return

                if builder is not None:
                    if mode == "copy":
                        final_plan, tail_segments = builder.finish_with_tail(mask)
                    else:
                        final_plan = builder.finish(mask)
                        tail_segments = ()
                else:
                    final_plan = splice_plan.build_plan(mask, frame_start, frame_end, kx, fps, mode, reason=reason)
                    tail_segments = ()

                gate.decided(self._plan_ai_mask(final_plan))
                gate.finish()

                record = {
                    "version": 2,
                    "source": source_info,
                    "frame_start": frame_start,
                    "frame_end": frame_end,
                    "mode": mode,
                    "reason": reason,
                    "decided_until": len(mask),
                    "mask_rle": splice_plan.encode_rle(mask),
                    "cuts": [int(cut) for cut in cuts],
                    "safe_keys_digest": safe_keys_digest,
                    "settings_digest": settings_digest,
                    "encoder": encoder.to_json(),
                    "plan": final_plan.to_json(),
                }
                self._atomic_json(plan_path, record)
                self._scan_completed = True
                self._stage("scan", "done", 1, f"Built {len(final_plan.encode_segments())} encode segment(s)",
                            done=total_frames, total=total_frames)
                active_stream.finish(plan=final_plan, tail_segments=tail_segments)
            except NotImplementedError as exc:
                active_stream.finish(error=exc)
            except Exception as exc:
                if in_background:
                    self._fail(exc)
                    self._stage("scan", "failed", detail=str(exc))
                active_stream.finish(error=exc)
            finally:
                self._scan_running = False
                gate.finish()
                active_stream.finish()

        scan_stream = self._SpliceScanStream(
            frame_start=frame_start, frame_end=frame_end, mode=mode, reason=reason,
            gate=gate, resume_count=len(resume_mask), total_frames=total_frames, start_fn=scan_worker)
        if len(resume_mask):
            gate.decided(resume_mask.copy())
            if builder is not None and mode == "copy":
                scan_stream.push(builder.feed(resume_mask, frame_start + len(resume_mask)))
        if stream and mode == "transcode" and total_frames > 0:
            scan_stream.push([splice_plan.Segment("encode", frame_start, frame_end)])

        if stream:
            return scan_stream, encoder

        self._stage("scan", "running", len(resume_mask) / max(total_frames, 1),
                    done=len(resume_mask), total=total_frames)
        scan_stream.run_sync()
        if isinstance(scan_stream.error, NotImplementedError):
            return None
        if scan_stream.error is not None:
            raise scan_stream.error
        if scan_stream.plan is None:
            return None
        return scan_stream.plan, encoder


    def _segment_writer(self, path, size, fps, encoder):
        kwargs = {"codec": getattr(encoder, "codec", roop.globals.video_encoder),
                  "crf": roop.globals.video_quality, "audiofile": None}
        parameters = inspect.signature(FFMPEG_VideoWriter).parameters.values()
        if any(parameter.name == "encoder_settings" or parameter.kind == inspect.Parameter.VAR_KEYWORD
               for parameter in parameters):
            kwargs["encoder_settings"] = encoder
        return FFMPEG_VideoWriter(path, size, fps, **kwargs)


    def _write_segment_state(self, root, frames, done=False):
        self._atomic_json(Path(root) / "state.json", {
            "frames": max(0, int(frames)), "parts": [], "done": bool(done), "version": 2,
        })

    @staticmethod
    def _cleanup_completed_segments(root, output_dir):
        """Keep server-job segments until its caller verifies the joined output."""
        if Path(output_dir, "job.json").is_file():
            return
        for child in Path(root).glob("seg-*"):
            shutil.rmtree(child, ignore_errors=True)


    def _run_splice_segments(self, source_video, target_video, frame_start, frame_end, fps, threads,
                             skip_audio, paints, plan, encoder, kx, size):
        root = Path(os.path.dirname(target_video)) / "parts" / Path(source_video).stem
        root.mkdir(parents=True, exist_ok=True)
        streaming = isinstance(plan, self._SpliceScanStream)
        stream = plan if streaming else None
        self._active_plan, self._active_key_index = plan, kx
        self._segment_state_root = root
        self.mask_start = frame_start
        if streaming:
            self.gate = stream.gate
            self._scan_running = True
        else:
            self.gate = Gate()
            self.gate.decided(self._plan_ai_mask(plan))
            self.gate.finish()
        self.last_splice_report = None
        existing_kept = 0
        try:
            saved_state = json.loads((root / "state.json").read_text("utf-8"))
            if isinstance(saved_state, dict) and not saved_state.get("done"):
                existing_kept = max(0, int(saved_state.get("frames", 0)))
        except (OSError, ValueError, TypeError):
            existing_kept = 0
        segment_parts, prefix = {}, 0
        all_complete = True
        try:
            try:
                if streaming:
                    self._stage("scan", "running",
                                stream.resume_count / max(stream.total_frames, 1),
                                done=stream.resume_count, total=stream.total_frames)
                    stream.start()
                segments_iter = stream.iter_segments(self._is_stopped) if streaming else iter(plan.segments)
                for segment in segments_iter:
                    if self._is_stopped():
                        all_complete = False
                        break
                    if segment.kind == "copy":
                        prefix += segment.length
                        self._write_segment_state(root, max(existing_kept, prefix))
                        if self.progress_gradio is not None:
                            self.progress_gradio((self.frames_before + prefix, self.total_frames),
                                                 desc="Processing", total=self.total_frames, unit="frames")
                        continue

                    stem = f"{Path(source_video).stem}/seg-{segment.first:08d}"
                    parts = Parts(os.path.dirname(target_video), stem,
                                  lambda path: self._segment_writer(path, size, fps, encoder))
                    before = prefix
                    if parts.frames < segment.length and not self._is_stopped():
                        self._progress_offset = before
                        self._swap_rest(parts, source_video, segment.first, segment.end, threads, paints, segment_mode=True)
                    else:
                        parts.close()
                    local_done = min(parts.frames, segment.length)
                    prefix += local_done
                    if local_done == segment.length:
                        segment_parts[segment.first] = [parts.folder / part["file"] for part in parts.state["parts"] if part.get("file")]
                        last = parts.last()
                        if last:
                            self.met_before = [{**person, "identity": np.float32(person["identity"])}
                                               for person in last.get("people", ()) if person.get("identity") is not None]
                    else:
                        all_complete = False
                    self._write_segment_state(root, max(existing_kept, prefix))
                    if local_done < segment.length:
                        break
            finally:
                self._progress_offset = 0
                if streaming:
                    stream.join()
                self._scan_running = False

            if streaming and isinstance(stream.error, NotImplementedError):
                for child in root.glob("seg-*"):
                    shutil.rmtree(child, ignore_errors=True)
                (root / "plan.json").unlink(missing_ok=True)
                (root / prescan.SCAN_PROGRESS_FILE).unlink(missing_ok=True)
                self._write_segment_state(root, 0)
                return False

            err = (stream.error if streaming and stream.error is not None else self.worker_error)
            if err is not None:
                raise RuntimeError(f"Video processing failed: {err}") from err

            final_plan = stream.plan if streaming else plan
            if self._is_stopped() or final_plan is None or not all_complete or prefix != frame_end - frame_start:
                return True
            try:
                self._stage("swap", "done", 1.0,
                            f"Swapped {self.total_frames:,} / {self.total_frames:,} frames")
                self._stage("finalize", "running", 0.0, "Assembling swapped segments...")
                report, spans = splice_merge.merge(
                    source_video, final_plan, segment_parts, target_video, kx, encoder,
                    keep_audio=False, quality=roop.globals.video_quality, work_dir=root,
                    on_progress=lambda done, total, detail: self._stage(
                        "finalize", "running", done / max(1, total) * 0.85,
                        detail, done=done, total=total))
            except NotImplementedError:
                # Day-0 compatibility: discard segment checkpoints and let the
                # established full-frame writer produce the output.
                for child in root.glob("seg-*"):
                    shutil.rmtree(child, ignore_errors=True)
                (root / "plan.json").unlink(missing_ok=True)
                (root / prescan.SCAN_PROGRESS_FILE).unlink(missing_ok=True)
                self._write_segment_state(root, 0)
                return False
            self.last_splice_report = report
            self.sound_spans = list(spans or [])
            self.skipped_frame_indices = []
            self._write_segment_state(root, frame_end - frame_start, done=True)
            report_data = report.to_json() if hasattr(report, "to_json") else report
            roop.globals.last_splice_report = report_data
            self._stage("finalize", "running", 0.85, "Merged video; checking output...", report_data)
            # Server jobs verify the joined output after Engine.run returns, so keep
            # the checkpoints until that verification accepts or rejects the file.
            self._cleanup_completed_segments(root, os.path.dirname(target_video))
            return True
        finally:
            self._clear_splice_context()


    def run_batch_inmem(self, source_video, target_video, frame_start, frame_end, fps, threads:int = 1, skip_audio=False, paints=()):
        self.skipped_frame_indices = []     # those of the video before would cut the sound of this one
        self.sound_spans = []       # the seconds of the input that the result shows
        self.last_splice_report = None
        self._scan_completed = False
        self.stage_decode_counts = {"scan": 0, "prepass": 0, "swap": 0}
        kx = None
        try:
            kx = frame_times.key_index(source_video)
        except NotImplementedError:
            pass
        if kx is not None and kx.count > 0:
            frame_end = min(frame_end, kx.count)
        frame_end = max(frame_start, frame_end)
        animation_last_duration = None
        suffix = source_video.lower()
        if suffix.endswith(('.gif', '.webp')):
            from roop.image import open_image
            try:
                fmt = "WEBP" if suffix.endswith('.webp') else "GIF"
                with open_image(source_video, formats=(fmt,)) as img:
                    width, height = img.width, img.height
                    total = getattr(img, "n_frames", 1)
                    selected_end = min(frame_end, total) if frame_end > frame_start else total
                    if selected_end > frame_start:
                        img.seek(selected_end - 1)
                        img.load()
                        duration = img.info.get("duration")
                        if isinstance(duration, (int, float)) and duration > 0:
                            animation_last_duration = duration / 1000.0
                        else:
                            animation_last_duration = 0.1
                frame_count = max(0, selected_end - frame_start)
                if roop.globals.draft and width > 0 and height > 0:
                    width, height = draft_size(width, height)
            except Exception:
                width, height, frame_count = 0, 0, 0
        else:
            cap = cv2.VideoCapture(source_video)
            frame_count = frame_end - frame_start
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            cap.release()
            if roop.globals.draft:
                width, height = draft_size(width, height)

        processed_resolution = None
        for p in self.processors:
            if hasattr(p, 'getProcessedResolution'):
                processed_resolution = p.getProcessedResolution(width, height)
                print(f"Processed resolution: {processed_resolution}")
        if processed_resolution is not None:
            width, height = processed_resolution

        self.total_frames = frame_count
        self.num_threads = threads
        splice_params = inspect.signature(self._splice_plan).parameters
        context = (self._splice_plan(source_video, target_video, frame_start, frame_end, fps, kx, stream=True)
                   if "stream" in splice_params else
                   self._splice_plan(source_video, target_video, frame_start, frame_end, fps, kx))
        if context is not None:
            plan, encoder = context
            if self._run_splice_segments(source_video, target_video, frame_start, frame_end, fps, threads,
                                         skip_audio, paints, plan, encoder, kx, (width, height)):
                return

        self._active_plan = None
        self._active_key_index = None
        parts = Parts(os.path.dirname(target_video), Path(source_video).stem, lambda path: FFMPEG_VideoWriter(
            path, (width, height), fps, codec=roop.globals.video_encoder, crf=roop.globals.video_quality, audiofile=None))
        if parts.frames < frame_count:
            self._swap_rest(parts, source_video, frame_start, frame_end, threads, paints)
        self.skipped_frame_indices = parts.dropped()
        if roop.globals.processing:
            last_duration = animation_last_duration
            if kx is not None and kx.count and frame_end > frame_start:
                if frame_end < kx.count:
                    ticks = int(kx.pts[frame_end]) - int(kx.pts[frame_end - 1])
                else:
                    ticks = getattr(kx, "last_duration", None)
                if ticks and ticks > 0:
                    last_duration = int(ticks) * float(kx.time_base)
            self.sound_spans = parts.join(run_ffmpeg, target_video, fps, frame_start,
                                          last_duration=last_duration)


    def _swap_rest(self, parts, source_video, frame_start, frame_end, threads, paints, segment_mode=False):
        """Swap and write everything that is not in `parts` yet."""
        warm_up = min(WARM_UP, parts.frames)
        begin, counted_from = frame_start + parts.frames - warm_up, None
        previous_people = self.met_before if segment_mode else []
        self.met_before, self.first_track = previous_people, None
        self.num_failed_frames += parts.failed()
        if parts.frames:
            before = parts.last()
            self.met_before = [{**one, "identity": np.float32(one["identity"])} for one in before["people"]]
            # In some files a jump does not land on the right frame.
            seen = None
            for seen, _ in self._frames(source_video, begin, begin + warm_up):
                pass
            if seen is None or fingerprint(seen) != before["check"]:
                counted_from = frame_start

        if self._active_plan is None:
            self.gate, self.mask_start = None, frame_start
        scanner = None
        if self._active_plan is None and self._may_skip_faceless():
            self.gate = Gate()
            scanner = Thread(target=self._scan_faceless, args=(source_video, frame_start, frame_end, self.gate))
        elif self._active_plan is not None:
            if not self._scan_completed and not getattr(self, "_scan_running", False):
                self._stage('scan', 'skipped', detail='Using the persisted segment plan')
        else:
            self._stage('scan', 'skipped', detail='Every frame is searched')
        records = follower = None
        if len(self.input_face_datas) > 0 and roop.globals.processing:
            records = Ahead()
            follower = Thread(target=self._prepass, args=(source_video, begin, frame_end, counted_from, records))
        else:
            self._stage('prepass', 'skipped', detail='There is nobody to look for')
        if not roop.globals.processing:
            parts.close()
            if self.worker_error is not None:
                raise RuntimeError(f'Video processing failed: {self.worker_error}') from self.worker_error
            return
        self._stage('swap', 'running')

        # Both queues are short: they bound how many pictures are in memory.
        frames, results, times = Queue(4), Queue(threads + 2), deque()
        progress_bar_format = '{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}{postfix}]'
        with tqdm(total=self.total_frames, initial=min(self.total_frames, self._progress_offset + parts.frames), desc='Processing', unit='frames', dynamic_ncols=True, bar_format=progress_bar_format) as progress:
            reader = Thread(target=self._read_frames,
                            args=(source_video, begin, frame_end, frames, times, counted_from),
                            kwargs={"colour": True, "stage": "swap"})
            writer = Thread(target=self._write_frames, args=(results, times, parts, warm_up, lambda: self.update_progress(progress)))
            if scanner is not None:
                scanner.start()
            if follower is not None:
                follower.start()
            reader.start()
            writer.start()
            self._swap_frames(frames, results, records, threads, paints, begin, begin + warm_up)
            writer.join()
            reader.join()
            if follower is not None:
                follower.join()
            if scanner is not None:
                scanner.join()
        try:
            parts.close()       # what was done before a stop or an error stays
        except Exception as exc:
            self._fail(exc)
        if self.worker_error is not None:
            raise RuntimeError(f'Video processing failed: {self.worker_error}') from self.worker_error


    @staticmethod
    def _stage(stage, state, progress=None, detail='', stats=None, done=None, total=None):
        tell = getattr(roop.globals, 'on_stage', None)
        if tell is not None:
            tell(stage, state, progress, detail, stats, done=done, total=total)


    def _may_skip_faceless(self):
        """Only when a frame without a face comes out as it went in."""
        return (getattr(roop.globals, 'skip_faceless', False) and len(self.input_face_datas) > 0
                and roop.globals.no_face_action in (eNoFaceAction.USE_ORIGINAL_FRAME, eNoFaceAction.RETRY_ROTATED))


    def _face_probe(self):
        """has_face(picture) for the scan: is there anyone here that might be swapped?"""
        targets = ([target.embedding for target in self.target_face_datas]
                   if self.options.swap_mode == 'selected' else [])
        limit = self.options.face_distance_threshold + 0.12     # a sample may show the person badly
        turns = [None]
        if roop.globals.no_face_action == eNoFaceAction.RETRY_ROTATED and not getattr(roop.globals, 'autorotate_faces', False):
            turns += [rotate_clockwise, rotate_anticlockwise]
        skip = self._unused_models()

        turned = getattr(roop.globals, 'autorotate_faces', False)
        threshold = getattr(roop.globals, 'det_score_threshold', 0.5) * SCAN_SHARE

        def has_face(picture):
            token, started = self._pipeline_start("scan")
            try:
                return search(picture)
            finally:
                self._pipeline_finish(token, "scan", started)

        def search(picture):
            if not targets:     # anyone will do: the detector alone answers that
                try:
                    with self.meter.turn(_gpu_turn()):
                        found = anyone(get_face_analyser(), picture, threshold, turned or len(turns) > 1)
                        if found is None:       # doubtful hits: measure them as the swap would
                            faces = get_all_faces_auto(picture, lenient=True, skip=skip | {'recognition'})
                            found = True if faces is None else bool(faces)
                        return found
                except Exception as exc:
                    print(f'[ProcessMgr] The search failed: {exc!r}')
                    return True     # swap rather than guess
            for turn in turns:
                with self.meter.turn(_gpu_turn()):
                    faces = get_all_faces_auto(picture if turn is None else np.ascontiguousarray(turn(picture)),
                                               lenient=True, skip=skip)
                if faces is None:
                    return True     # the search failed: swap rather than guess
                if any(face.get('embedding') is None
                       or min(compute_cosine_distance(one, face.embedding) for one in targets) <= limit
                       for face in faces):
                    return True
            return False
        return has_face


    def _scan_faceless(self, source_video, frame_start, frame_end, gate):
        """Stage 1, telling `gate` which frames to swap as soon as it knows."""
        total = frame_end - frame_start
        self._stage('scan', 'running', 0, done=0, total=total)
        try:
            cap = cv2.VideoCapture(source_video)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25
            cap.release()
            self._prescan_cuts = frozenset()
            self._prescan_cuts_ready = False
            cuts = Cuts(turn=_gpu_turn)
            self._shot_cuts_tracker = cuts
            self._shot_cuts_origin = frame_start
            def scan_frames():
                mark = telemetry.now()
                for frame, _ in self._frames(source_video, frame_start, frame_end, colour=False):
                    self.meter.add("decode_scan", telemetry.now() - mark)
                    self.stage_decode_counts["scan"] += 1
                    yield frame
                    mark = telemetry.now()

            found = scan(scan_frames(), self._face_probe(), total, fps,
                         stopped=lambda: not roop.globals.processing, decided=gate.decided,
                         cuts=cuts,
                         progress=lambda done, of: self._stage(
                             'scan', 'running', done / max(of, 1),
                             f'Scanned {done:,} / {of:,} frames ({max(0, of - done):,} left)',
                             done=done, total=of))
            if found is not None:
                mask, cuts = found
                self._prescan_cuts = frozenset(frame_start + int(cut) for cut in cuts)
                self._prescan_cuts_ready = True
                active = int(mask.sum())
                self.scanned.append({'ranges': len(ranges_of(mask)), 'active': active, 'total': len(mask),
                                     'shots': len(cuts) + 1})
                self._stage('scan', 'done', 1,
                            f'{len(cuts) + 1} shot(s), {len(mask) - active:,} of {len(mask):,} frames have no face to swap',
                            self.scanned[-1], done=len(mask), total=len(mask))
        except Exception as exc:
            print(f'[ProcessMgr] The scan failed, every remaining frame is searched: {exc!r}')
            self._stage('scan', 'failed', detail='Every frame is searched')
        finally:
            gate.finish()


    def update_progress(self, progress: Any = None) -> None:
        memory_usage = _PROCESS.memory_info().rss / 1024 / 1024 / 1024
        progress.set_postfix({
            'memory_usage': '{:.2f}'.format(memory_usage).zfill(5) + 'GB',
            'execution_threads': self.num_threads
        })
        progress.update(1)
        if self.progress_gradio is not None:
            self.progress_gradio((self.frames_before + progress.n, self.total_frames),
                                 desc='Processing', total=self.total_frames, unit='frames')


    def process_frame(self, frame:Frame, chosen=None, paints=(), number=0):
        """Swap one frame. In a video `chosen` holds the [(face set, face)] to
        swap and the number of faces in the picture, found beforehand. Otherwise
        `paints` are the painted masks and `number` is that of the frame in its file."""
        if self._preview_is_cancelled():
            return frame
        if len(self.input_face_datas) < 1:
            return frame
        in_video = chosen is not None
        if in_video:
            pairs, num_faces = chosen or ([], 0)
            num_swapped = len(pairs)
            result = self._swap_chosen(frame, pairs) if pairs else frame
        else:
            num_faces, num_swapped, result = self.swap_faces(frame, paints, number)
        if self._preview_is_cancelled():
            return frame
        if num_swapped > 0:
            self.num_frames_no_face = 0
            self.last_swapped_frame = None if in_video else result.copy()
            return result
        action = roop.globals.no_face_action
        if action == eNoFaceAction.USE_LAST_SWAPPED:
            if in_video:
                return REUSE_LAST
            if self.last_swapped_frame is not None and self.num_frames_no_face < self.options.max_num_reuse_frame:
                self.num_frames_no_face += 1
                return self.last_swapped_frame.copy()
        elif action == eNoFaceAction.SKIP_FRAME_IF_DISSIMILAR:
            # Drop frames that only show other people, keep frames without anyone.
            return None if num_faces > 0 else frame
        elif action == eNoFaceAction.SKIP_FRAME:
            return None
        elif action == eNoFaceAction.RETRY_ROTATED and not getattr(roop.globals, 'autorotate_faces', False):
            return self.retry_rotated(frame, paints, number)
        return frame

    def retry_rotated(self, frame, paints=(), number=0):
        """Only for upright detection: the search at any angle has looked there already."""
        for turn, back in ((rotate_clockwise, rotate_anticlockwise), (rotate_anticlockwise, rotate_clockwise)):
            if self._preview_is_cancelled():
                return frame
            _, num_swapped, result = self.swap_faces(np.ascontiguousarray(turn(frame)), paints, number)
            if self._preview_is_cancelled():
                return frame
            if num_swapped > 0:
                return np.ascontiguousarray(back(result))
        return frame

    def _preview_is_cancelled(self):
        cancelled = self._preview_cancelled
        return cancelled is not None and cancelled()


    def _unused_models(self):
        """Analysis that nothing needs with the current options."""
        needed = {'recognition'}  # keeps the tracks of different people apart
        if any(getattr(self.options, name, False) for name in ('use_3d_recon', 'use_source_bank', 'use_frontalization')):
            needed.add('landmark_3d_68')
        if (self.options.restore_original_mouth or getattr(self.options, 'inner_mouth_blend', 0.0) > 0
                or getattr(self.options, 'expression_strength', 0.0) > 0 or get_face_analyser().landmarker is None
                or 'dmdnet' in self.options.processors):
            needed.add('landmark_2d_106')
        return {'recognition', 'landmark_3d_68', 'landmark_2d_106'} - needed


    def find_faces(self, frame, skip=(), side_by_side=map):
        lenient = roop.globals.no_face_action == eNoFaceAction.RETRY_ROTATED
        faces = get_all_faces_auto(frame, lenient=lenient, skip=skip, side_by_side=side_by_side,
                                   cancelled=self._preview_cancelled)
        if faces is None:
            raise RuntimeError('[ProcessMgr] Face detection failed; the frame could not be classified')
        return faces


    def swap_faces(self, frame, paints=(), number=0):
        """(faces in the picture, faces swapped, picture) for a picture on its own."""
        token, analysis_started = self._pipeline_start("analysis")
        try:
            faces = self.find_faces(frame, self._unused_models())
            # Temporal hint: if detection failed, retry each last-known face region.
            if not faces and self.last_found_bboxes is not None:
                faces = [f for f in (_detect_face_in_roi(frame, bbox) for bbox in self.last_found_bboxes) if f is not None]
        finally:
            self._pipeline_finish(token, "analysis", analysis_started)
        if self._preview_is_cancelled():
            return 0, 0, frame
        if self._preview_is_cancelled():
            return 0, 0, frame
        if not faces:
            return 0, 0, frame
        self.last_found_bboxes = np.array([f.bbox for f in faces])
        pairs = self._choose(faces)
        for person, paint in match_paint(paints, [face.get('embedding') for face in faces]).items():
            faces[person]['paint'] = paints[paint].at(number)
        if self._preview_is_cancelled():
            return len(faces), 0, frame
        return len(faces), len(pairs), self._swap_chosen(frame, pairs) if pairs else frame


    def _choose(self, faces):
        """[(face set, face)] to swap. `faces` go from left to right."""
        mode, chosen = self.options.swap_mode, self.options.selected_index
        if mode == "first":
            return [(chosen, faces[0])] if 0 <= chosen < len(self.input_face_datas) else []
        if mode == "all":
            return [(chosen, face) for face in faces] if 0 <= chosen < len(self.input_face_datas) else []
        if mode == "all_input":
            return list(enumerate(faces[:len(self.input_face_datas)]))
        distances = [[compute_cosine_distance(target.embedding, face.embedding) for face in faces]
                     for target in self.target_face_datas]
        return [(index, faces[i]) for index, i in self._match(distances)]


    def _match(self, distances):
        """[(face set, column)] for distances[target][person]: every target goes
        to the most similar person, and every person is used once."""
        return [(index, person) for _, index, person in self._match_with_target(distances)]


    def _match_with_target(self, distances):
        """[(target, face set, column)] for distances[target][person]."""
        single = len(self.target_face_datas) == 1
        pairs, used = [], set()
        ranked = sorted((d, t, p) for t, row in enumerate(distances) for p, d in enumerate(row))
        done = set()
        for distance, target, person in ranked:
            if distance > self.options.face_distance_threshold or target in done or person in used:
                continue
            index = self.options.selected_index if single else target
            if 0 <= index < len(self.input_face_datas):
                pairs.append((target, index, person))
                done.add(target)
                used.add(person)
        return pairs


    def _choose_tracked(self, tracked, tracker):
        """Like _choose, but decided per person: ([(face set, face)], faces in the picture)."""
        mode = self.options.swap_mode
        if not tracked:
            return [], 0
        if mode == "all":
            pairs = self._choose([face for _, face in tracked])
        elif mode == "first":
            # Stay with the same person when others walk past on the left.
            if self.first_track not in tracker.tracks:
                known = self._met_before(tracked, lambda one: one["first"])
                self.first_track = next(iter(known), None) or min(tracked, key=lambda pair: pair[1].bbox[0])[0]
            if 0 <= self.options.selected_index < len(self.input_face_datas):
                pairs = [(self.options.selected_index, face) for track, face in tracked if track is self.first_track]
            else:
                pairs = []
        elif mode == "all_input":
            for track, one in self._met_before(tracked, lambda one: one["choice"] is not None).items():
                if track.choice is None and one["choice"] not in {t.choice for t in tracker.tracks}:
                    track.choice = one["choice"]
            for track, _ in sorted(tracked, key=lambda pair: pair[1].bbox[0]):
                if track.choice is None:
                    taken = {t.choice for t in tracker.tracks}
                    track.choice = next(i for i in range(len(tracker.tracks) + 1) if i not in taken)
            pairs = [(track.choice, face) for track, face in tracked if 0 <= track.choice < len(self.input_face_datas)]
        else:
            # The identity of a track comes from its well visible frames, so it
            # still holds when the head is turned too far to recognise.
            known = [track.identity if track.identity is not None else face.embedding for track, face in tracked]
            distances = [[compute_cosine_distance(target.embedding, one) - (0.1 if track.choice == t else 0)
                          for (track, _), one in zip(tracked, known)] for t, target in enumerate(self.target_face_datas)]
            pairs = []
            for target_idx, index, person in self._match_with_target(distances):
                track, face = tracked[person]
                track.choice = target_idx
                pairs.append((index, face))
        return pairs, len(tracked)


    def _met_before(self, tracked, wanted):
        """{track: what is known about this person from before the video was stopped}, the surest first."""
        known = [one for one in self.met_before if wanted(one)]
        pairs = sorted((compute_cosine_distance(one["identity"], track.identity), i, j) for i, one in enumerate(known)
                       for j, (track, _) in enumerate(tracked) if track.identity is not None)
        found = {}
        for distance, i, j in pairs:
            if distance <= MET_BEFORE and tracked[j][0] not in found and not any(known[i] is one for one in found.values()):
                found[tracked[j][0]] = known[i]
        return found


    @staticmethod
    def _paint_tracked(tracked, paints, number):
        """Give every person in frame `number` the mask that was painted on them."""
        before = {person: track.paint for person, (track, _) in enumerate(tracked)}
        found = match_paint(paints, [face.get('embedding') if track.identity is None else track.identity
                                     for track, face in tracked], before)
        for person, (track, face) in enumerate(tracked):
            track.paint = found.get(person)
            if track.paint is not None:
                face['paint'] = paints[track.paint].at(number)


    def _link_faces(self, tracked, chosen):
        """Tie each face to swap to the same swap in the frame before, for `steady`."""
        links = {}
        for index, face in chosen[0]:
            track = next(track for track, one in tracked if one is face)
            links[track.number, index] = face['steady'] = Link(self.last_links.get((track.number, index)))
        self.last_links = links
        return list(links.values())


    def _face_bounds(self, face, frame_shape):
        """Conservative pixel box enclosing everything process_face reads or writes."""
        swap_p = next((p for p in self.processors if p.type == 'swap'), None)
        model_output_size = getattr(swap_p, 'model_output_size', 128)
        subsample_size = max(self.options.subsample_size, model_output_size)
        M = self.crop_matrix(face, subsample_size)
        scale = scale_of(M)
        if scale < 1e-3:
            return None
        back = cv2.invertAffineTransform(M)
        corners = move([[0, 0], [subsample_size, 0], [subsample_size, subsample_size], [0, subsample_size]], back)
        frame_h, frame_w = frame_shape[:2]
        min_factor = min(1.0, (256 if roop.globals.draft else 512) / subsample_size)
        pad = np.ceil(2 / (scale * min_factor) + 0.5 / scale) + 4
        x0, y0 = np.clip(np.floor(corners.min(0) - pad), 0, [frame_w, frame_h]).astype(int)
        x1, y1 = np.clip(np.ceil(corners.max(0) + pad), 0, [frame_w, frame_h]).astype(int)
        return (int(x0), int(y0), int(x1), int(y1))

    def _swap_chosen(self, frame, pairs):
        temp_frame = frame.copy()
        parallel = (
            len(pairs) >= 2
            and self._face_pool is not None
            and _gpu_turn() is not _gpu_lock
            and not getattr(self.options, 'restore_original_mouth', False)
            and getattr(self.options, 'inner_mouth_blend', 0.0) <= 0.0
            and (not getattr(self.options, 'steady_video', False) or len(pairs) <= 4)
        )
        if parallel:
            boxes = [self._face_bounds(face, temp_frame.shape) for _, face in pairs]
            if (any(b is None for b in boxes)
                    or any(_boxes_overlap(boxes[i], boxes[j]) for i in range(len(boxes)) for j in range(i + 1, len(boxes)))):
                parallel = False
        if not parallel:
            for index, face in pairs:
                if self._preview_is_cancelled():
                    return frame
                temp_frame = self.process_face(index, face, temp_frame)
                if self._preview_is_cancelled():
                    return frame
            return temp_frame
        futures = [self._face_pool.submit(self.process_face, index, face, temp_frame) for index, face in pairs[1:]]
        error = None
        try:
            self.process_face(pairs[0][0], pairs[0][1], temp_frame)
        except Exception as exc:
            error = exc
        for future in futures:
            try:
                future.result()
            except Exception as exc:
                if error is None:
                    error = exc
        if error is not None:
            raise error
        return temp_frame


    @staticmethod
    def _has_cuda_runner(session):
        backend = getattr(session, 'fast', session)
        return callable(getattr(backend, 'run_cuda', None))


    def _gpu_models_supported(self, subsample_size, frontal_matrix):
        """Whether Swap -> Mask -> Enhance can stay GPU-resident on CUDA tensors."""
        from roop.gpu_composite import gpu_composite_available

        if not gpu_composite_available() or subsample_size < 256 or frontal_matrix is not None:
            return False
        if (getattr(self.options, 'expression_strength', 0.0) > 0.0
                and self.expression_driving_data is not None):
            return False

        swappers = [processor for processor in self.processors if processor.type == 'swap']
        if len(swappers) != 1 or not callable(getattr(swappers[0], 'Run_cuda', None)):
            return False
        swap_session = getattr(swappers[0], 'session', None)
        if swap_session is None or not self._has_cuda_runner(swap_session):
            return False
        for processor in self.processors:
            if processor.type == 'mask':
                sessions = getattr(processor, 'sessions', ())
                if (not callable(getattr(processor, 'Run_cuda', None)) or not sessions
                        or not all(self._has_cuda_runner(session) for session in sessions)):
                    return False
            elif processor.type == 'enhance':
                sessions = getattr(processor, 'sessions', {})
                needed = (256, 1024) if getattr(processor, 'model', None) == 'zero' else (
                    (int(getattr(processor, 'model', 512)),)
                    if str(getattr(processor, 'model', '512')).isdigit() else ())
                if (not callable(getattr(processor, 'Run_cuda', None)) or not needed
                        or any(size not in sessions or not self._has_cuda_runner(sessions[size]) for size in needed)):
                    return False
            elif processor.type != 'swap':
                return False
        return True

    def _gpu_pipeline_supported(self, target_face, paint, subsample_size, frontal_matrix):
        """Compatibility helper: True when both models and paste stay on tensors."""
        if not self._gpu_models_supported(subsample_size, frontal_matrix) or paint is not None:
            return False
        if (getattr(self.options, 'restore_original_mouth', False)
                or getattr(self.options, 'inner_mouth_blend', 0.0) > 0.0):
            return False
        landmark_106 = getattr(target_face, 'landmark_2d_106', None)
        landmark_68 = target_face.get('landmark_68') if hasattr(target_face, 'get') else None
        kps = target_face.get('kps') if hasattr(target_face, 'get') else getattr(target_face, 'kps', None)
        steady_link = target_face.get('steady') if hasattr(target_face, 'get') else None
        return landmark_106 is None and landmark_68 is None and kps is None and steady_link is None


    def process_face(self, face_index, target_face:Face, frame:Frame):
        # Every step below works in the upright face, whatever its angle in the
        # picture: one warp out of the untouched frame and one back into it.

        enhanced_frame = None
        paint = target_face.get('paint') if isinstance(target_face, dict) else None
        # inputface is assigned after pose computation below (supports source bank)
        inputface = None

        # ── Model output size (inswapper uses 128 × 128) ─────────────────────
        swap_p = next((p for p in self.processors if p.type == 'swap'), None)
        model_output_size = getattr(swap_p, 'model_output_size', 128)

        subsample_size = self.options.subsample_size
        # Ensure subsample_size is an integer multiple of model_output_size
        if subsample_size < model_output_size:
            subsample_size = model_output_size
        else:
            subsample_size = (subsample_size // model_output_size) * model_output_size
        subsample_total = subsample_size // model_output_size

        # A tracked face brings its smoothed position along.
        M = self.crop_matrix(target_face, subsample_size)
        aligned_img = warp_shrinking(frame, M, (subsample_size, subsample_size))
        fake_frame = aligned_img
        target_face.matrix = M

        # ── Shared landmark / pose computation ────────────────────────────────
        # Computed once and reused by source-bank selection, 3D recon, and
        # frontalization.  Guards against missing landmark_3d_68 gracefully.
        import math as _math
        tgt_lm68_crop = None
        tgt_yaw_deg   = 0.0
        tgt_pitch_deg = 0.0
        try:
            if (hasattr(target_face, 'landmark_3d_68')
                    and target_face.landmark_3d_68 is not None):
                from roop.face_3d_recon import (
                    landmarks_to_crop_space, estimate_pose, decompose_yaw_pitch,
                )
                tgt_lm68_crop = landmarks_to_crop_space(target_face.landmark_3d_68, M)
                rvec, _ = estimate_pose(tgt_lm68_crop, subsample_size)
                ty, tp  = decompose_yaw_pitch(rvec)
                tgt_yaw_deg   = _math.degrees(ty)
                tgt_pitch_deg = _math.degrees(tp)
        except Exception:
            pass   # landmarks unavailable — features that need pose will no-op

        # ── Option 1: Multi-angle source bank ────────────────────────────────
        # Select the source face whose pose best matches this target frame.
        # Falls back to faces[0] when the feature is off or poses are absent.
        if len(self.input_face_datas) > 0:
            fs = self.input_face_datas[face_index]
            inputface = fs.faces[0]   # default
            if (getattr(self.options, 'use_source_bank', False)
                    and len(fs.faces) > 1
                    and fs.face_poses is not None):
                best_idx  = 0
                best_dist = float('inf')
                for i, (yaw_d, pitch_d) in enumerate(fs.face_poses):
                    if yaw_d is None:
                        continue
                    dy = (tgt_yaw_deg - yaw_d + 180.0) % 360.0 - 180.0
                    dp = (tgt_pitch_deg - pitch_d + 180.0) % 360.0 - 180.0
                    dist = dy * dy + dp * dp
                    if dist < best_dist:
                        best_dist = dist
                        best_idx  = i
                inputface = fs.faces[best_idx]

        # ── 3D source pose matching (existing, uses shared tgt_lm68_crop) ─────
        if (getattr(self.options, 'use_3d_recon', False)
                and inputface is not None
                and len(self.input_face_datas) > face_index
                and self.input_face_datas[face_index].face_3d is not None):
            try:
                from roop.face_3d_recon import Face3DRecon, landmarks_to_crop_space
                from roop.face_util import get_first_face as _gff

                face_data = self.input_face_datas[face_index].face_3d
                src_crop_512 = face_data.get('src_crop')
                src_lm68_img = face_data.get('src_lm68')

                if src_crop_512 is not None and tgt_lm68_crop is not None:
                    src_M_512 = face_data.get('src_M')
                    if src_lm68_img is not None and src_M_512 is not None:
                        lm_512 = landmarks_to_crop_space(src_lm68_img, src_M_512)
                        src_lm68_crop = lm_512 * (subsample_size / 512.0)
                    else:
                        src_lm68_crop = np.full((68, 2), subsample_size / 2.0,
                                                dtype=np.float32)

                    recon = Face3DRecon.instance()
                    src_crop_ss = cv2.resize(src_crop_512, (subsample_size, subsample_size))
                    posed_crop = recon.get_posed_source_crop(
                        src_crop_ss, src_lm68_crop, tgt_lm68_crop,
                        img_size=subsample_size,
                    )
                    try:
                        from roop.face_3d_recon import estimate_pose, decompose_yaw_pitch
                        sv, _ = estimate_pose(src_lm68_crop, subsample_size)
                        sy, sp = decompose_yaw_pitch(sv)
                        dy = tgt_yaw_deg - _math.degrees(sy)
                        dp = tgt_pitch_deg - _math.degrees(sp)
                        if abs(dy) > 15 or abs(dp) > 15:
                            print(f"[3DRecon] pose correction: Δyaw={dy:+.1f}° Δpitch={dp:+.1f}°")
                    except Exception:
                        pass

                    posed_face = _gff(posed_crop)
                    if (posed_face is not None
                            and hasattr(posed_face, 'normed_embedding')
                            and posed_face.normed_embedding is not None):
                        inputface = _with_posed_embedding(inputface, posed_face)
            except Exception as e:
                print(f"[ProcessMgr] Pose-aware embedding failed: {e}")

        # ── Option 2: Target frontalization ──────────────────────────────────
        # Warp the aligned crop toward frontal before the swap, then apply
        # the inverse affine after the swap to restore the original pose.
        M_frontal = None
        aligned_for_swap = aligned_img   # may be replaced by frontalized version

        if (getattr(self.options, 'use_frontalization', False)
                and tgt_lm68_crop is not None
                and inputface is not None):
            try:
                ft_threshold = getattr(self.options, 'frontalization_threshold', 25.0)
                if abs(tgt_yaw_deg) > ft_threshold or abs(tgt_pitch_deg) > ft_threshold:
                    from roop.face_frontalize import frontalize_crop
                    # frontal_lm68=None → auto-computed via solvePnP re-projection
                    frontalized, M_frontal = frontalize_crop(
                        aligned_img, tgt_lm68_crop,
                    )
                    if M_frontal is not None:
                        aligned_for_swap = frontalized
                        print(f"[Frontalize] Δyaw={tgt_yaw_deg:+.1f}° Δpitch={tgt_pitch_deg:+.1f}°"
                              f" — frontalization applied")
            except Exception as e:
                print(f"[ProcessMgr] Frontalization failed: {e}")

        fake_frame = aligned_for_swap
        gpu_flow = self._gpu_models_supported(subsample_size, M_frontal)
        aligned_cuda = None
        worker_stream = None
        stream_ctx = nullcontext()
        if gpu_flow:
            import torch
            tensor_device = 'cuda' if torch.cuda.is_available() else 'cpu'
            worker_stream = _worker_cuda_stream(torch) if tensor_device == 'cuda' else None
            stream_ctx = (
                torch.cuda.stream(worker_stream)
                if worker_stream is not None else nullcontext()
            )
            with stream_ctx, torch.inference_mode():
                aligned_cuda = torch.as_tensor(
                    np.ascontiguousarray(aligned_img.transpose(2, 0, 1)), device=tensor_device)

        for p in self.processors:
            if self._preview_is_cancelled():
                return frame
            step = "swapper" if p.type == "swap" else "mask" if p.type == "mask" else "enhancer"
            preview_stage = "swap" if step == "swapper" else "enhance" if step == "enhancer" else None
            token, stage_started = self._pipeline_start(step)
            try:
                if p.type == 'swap':
                    if gpu_flow:
                        import torch
                        with stream_ctx, torch.inference_mode():
                            tiles = aligned_cuda.permute(1, 2, 0).reshape(
                                model_output_size, subsample_total, model_output_size, subsample_total, 3) \
                                .permute(1, 3, 0, 2, 4).reshape(
                                    subsample_total * subsample_total, model_output_size, model_output_size, 3) \
                                .permute(0, 3, 1, 2).flip(1).to(torch.float32).div_(255.0).contiguous()
                            for _ in range(self.options.num_swap_steps):
                                tiles = p.Run(inputface, target_face, tiles)
                                tiles = torch.round(tiles * 255.0).clamp(0, 255).div_(255.0)
                            tiles_u8 = torch.round(tiles * 255.0).clamp(0, 255).to(torch.uint8) \
                                .permute(0, 2, 3, 1).flip(-1)
                            fake_frame = tiles_u8.reshape(
                                subsample_total, subsample_total, model_output_size, model_output_size, 3) \
                                .permute(2, 0, 3, 1, 4).reshape(subsample_size, subsample_size, 3) \
                                .permute(2, 0, 1).contiguous()
                        gpu_flow = torch.is_tensor(fake_frame) and (
                            fake_frame.device.type == 'cuda' or not torch.cuda.is_available())
                        if not gpu_flow and torch.is_tensor(fake_frame):
                            fake_frame = fake_frame.permute(1, 2, 0).cpu().numpy()
                    else:
                        tiles = self.implode_pixel_boost(aligned_for_swap, model_output_size, subsample_total)
                        tiles = tiles[..., ::-1].transpose(0, 3, 1, 2).astype(np.float32) / 255.0
                        if self.options.num_swap_steps > 1 and callable(getattr(p, 'Run_steps', None)):
                            tiles = p.Run_steps(inputface, target_face, tiles, self.options.num_swap_steps)
                        else:
                            for _ in range(0, self.options.num_swap_steps):
                                tiles = np.rint(p.Run(inputface, target_face, tiles) * 255.0).clip(0, 255) / 255.0
                                tiles = tiles.astype(np.float32)
                        tiles = np.rint(tiles * 255).astype(np.uint8).transpose(0, 2, 3, 1)[..., ::-1]
                        fake_frame = self.explode_pixel_boost(tiles, model_output_size, subsample_total, subsample_size)
                # ── Defrontalize after swap (Option 2) ────────────────────────
                    if M_frontal is not None:
                        try:
                            from roop.face_frontalize import defrontalize_crop
                            fake_frame = defrontalize_crop(fake_frame, M_frontal)
                        except Exception as e:
                            print(f"[ProcessMgr] Defrontalization failed: {e}")
                elif p.type == 'mask':
                    if gpu_flow:
                        import torch
                        with stream_ctx, torch.inference_mode():
                            fake_frame = self.process_mask(p, aligned_cuda, fake_frame, paint)
                        if not torch.is_tensor(fake_frame) or (
                                torch.cuda.is_available() and fake_frame.device.type != 'cuda'):
                            gpu_flow = False
                            if torch.is_tensor(fake_frame):
                                fake_frame = fake_frame.permute(1, 2, 0).cpu().numpy()
                    else:
                        fake_frame = self.process_mask(p, aligned_img, fake_frame, paint)
                else:
                    if gpu_flow:
                        import torch
                        with stream_ctx, torch.inference_mode():
                            enhanced_frame, _ = p.Run(self.input_face_datas[face_index], target_face, fake_frame)
                        if not torch.is_tensor(enhanced_frame) or (
                                torch.cuda.is_available() and enhanced_frame.device.type != 'cuda'):
                            gpu_flow = False
                            if torch.is_tensor(fake_frame):
                                fake_frame = fake_frame.permute(1, 2, 0).cpu().numpy()
                            if torch.is_tensor(enhanced_frame):
                                enhanced_frame = enhanced_frame.permute(1, 2, 0).cpu().numpy()
                    else:
                        enhanced_frame, _ = p.Run(self.input_face_datas[face_index], target_face, fake_frame)
            finally:
                self._pipeline_finish(token, step, stage_started, preview_stage)
            if self._preview_is_cancelled():
                return frame

        # ── Expression warp (post-swap, pre-paste) ───────────────────────────
        # Warps the swapped face crop toward the user-supplied expression
        # reference using a TPS displacement field built from 106-pt landmarks.
        # Applied in crop space (at subsample_size) so the enhancer's
        # upscaled details are preserved; the remap uses REFLECT_101 to avoid
        # black borders at the crop edges.
        _estr = getattr(self.options, 'expression_strength', 0.0)
        if (_estr > 0.0
                and self.expression_driving_data is not None
                and hasattr(target_face, 'landmark_2d_106')
                and target_face.landmark_2d_106 is not None):
            try:
                from roop.expression_reenact import ExpressionReenactor
                from roop.face_3d_recon import landmarks_to_crop_space
                lm_crop = landmarks_to_crop_space(target_face.landmark_2d_106, M)
                reenactor = ExpressionReenactor.instance()
                fake_frame = reenactor.apply(
                    fake_frame, lm_crop,
                    self.expression_driving_data,
                    _estr, subsample_size,
                )
                if enhanced_frame is not None:
                    enh_size = enhanced_frame.shape[0]
                    lm_enh = lm_crop * (enh_size / subsample_size)
                    enhanced_frame = reenactor.apply(
                        enhanced_frame, lm_enh,
                        self.expression_driving_data,
                        _estr, enh_size,
                    )
            except Exception as e:
                print(f"[ProcessMgr] Expression warp failed: {e}")

        mask_offsets = [0, 0, 0, 0, 20.0, 10.0] if inputface is None else inputface.mask_offsets
        face_lm = target_face.landmark_2d_106 if hasattr(target_face, 'landmark_2d_106') and target_face.landmark_2d_106 is not None else None
        outline = target_face.get('landmark_68') if isinstance(target_face, dict) else None
        _imb = getattr(self.options, 'inner_mouth_blend', 0.0)
        _inner_mask = None
        _inner_box = None
        _inner_original = None
        if _imb > 0.0 and face_lm is not None:
            _inner_mask, _inner_box = self.create_inner_mouth_mask_roi(
                face_lm, frame.shape, mask_offsets[4])
            if _inner_mask is not None:
                _x0, _y0, _x1, _y1 = _inner_box
                _inner_original = frame[_y0:_y1, _x0:_x1].copy()

        _mouth_data = None
        if self.options.restore_original_mouth:
            _mouth_data = self.create_mouth_mask(target_face, frame, mask_offsets)

        kps = target_face.get('kps') if isinstance(target_face, dict) else getattr(target_face, 'kps', None)
        align = target_face.get('align') if isinstance(target_face, dict) else None
        profile_dx = profile_offset(kps, align) if kps is not None else 0.0
        auto_mouth = not self.options.restore_original_mouth and _imb <= 0.0
        composite_token, composite_started = self._pipeline_start("composite")
        try:
            result = self.paste_face(fake_frame, enhanced_frame, M, frame, mask_offsets, face_lm if outline is None else outline, paint,
                                     target_face.get('visible', 1.0) if isinstance(target_face, dict) else 1.0,
                                     target_face.get('steady') if isinstance(target_face, dict) else None,
                                     kps=kps, profile_dx=profile_dx, auto_mouth=auto_mouth)
        finally:
            self._pipeline_finish(composite_token, "composite", composite_started)

        # ── Inner-mouth (teeth / tongue) blend ───────────────────────────────
        # Blends the original target frame back into the inner-lip opening so
        # inswapper artefacts on teeth and tongue are replaced with the crisp
        # source pixels.  Only affects the area enclosed by the 8 inner-lip
        # landmarks — the outer lips and the rest of the face are untouched.
        if _imb > 0.0 and _inner_mask is not None and _inner_box is not None:
            _x0, _y0, _x1, _y1 = _inner_box
            _m3 = _inner_mask[:, :, np.newaxis]
            _roi = result[_y0:_y1, _x0:_x1]
            _weight = _imb * _m3
            _roi[:] = (_roi.astype(np.float32) * (1.0 - _weight) +
                       _inner_original.astype(np.float32) * _weight).astype(np.uint8)

        if _mouth_data is not None:
            result = self.apply_mouth_area(result, *_mouth_data, mask_offsets[5])

        return result


    @staticmethod
    def crop_matrix(face, size):
        """Frame -> upright crop of `size` pixels, a multiple of 128."""
        align = face.get('align') if isinstance(face, dict) else None
        kps = face.get('kps') if isinstance(face, dict) else getattr(face, 'kps', None)
        if align is None:
            align = similarity(kps, TEMPLATE)
        dx = profile_offset(kps, align) if kps is not None else 0.0
        # The swap models expect the 112 px template with 8 px more on each side.
        return (align + [[0, 0, 8 + dx], [0, 0, 0]]) * (size / 128)


    def paste_face(self, fake_face, enhanced, M, target_img, mask_offsets, face_landmarks=None, paint=None, strength=1.0, link=None,
                   kps=None, profile_dx=0.0, auto_mouth=False):
        """Blend the upright face back into `target_img` (changed in place).
        `paint` is what the user painted, see roop/paint.py.
        `strength` below 1 lets the original show through a face that turns away,
        `link` holds the face steady over the frames of a video."""
        gpu_preblended = False
        orig_fake_size = None
        try:
            import torch
            if torch.is_tensor(fake_face):
                worker_stream = _worker_cuda_stream(torch) if fake_face.is_cuda else None
                stream_ctx = (
                    torch.cuda.stream(worker_stream)
                    if worker_stream is not None else nullcontext()
                )
                with stream_ctx, torch.inference_mode():
                    try:
                        result = self._paste_face_cuda(
                            fake_face, enhanced, M, target_img, mask_offsets,
                            face_landmarks, paint, strength, link, kps,
                            profile_dx, auto_mouth)
                        if result is not None:
                            return result
                    except RuntimeError:
                        pass
                    # Fuse crop resize + enhancer blend on GPU so we transfer only
                    # one uint8 crop back to host for landmark/steady preservation.
                    from roop import gpu_composite
                    orig_fake_size = int(fake_face.shape[-1])
                    size = 256 if roop.globals.draft else 512
                    enh_side = (int(enhanced.shape[-2]) if torch.is_tensor(enhanced)
                                else int(enhanced.shape[0]) if enhanced is not None else 0)
                    if enhanced is not None and enh_side > size and orig_fake_size / scale_of(M) > size:
                        size = enh_side
                    face_t = fake_face
                    if orig_fake_size != size:
                        face_t = gpu_composite.resize_torch(face_t, (size, size), 'bicubic')
                    if enhanced is not None:
                        enh_t = (enhanced.to(device=face_t.device) if torch.is_tensor(enhanced)
                                 else torch.as_tensor(np.ascontiguousarray(enhanced.transpose(2, 0, 1)),
                                                      device=face_t.device))
                        if enh_t.shape[-2:] != (size, size):
                            mode = 'area' if enh_t.shape[-2] > size else 'bicubic'
                            enh_t = gpu_composite.resize_torch(enh_t, (size, size), mode)
                        face_t = (enh_t.to(torch.float32) * self.options.blend_ratio
                                  + face_t.to(torch.float32) * (1.0 - self.options.blend_ratio)) \
                            .round().clamp(0, 255).to(torch.uint8)
                    fake_face = face_t.detach().permute(1, 2, 0).cpu().numpy()
                    enhanced = None
                    gpu_preblended = True
        except ImportError:
            pass
        if gpu_preblended:
            size = fake_face.shape[0]
            factor = size / orig_fake_size
            to_face = M * factor + [[0, 0, (factor - 1) / 2]] * 2
        else:
            size = 256 if roop.globals.draft else 512
            if enhanced is not None and enhanced.shape[0] > size and fake_face.shape[0] / scale_of(M) > size:
                size = enhanced.shape[0]        # large enough in the picture to show the extra detail
            factor = size / fake_face.shape[0]
            # Pixel centres, not corners, have to land on each other when resizing.
            to_face = M * factor + [[0, 0, (factor - 1) / 2]] * 2
            if factor != 1:
                fake_face = cv2.resize(fake_face, (size, size), interpolation=cv2.INTER_CUBIC)
            if enhanced is not None:
                if enhanced.shape[0] != size:
                    enhanced = cv2.resize(enhanced, (size, size), interpolation=cv2.INTER_AREA if enhanced.shape[0] > size else cv2.INTER_CUBIC)
                fake_face = cv2.addWeighted(enhanced, self.options.blend_ratio, fake_face, 1.0 - self.options.blend_ratio, 0)

        # ── Mask, in the upright face ────────────────────────────────────────
        img_matte = np.zeros((size, size), dtype=np.uint8)
        w = h = size
        top = int(mask_offsets[0] * h)
        bottom = int(h - (mask_offsets[1] * h))
        left = int(mask_offsets[2] * w)
        right = int(w - (mask_offsets[3] * w))
        # Ellipse avoids rectangular corners that create visible box seams
        cx = (left + right) // 2
        cy = (top + bottom) // 2
        ax = max(1, (right - left) // 2)
        ay = max(1, (bottom - top) // 2)
        cv2.ellipse(img_matte, (cx, cy), (ax, ay), 0, 0, 360, 255, -1)

        # Keep to the outline of the face, or a turned face would get the swap
        # painted onto the background next to it.
        lm_crop = move(face_landmarks, to_face) if face_landmarks is not None else None
        kps_crop = move(kps, to_face) if kps is not None else None
        if lm_crop is not None:
            lm_mask = self.create_landmark_mask(lm_crop, (size, size), mask_offsets[4])
            img_matte = np.minimum(img_matte, lm_mask)
        img_matte[:1, :] = img_matte[-1:, :] = img_matte[:, :1] = img_matte[:, -1:] = 0
        img_matte = self.blur_area(img_matte, mask_offsets[4]).astype(np.float32) / 255
        # The blur may reach the border of the square, which must stay invisible.
        img_matte *= self._border_fade(size)

        original = warp_shrinking(target_img, to_face, (size, size), cv2.BORDER_REPLICATE)
        fake_face = match_light(fake_face, original, img_matte, self.options.match_light)
        fake_face = self.match_edges(fake_face, original, img_matte)
        fake_face = preserve_relief(fake_face, original, img_matte, lm_crop, kps_crop, profile_dx)
        if link is not None:
            fake_face = steady(fake_face, original, link)
        fake_face = preserve_blinks(fake_face, original, img_matte, lm_crop, kps_crop, profile_dx)
        if auto_mouth:
            fake_face = preserve_open_mouth(fake_face, original, img_matte, lm_crop, kps_crop, profile_dx)

        # After the colours have met at the outline of the face, not at the paint.
        if paint is not None:
            keep, new = (cv2.resize(mask, (size, size), interpolation=cv2.INTER_LINEAR) for mask in paint)
            img_matte = np.maximum(img_matte, new * self._border_fade(size)) * (1 - keep)

        # ── Only the part of the frame that the face covers ──────────────────
        back = cv2.invertAffineTransform(to_face)
        corners = move([[0, 0], [size, 0], [size, size], [0, size]], back)
        frame_h, frame_w = target_img.shape[:2]
        x0, y0 = np.clip(np.floor(corners.min(0)) - 1, 0, [frame_w, frame_h]).astype(int)
        x1, y1 = np.clip(np.ceil(corners.max(0)) + 2, 0, [frame_w, frame_h]).astype(int)
        if x1 <= x0 or y1 <= y0:
            return target_img
        back = back - [[0, 0, x0], [0, 0, y0]]
        region = target_img[y0:y1, x0:x1]
        matte = warp_shrinking(img_matte * np.float32(strength), back, (x1 - x0, y1 - y0))
        face = warp_shrinking(fake_face, back, (x1 - x0, y1 - y0), cv2.BORDER_REPLICATE)

        matte = np.asarray(matte, np.float32)
        target_img[y0:y1, x0:x1] = cv2.blendLinear(face, region, matte, 1 - matte)
        return target_img


    def _paste_face_cuda(self, fake_face, enhanced, M, target_img, mask_offsets,
                         face_landmarks, paint, strength, link, kps,
                         profile_dx, auto_mouth):
        """Torch ROI compositor for crops with no CPU-only face edits."""
        import torch
        from roop import gpu_composite

        if (not gpu_composite.gpu_composite_available() or fake_face.ndim != 3
                or fake_face.shape[-1] < 256 or paint is not None or link is not None
                or face_landmarks is not None or kps is not None
                or (auto_mouth and (face_landmarks is not None or kps is not None))):
            return None
        size = 256 if roop.globals.draft else 512
        if enhanced is not None and enhanced.shape[-2] > size and fake_face.shape[-1] / scale_of(M) > size:
            size = enhanced.shape[-2]
        factor = size / fake_face.shape[-1]
        to_face = M * factor + [[0, 0, (factor - 1) / 2]] * 2
        device = fake_face.device
        face_t = fake_face
        if factor != 1:
            face_t = gpu_composite.resize_torch(face_t, (size, size), 'bicubic')
        if enhanced is not None:
            enhanced_t = enhanced.to(device=device)
            if enhanced_t.shape[-2:] != (size, size):
                mode = 'area' if enhanced_t.shape[-2] > size else 'bicubic'
                enhanced_t = gpu_composite.resize_torch(enhanced_t, (size, size), mode)
            face_t = (enhanced_t.to(torch.float32) * self.options.blend_ratio
                      + face_t.to(torch.float32) * (1 - self.options.blend_ratio)) \
                .round().clamp(0, 255).to(torch.uint8)

        matte_u8 = np.zeros((size, size), dtype=np.uint8)
        top, bottom = int(mask_offsets[0] * size), int(size - mask_offsets[1] * size)
        left, right = int(mask_offsets[2] * size), int(size - mask_offsets[3] * size)
        cv2.ellipse(matte_u8, ((left + right) // 2, (top + bottom) // 2),
                    (max(1, (right - left) // 2), max(1, (bottom - top) // 2)),
                    0, 0, 360, 255, -1)
        matte_u8[:1, :] = matte_u8[-1:, :] = matte_u8[:, :1] = matte_u8[:, -1:] = 0
        matte = self.blur_area(matte_u8, mask_offsets[4]).astype(np.float32) / 255
        matte *= self._border_fade(size)

        def warp(image, matrix, out_hw, padding_mode):
            """Area-prefilter shrinking affine maps, then bilinear-sample them."""
            affine = np.asarray(matrix, dtype=np.float64)
            scale = scale_of(affine)
            if scale < 0.6:
                in_h, in_w = image.shape[-2:]
                small_h, small_w = max(1, round(in_h * scale)), max(1, round(in_w * scale))
                sx, sy = small_w / in_w, small_h / in_h
                image = gpu_composite.resize_torch(image, (small_h, small_w), 'area')
                original_from_small = np.array([
                    [1 / sx, 0, (1 / sx - 1) / 2],
                    [0, 1 / sy, (1 / sy - 1) / 2],
                    [0, 0, 1],
                ], dtype=np.float64)
                affine = (np.vstack((affine, [0, 0, 1])) @ original_from_small)[:2]
            return gpu_composite.warp_affine_torch(
                image, affine, out_hw, mode='bilinear', padding_mode=padding_mode)

        back = cv2.invertAffineTransform(to_face)
        corners = move([[0, 0], [size, 0], [size, size], [0, size]], back)
        frame_h, frame_w = target_img.shape[:2]
        x0, y0 = np.clip(np.floor(corners.min(0)) - 1, 0, [frame_w, frame_h]).astype(int)
        x1, y1 = np.clip(np.ceil(corners.max(0)) + 2, 0, [frame_w, frame_h]).astype(int)
        if x1 <= x0 or y1 <= y0:
            return target_img
        pad = max(2, int(np.ceil(2 / max(scale_of(to_face), 1e-3))) + 2)
        src_x0, src_y0 = max(0, int(x0) - pad), max(0, int(y0) - pad)
        src_x1, src_y1 = min(frame_w, int(x1) + pad), min(frame_h, int(y1) + pad)
        src_roi = torch.as_tensor(
            np.ascontiguousarray(target_img[src_y0:src_y1, src_x0:src_x1].transpose(2, 0, 1)),
            device=device)
        to_face_roi = (np.vstack((to_face, [0, 0, 1])) @ np.array([
            [1.0, 0.0, float(src_x0)],
            [0.0, 1.0, float(src_y0)],
            [0.0, 0.0, 1.0],
        ], dtype=np.float64))[:2]
        original = warp(src_roi, to_face_roi, (size, size), 'border')
        matte_t = torch.as_tensor(np.ascontiguousarray(matte), dtype=torch.float32, device=device)
        if self.options.match_light > 0:
            from roop.light import match_light_torch
            face_t = match_light_torch(face_t, original, matte_t, self.options.match_light)
        face_t = gpu_composite.match_edges_torch(face_t, original, matte_t)

        back = back - [[0, 0, x0], [0, 0, y0]]
        matte_back = warp((matte_t * np.float32(strength)).unsqueeze(0), back,
                          (y1 - y0, x1 - x0), 'zeros')[0]
        face_back = warp(face_t, back, (y1 - y0, x1 - x0), 'border')
        target_roi = src_roi[:, y0 - src_y0:y1 - src_y0, x0 - src_x0:x1 - src_x0]
        blended = gpu_composite.blend_roi_torch(target_roi, face_back, matte_back)
        target_img[y0:y1, x0:x1] = blended.permute(1, 2, 0).cpu().numpy()
        return target_img


    @staticmethod
    def match_edges(face, original, matte):
        """Shift the light and colour of `face` so that it meets `original` along
        the edge of the matte. The shift spreads smoothly over the whole face,
        which hides the seam and keeps every detail."""
        small = (64, 64)
        cover = cv2.resize(matte, small, interpolation=cv2.INTER_AREA)
        edge = 4 * cover * (1 - cover)
        if edge.sum() < 1:
            return face
        gap = cv2.resize(original, small, interpolation=cv2.INTER_AREA).astype(np.float32) \
            - cv2.resize(face, small, interpolation=cv2.INTER_AREA)
        # Hair or a hand at the edge must not darken the face.
        gap = np.clip(gap, -EDGE_SHIFT, EDGE_SHIFT)
        known = np.dstack([gap * edge[:, :, None], edge])
        spread = sum(cv2.GaussianBlur(known, (0, 0), sigma, borderType=cv2.BORDER_CONSTANT) / sigma ** 0.5
                     for sigma in (1.5, 4, 10, 25))
        shift = cv2.resize(spread[:, :, :3] / (spread[:, :, 3:] + 1e-6), face.shape[1::-1], interpolation=cv2.INTER_LINEAR)
        return cv2.add(face, shift, dtype=cv2.CV_8U)


    @staticmethod
    @lru_cache(maxsize=16)
    def _border_fade(size, width=8):
        ramp = np.clip(np.minimum(np.arange(size), np.arange(size)[::-1]) / width, 0, 1).astype(np.float32)
        return np.minimum(ramp[None, :], ramp[:, None])


    def blur_area(self, img_matte, face_mask_blend):
        # Always apply minimal anti-aliasing after the affine warp
        img_matte = cv2.GaussianBlur(img_matte, (3, 3), 0)
        if face_mask_blend <= 0:
            return img_matte
        _, _, mask_w, mask_h = cv2.boundingRect(cv2.threshold(img_matte, 127, 255, cv2.THRESH_BINARY)[1])
        if not mask_w:
            return img_matte
        mask_w, mask_h = mask_w - 1, mask_h - 1
        mask_size = int(np.sqrt(mask_h * mask_w))
        # blend_px controls ONLY edge softness — no erosion, mask coverage unchanged
        blend_px = max(1, int(mask_size * face_mask_blend / 200))
        blur_size = blend_px * 2 + 1
        shrink = min(4, blend_px // 6)
        if shrink < 2:
            return cv2.GaussianBlur(img_matte, (blur_size, blur_size), 0)
        # A wide blur leaves nothing fine: the same is made from a small copy,
        # in a fraction of the time. The sigma is what OpenCV takes for this size.
        sigma = (0.3 * (blend_px - 1) + 0.8) / shrink
        side = 2 * round(blend_px / shrink) + 1
        small = cv2.resize(img_matte, None, fx=1 / shrink, fy=1 / shrink, interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small.astype(np.float32), (side, side), sigma)
        smooth = cv2.resize(small, img_matte.shape[::-1], interpolation=cv2.INTER_LINEAR)
        return cv2.convertScaleAbs(smooth)


    def create_landmark_mask(self, landmarks_2d, frame_shape, blend_amount):
        """Build a binary mask from the convex hull of the face landmarks.

        Expects an upright face. Follows the visible face area regardless of
        yaw/pitch — unlike the ellipse, which can bleed past the face edge on
        profile shots.

        The landmarks end at the eyebrows, so a round forehead of 55 % of the
        brow-to-chin distance is added. Its shape leaves out the temples, where
        the swap models like to paint hair that is not there.
        """
        mask = np.zeros(frame_shape[:2], dtype=np.uint8)
        pts = landmarks_2d.astype(np.int32)

        # Find the topmost y of the eyebrows (68 or 106 landmarks).
        brow_pts = pts[17:27] if len(pts) == 68 else pts[33:53]
        top_brow_y = int(np.min(brow_pts[:, 1]))
        chin_y    = int(np.max(pts[:, 1]))
        face_h    = max(1, chin_y - top_brow_y)

        # Horizontal extent of the top of the face (near brow line).
        top_zone = pts[pts[:, 1] < top_brow_y + int(face_h * 0.15)]
        if len(top_zone) >= 2:
            left_x  = int(np.min(top_zone[:, 0]))
            right_x = int(np.max(top_zone[:, 0]))
        else:
            left_x  = int(np.min(pts[:, 0]))
            right_x = int(np.max(pts[:, 0]))

        middle, half = (left_x + right_x) / 2, (right_x - left_x) / 2
        around = np.linspace(0, np.pi, 13)
        forehead_pts = np.column_stack([middle + half * np.cos(around),
                                        top_brow_y - face_h * 0.55 * np.sin(around)]).astype(np.int32)

        all_pts = np.vstack([pts, forehead_pts])
        hull    = cv2.convexHull(all_pts)
        cv2.fillConvexPoly(mask, hull, 255)

        # Dilate slightly so the hull doesn't clip skin right at the landmark
        # boundary — especially at jaw/temple edges.
        if blend_amount > 0:
            face_w    = max(1, right_x - left_x)
            expand_px = max(1, int(np.sqrt(face_h * face_w) * blend_amount / 400))
            # A thick outline with round corners widens the shape as a round
            # dilation does, without visiting every pixel of the square.
            cv2.polylines(mask, [hull], True, 255, expand_px * 2 + 1)

        return mask


    def implode_pixel_boost(self, aligned_face_frame, model_size, pixel_boost_total:int):
        subsample_frame = aligned_face_frame.reshape(model_size, pixel_boost_total, model_size, pixel_boost_total, 3)
        subsample_frame = subsample_frame.transpose(1, 3, 0, 2, 4).reshape(pixel_boost_total ** 2, model_size, model_size, 3)
        return subsample_frame

    def explode_pixel_boost(self, subsample_frame, model_size, pixel_boost_total, pixel_boost_size):
        final_frame = np.stack(subsample_frame, axis=0).reshape(pixel_boost_total, pixel_boost_total, model_size, model_size, 3)
        final_frame = final_frame.transpose(2, 0, 3, 1, 4).reshape(pixel_boost_size, pixel_boost_size, 3)
        return final_frame

    def process_mask(self, processor, frame:Frame, target:Frame, paint=None):
        try:
            import torch
            if torch.is_tensor(target):
                from roop.gpu_composite import process_mask_torch, resize_torch

                img_mask = processor.Run(frame, self.options.masking_text)
                if not torch.is_tensor(img_mask):
                    img_mask = torch.as_tensor(img_mask, dtype=torch.float32, device=target.device)
                else:
                    img_mask = img_mask.to(device=target.device, dtype=torch.float32)
                if img_mask.ndim == 2:
                    img_mask = img_mask.unsqueeze(0)
                elif img_mask.ndim == 3 and img_mask.shape[-1] == 1:
                    img_mask = img_mask.permute(2, 0, 1)
                elif img_mask.ndim == 4 and img_mask.shape[-1] == 1:
                    img_mask = img_mask[0].permute(2, 0, 1)
                img_mask = resize_torch(img_mask, target.shape[-2:], 'bilinear')
                if paint is not None:
                    painted = torch.as_tensor(np.ascontiguousarray(paint[1]), dtype=torch.float32,
                                               device=target.device)
                    painted = resize_torch(painted.unsqueeze(0), target.shape[-2:], 'bilinear')[0]
                    img_mask = img_mask * (1 - painted.unsqueeze(0))
                frame_t = frame.to(device=target.device) if torch.is_tensor(frame) else torch.as_tensor(
                    np.ascontiguousarray(frame.transpose(2, 0, 1)), device=target.device)
                return process_mask_torch(frame_t, target, img_mask[0])
        except ImportError:
            pass
        img_mask = processor.Run(frame, self.options.masking_text)
        img_mask = cv2.resize(img_mask, (target.shape[1], target.shape[0]))
        img_mask = np.reshape(img_mask, [img_mask.shape[0], img_mask.shape[1], 1])

        if paint is not None:       # the user knows better where the new face belongs
            img_mask = img_mask * (1 - cv2.resize(paint[1], target.shape[1::-1], interpolation=cv2.INTER_LINEAR))[:, :, None]

        target = target.astype(np.float32)
        result = (1 - img_mask) * target
        result += img_mask * frame.astype(np.float32)
        return np.uint8(result)


    def create_mouth_mask(self, face:Face, frame:Frame, mask_offsets=None):
        mouth_cutout = None
        mouth_mask_points = None
        # Initialize so the return is always safe even when landmarks is absent
        min_x, min_y, max_x, max_y = 0, 0, 0, 0
        # Scale factors for each side of the mouth bounding box (indices 6-9).
        # 1.0 = default padding; 2.0 = double padding (larger mouth region).
        if mask_offsets is not None and len(mask_offsets) >= 10:
            s_top, s_bot, s_left, s_right = mask_offsets[6], mask_offsets[7], mask_offsets[8], mask_offsets[9]
        else:
            s_top = s_bot = s_left = s_right = 1.0
        landmarks = face.landmark_2d_106
        if landmarks is not None:
            mouth_points = landmarks[52:71].astype(np.int32)
            raw_min_x, raw_min_y = np.min(mouth_points, axis=0)
            raw_max_x, raw_max_y = np.max(mouth_points, axis=0)
            mouth_w = max(1, raw_max_x - raw_min_x)
            mouth_h = max(1, raw_max_y - raw_min_y)
            pad_top    = int(mouth_h * 0.35 * s_top)
            pad_bottom = int(mouth_h * 0.50 * s_bot)
            pad_left   = int(mouth_w * 0.40 * s_left)
            pad_right  = int(mouth_w * 0.40 * s_right)
            min_x = max(0, raw_min_x - pad_left)
            min_y = max(0, raw_min_y - pad_top)
            max_x = min(frame.shape[1], raw_max_x + pad_right)
            max_y = min(frame.shape[0], raw_max_y + pad_bottom)
            mouth_cutout = frame[min_y:max_y, min_x:max_x].copy()
            # Landmark points in cutout-local coordinates for polygon masking
            mouth_mask_points = mouth_points - np.array([min_x, min_y], dtype=np.int32)
        return mouth_cutout, (min_x, min_y, max_x, max_y), mouth_mask_points

    def create_inner_mouth_mask(self, landmarks_2d: np.ndarray, frame_shape: tuple, blend_amount: float = 20.0):
        """Feathered mask over the inner-lip opening (teeth / tongue area).

        Uses the 8 inner-lip landmark points from the insightface 106-pt model
        (indices 54, 57, 60, 62, 65, 66, 69, 70) which form the mouth-opening
        ring — the boundary between the lips and the visible teeth / tongue.

        Returns a float32 H×W mask in [0,1], or None if landmarks are invalid.
        """
        mask, (x0, y0, x1, y1) = self.create_inner_mouth_mask_roi(
            landmarks_2d, frame_shape, blend_amount)
        if mask is None:
            return None
        full = np.zeros(frame_shape[:2], dtype=np.float32)
        full[y0:y1, x0:x1] = mask
        return full


    @staticmethod
    def create_inner_mouth_mask_roi(landmarks_2d: np.ndarray, frame_shape: tuple,
                                    blend_amount: float = 20.0):
        """Blur the inner-mouth polygon inside its padded ROI only.

        The zero-filled working halo is at least ceil(3*sigma) and the kernel
        radius, so pixels inside the returned box match a full-frame blur. At
        a frame edge the clipped ROI keeps OpenCV's original reflected border.
        """
        inner_pts = landmarks_2d[_INNER_LIP_IDX]
        if not np.all(np.isfinite(inner_pts)):
            return None, (0, 0, 0, 0)
        pts = inner_pts.astype(np.int32)
        mouth_w = max(1, int(np.ptp(pts[:, 0])))
        mouth_h = max(1, int(np.ptp(pts[:, 1])))
        face_size = max(1, int(np.sqrt(mouth_w * mouth_h)))
        blur_px = max(1, int(face_size * blend_amount / 300))
        sigma = 0.3 * (blur_px - 1) + 0.8  # OpenCV's sigma when the kernel size is explicit
        pad = max(blur_px, int(np.ceil(3 * sigma)))
        frame_h, frame_w = frame_shape[:2]
        x0 = max(0, int(pts[:, 0].min()) - blur_px)
        y0 = max(0, int(pts[:, 1].min()) - blur_px)
        x1 = min(frame_w, int(pts[:, 0].max()) + blur_px + 1)
        y1 = min(frame_h, int(pts[:, 1].max()) + blur_px + 1)
        if x1 <= x0 or y1 <= y0:
            return None, (x0, y0, x1, y1)

        # Keep a separate filter halo around the visible output box. Without
        # it OpenCV would reflect at the ROI edge where the full-frame mask
        # still has actual zero-valued pixels.
        work_x0, work_y0 = max(0, x0 - pad), max(0, y0 - pad)
        work_x1, work_y1 = min(frame_w, x1 + pad), min(frame_h, y1 + pad)
        roi_mask = np.zeros((work_y1 - work_y0, work_x1 - work_x0), dtype=np.uint8)
        hull = cv2.convexHull(pts - np.array([work_x0, work_y0], dtype=np.int32))
        cv2.fillConvexPoly(roi_mask, hull, 255)
        roi_mask = cv2.GaussianBlur(
            roi_mask.astype(np.float32), (blur_px * 2 + 1, blur_px * 2 + 1), 0)
        roi_mask = roi_mask[y0 - work_y0:y1 - work_y0, x0 - work_x0:x1 - work_x0]
        max_val = roi_mask.max()
        if max_val <= 0:
            return None, (x0, y0, x1, y1)
        return roi_mask / max_val, (x0, y0, x1, y1)

    def create_feathered_mask(self, shape, feather_amount=30):
        mask = np.zeros(shape[:2], dtype=np.float32)
        center = (shape[1] // 2, shape[0] // 2)
        # Use full extent so lip-adjacent pixels are fully inside the ellipse.
        # Feathering then falls off only at the bounding-box edge, not into the lips.
        axes = (max(1, shape[1] // 2), max(1, shape[0] // 2))
        cv2.ellipse(mask, center, axes, 0, 0, 360, 1, -1)
        mask = cv2.GaussianBlur(mask, (feather_amount * 2 + 1, feather_amount * 2 + 1), 0)
        max_val = np.max(mask)
        return mask / max_val if max_val > 0 else mask

    def apply_mouth_area(self, frame:np.ndarray, mouth_cutout:np.ndarray, mouth_box:tuple, mouth_polygon=None, mouth_blend:float=10.0) -> np.ndarray:
        min_x, min_y, max_x, max_y = mouth_box
        box_width = max_x - min_x
        box_height = max_y - min_y
        if mouth_cutout is None or box_width <= 0 or box_height <= 0:
            return frame
        try:
            resized_mouth_cutout = cv2.resize(mouth_cutout, (box_width, box_height))
            roi = frame[min_y:max_y, min_x:max_x]
            if roi.shape != resized_mouth_cutout.shape:
                resized_mouth_cutout = cv2.resize(resized_mouth_cutout, (roi.shape[1], roi.shape[0]))
            color_corrected_mouth = self.apply_color_transfer(resized_mouth_cutout, roi)

            if mouth_polygon is not None:
                # Scale polygon from original cutout coords to the resized box
                scale_x = box_width  / max(1, mouth_cutout.shape[1])
                scale_y = box_height / max(1, mouth_cutout.shape[0])
                scaled_pts = (mouth_polygon * [scale_x, scale_y]).astype(np.int32)
                hull = cv2.convexHull(scaled_pts)
                mask = np.zeros(resized_mouth_cutout.shape[:2], dtype=np.uint8)
                cv2.fillConvexPoly(mask, hull, 255)
                # mouth_blend (0-30) controls dilation and edge softness.
                # At 0: binary mask with only 3px anti-alias blur (hardest edge).
                # Higher values expand the mask outward and soften the transition.
                dilate_px = max(0, min(int(mouth_blend), min(box_width, box_height) // 4))
                if dilate_px > 0:
                    dilate_kernel = cv2.getStructuringElement(
                        cv2.MORPH_ELLIPSE, (dilate_px * 2 + 1, dilate_px * 2 + 1))
                    mask = cv2.dilate(mask, dilate_kernel, iterations=1)
                    blur_k = dilate_px * 2 + 1
                else:
                    blur_k = 3
                mask = cv2.GaussianBlur(mask.astype(np.float32), (blur_k, blur_k), 0)
                mask /= 255.0
            else:
                feather_amount = max(1, min(30, box_width // 15, box_height // 15))
                mask = self.create_feathered_mask(resized_mouth_cutout.shape, feather_amount)

            mask = mask[:, :, np.newaxis]
            blended = (color_corrected_mouth * mask + roi * (1 - mask)).astype(np.uint8)
            frame[min_y:max_y, min_x:max_x] = blended

        except Exception as e:
            print(f'Error in apply_mouth_area: {e}')
        return frame

    def apply_color_transfer(self, source, target):
        # If source is effectively grayscale (B&W media), skip color transfer.
        # Chrominance std ≈ 0 causes division explosion → blue artifact.
        src_f = source.astype(np.float32)
        if (np.mean(np.abs(src_f[:, :, 0] - src_f[:, :, 1])) < 5 and
                np.mean(np.abs(src_f[:, :, 1] - src_f[:, :, 2])) < 5):
            return source
        source = cv2.cvtColor(source, cv2.COLOR_BGR2LAB).astype("float32")
        target = cv2.cvtColor(target, cv2.COLOR_BGR2LAB).astype("float32")
        source_mean, source_std = cv2.meanStdDev(source)
        target_mean, target_std = cv2.meanStdDev(target)
        source_mean = source_mean.reshape(1, 1, 3)
        source_std  = np.maximum(source_std.reshape(1, 1, 3), 1.0)  # guard near-zero
        target_mean = target_mean.reshape(1, 1, 3)
        target_std  = target_std.reshape(1, 1, 3)
        source = (source - source_mean) * (target_std / source_std) + target_mean
        return cv2.cvtColor(np.clip(source, 0, 255).astype("uint8"), cv2.COLOR_LAB2BGR)


    def unload_models():
        pass


    def release_resources(self):
        release_shots()
        for p in self.processors:
            p.Release()
        self.processors.clear()
        # FIX: Clear face data and cached frame references so nothing holds VRAM-backed data
        self.input_face_datas = []
        self.target_face_datas = []
        self.last_swapped_frame = None
