"""Where the shots of a video begin, found by TransNetV2 (Soucek and Lokoc, MIT).

The network looks at tiny 48 x 27 pictures, 100 at a time, and says for every
frame whether a shot ends there. It knows hard cuts and fades apart from fast
motion and flashes, which a difference between two pictures does not.
ONNX export: huggingface.co/edgetools/transnetv2
"""
import hashlib
import logging
import os
from contextlib import nullcontext

import cv2
import numpy as np

from roop.downloads import conditional_download
from roop.utilities import resolve_relative_path

URL = ('https://huggingface.co/edgetools/transnetv2/resolve/'
       '4b2cef0e4f246904228785e9f0a693a2363e0a6b/transnetv2.onnx')
SHA256 = 'c4d54a682bace32f25136ef83ca2c9d403e8f8193775efeb995172a0d95a8e0c'
SIZE = (48, 27)
WINDOW, STEP, EDGE = 100, 50, 25
LIKELY = 0.5

_session = None
_session_force_cpu = None


def _providers(force_cpu, providers):
    """Keep selected providers except TensorRT, preserving any provider options."""
    if force_cpu:
        return ['CPUExecutionProvider']
    wanted = []
    for entry in providers:
        name = entry[0] if isinstance(entry, tuple) else entry
        if str(name).lower() != 'tensorrtexecutionprovider':
            wanted.append(entry)
    if not any((entry[0] if isinstance(entry, tuple) else entry) == 'CPUExecutionProvider'
               for entry in wanted):
        wanted.append('CPUExecutionProvider')
    return wanted


def small(frame):
    """A frame as the network wants it."""
    # nearest first: averaging a whole 4K frame costs more than the rest of the scan
    frame = cv2.resize(frame, (SIZE[0] * 4, SIZE[1] * 4), interpolation=cv2.INTER_NEAREST)
    return cv2.cvtColor(cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)


def _model():
    global _session, _session_force_cpu
    import roop.globals
    force_cpu = bool(getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False))
    if _session is not None and _session_force_cpu != force_cpu:
        _session = None
    if _session is None:
        folder = resolve_relative_path('../models')
        path = os.path.join(folder, 'transnetv2.onnx')
        if not os.path.isfile(path):
            conditional_download(folder, [URL])
        with open(path, 'rb') as file:
            if hashlib.sha256(file.read()).hexdigest() != SHA256:
                raise RuntimeError(f'{path} is damaged, delete it to download it again')
        from roop import utilities
        wanted = _providers(force_cpu, roop.globals.execution_providers)
        _session = utilities.create_inference_session(path, None, wanted)
        _session_force_cpu = force_cpu
    return _session


def release():
    global _session, _session_force_cpu
    _session = None
    _session_force_cpu = None


class Cuts:
    """The frames that begin a new shot, found while the frames come in.

    `add` the `small` of every frame and `finish` once. `known` says for how many
    frames from the first the answer in `starts()` will not change any more."""

    def __init__(self, model=None, turn=nullcontext):
        self.model = model
        self._load_model = model is None
        self.turn = turn        # held while the graphics card is used, see ProcessMgr._gpu_turn
        self.held, self.likely = [], []     # thumbnails of the next windows, one number per frame
        self.count = 0
        self.known = 0
        self._starts = []
        self._run = []      # (frame, how likely) of the cut being read

    def add(self, thumb):
        if not self.count:
            self.held = [thumb] * EDGE
        self.held.append(thumb)
        self.count += 1
        if len(self.held) >= WINDOW:
            self._window()

    def finish(self):
        last = self.held[-1] if self.held else None
        while len(self.likely) < self.count:
            self.held.extend([last] * (WINDOW - len(self.held)))
            self._window()
        self._close()
        self.known = self.count

    def starts(self):
        return [c for c in self._starts if c < self.count]

    def _window(self):
        stack = np.asarray(self.held[:WINDOW], np.float32)[None]
        if self._load_model and self.model is None:
            with self.turn():
                try:
                    self.model = _model()
                except Exception as exc:
                    logging.getLogger(__name__).warning("TransNetV2 disabled for this scan: %s", exc)
                    self._load_model = False
        model = self.model
        if model is None:
            single = np.zeros((1, WINDOW, 1), dtype=np.float32)
        else:
            with self.turn():
                single = model.run(None, {model.get_inputs()[0].name: stack})[0]
        del self.held[:STEP]
        for value in np.ravel(single)[EDGE:EDGE + STEP]:
            number = len(self.likely)
            if number >= self.count:
                break
            self.likely.append(float(value))
            if value > LIKELY:
                self._run.append((number, value))
            else:
                self._close()
        self.known = self._run[0][0] if self._run else len(self.likely)

    def _close(self):
        """A cut is marked on the last frame of the shot that ends; take the peak of the run."""
        if self._run:
            self._starts.append(max(self._run, key=lambda one: one[1])[0] + 1)
            self._run = []


def starts(thumbs, model=None):
    """The numbers of the frames that begin a new shot (never 0), from the `small` of every frame."""
    if len(thumbs) < 2:
        return []
    cuts = Cuts(model)
    for thumb in thumbs:
        cuts.add(thumb)
    cuts.finish()
    return cuts.starts()
