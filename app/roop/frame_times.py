"""When the frames of a video are really shown, and how to get to one of them.

Phones and screen recorders do not take pictures at an even pace, so frame 300
of a video with 30 frames per second may come at 11 seconds instead of 10. A
jump of OpenCV reckons with the even pace and lands on another frame.
"""
import json
import math
import os
import subprocess
from functools import lru_cache

import cv2
import numpy as np

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


def _ffprobe(path, *what):
    try:
        return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0", *what, path], capture_output=True, **NO_WINDOW).stdout
    except OSError:
        return b""


@lru_cache(maxsize=64)
def _frame_times(path, _changed):
    if path.lower().endswith((".mp4", ".mov", ".m4v")):
        # These files tell when all frames last equally long, which saves reading all of a big one.
        try:
            stream = json.loads(_ffprobe(path, "-show_entries", "stream=r_frame_rate,avg_frame_rate", "-of", "json"))["streams"][0]
            if stream["r_frame_rate"] == stream["avg_frame_rate"] != "0/0":
                return None
        except (ValueError, LookupError):
            return None
    times = []
    for line in _ffprobe(path, "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0").splitlines():
        time, _, flags = line.partition(b",")
        if b"D" in flags:   # not shown
            continue
        try:
            times.append(float(time))
        except ValueError:
            continue
    times = np.sort(np.float64([time for time in times if math.isfinite(time)]))
    times.flags.writeable = False
    return times


def real_times(path, frames, fps):
    """When each frame is shown, in seconds since the start of the file's own clock,
    or None if that is simply its number / `fps`. `frames` is how many the file claims to have."""
    path = str(path)
    if path.lower().endswith((".gif", ".webp")) or not fps:
        return None
    times = _frame_times(path, os.stat(path).st_mtime_ns)
    if times is None or len(times) < 2:
        return None
    even = times[0] + np.arange(len(times)) / fps
    if len(times) == frames and np.abs(times - even).max() <= min(0.002, 0.05 / fps):
        return None
    return times


def player_times(path, frames, fps):
    """Like `real_times`, for the clock of a browser: that also needs them if an even video starts late."""
    times = real_times(path, frames, fps)
    if times is None and str(path).lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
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
    aim = int(times[before] * fps)
    while aim > 1:
        capture.set(cv2.CAP_PROP_POS_FRAMES, aim)
        if not capture.grab():
            capture.open(path)      # after the end it would miss a frame
            aim = min(aim, frames) - 16
            continue
        at = int(np.abs(times - capture.get(cv2.CAP_PROP_POS_MSEC) / 1000).argmin())
        # OpenCV reckons which frame this is, and reads no further when it believes to be at the end.
        ahead = capture.get(cv2.CAP_PROP_POS_FRAMES) - 1 - at
        alone = np.count_nonzero(np.abs(times - times[at]) < 1e-4) == 1      # or it may be the other one
        if at <= before and alone and last + ahead <= frames:
            break
        aim -= max(at - before, 0) + 16
        if at <= before and alone:      # to where it is less far ahead
            fitting = np.flatnonzero(times[:at] * fps - np.arange(at) <= frames - last)
            aim = min(aim, int(times[fitting[-1]] * fps)) if len(fitting) else 0
    else:
        capture.open(path)
        at = -1
    for _ in range(before - at):
        capture.grab()
