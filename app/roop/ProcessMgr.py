import os
import cv2 
import numpy as np
import psutil

from roop.ProcessOptions import ProcessOptions

from roop.any_angle import TEMPLATE, move, scale_of, similarity, warp_shrinking
from roop.face_track import RESEARCH, SEARCH_EVERY, Tracker
from roop.steady import Link, steady
from roop.face_util import get_all_faces_auto, get_face_analyser, measure_face, rotate_anticlockwise, rotate_clockwise
from roop.utilities import compute_cosine_distance, get_device, str_to_class

from typing import Any, List, Callable
from roop.typing import Frame, Face
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from threading import Thread, Lock
from collections import deque
from queue import Full, Queue

# TensorRT is not safe to use from several threads at once: concurrent copies
# corrupt its CUDA context (error 999). Whole frames take turns there. Plain
# CUDA only needs one run at a time per model, see utilities.LockedSession.
_gpu_lock = Lock()


def _gpu_turn():
    names = [p[0] if isinstance(p, tuple) else p for p in roop.globals.execution_providers]
    return _gpu_lock if 'TensorrtExecutionProvider' in names else nullcontext()


from tqdm import tqdm
from roop.ffmpeg_writer import FFMPEG_VideoWriter
import roop.globals

EDGE_SHIFT = 35     # most a colour (0-255) may move to meet the picture around the face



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


def create_queue(temp_frame_paths: List[str]) -> Queue[str]:
    queue: Queue[str] = Queue()
    for frame_path in temp_frame_paths:
        queue.put(frame_path)
    return queue


def pick_queue(queue: Queue[str], queue_per_future: int) -> List[str]:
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
        'codeformer'        : 'Enhance_CodeFormer',
        'gfpgan'            : 'Enhance_GFPGAN',
        'dmdnet'            : 'Enhance_DMDNet',
        'gpen'              : 'Enhance_GPEN',
        'restoreformer++'   : 'Enhance_RestoreFormerPPlus',
        'filter_generic'    : 'Frame_Filter',
    }

    def __init__(self, progress):
        # FIX: All mutable state as instance attributes (previously class-level,
        # which caused processor/model references to persist across ProcessMgr instances
        # and prevented VRAM from being released between runs).
        self.input_face_datas = []
        self.target_face_datas = []
        self.imagemask = None
        self.processors = []
        self.options = None
        self.num_threads = 1
        self.current_index = 0
        self.lock = Lock()
        self.videowriter = None
        self.progress_gradio = None
        self.total_frames = 0
        self.num_frames_no_face = 0
        self.last_swapped_frame = None
        self.last_found_bboxes = None  # np.ndarray of shape (N, 4) — last detected face bboxes
        self.expression_driving_data = None  # cached output of ExpressionReenactor.prepare_preset()
        self.skipped_frame_indices = []  # 0-based indices of frames dropped by SKIP_FRAME action
        # Per-faceset canvas masks: {faceset_idx (int): {'exclude_mask': arr, 'include_mask': arr,
        #                                                  'ref_kps': arr, 'is_canonical': bool}}
        self.face_masks = {}
        self.first_track = None         # the person 'first' mode stays with in a video
        self.last_links = {}            # (track, face set) -> steady.Link of the latest frame
        self.num_failed_frames = 0      # frames written unswapped because of a GPU error
        self.worker_error = None        # first exception raised in a video worker thread

        if progress is not None:
            self.progress_gradio = progress

    def reuseOldProcessor(self, name:str):
        for p in self.processors:
            if p.processorname == name:
                return p
        return None


    def initialize(self, input_faces, target_faces, options):
        self.input_face_datas = input_faces
        self.target_face_datas = target_faces
        self.num_frames_no_face = 0
        self.last_swapped_frame = None
        self.last_found_bboxes = None
        self.expression_driving_data = None
        self.skipped_frame_indices = []
        self.num_failed_frames = 0
        self.worker_error = None
        self.first_track = None
        self.options = options
        devicename = get_device()

        roop.globals.g_desired_face_analysis = ["landmark_3d_68", "landmark_2d_106", "detection", "recognition"]

        for p in self.processors:
            newp = next((x for x in options.processors.keys() if x == p.processorname), None)
            if newp is None:
                p.Release()
                del p

        newprocessors = []
        for key, extoption in options.processors.items():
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

        # ── Parse manual mask JSON (written by the canvas masking modal) ──────
        # New format: {"0": {"exclude": "data:...", "canonical": true}, "1": {...}}
        # Old format: {"exclude": "data:...", "canonical": true}  (treated as faceset 0)
        # face_masks: {faceset_idx (int): {'exclude_mask': arr, 'include_mask': arr,
        #                                   'ref_kps': arr, 'is_canonical': bool}}
        self.face_masks = {}
        mask_src = self.options.imagemask
        if isinstance(mask_src, str) and mask_src.strip().startswith('{'):
            try:
                import json as _json, base64 as _b64
                raw = _json.loads(mask_src)
                blend_amount = 20.0
                if self.input_face_datas and len(self.input_face_datas[0].faces) > 0:
                    blend_amount = self.input_face_datas[0].faces[0].mask_offsets[4]

                def _decode_mask(data_url):
                    if not data_url:
                        return None
                    try:
                        _, b64 = data_url.split(',', 1)
                        arr = np.frombuffer(_b64.b64decode(b64), dtype=np.uint8)
                        img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
                        if img is None or not np.any(img):
                            return None
                        img = self.blur_area(img, blend_amount)
                        return img.astype(np.float32) / 255.0
                    except Exception:
                        return None

                def _parse_one_faceset_entry(mask_data):
                    """Decode one faceset's mask dict → face_masks entry, or None."""
                    exclude_mask = _decode_mask(mask_data.get('exclude'))
                    include_mask = _decode_mask(mask_data.get('include'))
                    if exclude_mask is None and include_mask is None:
                        return None
                    ref_kps = None
                    raw_kps = mask_data.get('ref_kps')
                    if raw_kps:
                        try:
                            ref_kps = np.array(raw_kps, dtype=np.float32)
                        except Exception:
                            pass
                    return {
                        'exclude_mask': exclude_mask,
                        'include_mask': include_mask,
                        'ref_kps': ref_kps,
                        'is_canonical': bool(mask_data.get('canonical', False)),
                    }

                # Detect format: new = all top-level keys are digit strings.
                top_keys = list(raw.keys())
                is_new_format = bool(top_keys) and all(k.isdigit() for k in top_keys)
                if is_new_format:
                    for k, v in raw.items():
                        if isinstance(v, dict):
                            entry = _parse_one_faceset_entry(v)
                            if entry is not None:
                                self.face_masks[int(k)] = entry
                else:
                    # Old flat format → treat as faceset 0
                    entry = _parse_one_faceset_entry(raw)
                    if entry is not None:
                        self.face_masks[0] = entry

            except Exception as e:
                print(f"[ProcessMgr] Failed to parse mask JSON: {e}")
                self.face_masks = {}
        # Clear legacy imagemask — we only use face_masks now
        self.options.imagemask = None

        self.options.frame_processing = False
        for p in self.processors:
            if p.type.startswith("frame_"):
                self.options.frame_processing = True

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
                                rvec, _ = estimate_pose(lm, 512)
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


    def run_batch(self, source_files, target_files, threads:int = 1):
        progress_bar_format = '{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}{postfix}]'
        self.total_frames = len(source_files)
        self.num_threads = threads
        with tqdm(total=self.total_frames, desc='Processing', unit='frame', dynamic_ncols=True, bar_format=progress_bar_format) as progress:
            with ThreadPoolExecutor(max_workers=threads) as executor:
                futures = []
                queue = create_queue(source_files)
                queue_per_future = max(len(source_files) // threads, 1)
                while not queue.empty():
                    future = executor.submit(self.process_frames, source_files, target_files, pick_queue(queue, queue_per_future), lambda: self.update_progress(progress))
                    futures.append(future)
                for future in as_completed(futures):
                    future.result()

        # If any frames were skipped, renumber the remaining files sequentially
        # so ffmpeg's %06d frame reader sees no gaps when building the video.
        if self.skipped_frame_indices and target_files:
            import glob as _glob
            frames_dir = os.path.dirname(target_files[0])
            image_format = roop.globals.CFG.output_image_format
            existing = sorted(_glob.glob(os.path.join(frames_dir, f'*.{image_format}')))
            for new_idx, old_path in enumerate(existing, start=1):
                new_path = os.path.join(frames_dir, f'{new_idx:06d}.{image_format}')
                if old_path != new_path:
                    os.rename(old_path, new_path)
            print(f"[ProcessMgr] Renumbered {len(existing)} frames "
                  f"({len(self.skipped_frame_indices)} skipped)")


    def process_frames(self, source_files: List[str], target_files: List[str], current_files, update: Callable[[], None]) -> None:
        for f in current_files:
            if not roop.globals.processing:
                return
            temp_frame = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
            if temp_frame is not None:
                try:
                    with _gpu_turn():
                        if self.options.frame_processing:
                            frame = temp_frame
                            for p in self.processors:
                                frame = p.Run(frame)
                            resimg = frame
                        else:
                            resimg = self.process_frame(temp_frame)
                except RuntimeError as exc:
                    # Catch per-frame GPU failures (CUDA error 999, OOM, etc.) so a
                    # single bad frame does not abort the entire batch.  Write the
                    # unprocessed original frame instead so the output is continuous.
                    err_str = str(exc)
                    if 'CUDA' in err_str or 'cuda' in err_str or 'onnxruntime' in err_str.lower():
                        print(f'[ProcessMgr] GPU error on {f} — writing original frame: {err_str[:200]}')
                        self.num_failed_frames += 1
                        resimg = temp_frame   # fall back to unmodified frame
                    else:
                        raise   # non-GPU errors propagate normally
                if resimg is None:
                    # Frame skipped (SKIP_FRAME action) — record index so audio
                    # can be trimmed to match the shorter output video.
                    i = source_files.index(f)
                    with self.lock:
                        self.skipped_frame_indices.append(i)
                else:
                    i = source_files.index(f)
                    cv2.imwrite(target_files[i], resimg)
            if update:
                update()


    def _read_frames(self, source_video, frame_start, frame_end, out):
        """Decode into the queue `out`, ending with None."""
        try:
            for frame in self._frames(source_video, frame_start, frame_end):
                while roop.globals.processing:
                    try:
                        out.put(frame, timeout=0.2)
                        break
                    except Full:
                        continue
                else:
                    break
        except Exception as exc:
            self._fail(exc)
        out.put(None)


    @staticmethod
    def _frames(source_video, frame_start, frame_end):
        if source_video.lower().endswith('.webp'):  # animated, OpenCV cannot decode it
            import roop.capturer as capturer
            capturer._load_animated_webp(source_video)
            yield from (capturer._awebp_frames or [])[frame_start:frame_end if frame_end > frame_start else None]
            return
        cap = cv2.VideoCapture(source_video)
        try:
            if frame_start > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_start)
            number = frame_start
            while frame_end <= frame_start or number < frame_end:
                ret, frame = cap.read()
                if not ret:
                    return
                yield frame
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
            with _gpu_turn():
                if not self.options.frame_processing:
                    return self.process_frame(frame, chosen)
                for p in self.processors:
                    frame = p.Run(frame)
                return frame
        except Exception as exc:
            err_str = str(exc)
            if isinstance(exc, RuntimeError) and ('CUDA' in err_str or 'cuda' in err_str or 'onnxruntime' in err_str.lower()):
                print(f'[ProcessMgr] GPU error, keeping the original frame: {err_str[:200]}')
                with self.lock:
                    self.num_failed_frames += 1
            else:
                self._fail(exc)
            return frame


    def _write_frames(self, results, progress):
        """Write finished frames in order. `results` holds futures, then None."""
        index = 0
        last, reused = None, 0
        while (future := results.get()) is not None:
            source, frame = future.result()
            if frame is REUSE_LAST:
                reused += 1
                frame = last if last is not None and reused <= self.options.max_num_reuse_frame else source
            elif frame is not source:
                last, reused = frame, 0
            if frame is None:
                self.skipped_frame_indices.append(index)
            elif self.worker_error is None and roop.globals.processing:
                try:
                    self.videowriter.write_frame(frame)
                except Exception as exc:
                    self._fail(exc)
            index += 1
            progress()


    def _swap_frames(self, frames, results, threads):
        """Find the faces, follow them, and hand each frame to a swap worker."""
        looking = not self.options.frame_processing and (len(self.input_face_datas) > 0 or self.options.show_face_masking)
        turned = getattr(roop.globals, 'autorotate_faces', False)
        searches, number = deque(), 0
        self.last_links = {}
        frame = ()      # until the first one arrives

        def look(frame):
            with _gpu_turn():
                return self.find_faces(frame, skip)

        def hand_over(end=False):
            for picture, tracked in tracker.ready(end):
                chosen = self._choose_tracked(tracked, tracker)
                links = self._link_faces(tracked, chosen) if self.options.steady_video else []
                results.put(swappers.submit(swap, picture, chosen, links))

        def swap(frame, chosen, links):
            try:
                return frame, self._process_video_frame(frame, chosen)
            finally:
                for link in links:
                    link.finish()

        if self.options.steady_video and _gpu_turn() is _gpu_lock:
            threads = 1     # a frame waits for the one before, which could not get its turn
        with ThreadPoolExecutor(threads, thread_name_prefix='swap') as swappers, \
             ThreadPoolExecutor(2, thread_name_prefix='find') as finders:
            try:
                skip = self._unused_models()
                tracker = Tracker((lambda picture, points: measure_face(picture, points, RESEARCH, skip)) if turned else None,
                                  getattr(roop.globals, 'det_score_threshold', 0.5))
                while True:
                    frame = frames.get()
                    if frame is not None and roop.globals.processing:
                        if not looking:
                            results.put(swappers.submit(lambda f=frame: (f, self._process_video_frame(f, []))))
                            continue
                        # Upright detection cannot follow a face, so it looks every time.
                        due = not turned or number % SEARCH_EVERY == 0
                        searches.append((frame, finders.submit(look, frame) if due else None))
                        number += 1
                    while searches and (frame is None or len(searches) > 3) and roop.globals.processing:
                        picture, found = searches.popleft()
                        tracker.add(picture, found.result() if found else None)
                        hand_over()
                    if frame is None:
                        break
                if roop.globals.processing:
                    hand_over(end=True)
            except Exception as exc:
                self._fail(exc)
                while frame is not None:
                    frame = frames.get()
            finally:
                self.last_links = {}
                results.put(None)


    def run_batch_inmem(self, source_video, target_video, frame_start, frame_end, fps, threads:int = 1, skip_audio=False):
        if source_video.lower().endswith('.webp'):
            frames = list(self._frames(source_video, frame_start, frame_end))
            height, width = frames[0].shape[:2] if frames else (0, 0)
            frame_count = len(frames)
            del frames
        else:
            cap = cv2.VideoCapture(source_video)
            frame_count = frame_end - frame_start
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            cap.release()

        processed_resolution = None
        for p in self.processors:
            if hasattr(p, 'getProcessedResolution'):
                processed_resolution = p.getProcessedResolution(width, height)
                print(f"Processed resolution: {processed_resolution}")
        if processed_resolution is not None:
            width = processed_resolution[0]
            height = processed_resolution[1]

        self.total_frames = frame_count
        self.num_threads = threads
        self.videowriter = FFMPEG_VideoWriter(target_video, (width, height), fps, codec=roop.globals.video_encoder, crf=roop.globals.video_quality, audiofile=None)

        # Both queues are short: they bound how many pictures are in memory.
        frames, results = Queue(4), Queue(threads + 2)
        progress_bar_format = '{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}{postfix}]'
        with tqdm(total=self.total_frames, desc='Processing', unit='frames', dynamic_ncols=True, bar_format=progress_bar_format) as progress:
            reader = Thread(target=self._read_frames, args=(source_video, frame_start, frame_end, frames))
            writer = Thread(target=self._write_frames, args=(results, lambda: self.update_progress(progress)))
            reader.start()
            writer.start()
            self._swap_frames(frames, results, threads)
            writer.join()
            reader.join()

        return_code = self.videowriter.close()
        self.videowriter = None  # FIX: null out so GC can collect
        if self.worker_error is not None:
            raise RuntimeError(f'Video processing failed: {self.worker_error}') from self.worker_error
        if return_code:
            raise RuntimeError(f'ffmpeg could not write {os.path.basename(target_video)} (exit code {return_code})')


    def update_progress(self, progress: Any = None) -> None:
        process = psutil.Process(os.getpid())
        memory_usage = process.memory_info().rss / 1024 / 1024 / 1024
        progress.set_postfix({
            'memory_usage': '{:.2f}'.format(memory_usage).zfill(5) + 'GB',
            'execution_threads': self.num_threads
        })
        progress.update(1)
        if self.progress_gradio is not None:
            self.progress_gradio((progress.n, self.total_frames), desc='Processing', total=self.total_frames, unit='frames')


    def process_frame(self, frame:Frame, chosen=None):
        """Swap one frame. In a video `chosen` holds the [(face set, face)] to
        swap and the number of faces in the picture, found beforehand."""
        if len(self.input_face_datas) < 1 and not self.options.show_face_masking:
            return frame
        in_video = chosen is not None
        if in_video:
            pairs, num_faces = chosen or ([], 0)
            num_swapped = len(pairs)
            result = self._swap_chosen(frame, pairs) if pairs else frame
        else:
            num_faces, num_swapped, result = self.swap_faces(frame)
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
            return self.retry_rotated(frame)
        return frame

    def retry_rotated(self, frame):
        """Only for upright detection: the search at any angle has looked there already."""
        for turn, back in ((rotate_clockwise, rotate_anticlockwise), (rotate_anticlockwise, rotate_clockwise)):
            _, num_swapped, result = self.swap_faces(np.ascontiguousarray(turn(frame)))
            if num_swapped > 0:
                return np.ascontiguousarray(back(result))
        return frame


    def _unused_models(self):
        """Analysis that nothing needs with the current options."""
        needed = {'recognition'}  # keeps the tracks of different people apart
        if any(getattr(self.options, name, False) for name in ('use_3d_recon', 'use_source_bank', 'use_frontalization')):
            needed.add('landmark_3d_68')
        if (self.options.restore_original_mouth or getattr(self.options, 'inner_mouth_blend', 0.0) > 0
                or getattr(self.options, 'expression_strength', 0.0) > 0 or get_face_analyser().landmarker is None):
            needed.add('landmark_2d_106')
        return {'recognition', 'landmark_3d_68', 'landmark_2d_106'} - needed


    def find_faces(self, frame, skip=()):
        lenient = roop.globals.no_face_action == eNoFaceAction.RETRY_ROTATED
        return get_all_faces_auto(frame, lenient=lenient, skip=skip) or []


    def swap_faces(self, frame):
        """(faces in the picture, faces swapped, picture) for a picture on its own."""
        faces = self.find_faces(frame, self._unused_models())
        # Temporal hint: if detection failed, retry each last-known face region
        if not faces and self.last_found_bboxes is not None:
            faces = [f for f in (_detect_face_in_roi(frame, bbox) for bbox in self.last_found_bboxes) if f is not None]
        if not faces:
            return 0, 0, frame
        self.last_found_bboxes = np.array([f.bbox for f in faces])
        pairs = self._choose(faces)
        return len(faces), len(pairs), self._swap_chosen(frame, pairs) if pairs else frame


    def _choose(self, faces):
        """[(face set, face)] to swap. `faces` go from left to right."""
        mode, chosen = self.options.swap_mode, self.options.selected_index
        if mode == "first":
            return [(chosen, faces[0])]
        if mode == "all":
            return [(chosen, face) for face in faces]
        if mode == "all_input":
            return list(enumerate(faces[:len(self.input_face_datas)]))
        distances = [[compute_cosine_distance(target.embedding, face.embedding) for face in faces]
                     for target in self.target_face_datas]
        return [(index, faces[i]) for index, i in self._match(distances)]


    def _match(self, distances):
        """[(face set, column)] for distances[target][person]: every target goes
        to the most similar person, and every person is used once."""
        single = len(self.target_face_datas) == 1
        pairs, used = [], set()
        ranked = sorted((d, t, p) for t, row in enumerate(distances) for p, d in enumerate(row))
        done = set()
        for distance, target, person in ranked:
            if distance > self.options.face_distance_threshold or target in done or person in used:
                continue
            index = self.options.selected_index if single else target
            if index < len(self.input_face_datas):
                pairs.append((index, person))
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
                self.first_track = min(tracked, key=lambda pair: pair[1].bbox[0])[0]
            pairs = [(self.options.selected_index, face) for track, face in tracked if track is self.first_track]
        elif mode == "all_input":
            for track, _ in sorted(tracked, key=lambda pair: pair[1].bbox[0]):
                if track.choice is None:
                    taken = {t.choice for t in tracker.tracks}
                    track.choice = next(i for i in range(len(tracker.tracks) + 1) if i not in taken)
            pairs = [(track.choice, face) for track, face in tracked if track.choice < len(self.input_face_datas)]
        else:
            # The identity of a track comes from its well visible frames, so it
            # still holds when the head is turned too far to recognise.
            known = [track.identity if track.identity is not None else face.embedding for track, face in tracked]
            distances = [[compute_cosine_distance(target.embedding, one) - (0.1 if track.choice == t else 0)
                          for (track, _), one in zip(tracked, known)] for t, target in enumerate(self.target_face_datas)]
            pairs = []
            for index, person in self._match(distances):
                track, face = tracked[person]
                track.choice = int(np.argmin([row[person] for row in distances]))
                pairs.append((index, face))
        return pairs, len(tracked)


    def _link_faces(self, tracked, chosen):
        """Tie each face to swap to the same swap in the frame before, for `steady`."""
        links = {}
        for index, face in chosen[0]:
            track = next(track for track, one in tracked if one is face)
            links[track.number, index] = face['steady'] = Link(self.last_links.get((track.number, index)))
        self.last_links = links
        return list(links.values())


    def _swap_chosen(self, frame, pairs):
        temp_frame = frame.copy()
        for index, face in pairs:
            temp_frame = self.process_face(index, face, temp_frame)

        # ── Apply manual include / exclude masks ────────────────────────────
        # Canonical masks and ref_kps warp masks are applied inside process_face.
        # This fallback full-frame blend only runs for genuinely legacy masks
        # (no ref_kps, not canonical) saved before face-crop tracking was added.
        # Uses faceset-0 entry as the representative mask for the whole frame.
        _legacy_fm = self.face_masks.get(0)
        if (_legacy_fm is not None
                and _legacy_fm.get('ref_kps') is None
                and not _legacy_fm.get('is_canonical', False)):
            h, w = frame.shape[:2]
            combined = np.zeros((h, w), dtype=np.float32)

            exc = _legacy_fm.get('exclude_mask')
            if exc is not None:
                if exc.shape[:2] != (h, w):
                    exc = cv2.resize(exc, (w, h), interpolation=cv2.INTER_LINEAR)
                combined = np.maximum(combined, exc)

            inc = _legacy_fm.get('include_mask')
            if inc is not None:
                if inc.shape[:2] != (h, w):
                    inc = cv2.resize(inc, (w, h), interpolation=cv2.INTER_LINEAR)
                combined = combined * (1.0 - inc)

            temp_frame = self.simple_blend_with_mask(temp_frame, frame, combined)

        return temp_frame


    def process_face(self, face_index, target_face:Face, frame:Frame):
        # Every step below works in the upright face, whatever its angle in the
        # picture: one warp out of the untouched frame and one back into it.
        orig_fh, orig_fw = frame.shape[:2]
        # The options that bring back original details need the picture as it was.
        original = frame
        if self.options.restore_original_mouth or getattr(self.options, 'inner_mouth_blend', 0.0) > 0:
            original = frame.copy()

        enhanced_frame = None
        # inputface is assigned after pose computation below (supports source bank)
        inputface = None

        # ── Model output size (inswapper uses 128 × 128) ─────────────────────
        swap_p = next((p for p in self.processors if p.type == 'swap'), None)
        model_output_size = getattr(swap_p, 'model_output_size', 128)

        subsample_size = self.options.subsample_size
        # Ensure subsample_size is an integer multiple of model_output_size
        if subsample_size < model_output_size:
            subsample_size = model_output_size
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
                    dist = (tgt_yaw_deg - yaw_d) ** 2 + (tgt_pitch_deg - pitch_d) ** 2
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
                        import copy
                        posed_input = copy.copy(inputface)
                        posed_input.normed_embedding = posed_face.normed_embedding
                        inputface = posed_input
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

        for p in self.processors:
            if p.type == 'swap':
                tiles = self.implode_pixel_boost(aligned_for_swap, model_output_size, subsample_total)
                tiles = tiles[..., ::-1].transpose(0, 3, 1, 2).astype(np.float32) / 255.0
                for _ in range(0, self.options.num_swap_steps):
                    tiles = np.rint(p.Run(inputface, target_face, tiles) * 255.0).clip(0, 255) / 255.0
                    tiles = tiles.astype(np.float32)
                tiles = np.rint(tiles * 255.0).astype(np.uint8).transpose(0, 2, 3, 1)[..., ::-1]
                fake_frame = self.explode_pixel_boost(tiles, model_output_size, subsample_total, subsample_size)
                # ── Defrontalize after swap (Option 2) ────────────────────────
                if M_frontal is not None:
                    try:
                        from roop.face_frontalize import defrontalize_crop
                        fake_frame = defrontalize_crop(fake_frame, M_frontal)
                    except Exception as e:
                        print(f"[ProcessMgr] Defrontalization failed: {e}")
            elif p.type == 'mask':
                fake_frame = self.process_mask(p, aligned_img, fake_frame)
            else:
                enhanced_frame, _ = p.Run(self.input_face_datas[face_index], target_face, fake_frame)

        # ── Resolve manual include / exclude mask (canonical crop-space) ──────
        # combined=1 → original pixels wanted   [exclude / red paint]
        # combined=0 → swapped pixels wanted
        #
        # IMPORTANT: we do NOT blend this into fake_frame/enhanced_frame here.
        # Doing so previously replaced the excluded area with `aligned_img`,
        # which had already been downsampled to subsample_size and would later
        # be upsampled again to the paste resolution (and, for angled faces,
        # warped a second time) — a double/triple resample that visibly
        # softened the "excluded" region relative to the true source frame.
        # Instead we carry `_exclude_mask_crop` (same canonical coordinate
        # space fake_frame is in right now) through to paste_upscale, which
        # composites it straight against the pristine, never-resampled
        # `frame`, with the same edge feathering (mask_offsets[4]) used for
        # the rest of the face mask.
        #
        # Two source modes:
        #   canonical=True  — mask painted directly on face crop; resize to subsample_size.
        #   ref_kps         — legacy mask in full-frame coords; warp via M_ref.
        #                     Uses orig_fh/orig_fw so autorotate_faces doesn't corrupt dims.
        #
        # face_index selects the per-faceset mask; falls back to faceset 0 when only
        # one mask was painted (single-face / "first found" scenarios).
        _exclude_mask_crop = None
        _fm = self.face_masks.get(face_index)
        if _fm is None and self.face_masks:
            _fm = self.face_masks.get(0)
        if _fm is not None:
            _exc_mask  = _fm.get('exclude_mask')
            _inc_mask  = _fm.get('include_mask')
            _ref_kps   = _fm.get('ref_kps')
            _canonical = _fm.get('is_canonical', False)
            if _canonical:
                try:
                    def _resize_to_ss(mask):
                        if mask is None:
                            return None
                        mh, mw = mask.shape[:2]
                        if (mh, mw) == (subsample_size, subsample_size):
                            return mask
                        m8 = cv2.resize((mask * 255.0).clip(0, 255).astype(np.uint8),
                                        (subsample_size, subsample_size),
                                        interpolation=cv2.INTER_LINEAR)
                        return m8.astype(np.float32) / 255.0

                    exc_can = _resize_to_ss(_exc_mask)
                    inc_can = _resize_to_ss(_inc_mask)

                    combined_can = np.zeros((subsample_size, subsample_size), dtype=np.float32)
                    if exc_can is not None:
                        combined_can = np.maximum(combined_can, exc_can)
                    if inc_can is not None:
                        combined_can = combined_can * (1.0 - inc_can)

                    if np.any(combined_can > 0):
                        _exclude_mask_crop = combined_can
                except Exception as e:
                    print(f"[ProcessMgr] Canonical mask resolution failed: {e}")

            elif _ref_kps is not None:
                try:
                    from roop.face_util import estimate_norm
                    # Use original (pre-rotation-rebind) frame dimensions so that
                    # ref_kps — which are always in full-frame coords — map correctly.
                    fh, fw = orig_fh, orig_fw
                    M_ref = estimate_norm(_ref_kps, subsample_size)

                    def _to_canonical(mask):
                        if mask is None:
                            return None
                        mh, mw = mask.shape[:2]
                        m8 = (
                            cv2.resize((mask * 255.0).clip(0, 255).astype(np.uint8),
                                       (fw, fh), interpolation=cv2.INTER_LINEAR)
                            if (mh, mw) != (fh, fw)
                            else (mask * 255.0).clip(0, 255).astype(np.uint8)
                        )
                        c = cv2.warpAffine(m8, M_ref, (subsample_size, subsample_size),
                                           flags=cv2.INTER_LINEAR,
                                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)
                        return c.astype(np.float32) / 255.0

                    exc_can = _to_canonical(_exc_mask)
                    inc_can = _to_canonical(_inc_mask)

                    combined_can = np.zeros((subsample_size, subsample_size), dtype=np.float32)
                    if exc_can is not None:
                        combined_can = np.maximum(combined_can, exc_can)
                    if inc_can is not None:
                        combined_can = combined_can * (1.0 - inc_can)

                    if np.any(combined_can > 0):
                        _exclude_mask_crop = combined_can
                except Exception as e:
                    print(f"[ProcessMgr] Warp-based mask resolution failed: {e}")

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
        result = self.paste_face(fake_frame, enhanced_frame, M, frame, mask_offsets, face_lm if outline is None else outline, _exclude_mask_crop,
                                 target_face.get('visible', 1.0) if isinstance(target_face, dict) else 1.0,
                                 target_face.get('steady') if isinstance(target_face, dict) else None)

        # ── Inner-mouth (teeth / tongue) blend ───────────────────────────────
        # Blends the original target frame back into the inner-lip opening so
        # inswapper artefacts on teeth and tongue are replaced with the crisp
        # source pixels.  Only affects the area enclosed by the 8 inner-lip
        # landmarks — the outer lips and the rest of the face are untouched.
        _imb = getattr(self.options, 'inner_mouth_blend', 0.0)
        if _imb > 0.0 and face_lm is not None:
            _inner_mask = self.create_inner_mouth_mask(face_lm, frame.shape, mask_offsets[4])
            if _inner_mask is not None:
                _m3 = _inner_mask[:, :, np.newaxis]
                result = (result.astype(np.float32) * (1.0 - _imb * _m3) +
                          original.astype(np.float32) * (_imb * _m3)).astype(np.uint8)

        if self.options.restore_original_mouth:
            mouth_cutout, mouth_bb, mouth_polygon = self.create_mouth_mask(target_face, original, mask_offsets)
            result = self.apply_mouth_area(result, mouth_cutout, mouth_bb, mouth_polygon, mask_offsets[5])

        return result


    @staticmethod
    def crop_matrix(face, size):
        """Frame -> upright crop of `size` pixels, a multiple of 128."""
        align = face.get('align') if isinstance(face, dict) else None
        if align is None:
            align = similarity(face.kps, TEMPLATE)
        # The swap models expect the 112 px template with 8 px more on each side.
        return (align + [[0, 0, 8], [0, 0, 0]]) * (size / 128)


    def simple_blend_with_mask(self, image1, image2, mask):
        # mask may be 2-D (H×W) or 3-D (H×W×3); normalise to H×W×1 so it
        # broadcasts cleanly against BGR images without needing an explicit loop.
        if mask.ndim == 2:
            mask = mask[:, :, np.newaxis]
        elif mask.shape[2] == 3:
            mask = mask[:, :, :1]   # collapse to single channel
        blended_image = image1.astype(np.float32) * (1.0 - mask) + image2.astype(np.float32) * mask
        return blended_image.astype(np.uint8)


    def paste_face(self, fake_face, enhanced, M, target_img, mask_offsets, face_landmarks=None, exclude_mask=None, strength=1.0, link=None):
        """Blend the upright face back into `target_img` (changed in place).
        `strength` below 1 lets the original show through a face that turns away,
        `link` holds the face steady over the frames of a video."""
        size = 512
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
        if face_landmarks is not None:
            lm_mask = self.create_landmark_mask(move(face_landmarks, to_face), (size, size), mask_offsets[4])
            img_matte = np.minimum(img_matte, lm_mask)
        img_matte[:1, :] = img_matte[-1:, :] = img_matte[:, :1] = img_matte[:, -1:] = 0
        img_matte = self.blur_area(img_matte, mask_offsets[4]).astype(np.float32) / 255
        # The blur may reach the border of the square, which must stay invisible.
        img_matte *= self._border_fade(size)

        # Parts the user painted out keep the untouched original.
        if exclude_mask is not None:
            em = cv2.resize((exclude_mask * 255.0).clip(0, 255).astype(np.uint8), (size, size), interpolation=cv2.INTER_LINEAR)
            img_matte *= 1 - self.blur_area(em, mask_offsets[4]).astype(np.float32) / 255

        original = warp_shrinking(target_img, to_face, (size, size), cv2.BORDER_REPLICATE)
        fake_face = self.match_edges(fake_face, original, img_matte)
        if link is not None:
            fake_face = steady(fake_face, original, link)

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

        under = region.astype(np.float32)
        change = cv2.multiply(cv2.subtract(face.astype(np.float32), under), cv2.merge([matte] * 3))
        blended = cv2.convertScaleAbs(cv2.add(under, change))

        if self.options.show_face_area_overlay:
            # Green in the core (mask≈1), yellow/orange at the edge blend zone
            # (mask≈0.5), invisible outside.
            overlay = np.zeros_like(blended)
            overlay[:, :, 1] = (matte * 200).astype(np.uint8)
            overlay[:, :, 2] = np.clip((1.0 - matte) * matte * 4 * 255, 0, 255).astype(np.uint8)
            blended = cv2.addWeighted(blended, 0.6, overlay, 0.4, 0)
        target_img[y0:y1, x0:x1] = blended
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
        return np.clip(face + shift, 0, 255).astype(np.uint8)


    @staticmethod
    def _border_fade(size, width=8):
        ramp = np.clip(np.minimum(np.arange(size), np.arange(size)[::-1]) / width, 0, 1).astype(np.float32)
        return np.minimum(ramp[None, :], ramp[:, None])


    def blur_area(self, img_matte, face_mask_blend):
        # Always apply minimal anti-aliasing after the affine warp
        img_matte = cv2.GaussianBlur(img_matte, (3, 3), 0)
        if face_mask_blend <= 0:
            return img_matte
        mask_h_inds, mask_w_inds = np.where(img_matte > 127)
        if len(mask_h_inds) == 0 or len(mask_w_inds) == 0:
            return img_matte
        mask_h = np.max(mask_h_inds) - np.min(mask_h_inds)
        mask_w = np.max(mask_w_inds) - np.min(mask_w_inds)
        mask_size = int(np.sqrt(mask_h * mask_w))
        # blend_px controls ONLY edge softness — no erosion, mask coverage unchanged
        blend_px = max(1, int(mask_size * face_mask_blend / 200))
        blur_size = blend_px * 2 + 1
        return cv2.GaussianBlur(img_matte, (blur_size, blur_size), 0)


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
            kernel    = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (expand_px * 2 + 1, expand_px * 2 + 1))
            mask = cv2.dilate(mask, kernel, iterations=1)

        return mask


    def implode_pixel_boost(self, aligned_face_frame, model_size, pixel_boost_total:int):
        subsample_frame = aligned_face_frame.reshape(model_size, pixel_boost_total, model_size, pixel_boost_total, 3)
        subsample_frame = subsample_frame.transpose(1, 3, 0, 2, 4).reshape(pixel_boost_total ** 2, model_size, model_size, 3)
        return subsample_frame

    def explode_pixel_boost(self, subsample_frame, model_size, pixel_boost_total, pixel_boost_size):
        final_frame = np.stack(subsample_frame, axis=0).reshape(pixel_boost_total, pixel_boost_total, model_size, model_size, 3)
        final_frame = final_frame.transpose(2, 0, 3, 1, 4).reshape(pixel_boost_size, pixel_boost_size, 3)
        return final_frame

    def process_mask(self, processor, frame:Frame, target:Frame):
        img_mask = processor.Run(frame, self.options.masking_text)
        img_mask = cv2.resize(img_mask, (target.shape[1], target.shape[0]))
        img_mask = np.reshape(img_mask, [img_mask.shape[0], img_mask.shape[1], 1])

        if self.options.show_face_masking:
            result = (1 - img_mask) * frame.astype(np.float32)
            return np.uint8(result)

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
        pts = landmarks_2d[_INNER_LIP_IDX].astype(np.int32)
        hull = cv2.convexHull(pts)
        mask = np.zeros(frame_shape[:2], dtype=np.uint8)
        cv2.fillConvexPoly(mask, hull, 255)

        mouth_w = max(1, int(np.ptp(pts[:, 0])))
        mouth_h = max(1, int(np.ptp(pts[:, 1])))
        face_size = max(1, int(np.sqrt(mouth_w * mouth_h)))
        blur_px = max(1, int(face_size * blend_amount / 300))
        mask = cv2.GaussianBlur(mask.astype(np.float32), (blur_px * 2 + 1, blur_px * 2 + 1), 0)

        max_val = mask.max()
        if max_val <= 0:
            return None
        return mask / max_val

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
                dilate_px = max(0, min(int(mouth_blend), box_width // 4))
                if dilate_px > 0:
                    dilate_kernel = cv2.getStructuringElement(
                        cv2.MORPH_ELLIPSE, (dilate_px * 2, dilate_px * 2))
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

            if self.options.show_face_area_overlay:
                # Draw a red overlay on the mouth restore region so it's visible
                # alongside the green face-swap overlay
                red_overlay = np.zeros_like(frame[min_y:max_y, min_x:max_x])
                red_overlay[:, :, 2] = 255  # BGR red
                frame[min_y:max_y, min_x:max_x] = cv2.addWeighted(
                    frame[min_y:max_y, min_x:max_x], 0.5, red_overlay, 0.5, 0)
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
        for p in self.processors:
            p.Release()
        self.processors.clear()
        # FIX: Null out writer references after closing so GC can collect them
        if self.videowriter is not None:
            self.videowriter.close()
            self.videowriter = None
        # FIX: Clear face data and cached frame references so nothing holds VRAM-backed data
        self.input_face_datas = []
        self.target_face_datas = []
        self.last_swapped_frame = None