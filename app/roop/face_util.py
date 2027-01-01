import os
import threading
from typing import Any
import insightface

import roop.globals
from roop.typing import Frame, Face

import cv2
import numpy as np
from insightface.model_zoo.scrfd import SCRFD
from skimage import transform as trans
from roop.any_angle import find_faces, measure
from roop.fast_models import open_model
from roop.utilities import (
    LockedSession,
    _configure_cuda_provider_options,
    create_inference_session,
    resolve_relative_path,
)

SCANNER_FILE = 'scrfd_34g_gnkps.onnx'
FACE_ANALYSER = None
THREAD_LOCK_ANALYSER = threading.Lock()
_current_det_thresh = None
_current_force_cpu = None


def release_face_analyser():
    global FACE_ANALYSER, _current_force_cpu
    with THREAD_LOCK_ANALYSER:
        if FACE_ANALYSER is not None:
            del FACE_ANALYSER
            FACE_ANALYSER = None
        _current_force_cpu = None


def get_face_analyser() -> Any:
    global FACE_ANALYSER, _current_det_thresh, _current_force_cpu

    with THREAD_LOCK_ANALYSER:
        desired_thresh = getattr(roop.globals, 'det_score_threshold', 0.5)
        force_cpu = bool(getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False))
        if (FACE_ANALYSER is None
                or roop.globals.g_current_face_analysis != roop.globals.g_desired_face_analysis
                or force_cpu != _current_force_cpu):
            model_path = resolve_relative_path('..')
            # InsightFace looks in root/models/name. The model folder can be somewhere else (standalone
            # installs), and an absolute name replaces that whole path, so nothing is downloaded twice.
            pack = resolve_relative_path('../models/buffalo_l')
            if not os.path.isdir(pack):
                pack = "buffalo_l"
            allowed_modules = roop.globals.g_desired_face_analysis
            roop.globals.g_current_face_analysis = roop.globals.g_desired_face_analysis
            if force_cpu:
                print("Forcing CPU for Face Analysis")
                FACE_ANALYSER = insightface.app.FaceAnalysis(
                    name=pack,
                    root=model_path, providers=["CPUExecutionProvider"], allowed_modules=allowed_modules
                )
            else:
                trt_dir = os.environ.get("RECAST_TRT_PACKAGE_DIR",
                                         resolve_relative_path("../optional/tensorrt-rtx"))
                trt_installed = (bool(roop.globals.tensorrt_wanted)
                                 and os.path.isfile(os.path.join(trt_dir, ".recast-setup-tensorrt.json")))
                init_providers = (["CPUExecutionProvider"] if trt_installed
                                  else _configure_cuda_provider_options(roop.globals.execution_providers))
                FACE_ANALYSER = insightface.app.FaceAnalysis(
                    name=pack, root=model_path, providers=init_providers, allowed_modules=allowed_modules
                )
            FACE_ANALYSER.prepare(
                ctx_id=0,
                det_size=(640, 640) if roop.globals.default_det_size else (320, 320),
                det_thresh=desired_thresh,
            )
            files = {
                'detection': 'det_10g.onnx',
                'recognition': 'w600k_r50.onnx',
                'landmark_2d_106': '2d106det.onnx',
                'landmark_3d_68': '1k3d68.onnx',
            }
            for name, model in FACE_ANALYSER.models.items():
                session = model.session
                if not force_cpu and roop.globals.tensorrt_wanted:
                    path = getattr(model, 'model_file', None) or getattr(model.session, '_model_path', None)
                    if not path:
                        path = resolve_relative_path(f'../models/buffalo_l/{files.get(name, "")}')
                    if path and os.path.isfile(path):
                        try:
                            session = create_inference_session(path, None, roop.globals.execution_providers)
                        except Exception as exc:
                            print(f'[face_util] {os.path.basename(path)} stays on CUDA: {exc!r}')
                model.session = (session if getattr(session, 'supports_concurrent_runs', False)
                                 else LockedSession(session))
            # Places 68 points much more steadily than the detector does its five,
            # also on faces seen from the side, above or below.
            providers = ['CPUExecutionProvider'] if force_cpu else None
            FACE_ANALYSER.landmarker = None
            if os.path.isfile(resolve_relative_path('../models/hrffa.onnx')):
                FACE_ANALYSER.landmarker = open_model('hrffa.onnx', providers=providers)
            # Finds small and turned faces in one look, see any_angle.py.
            FACE_ANALYSER.scanner = None
            if os.path.isfile(resolve_relative_path(f'../models/{SCANNER_FILE}')):
                try:
                    FACE_ANALYSER.scanner = SCRFD(session=open_model(SCANNER_FILE, providers=providers))
                except Exception as exc:    # faces are still found without it, only fewer
                    print(f'[face_util] {SCANNER_FILE} cannot be used: {exc!r}')
            _current_force_cpu = force_cpu

        # InsightFace keeps the active detector threshold on both FaceAnalysis
        # and its SCRFD model. Updating those fields changes postprocessing only;
        # the detector and its (possibly TensorRT-wrapped) session stay loaded.
        if _current_det_thresh != desired_thresh:
            FACE_ANALYSER.det_thresh = desired_thresh
            FACE_ANALYSER.det_model.det_thresh = desired_thresh
            _current_det_thresh = desired_thresh
    return FACE_ANALYSER


# The detector misses faces that fill almost the whole picture. Giving them a
# border this wide (relative to the longer side) makes them detectable again.
_CLOSE_UP_BORDER = 0.6


def _retry_with_border(detect, frame: Frame, cancelled=None) -> Any:
    """Run `detect`, and once more with a border around the frame if it finds
    nothing. Coordinates are always returned relative to the original frame."""
    faces = detect(frame)
    if faces or faces is None or (cancelled is not None and cancelled()):
        return faces
    h, w = frame.shape[:2]
    pad = int(max(h, w) * _CLOSE_UP_BORDER)
    bordered = cv2.copyMakeBorder(frame, pad, pad, pad, pad, cv2.BORDER_CONSTANT)
    found = []
    for face in detect(bordered) or []:
        for name in ('bbox', 'kps', 'landmark_2d_106', 'landmark_3d_68'):
            points = getattr(face, name, None)
            if points is None:
                continue
            points = np.array(points, dtype=np.float32)
            if name == 'bbox':
                points -= pad
            else:
                points[:, :2] -= pad
            setattr(face, name, points)
        x1, y1, x2, y2 = face.bbox[:4]
        if 0 <= (x1 + x2) / 2 < w and 0 <= (y1 + y2) / 2 < h:
            found.append(face)
    return found


def _detect_upright(frame: Frame) -> Any:
    return sorted(get_face_analyser().get(frame), key=lambda x: x.bbox[0])


def get_first_face(frame: Frame) -> Any:
    faces = get_all_faces(frame)
    return faces[0] if faces else None


def get_all_faces(frame: Frame, cancelled=None) -> Any:
    """All faces from left to right, [] if there are none, None on an error."""
    try:
        return _retry_with_border(_detect_upright, frame, cancelled)
    except Exception as exc:
        print(f"[face_util] Face detection failed: {exc!r}")
        return None


def get_all_faces_any_orientation(frame: Frame, lenient=False, skip=(), side_by_side=map, cancelled=None) -> Any:
    """Faces at ANY angle, see any_angle.py. [] if there are none, None on an error."""
    try:
        return find_faces(get_face_analyser(), frame, _det_threshold(), lenient, skip, side_by_side, cancelled)
    except Exception as exc:
        print(f"[face_util] Face detection failed: {exc!r}")
        return None


def measure_face(frame: Frame, points, strictness=1.0, skip=()) -> Any:
    """The face near five given points, measured upright, or None."""
    track_cache = getattr(points, '_track_cache', None)
    if track_cache is None:
        return measure(get_face_analyser(), frame, points, _det_threshold() * strictness, skip)
    skip_names = set(skip)
    skip_names.add('recognition')
    return measure(
        get_face_analyser(), frame, points, _det_threshold() * strictness, skip_names,
        cached_embedding=track_cache.get('embedding'),
        cached_normed_embedding=track_cache.get('normed_embedding'),
        expected_score=track_cache.get('det_score'),
    )


def _det_threshold():
    return float(getattr(roop.globals, 'det_score_threshold', 0.5))


def get_all_faces_auto(frame: Frame, lenient=False, skip=(), side_by_side=map, cancelled=None) -> Any:
    """get_all_faces(), upgraded to any-orientation detection when the
    'Auto rotate tilted Faces' option is on."""
    if getattr(roop.globals, 'autorotate_faces', False):
        return get_all_faces_any_orientation(frame, lenient, skip, side_by_side, cancelled)
    if cancelled is not None and cancelled():
        return []
    return get_all_faces(frame, cancelled)


def rotate_image_90(image, rotate=True):
    if rotate:
        return np.rot90(image)
    else:
        return np.rot90(image, 1, (1, 0))


def rotate_anticlockwise(frame):
    return rotate_image_90(frame)


def rotate_clockwise(frame):
    return rotate_image_90(frame, False)


# alignment code from insightface https://github.com/deepinsight/insightface/blob/master/python-package/insightface/utils/face_align.py

arcface_dst = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


def estimate_norm(lmk, image_size=112):
    assert lmk.shape == (5, 2)
    if image_size % 112 == 0:
        ratio = float(image_size) / 112.0
        diff_x = 0
    elif image_size % 128 == 0:
        ratio = float(image_size) / 128.0
        diff_x = 8.0 * ratio
    elif image_size % 512 == 0:
        ratio = float(image_size) / 512.0
        diff_x = 32.0 * ratio

    dst = arcface_dst * ratio
    dst[:, 0] += diff_x
    tform = trans.SimilarityTransform()
    tform.estimate(lmk, dst)
    M = tform.params[0:2, :]
    return M



# aligned, M = norm_crop2(f[1], face.kps, 512)
def align_crop(img, landmark, image_size=112, mode="arcface"):
    M = estimate_norm(landmark, image_size)
    warped = cv2.warpAffine(img, M, (image_size, image_size), borderValue=0.0)
    return warped, M


