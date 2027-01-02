"""Read the colours of a video right.

OpenCV turns every video into RGB with the formula of old standard definition
video (BT.601). HD video, and so nearly every phone and camera file, is made
with another one (BT.709), and came out with its colours a little off. Some
files are made with BT.2020, and 10-bit files that are full range (not "TV"
range) come out with their contrast off, because OpenCV takes them for TV range.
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


MATRICES = {"bt601": _to_rgb(0.299, 0.114), "bt709": _to_rgb(0.2126, 0.0722), "bt2020": _to_rgb(0.2627, 0.0593)}
FLIP = np.eye(3)[::-1]    # RGB and BGR order


@lru_cache(maxsize=64)
def _fix_of(path, _changed, _size, _device, _inode):
    found = dict(line.split("=", 1) for line in
                 _ffprobe(path, "-show_entries", "stream=width,height,pix_fmt,color_space,color_range", "-of", "default=nw=1").decode("utf-8", "replace").split()
                 if "=" in line)
    if not found.get("pix_fmt", "").startswith(("yuv", "nv", "p0")):
        return None    # made of RGB to begin with, like a GIF
    space = found.get("color_space", "unknown")
    if space in MATRICES or space in ("bt2020nc", "bt2020c"):
        matrix = "bt2020" if space.startswith("bt2020") else space
    elif space == "unknown" and (int(found.get("height") or 0) >= 720 or int(found.get("width") or 0) >= 1280):
        matrix = "bt709"    # a file that does not say: players take HD for BT.709
    else:
        matrix = "bt601"
    # OpenCV takes 10-bit full range pictures for TV range, so its contrast is off.
    wide = "10" in found["pix_fmt"] and found.get("color_range") == "pc"
    if matrix == "bt601" and not wide:
        return None
    scale, offset = np.eye(3), np.zeros(3)
    if wide:
        scale = np.diag([876 / 1023, 896 / 1023, 896 / 1023])
        offset = 255 * MATRICES[matrix] @ np.array([64 / 1023, 0, 0])
    # What OpenCV made of a picture (BT.601, TV range) -> what it should be, in BGR order.
    fix = MATRICES[matrix] @ scale @ np.linalg.inv(MATRICES["bt601"])
    return np.hstack([FLIP @ fix @ FLIP, (FLIP @ offset)[:, None]]).astype(np.float32)


def fix_of(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return _fix_of(str(path), stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino)


class Video:
    """cv2.VideoCapture whose pictures have the right colours."""

    def __init__(self, path, threads=0, colour=True):
        """`threads` caps the decoder; `colour=False` leaves decoded pixels untouched."""
        self._video = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, threads]) if threads else None
        if self._video is None or not self._video.isOpened():
            self._video = cv2.VideoCapture(str(path))
        # OpenCV 4.11's bundled FFmpeg backend reports display-matrix rotation but
        # leaves autorotation disabled by default.  Keep seeks and sequential reads
        # in the same upright orientation as FFmpeg's frame-decode fast path.
        orientation_auto = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", None)
        if orientation_auto is not None:
            try:
                self._video.set(orientation_auto, 1)
            except cv2.error:
                pass  # Other VideoCapture backends may not implement this property.
        self._fix = fix_of(path) if colour else None

    def __getattr__(self, name):
        return getattr(self._video, name)

    def _right(self, answer):
        ok, frame = answer
        if ok and self._fix is not None:
            frame = cv2.transform(frame, self._fix)
        return ok, frame

    def read(self):
        return self._right(self._video.read())

    def retrieve(self):
        return self._right(self._video.retrieve())
