import os
from typing import Optional
import threading
import cv2
import numpy as np

from roop.colour import Video
from roop.image import open_image
from roop.typing import Frame

current_video_path = None
current_video_fingerprint = None
current_frame_total = 0
current_capture = None

# Serialises all access to the shared VideoCapture and animated-WebP cache.
# cv2.VideoCapture is NOT thread-safe: concurrent reads from multiple Gradio
# worker threads corrupt FFmpeg's internal codec context, triggering:
#   "Assertion fctx->async_lock failed at libavcodec/pthread_frame.c:173"
_capture_lock = threading.Lock()

# PIL-based cache for animated webp (PIL is already in the env via clip)
_awebp_path = None
_awebp_mtime_ns = None
_awebp_size = None
_awebp_device = None
_awebp_inode = None
_awebp_frames = None   # list of BGR numpy arrays, populated lazily
_awebp_times = None    # presentation times in seconds, from the first frame


def _load_animated_webp(video_path: str):
    """Load all frames of an animated WebP into memory as BGR arrays.

    Must be called while holding _capture_lock."""
    global _awebp_path, _awebp_mtime_ns, _awebp_size, _awebp_device, _awebp_inode
    global _awebp_frames, _awebp_times
    stat = os.stat(video_path)
    mtime_ns, size = stat.st_mtime_ns, stat.st_size
    if (_awebp_path == video_path and _awebp_mtime_ns == mtime_ns
            and _awebp_size == size and _awebp_device == stat.st_dev
            and _awebp_inode == stat.st_ino and _awebp_frames is not None):
        return
    frames, times, at = [], [], 0.0
    with open_image(video_path, formats=("WEBP",)) as img:
        for i in range(getattr(img, "n_frames", 1)):
            img.seek(i)
            img.load()
            duration = img.info.get("duration")
            duration = duration if isinstance(duration, (int, float)) and duration > 0 else 100
            times.append(at)
            at += duration / 1000.0
            frame_rgb = np.array(img.convert("RGB"))
            frames.append(cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR))
    _awebp_path = video_path
    _awebp_mtime_ns = mtime_ns
    _awebp_size = size
    _awebp_device = stat.st_dev
    _awebp_inode = stat.st_ino
    _awebp_frames = frames
    _awebp_times = times


def get_video_frame(video_path: str, frame_number: int = 0) -> Optional[Frame]:
    global current_video_path, current_video_fingerprint, current_capture, current_frame_total
    global _awebp_path, _awebp_mtime_ns, _awebp_frames

    with _capture_lock:
        # Animated WebP — use PIL-based reader (no FFmpeg involved)
        if video_path.lower().endswith(".webp"):
            try:
                _load_animated_webp(video_path)
            except Exception:
                # A corrupt or misnamed WebP should make the preview unavailable,
                # not leak a decoder exception or reuse the prior file's frames.
                _awebp_path, _awebp_mtime_ns, _awebp_frames = video_path, None, []
                return None
            if _awebp_frames:
                idx = max(0, min(len(_awebp_frames) - 1, frame_number - 1))
                return _awebp_frames[idx].copy()
            return None

        try:
            stat = os.stat(video_path)
            fingerprint = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        except OSError:
            fingerprint = None
        if (current_capture is None or video_path != current_video_path
                or fingerprint != current_video_fingerprint):
            release_video()
            current_capture = Video(video_path)
            if not current_capture.isOpened():
                current_capture.release()
                current_capture = None
                current_video_path = None
                current_frame_total = 0
                return None
            current_video_path = video_path
            current_video_fingerprint = fingerprint
            current_frame_total = current_capture.get(cv2.CAP_PROP_FRAME_COUNT)

        target = max(0, min(int(current_frame_total) - 1, frame_number - 1))
        current_capture.set(cv2.CAP_PROP_POS_FRAMES, target)
        has_frame, frame = current_capture.read()
        if has_frame:
            return frame
    return None


def release_video():
    global current_capture, current_video_path, current_video_fingerprint, current_frame_total
    global _awebp_path, _awebp_mtime_ns, _awebp_size, _awebp_device, _awebp_inode
    global _awebp_frames, _awebp_times

    # Caller must hold _capture_lock when called from get_video_frame;
    # direct callers (shutdown, etc.) should also acquire it.
    if current_capture is not None:
        current_capture.release()
        current_capture = None
    current_video_path = None
    current_video_fingerprint = None
    current_frame_total = 0
    _awebp_path = None
    _awebp_mtime_ns = None
    _awebp_size = None
    _awebp_device = None
    _awebp_inode = None
    _awebp_frames = None
    _awebp_times = None


def get_video_frame_total(video_path: str) -> int:
    # Animated images — use PIL's frame table instead of a codec-specific estimate.
    suffix = video_path.lower()
    if suffix.endswith(".webp") or suffix.endswith(".gif"):
        try:
            fmt = "WEBP" if suffix.endswith(".webp") else "GIF"
            with open_image(video_path, formats=(fmt,)) as img:
                return getattr(img, "n_frames", 1)
        except Exception:
            return 1
    capture = cv2.VideoCapture(video_path)
    video_frame_total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    return video_frame_total
