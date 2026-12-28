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
from roop.typing import Frame
from roop.utilities import conditional_download, resolve_relative_path

FILES = {
    'xseg.onnx': 'https://huggingface.co/countfloyd/deepfake/resolve/main/xseg.onnx',
    'xseg_2.onnx': 'https://github.com/facefusion/facefusion-assets/releases/download/models-3.1.0/xseg_2.onnx',
}
SOFT = 0.3          # how much of the probability range around one half is a soft edge
_LOCK = threading.Lock()


def fetch() -> None:
    with _LOCK:
        for file, url in FILES.items():
            conditional_download(resolve_relative_path('../models'), [url], [file])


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
        face = cv2.resize(img1, (256, 256)).astype(np.float32)[None] / 255
        found = [session.run(None, {session.get_inputs()[0].name: face})[0][0] for session in self.sessions]
        return 1 - np.clip(0.5 + (np.mean(found, axis=0) - 0.5) / SOFT, 0, 1)


    def Release(self):
        self.sessions = []
