"""Read the colours of a video right.

OpenCV turns every video into RGB with the formula of old standard definition
video (BT.601). HD video, and so nearly every phone and camera file, is made
with another one (BT.709), and came out with its colours a little off.
"""
import os
from functools import lru_cache

import cv2
import numpy as np

from roop.frame_times import _ffprobe


def _to_rgb(kr, kb):
    """(Y, Cb, Cr) to (R, G, B)."""
    kg = 1 - kr - kb
    return np.array([[1, 0, 2 * (1 - kr)], [1, -2 * kb * (1 - kb) / kg, -2 * kr * (1 - kr) / kg], [1, 2 * (1 - kb), 0]])


# What OpenCV made of a BT.709 picture -> what it should be, for pictures in BGR order.
FIX = (_to_rgb(0.2126, 0.0722) @ np.linalg.inv(_to_rgb(0.299, 0.114)))[::-1, ::-1].astype(np.float32)


@lru_cache(maxsize=64)
def _is_709(path, _changed):
    found = dict(line.split("=", 1) for line in
                 _ffprobe(path, "-show_entries", "stream=width,height,pix_fmt,color_space", "-of", "default=nw=1").decode("utf-8", "replace").split()
                 if "=" in line)
    if not found.get("pix_fmt", "").startswith(("yuv", "nv", "p0")):
        return False    # made of RGB to begin with, like a GIF
    space = found.get("color_space", "unknown")
    if space != "unknown":
        return space == "bt709"
    # A file that does not say: players take HD for BT.709.
    return int(found.get("height") or 0) >= 720 or int(found.get("width") or 0) >= 1280


def is_709(path):
    try:
        changed = os.stat(path).st_mtime_ns
    except OSError:
        return False
    return _is_709(str(path), changed)


class Video:
    """cv2.VideoCapture whose pictures have the right colours."""

    def __init__(self, path):
        self._video = cv2.VideoCapture(str(path))
        self._fix = is_709(path)

    def __getattr__(self, name):
        return getattr(self._video, name)

    def _right(self, answer):
        ok, frame = answer
        if ok and self._fix:
            frame = cv2.transform(frame, FIX)
        return ok, frame

    def read(self):
        return self._right(self._video.read())

    def retrieve(self):
        return self._right(self._video.retrieve())
