"""When the frames of a video are really shown, and how to get to one of them.

Phones and screen recorders do not take pictures at an even pace, so frame 300
of a video with 30 frames per second may come at 11 seconds instead of 10. A
jump of OpenCV reckons with the even pace and lands on another frame.
"""
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import math
import os
import subprocess

import cv2
import numpy as np

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_SAFE_DEMUXERS = "mov,matroska,avi,gif,webp_pipe,mp3,wav,aac,flac,ogg"
_INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", _SAFE_DEMUXERS]


@dataclass(frozen=True)
class KeyIndex:
    """Packet-level video timing and clean random-access keyframe index."""
    pts: np.ndarray        # int64, display order, in time_base ticks
    time_base: Fraction    # stream time_base (e.g. Fraction(1, 90000))
    keys: np.ndarray       # display indices of packets with flag K
    safe: np.ndarray       # subset of keys that are closed-GOP safe cut points
    count: int             # decodable frames (D-flagged packets excluded)


def key_index(path) -> KeyIndex | None:
    """Cached :class:`KeyIndex` for *path*, preserving decode order for open-GOP detection."""
    raise NotImplementedError("Implemented by WS-C")


def _ffprobe(path, *what):
    try:
        return subprocess.run(["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", *what, path],
                              capture_output=True, **NO_WINDOW).stdout
    except OSError:
        return b""


def _empty_packet_index():
    empty_times = np.empty(0, dtype=np.float64)
    empty_keys = np.empty(0, dtype=np.int64)
    empty_times.flags.writeable = False
    empty_keys.flags.writeable = False
    return empty_times, empty_keys


@lru_cache(maxsize=64)
def _packet_scan(path, _changed):
    lines = _ffprobe(path, "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0").splitlines()
    # Preserve the old `-read_intervals %+#1` start-time semantics: first packet line in file order,
    # before filtering discarded (`D`) or non-finite entries.
    first_packet_pts = 0.0
    if lines:
        try:
            first_value = float(lines[0].split(b",", 1)[0])
            if math.isfinite(first_value):
                first_packet_pts = first_value
        except ValueError:
            first_packet_pts = 0.0
    times = []
    keys = []
    for line in lines:
        time, _, flags = line.partition(b",")
        if b"D" in flags:   # not shown
            continue
        try:
            value = float(time)
        except ValueError:
            continue
        if not math.isfinite(value):
            continue
        times.append(value)
        keys.append(b"K" in flags)
    if not times:
        empty_times, empty_keys = _empty_packet_index()
        return empty_times, empty_keys, first_packet_pts
    raw_times = np.asarray(times, dtype=np.float64)
    order = np.argsort(raw_times, kind="stable")
    sorted_times = raw_times[order]
    keyframes = np.flatnonzero(np.asarray(keys, dtype=np.bool_)[order]).astype(np.int64)
    sorted_times.flags.writeable = False
    keyframes.flags.writeable = False
    return sorted_times, keyframes, first_packet_pts


def _packet_index(path, _changed):
    return _packet_scan(path, _changed)[:2]


_packet_index.cache_clear = _packet_scan.cache_clear


def _frame_times(path, _changed):
    return _packet_scan(path, _changed)[0]


def packet_index(path):
    """Cached `(pts_times, keyframe_indices)` for a video file, or empty arrays when unavailable."""
    path = str(path)
    if path.lower().endswith((".gif", ".webp")):
        return _empty_packet_index()
    try:
        changed = os.stat(path).st_mtime_ns
    except OSError:
        return _empty_packet_index()
    return _packet_index(path, changed)


def real_times(path, frames, fps):
    """When each frame is shown, in seconds since the start of the file's own clock,
    or None if that is simply its number / `fps`. `frames` is how many the file claims to have."""
    path = str(path)
    if path.lower().endswith((".gif", ".webp")) or not fps:
        return None
    times = _frame_times(path, os.stat(path).st_mtime_ns)
    if len(times) < 2:
        return None
    even = times[0] + np.arange(len(times)) / fps
    if len(times) == frames and np.abs(times - even).max() <= min(0.002, 0.05 / fps):
        return None
    return times


def player_times(path, frames, fps):
    """Like `real_times`, for the clock of a browser: that also needs them if an even video starts late."""
    times = real_times(path, frames, fps)
    if times is None and str(path).lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
        if fps:
            # Reuse the first packet time in file order already scanned by real_times instead of spawning ffprobe again.
            start = _packet_scan(str(path), os.stat(path).st_mtime_ns)[2]
        else:
            try:
                start = float(_ffprobe(str(path), "-read_intervals", "%+#1", "-show_entries", "packet=pts_time", "-of", "csv=p=0").split(b",")[0])
            except ValueError:
                start = 0
        if start > 0.005:
            times = start + np.arange(frames) / fps
    return None if times is None else np.round(times, 6).tolist()


def go_to(capture, number, path, last=None):
    """Jump, so that the next picture `capture` reads is frame `number`, counting from 0.
    `last` is the last frame that will be read from there on, if there are more."""
    fps, frames = capture.get(cv2.CAP_PROP_FPS), int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    times = real_times(path, frames, fps) if number > 0 else None
    if times is None or number >= len(times):
        capture.set(cv2.CAP_PROP_POS_FRAMES, number)
        return
    times = times - times[0]
    last = min(max(number, last or 0), len(times) - 1)
    before = number - 1     # the only way to know where a jump landed is to read a picture
    aim, back = int(times[before] * fps), 8
    while aim > 1:
        back *= 2       # some files claim to be far longer than they are
        capture.set(cv2.CAP_PROP_POS_FRAMES, aim)
        if not capture.grab():
            capture.open(path)      # after the end it would miss a frame
            aim = min(aim, frames) - back
            continue
        at = int(np.abs(times - capture.get(cv2.CAP_PROP_POS_MSEC) / 1000).argmin())
        # OpenCV reckons which frame this is, and reads no further when it believes to be at the end.
        ahead = capture.get(cv2.CAP_PROP_POS_FRAMES) - 1 - at
        alone = np.count_nonzero(np.abs(times - times[at]) < 1e-4) == 1      # or it may be the other one
        if at <= before and alone and last + ahead <= frames:
            break
        aim -= max(at - before, 0) + back
        if at <= before and alone:      # to where it is less far ahead
            fitting = np.flatnonzero(times[:at] * fps - np.arange(at) <= frames - last)
            aim = min(aim, int(times[fitting[-1]] * fps)) if len(fitting) else 0
    else:
        capture.open(path)
        at = -1
    for _ in range(before - at):
        capture.grab()
