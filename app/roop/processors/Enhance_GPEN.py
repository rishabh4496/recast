import cv2
import numpy as np

from roop.any_angle import scale_of
from roop.fast_models import open_model
from roop.gpen_graph import MIX_AT
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Face, Frame, FaceSet
from roop.utilities import resolve_relative_path, run_batch

# picture size -> (file, download)
FILES = {
    256: ('GPEN-BFR-256.onnx', URLS['GPEN-BFR-256.onnx']),
    512: ('GPEN-BFR-512.onnx', URLS['GPEN-BFR-512.onnx']),
    1024: ('GPEN-BFR-1024.onnx', URLS['GPEN-BFR-1024.onnx']),
}
MODELS = {'256': [256], '512': [512], '1024': [1024], 'zero': [256, 1024]}

# GPEN Zero changes from the small to the large network while the square around
# the face grows between these sizes in the picture. In between it mixes both,
# so that nothing jumps when somebody walks towards the camera.
SMALL, LARGE = 256, 352


class Enhance_GPEN():
    """GPEN at one of three sizes, or GPEN Zero: the small network for small
    faces and the large one for large faces. Zero takes only the fine detail
    from them and keeps the shape, light and likeness of the swap."""
    plugin_options:dict = None
    model = None

    processorname = 'gpen'
    type = 'enhance'

    def __init__(self):
        self.sessions = {}


    def Initialize(self, plugin_options:dict):
        model = plugin_options.get('model', '512')
        if self.sessions and (self.plugin_options['devicename'] != plugin_options['devicename'] or self.model != model):
            self.Release()
        self.plugin_options, self.model = plugin_options, model
        for size in MODELS[model]:
            if size not in self.sessions:
                file, url = FILES[size]
                fetch_files(file)
                self.sessions[size] = open_model(file)


    def Run(self, source_faceset: FaceSet, target_face: Face, temp_frame: Frame) -> Frame:
        pictures = np.asarray(temp_frame)
        single = pictures.ndim == 3
        if self.model == 'zero':
            result = self._zero(pictures, pictures.shape[-3] / scale_of(target_face.matrix))
        else:
            result = self._enhance(pictures, MODELS[self.model][0], 'result')
        if single and result.ndim == 4:
            result = result[0]
        return result, result.shape[-3] / pictures.shape[-3]


    def _zero(self, face, on_screen):
        """`on_screen` is the side in pixels that the square of the face covers."""
        large = np.clip((on_screen - SMALL) / (LARGE - SMALL), 0, 1)
        if large == 0:
            return self._enhance(face, 256, 'detail')
        fine = self._enhance(face, 1024, 'detail')
        if large == 1:
            return fine
        small = self._enhance(face, 256, 'detail')
        if fine.ndim == 4:
            small = np.stack([resized(item, 1024) for item in small])
            return np.stack([cv2.addWeighted(a, large, b, 1 - large, 0) for a, b in zip(fine, small)])
        return cv2.addWeighted(fine, large, resized(small, 1024), 1 - large, 0)


    def _enhance(self, face, size, kind):
        """`result`: the picture GPEN makes. `detail`: the face with only the
        detail from it that is finer than the pixels of the swap."""
        session = self.sessions[size]
        single = face.ndim == 3
        batch = face[None] if single else face
        if batch.shape[1] > size or batch.shape[2] > size:
            batch = np.stack([resized(item, size) for item in batch])
        if session.get_inputs()[0].name == 'face':     # see gpen_graph.py
            result = run_batch(session, [kind], {'face': batch})[0]
            if result.dtype != np.uint8:
                result = np.rint(result).clip(0, 255).astype(np.uint8)
            return result[0] if single else result

        planes = np.concatenate([cv2.dnn.blobFromImage(
            resized(item, size), scalefactor=1 / 127.5,
            size=(size, size), mean=(127.5, 127.5, 127.5), swapRB=True,
            crop=False, ddepth=cv2.CV_32F) for item in batch])
        planes = run_batch(session, None, {session.get_inputs()[0].name: planes})[0]
        np.add(planes, 1, out=planes)
        np.multiply(planes, 127.5, out=planes)
        result = np.stack([cv2.merge((item[2], item[1], item[0])) for item in planes])
        np.clip(result, 0, 255, out=result)
        if kind == 'detail':
            details = []
            for original, enhanced in zip(batch, result):
                side = min(original.shape[0], MIX_AT)
                missing = resized(original, side).astype(np.float32) - resized(enhanced, side)
                missing = cv2.GaussianBlur(missing, (3, 3), 0.5, borderType=cv2.BORDER_REPLICATE)
                details.append(enhanced + cv2.resize(missing, (size, size), interpolation=cv2.INTER_LINEAR))
            result = np.stack(details)
        result = np.rint(result).clip(0, 255).astype(np.uint8)
        return result[0] if single else result


    def Release(self):
        sessions, self.sessions = self.sessions, {}
        for session in sessions.values():
            if callable(getattr(session, 'close', None)):
                session.close()


def resized(picture, size):
    if picture.shape[0] == size:
        return picture
    return cv2.resize(picture, (size, size), interpolation=cv2.INTER_AREA if picture.shape[0] > size else cv2.INTER_CUBIC)
