import cv2
import numpy as np

from roop.any_angle import scale_of
from roop.fast_models import open_model
from roop.gpen_graph import MIX_AT
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Face, Frame, FaceSet
from roop.utilities import resolve_relative_path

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
        if self.model == 'zero':
            result = self._zero(temp_frame, temp_frame.shape[0] / scale_of(target_face.matrix))
        else:
            result = self._enhance(temp_frame, MODELS[self.model][0], 'result')
        return result, result.shape[0] / temp_frame.shape[0]


    def _zero(self, face, on_screen):
        """`on_screen` is the side in pixels that the square of the face covers."""
        large = np.clip((on_screen - SMALL) / (LARGE - SMALL), 0, 1)
        if large == 0:
            return self._enhance(face, 256, 'detail')
        fine = self._enhance(face, 1024, 'detail')
        if large == 1:
            return fine
        return cv2.addWeighted(fine, large, resized(self._enhance(face, 256, 'detail'), 1024), 1 - large, 0)


    def _enhance(self, face, size, kind):
        """`result`: the picture GPEN makes. `detail`: the face with only the
        detail from it that is finer than the pixels of the swap."""
        session = self.sessions[size]
        if face.shape[0] > size:
            face = resized(face, size)
        if session.get_inputs()[0].name == 'face':     # see gpen_graph.py
            result = session.run([kind], {'face': face[None]})[0][0]
            if result.dtype != np.uint8:
                result = np.rint(result).clip(0, 255).astype(np.uint8)
            return result

        planes = cv2.dnn.blobFromImage(
            resized(face, size), scalefactor=1 / 127.5,
            size=(size, size), mean=(127.5, 127.5, 127.5), swapRB=True,
            crop=False, ddepth=cv2.CV_32F)
        planes = session.run(None, {session.get_inputs()[0].name: planes})[0][0]
        np.add(planes, 1, out=planes)
        np.multiply(planes, 127.5, out=planes)
        result = cv2.merge((planes[2], planes[1], planes[0]))
        np.clip(result, 0, 255, out=result)
        if kind == 'detail':
            side = min(face.shape[0], MIX_AT)
            missing = resized(face, side).astype(np.float32) - resized(result, side)
            missing = cv2.GaussianBlur(missing, (3, 3), 0.5, borderType=cv2.BORDER_REPLICATE)
            result = result + cv2.resize(missing, (size, size), interpolation=cv2.INTER_LINEAR)
        return np.rint(result).clip(0, 255).astype(np.uint8)


    def Release(self):
        self.sessions = {}


def resized(picture, size):
    if picture.shape[0] == size:
        return picture
    return cv2.resize(picture, (size, size), interpolation=cv2.INTER_AREA if picture.shape[0] > size else cv2.INTER_CUBIC)
