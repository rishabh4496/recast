"""When the frames of a video are really shown, and how to get to one of them.

Phones and screen recorders do not take pictures at an even pace, so frame 300
of a video with 30 frames per second may come at 11 seconds instead of 10. A
jump of OpenCV reckons with the even pace and lands on another frame.
"""
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import json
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
    last_duration: int | None = None  # positive duration of the final display packet in time_base ticks


def key_index(path) -> KeyIndex | None:
    """Return integer packet timing and safe keyframes for *path*.

    ``ffprobe -show_packets`` reports packets in demux/decode order.  That
    order is needed to spot leading pictures after an open-GOP random-access
    packet.  The public arrays are then indexed in presentation order, which
    keeps frame numbers compatible with the rest of the app.
    """
    path = str(path)
    if path.lower().endswith((".gif", ".webp")):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return _key_index(path, (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino))


@lru_cache(maxsize=64)
def _key_index(path, _changed):
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0",
            "-show_entries", "packet=pts,dts,duration,flags:stream=time_base", "-of", "json", path]
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=120,
                                check=False, **NO_WINDOW)
        if result.returncode:
            return None
        data = json.loads(result.stdout or "{}")
        streams = data.get("streams") or []
        if not streams:
            return None
        time_base = Fraction(str(streams[0].get("time_base", "0/1")))
        if time_base <= 0:
            return None
        decode_pts, decode_keys, decode_durs = [], [], []
        for packet in data.get("packets") or ():
            flags = str(packet.get("flags") or "")
            if "D" in flags:
                continue
            value = packet.get("pts")
            if value in (None, "N/A"):
                value = packet.get("dts")
            try:
                decode_pts.append(int(value))
            except (TypeError, ValueError):
                continue
            decode_keys.append("K" in flags)
            dur = packet.get("duration")
            try:
                dur_int = int(dur) if dur not in (None, "N/A") else None
            except (TypeError, ValueError):
                dur_int = None
            decode_durs.append(dur_int if dur_int and dur_int > 0 else None)
    except (OSError, subprocess.SubprocessError, ValueError, ZeroDivisionError, TypeError):
        return None
    if not decode_pts:
        return None

    # A packet after an IDR/CRA in decode order that is presented before that
    # key packet is a leading picture.  Such a point cannot begin a copied
    # segment independently.
    decode_safe = []
    key_positions = [i for i, key in enumerate(decode_keys) if key]
    for key_number, key_index_pos in enumerate(key_positions):
        next_key = key_positions[key_number + 1] if key_number + 1 < len(key_positions) else len(decode_pts)
        key_pts = decode_pts[key_index_pos]
        if not any(decode_pts[i] < key_pts for i in range(key_index_pos + 1, next_key)):
            decode_safe.append(key_index_pos)

    pts_decode = np.asarray(decode_pts, dtype=np.int64)
    order = np.argsort(pts_decode, kind="stable")
    decode_to_display = np.empty(len(order), dtype=np.int64)
    decode_to_display[order] = np.arange(len(order), dtype=np.int64)
    display_pts = pts_decode[order].copy()
    last_duration = decode_durs[int(order[-1])]
    keys = np.asarray([decode_to_display[i] for i in key_positions], dtype=np.int64)
    safe = np.asarray([decode_to_display[i] for i in decode_safe], dtype=np.int64)
    for array in (display_pts, keys, safe):
        array.flags.writeable = False
    return KeyIndex(display_pts, time_base, keys, safe, len(display_pts), last_duration)


def _ffprobe(path, *what):
    try:
        return subprocess.run(["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", *what, path],
                              capture_output=True, timeout=30, **NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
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
        stat = os.stat(path)
    except OSError:
        return _empty_packet_index()
    changed = (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino)
    indexed = key_index(path)
    if indexed is not None:
        return indexed.pts.astype(np.float64) * float(indexed.time_base), indexed.keys
    return _packet_index(path, changed)


def real_times(path, frames, fps):
    """When each frame is shown, in seconds since the start of the file's own clock,
    or None if that is simply its number / `fps`. `frames` is how many the file claims to have."""
    path = str(path)
    if path.lower().endswith((".gif", ".webp")) or not fps:
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    changed = (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino)
    indexed = key_index(path)
    times = (indexed.pts.astype(np.float64) * float(indexed.time_base)) if indexed is not None else _frame_times(path, changed)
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
            try:
                stat = os.stat(path)
                changed = (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino)
            except OSError:
                changed = None
            start = _packet_scan(str(path), changed)[2] if changed is not None else 0
        else:
            try:
                start = float(_ffprobe(str(path), "-read_intervals", "%+#1", "-show_entries", "packet=pts_time", "-of", "csv=p=0").split(b",")[0])
            except ValueError:
                start = 0
        if fps and start > 0.005:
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
