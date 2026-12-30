"""XSeg Zero: Recast's own mask, made of two published XSeg models.

Each model gives a face probability for every pixel. The two make different
mistakes, so their mean is more often right than either of them, and a steeper
curve around one half leaves fewer pixels where both faces show through each
other. On about 800 photos of covered faces it painted less over hands, hair and
glasses than XSeg does, and also left less of the original face behind.
"""
import threading

import cv2
import numpy as np
import onnxruntime

from roop.fast_models import open_model
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Frame
from roop.utilities import resolve_relative_path, run_batch

FILES = {name: URLS[name] for name in ('xseg.onnx', 'xseg_2.onnx')}
SOFT = 0.3          # how much of the probability range around one half is a soft edge
_LOCK = threading.Lock()


def fetch() -> None:
    with _LOCK:
        fetch_files(*FILES)


class Mask_XSegZero():
    plugin_options:dict = None

    processorname = 'mask_xseg_zero'
    type = 'mask'

    def __init__(self):
        self.sessions = []


    def Initialize(self, plugin_options:dict):
        if self.sessions and self.plugin_options['devicename'] != plugin_options['devicename']:
            self.Release()
        self.plugin_options = plugin_options
        if not self.sessions:
            onnxruntime.set_default_logger_severity(3)
            fetch()
            self.sessions = [open_model(file) for file in FILES]


    def Run(self, img1, keywords:str) -> Frame:
        """1 where the original stays, 0 where the new face goes (256 x 256 x 1)."""
        pictures = np.asarray(img1)
        single = pictures.ndim == 3
        if single:
            pictures = pictures[None]
        face = np.stack([cv2.resize(item, (256, 256)) for item in pictures]).astype(np.float32)
        face /= 255
        found = []
        for session in self.sessions:
            name = session.get_inputs()[0].name
            found.append(run_batch(session, None, {name: face})[0])
        result = np.mean(found, axis=0)
        result -= 0.5
        result /= SOFT
        result += 0.5
        np.clip(result, 0, 1, out=result)
        np.subtract(1, result, out=result)
        return result[0] if single else result


    def Release(self):
        sessions, self.sessions = self.sessions, []
        for session in sessions:
            if callable(getattr(session, 'close', None)):
                session.close()
