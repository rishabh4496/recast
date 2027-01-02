"""Uploaded pictures and videos: what they are, and how to read one frame."""
import atexit
import errno
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import weakref
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEOS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".gif"}
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
SAFE_DEMUXERS = "mov,matroska,avi,gif,webp_pipe,mp3,wav,aac,flac,ogg"
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", SAFE_DEMUXERS]
# What a video may really be, whatever its name says. No playlists (hls, concat, dash): those read other files.
VIDEO_FORMATS = SAFE_DEMUXERS + ",mpegts,mpeg,mpegvideo,flv,asf,h264,hevc,m4v,ivf,nut,mxf"


# The timeline, the picture and the preview each ask for single frames, often several at once. Uncapped, every one of
# them starts a decoder on every core, and the page stalls while they fight over the processor.
DECODE_THREADS = 4
_SINGLE_READS = threading.BoundedSemaphore(4)

# Small bounded cache + single-flight coalescing so concurrent requests for the same frame (e.g. open_target +
# thumbnail + stage still + preview) decode it once, and a tiny idle decoder pool so sequential/in-GOP reads skip
# reopening and re-seeking from the keyframe.
_FRAME_CACHE_MAX_ITEMS = 12
_FRAME_CACHE_MAX_BYTES = 64 * 1024 * 1024
# Count-bounded rather than bytes-bounded (each open decoder holds FFmpeg reference buffers proportional to
# width * height, e.g. 1080p vs 4K) to keep decoder reuse simple and predictable.
_MAX_IDLE_DECODERS = 4
_DECODER_IDLE_SECONDS = 5.0
# OpenCV 4.9's FFmpeg backend seeks backward with a 16-frame margin, so landing in [kf, kf + 16) overshoots into the
# previous GOP and decodes hundreds of extra frames.
_OPENCV_SEEK_MARGIN = 16
_FFMPEG_FAST_PATH_TIMEOUT = 10.0


class _Inflight:
    __slots__ = ("event", "frame", "error")

    def __init__(self):
        self.event = threading.Event()
        self.frame = None
        # Store only the error text (never an exception instance) so traceback frames cannot form a cycle with `self`.
        self.error = None


class _PooledDecoder:
    __slots__ = ("key", "capture", "next_index", "last_used", "path_gen", "epoch")

    def __init__(self, key, capture, next_index=None, path_gen=0, epoch=0):
        self.key = key
        self.capture = capture
        self.next_index = next_index
        self.last_used = time.monotonic()
        self.path_gen = path_gen
        self.epoch = epoch


class _PathState:
    __slots__ = ("refs", "active_reads", "generation", "closing", "cond")

    def __init__(self, cond):
        self.refs = 0
        self.active_reads = 0
        self.generation = 0
        self.closing = False
        self.cond = cond


_frame_lock = threading.Lock()
_frame_cache: OrderedDict = OrderedDict()
_frame_cache_bytes = 0
_cache_epoch = 0
_inflight: dict = {}

# Lock ordering: never acquire _pool_lock while holding _frame_lock, or _frame_lock while holding _pool_lock.
_pool_lock = threading.Lock()
_idle_decoders: list = []
_pool_timer: threading.Timer | None = None
_pool_epoch = 0
_next_path_gen = 0
_path_states: dict[str, _PathState] = {}
# Lock-free queue drained outside _pool_lock/_frame_lock so GC finalizers never reacquire those locks.
_pending_releases: deque[str] = deque()


def _next_gen_locked():
    global _next_path_gen
    _next_path_gen += 1
    return _next_path_gen


def _file_key(path_str: str):
    try:
        st = os.stat(path_str)
        return (path_str, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _close_captures(captures):
    for capture in captures:
        try:
            capture.release()
        except Exception:
            pass


def _drop_cache_for_path(path_str: str):
    global _frame_cache_bytes
    with _frame_lock:
        for key in [k for k in _frame_cache if k[0] == path_str]:
            removed = _frame_cache.pop(key)
            _frame_cache_bytes -= removed.nbytes


def _pop_idle_for_path_locked(path_str: str):
    to_close = []
    keep = []
    for entry in _idle_decoders:
        if entry.key[0] == path_str:
            to_close.append(entry.capture)
        else:
            keep.append(entry)
    _idle_decoders[:] = keep
    _schedule_reaper_locked()
    return to_close


def _drop_path_resources(path_str: str):
    with _pool_lock:
        to_close = _pop_idle_for_path_locked(path_str)
    _close_captures(to_close)
    _drop_cache_for_path(path_str)


def _schedule_reaper_locked(now=None):
    global _pool_timer
    if not _idle_decoders:
        if _pool_timer is not None:
            _pool_timer.cancel()
            _pool_timer = None
        return
    if _pool_timer is not None:
        # Avoid cancelling/recreating a Timer on every decoder return; _reap_idle reschedules for the oldest entry.
        return
    if now is None:
        now = time.monotonic()
    oldest = min(entry.last_used for entry in _idle_decoders)
    delay = max(0.05, _DECODER_IDLE_SECONDS - (now - oldest))
    _pool_timer = threading.Timer(delay, _reap_idle)
    _pool_timer.daemon = True
    _pool_timer.start()


def _drain_pending_releases():
    released = []
    while True:
        try:
            released.append(_pending_releases.popleft())
        except IndexError:
            break
    if not released:
        return
    counts: dict[str, int] = {}
    for path_str in released:
        counts[path_str] = counts.get(path_str, 0) + 1
    paths_to_release = []
    with _pool_lock:
        for path_str, drop in counts.items():
            state = _path_states.get(path_str)
            if state is None:
                continue
            state.refs -= drop
            if state.refs <= 0:
                state.refs = 0
                if state.active_reads == 0:
                    _path_states.pop(path_str, None)
                else:
                    state.closing = True
                    state.generation = _next_gen_locked()
                paths_to_release.append(path_str)
    for path_str in paths_to_release:
        _drop_path_resources(path_str)


def _register_path(path_str: str):
    _drain_pending_releases()
    with _pool_lock:
        state = _path_states.get(path_str)
        if state is None:
            state = _PathState(threading.Condition(_pool_lock))
            state.generation = _next_gen_locked()
            _path_states[path_str] = state
        elif state.closing and state.active_reads == 0:
            state.closing = False
            state.generation = _next_gen_locked()
        state.refs += 1


def _current_gen(path_str: str):
    with _pool_lock:
        state = _path_states.get(path_str)
        if state is None or state.closing:
            return None
        return state.generation, _pool_epoch


def _is_read_current(path_str: str, path_gen: int, epoch: int) -> bool:
    with _pool_lock:
        state = _path_states.get(path_str)
        return (
            epoch == _pool_epoch
            and state is not None
            and not state.closing
            and state.generation == path_gen
        )


def _begin_read(target, path_str: str):
    _drain_pending_releases()
    with _pool_lock:
        state = _path_states.get(path_str)
        if target._closed or state is None or state.closing:
            raise MediaError("This file is no longer open")
        state.active_reads += 1
        return state.generation, _pool_epoch


def _end_read(path_str: str):
    with _pool_lock:
        state = _path_states.get(path_str)
        if state is None:
            return
        state.active_reads = max(0, state.active_reads - 1)
        if state.active_reads == 0:
            state.cond.notify_all()
            if state.refs <= 0 and not state.closing:
                _path_states.pop(path_str, None)


def _reap_idle():
    global _pool_timer
    _drain_pending_releases()
    to_close = []
    now = time.monotonic()
    with _pool_lock:
        _pool_timer = None
        keep = []
        for entry in _idle_decoders:
            if now - entry.last_used >= _DECODER_IDLE_SECONDS:
                to_close.append(entry.capture)
            else:
                keep.append(entry)
        _idle_decoders[:] = keep
        _schedule_reaper_locked(now)
    _close_captures(to_close)


def _acquire_decoder(file_key, index):
    if file_key is None:
        return None
    with _pool_lock:
        best_pos = None
        best_score = None
        for pos, entry in enumerate(_idle_decoders):
            if entry.key != file_key:
                continue
            # Prefer a decoder positioned at or closest before `index`.
            if entry.next_index is not None and entry.next_index <= index:
                score = (0, index - entry.next_index)
            else:
                score = (1, -entry.last_used)
            if best_score is None or score < best_score:
                best_score = score
                best_pos = pos
        if best_pos is None:
            return None
        return _idle_decoders.pop(best_pos)


def _return_decoder(entry):
    if entry is None:
        return
    entry.last_used = time.monotonic()
    evicted = []
    with _pool_lock:
        state = _path_states.get(entry.key[0])
        valid = (
            entry.epoch == _pool_epoch
            and state is not None
            and not state.closing
            and state.refs > 0
            and state.generation == entry.path_gen
        )
        if not valid:
            evicted.append(entry.capture)
        else:
            _idle_decoders.append(entry)
            while len(_idle_decoders) > _MAX_IDLE_DECODERS:
                oldest_pos = min(range(len(_idle_decoders)), key=lambda i: _idle_decoders[i].last_used)
                evicted.append(_idle_decoders.pop(oldest_pos).capture)
            _schedule_reaper_locked()
    _close_captures(evicted)


def _close_path(path_str: str, decrement_ref: bool = False):
    _drain_pending_releases()
    with _pool_lock:
        state = _path_states.get(path_str)
        to_close = []
        closing_now = False
        if state is not None:
            if decrement_ref:
                state.refs = max(0, state.refs - 1)
            if state.refs <= 0:
                closing_now = True
                state.closing = True
                state.generation = _next_gen_locked()
                to_close = _pop_idle_for_path_locked(path_str)
    if not closing_now:
        return
    _close_captures(to_close)
    _drop_cache_for_path(path_str)
    with _pool_lock:
        state = _path_states.get(path_str)
        while state is not None and state.active_reads > 0:
            state.cond.wait()
            state = _path_states.get(path_str)
        to_close = _pop_idle_for_path_locked(path_str)
        if state is not None and state.refs <= 0:
            _path_states.pop(path_str, None)
        elif state is not None and state.closing:
            state.closing = False
            state.generation = _next_gen_locked()
    _close_captures(to_close)
    _drop_cache_for_path(path_str)


def _on_target_gone(path_str: str):
    # Never acquire _pool_lock or _frame_lock inside a GC finalizer: GC can run on the same
    # thread while those locks are held and would self-deadlock.
    _pending_releases.append(path_str)


def release_all():
    """Close all idle decoders and drop cached decoded frames."""
    global _frame_cache_bytes, _pool_timer, _pool_epoch, _cache_epoch
    _drain_pending_releases()
    with _pool_lock:
        _pool_epoch += 1
        if _pool_timer is not None:
            _pool_timer.cancel()
            _pool_timer = None
        to_close = [entry.capture for entry in _idle_decoders]
        _idle_decoders.clear()
    _close_captures(to_close)
    with _frame_lock:
        _cache_epoch += 1
        _frame_cache.clear()
        _frame_cache_bytes = 0


atexit.register(release_all)


def _cache_get(cache_key):
    with _frame_lock:
        frame = _frame_cache.get(cache_key)
        if frame is not None:
            _frame_cache.move_to_end(cache_key)
            return frame.copy()
    return None


def _cache_put(cache_key, frame, path_gen=None, epoch=None, expected_cache_epoch=None):
    global _frame_cache_bytes
    if frame.nbytes > _FRAME_CACHE_MAX_BYTES:
        return
    if path_gen is not None and epoch is not None and not _is_read_current(cache_key[0], path_gen, epoch):
        return
    with _frame_lock:
        if expected_cache_epoch is not None and _cache_epoch != expected_cache_epoch:
            return
        old = _frame_cache.pop(cache_key, None)
        if old is not None:
            _frame_cache_bytes -= old.nbytes
        _frame_cache[cache_key] = frame
        _frame_cache_bytes += frame.nbytes
        while len(_frame_cache) > _FRAME_CACHE_MAX_ITEMS or _frame_cache_bytes > _FRAME_CACHE_MAX_BYTES:
            _, evicted = _frame_cache.popitem(last=False)
            _frame_cache_bytes -= evicted.nbytes


def _decode_near_keyframe_ffmpeg(path_str: str, pts_seconds: float, width: int, height: int):
    """Exact single-frame decode via ffmpeg to bypass OpenCV's 16-frame backward seek overshoot near keyframes."""
    if width <= 0 or height <= 0 or not math.isfinite(pts_seconds) or pts_seconds < 0:
        return None
    expected = width * height * 3
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-threads", str(DECODE_THREADS), *INPUT_OPTIONS,
                "-ss", f"{pts_seconds:.9f}", "-i", path_str,
                "-frames:v", "1",
                "-vf", "scale=in_color_matrix=bt601:out_color_matrix=bt601",
                "-sws_flags", "bicubic",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
            ],
            capture_output=True,
            timeout=_FFMPEG_FAST_PATH_TIMEOUT,
            **NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or len(result.stdout) != expected:
        return None
    frame = np.frombuffer(result.stdout, dtype=np.uint8).reshape((height, width, 3)).copy()
    from roop.colour import fix_of
    fix = fix_of(path_str)
    if fix is not None:
        frame = cv2.transform(frame, fix)
    return frame


def _keyframe_at_or_before(keyframes, index: int):
    if len(keyframes) == 0:
        return None
    pos = int(np.searchsorted(keyframes, index, side="right")) - 1
    if pos < 0:
        return None
    return int(keyframes[pos])


def _read_with_fresh_decoder(path_str: str, file_key, index: int, path_gen=None, epoch=None):
    from roop.colour import Video
    from roop.frame_times import go_to
    capture = Video(path_str, DECODE_THREADS)
    try:
        go_to(capture, index, path_str)
        ok, frame = capture.read()
    except Exception:
        capture.release()
        raise
    if not ok or frame is None:
        capture.release()
        return None, None
    if path_gen is None or epoch is None:
        capture.release()
        return frame, None
    return frame, _PooledDecoder(file_key, capture, index + 1, path_gen, epoch)


def _decode_video_frame(target, path_str: str, file_key, index: int):
    from roop.frame_times import go_to, packet_index
    gen = _current_gen(path_str)
    if gen is None:
        raise MediaError("This file is no longer open")
    path_gen, epoch = gen

    pts, kfs = packet_index(path_str) if index > 0 else ((), ())
    kf = _keyframe_at_or_before(kfs, index) if index > 0 else 0

    entry = _acquire_decoder(file_key, index)
    if entry is not None and entry.next_index is not None:
        if entry.next_index == index:
            try:
                ok, frame = entry.capture.read()
                if ok and frame is not None:
                    entry.next_index = index + 1
                    _return_decoder(entry)
                    return frame
            except Exception:
                pass
            try:
                entry.capture.release()
            except Exception:
                pass
            entry = None
        elif entry.next_index < index:
            same_gop = (kf is not None and entry.next_index >= kf) or (
                kf is None and index - entry.next_index <= _OPENCV_SEEK_MARGIN
            )
            if same_gop:
                try:
                    grabbed = True
                    for _ in range(index - entry.next_index):
                        if not entry.capture.grab():
                            grabbed = False
                            break
                    if grabbed:
                        ok, frame = entry.capture.read()
                        if ok and frame is not None:
                            entry.next_index = index + 1
                            _return_decoder(entry)
                            return frame
                except Exception:
                    pass
                try:
                    entry.capture.release()
                except Exception:
                    pass
                entry = None

    # No idle decoder sits in this GOP at or before `index`. If `index` lands within OpenCV's 16-frame seek
    # margin after a non-zero keyframe on a CFR video, decode with ffmpeg directly to avoid decoding the whole
    # previous GOP (pixel-identical to OpenCV + colour.Video).
    if (
        target.times is None
        and target.width > 0
        and target.height > 0
        and kf is not None
        and kf > 0
        and 0 <= index - kf < _OPENCV_SEEK_MARGIN
        and len(pts) > index
        and abs(float(pts[0])) <= 0.005
    ):
        _return_decoder(entry)
        entry = None
        # ffprobe PTS text is rounded to 6 decimals; back off safely inside the frame interval (clamped at the
        # current keyframe PTS and 0) so input seeking cannot skip past the true PTS of `index` or jump before
        # keyframe `kf` into the previous GOP.
        kf_pts = max(0.0, float(pts[kf] - pts[0]))
        seek_pts = max(0.0, float(pts[index] - pts[0]))
        if target.fps > 0 and index > kf:
            guard = 0.5 / target.fps
            step = float(pts[index] - pts[index - 1])
            if step > 0:
                guard = min(guard, 0.5 * step)
            seek_pts = max(kf_pts, seek_pts - guard)
        frame = _decode_near_keyframe_ffmpeg(path_str, seek_pts, target.width, target.height)
        if frame is not None:
            return frame

    if entry is not None:
        try:
            go_to(entry.capture, index, path_str)
            ok, frame = entry.capture.read()
            if ok and frame is not None:
                entry.next_index = index + 1
                _return_decoder(entry)
                return frame
        except Exception:
            pass
        try:
            entry.capture.release()
        except Exception:
            pass

    frame, fresh = _read_with_fresh_decoder(path_str, file_key, index, path_gen, epoch)
    if fresh is not None:
        _return_decoder(fresh)
    return frame


class MediaError(Exception):
    pass


def clean_name(name):
    """The bare file name, without anything Windows does not allow in one."""
    name = unicodedata.normalize("NFC", os.path.basename((name or "").replace("\\", "/")))
    stem, ext = os.path.splitext(name)
    stem = re.sub(r'[<>:"/|?*\x00-\x1f]', "_", stem).strip(" .")[:120].rstrip(" .") or "file"
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
        stem = f"_{stem}"
    ext = ext.lower()
    return stem, ext if re.fullmatch(r"\.[a-z0-9]{1,12}", ext) else ""


def jpeg(frame, width=None, quality=88):
    if width and frame.shape[1] > width:
        height = max(1, round(frame.shape[0] * width / frame.shape[1]))
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise MediaError("The picture could not be encoded")
    return data.tobytes()


@dataclass
class Target:
    id: str
    name: str
    path: Path
    kind: str  # image or video
    width: int
    height: int
    frames: int
    fps: float
    has_audio: bool = False
    hdr: bool = False
    faces: dict = field(default_factory=dict)  # face id -> (face, thumbnail, frame)
    people: dict = field(default_factory=dict)  # person id -> embedding, see Engine.people
    times: list | None = None  # when each frame is shown, None if that is simply frame / fps
    _closed: bool = field(default=False, init=False, repr=False, compare=False)
    _finalizer: weakref.finalize | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.kind == "video" and self.path.suffix.lower() != ".webp":
            path_str = str(self.path)
            _register_path(path_str)
            self._finalizer = weakref.finalize(self, _on_target_gone, path_str)

    def close(self):
        """Release any pooled decoders and cached frames for this target's file and wait for active reads."""
        self._closed = True
        if self.kind == "video" and self.path.suffix.lower() != ".webp":
            detached = self._finalizer is not None and self._finalizer.detach() is not None
            _close_path(str(self.path), decrement_ref=detached)

    def info(self):
        return {"id": self.id, "name": self.name, "kind": self.kind, "width": self.width,
                "height": self.height, "frames": self.frames, "fps": round(self.fps, 3),
                "duration": round(self.length(), 3), "timed": self.times is not None, "hdr": self.hdr}

    def length(self):
        """Seconds from the start of the file to the end of its last frame, as the frames are timed."""
        if not self.fps or not math.isfinite(self.fps) or self.fps <= 0:
            return 0
        if self.times and len(self.times) >= self.frames:
            return self.times[self.frames - 1] + 1 / self.fps
        return self.frames / self.fps

    def frame(self, index):
        """Frame `index`, counting from 0."""
        if not 0 <= index < self.frames:
            raise MediaError(f"This file has frames 0 to {self.frames - 1}")
        if self.path.suffix.lower() == ".webp" and self.kind == "video":
            from roop.capturer import get_video_frame
            frame = get_video_frame(str(self.path), index + 1)
        elif self.kind == "image":
            try:
                data = np.fromfile(self.path, np.uint8)
                if data.size == 0:
                    raise MediaError("This frame could not be read")
                frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
            except (OSError, cv2.error):
                raise MediaError("This frame could not be read") from None
        else:
            path_str = str(self.path)
            path_gen, epoch = _begin_read(self, path_str)
            try:
                file_key = _file_key(path_str)
                cache_key = (*file_key, index) if file_key is not None else None
                if cache_key is not None:
                    cached = _cache_get(cache_key)
                    if cached is not None:
                        return cached
                    with _frame_lock:
                        cached = _frame_cache.get(cache_key)
                        if cached is not None:
                            _frame_cache.move_to_end(cache_key)
                            return cached.copy()
                        slot = _inflight.get(cache_key)
                        owner = slot is None
                        if owner:
                            slot = _Inflight()
                            _inflight[cache_key] = slot
                        expected_cache_epoch = _cache_epoch
                    if not owner:
                        slot.event.wait()
                        if slot.error is not None:
                            raise MediaError(slot.error)
                        if slot.frame is None:
                            raise MediaError("This frame could not be read")
                        return slot.frame.copy()
                    try:
                        with _SINGLE_READS:
                            if not _is_read_current(path_str, path_gen, epoch):
                                raise MediaError("This file is no longer open")
                            frame = _decode_video_frame(self, path_str, file_key, index)
                        if frame is None:
                            raise MediaError("This frame could not be read")
                        _cache_put(cache_key, frame, path_gen, epoch, expected_cache_epoch)
                        slot.frame = frame
                        return frame.copy()
                    except Exception as exc:
                        slot.error = str(exc) or "This frame could not be read"
                        raise
                    finally:
                        with _frame_lock:
                            _inflight.pop(cache_key, None)
                        slot.event.set()
                with _SINGLE_READS:
                    if not _is_read_current(path_str, path_gen, epoch):
                        raise MediaError("This file is no longer open")
                    frame = _decode_video_frame(self, path_str, file_key, index)
            finally:
                _end_read(path_str)
        if frame is None:
            raise MediaError("This frame could not be read")
        return frame

    def frames_at(self, numbers, *, deadline=None, cancelled=None, on_skip=None):
        """Read a small ordered selection of video frames using one decoder."""
        numbers = sorted({int(index) for index in numbers})
        if any(index < 0 or index >= self.frames for index in numbers):
            raise MediaError(f"This file has frames 0 to {self.frames - 1}")

        def should_stop():
            return ((cancelled is not None and cancelled()) or
                    (deadline is not None and time.monotonic() >= deadline))

        if self.kind != "video" or self.path.suffix.lower() == ".webp":
            for index in numbers:
                if should_stop():
                    break
                try:
                    yield index, self.frame(index)
                except MediaError:
                    if on_skip:
                        on_skip(index)
                    continue
            return

        from roop.colour import Video
        from roop.frame_times import go_to

        capture = Video(self.path)
        try:
            for position, index in enumerate(numbers):
                if should_stop():
                    break
                following = numbers[position + 1] if position + 1 < len(numbers) else None
                try:
                    go_to(capture, index, str(self.path), following)
                    if should_stop():
                        break
                    ok, frame = capture.read()
                except (cv2.error, OSError, ValueError):
                    if on_skip:
                        on_skip(index)
                    continue
                if ok and frame is not None:
                    yield index, frame
                elif on_skip:
                    on_skip(index)
        finally:
            capture.release()


def verify_video_format(path: Path):
    """Refuses a playlist dressed up as a video before OpenCV, which would follow it, opens it."""
    if path.suffix.lower() == ".webp" or not shutil.which("ffprobe"):
        return
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", VIDEO_FORMATS,
             "-show_entries", "format=format_name",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, **NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise MediaError(f"{path.name} is not a readable video") from None
    if result.returncode != 0 or not (result.stdout or "").strip():
        raise MediaError(f"{path.name} is not a supported video format")


def open_target(target_id, name, path: Path, publish=None, workspace=None):
    """Check that an uploaded file really is a picture or video we can read."""
    from roop.utilities import detect_fps, is_animated_webp
    ext = path.suffix.lower()
    if ext in IMAGES and not is_animated_webp(str(path)):
        from PIL import Image
        from roop.image import ImageTooLargeError, open_image

        expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}[ext]
        try:
            with open_image(path, formats=(expected,)) as picture:
                picture.verify()
        except ImageTooLargeError:
            raise MediaError(f"{name} is too large to read safely") from None
        except MediaError:
            raise
        except (Image.DecompressionBombError, OSError, SyntaxError, ValueError):
            raise MediaError(f"{name} is not a readable picture") from None
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise MediaError(f"{name} is not a readable picture")
        return Target(target_id, name, path, "image", frame.shape[1], frame.shape[0], 1, 0)
    if ext not in VIDEOS | {".webp"}:
        raise MediaError(f"{name}: this file type is not supported")
    verify_video_format(path)
    from . import hdr
    path, was_hdr = hdr.make_sdr_copy(path, target_id, name, publish, workspace)
    from roop.capturer import get_video_frame_total
    from roop.frame_times import player_times
    frames = get_video_frame_total(str(path))
    fps = detect_fps(str(path)) or 0
    if frames < 1 or not math.isfinite(fps) or not 0 < fps < 1000:
        raise MediaError(f"{name} is not a readable video")
    target = Target(target_id, name, path, "video", 0, 0, frames, fps, hdr=was_hdr)
    try:
        # Overlap the ffprobe packet scan with frame-0 probing (which also warms the frame-0 cache and colour metadata).
        with ThreadPoolExecutor(max_workers=2) as pool:
            times_future = pool.submit(player_times, path, frames, fps)
            frame0 = target.frame(0)
            times = times_future.result()
    except Exception:
        target.close()
        raise
    if times:       # some files claim more frames than they have, or 1000 per second
        frames = min(frames, len(times))
        pace = (len(times) - 1) / (times[-1] - times[0]) if times[-1] > times[0] else fps
        fps = pace if fps > 1.5 * pace else fps
    if frames < 1 or not 0 < fps < 1000:
        target.close()
        raise MediaError(f"{name} is not a readable video")
    target.frames = frames
    target.fps = fps
    target.times = times
    target.height, target.width = frame0.shape[:2]
    return target


def paths_are_on_different_volumes(source: Path, folder: Path) -> bool:
    """Return whether moving ``source`` into ``folder`` needs a copy."""
    source_drive = os.path.splitdrive(os.path.abspath(source))[0].lower()
    folder_drive = os.path.splitdrive(os.path.abspath(folder))[0].lower()
    if source_drive and folder_drive and source_drive != folder_drive:
        return True
    try:
        return os.stat(Path(source).parent).st_dev != os.stat(folder).st_dev
    except OSError:
        return False


def show_in_folder(path: Path) -> bool:
    """Opens Explorer with the file selected. False where that is not possible."""
    if os.name != "nt":
        return False
    try:    # one string: Explorer does not read a quoted "/select,..." argument
        subprocess.Popen(f'explorer /select,"{Path(path)}"')
    except OSError:
        return False
    return True


def save_result(source: Path, folder: Path, name: str, promote=None, before_publish=None):
    """Move a finished file to `folder` as `name`, never replacing another one."""
    source = Path(source)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def atomic_publish(temporary, target):
        os.replace(temporary, target)
        return Path(target)

    publish = promote or atomic_publish

    def copy_and_promote(target):
        handle, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=folder
        )
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            shutil.copy2(source, temporary)
            # copy2 has closed its destination by this point. Flush and sync it
            # before publishing so the rename never exposes unwritten bytes.
            with temporary.open("rb+") as copied:
                copied.flush()
                os.fsync(copied.fileno())
            for attempt in range(4):
                try:
                    publish(temporary, target)
                    break
                except OSError as exc:
                    if not _is_sharing_or_permission_error(exc) or attempt == 3:
                        raise
                    time.sleep((0.15, 0.3, 0.5)[attempt])
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning(
                    "Could not remove temporary result file %s: %s", temporary, exc,
                )

        # The destination is already published. Windows scanners can keep the
        # source open briefly; that must not turn a successful delivery into a
        # failed job.
        for attempt in range(5):
            try:
                source.unlink()
                break
            except OSError as exc:
                if _is_sharing_or_permission_error(exc) and attempt < 4:
                    time.sleep(0.2)
                    continue
                logging.getLogger(__name__).warning(
                    "Published result %s but could not remove source %s: %s",
                    target, source, exc,
                )
                break

    # Drive letters catch Windows cross-volume paths even where st_dev is not
    # useful. st_dev also catches mount points and works on POSIX filesystems.
    different_volume = paths_are_on_different_volumes(source, folder)

    stem, ext = os.path.splitext(name)
    for number in range(1, 10000):
        target = folder / (name if number == 1 else f"{stem} ({number}){ext}")
        if not target.exists():
            reservation = folder / f".{target.name}.recast-reserve"
            try:
                reservation_fd = os.open(reservation, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                continue
            try:
                # Serialize the name choice across queue/editor/converter workers.
                # The lock file is separate so the output never appears before it is ready.
                if target.exists():
                    continue
                if before_publish is not None:
                    before_publish(target)
                if different_volume:
                    copy_and_promote(target)
                else:
                    move_error = None
                    for attempt in range(4):
                        try:
                            publish(source, target)
                            move_error = None
                            break
                        except OSError as exc:
                            if _is_sharing_or_permission_error(exc) and attempt < 3:
                                move_error = exc
                                time.sleep((0.15, 0.3, 0.5)[attempt])
                                continue
                            move_error = exc
                            break
                    if move_error is not None:
                        if move_error.errno == errno.EXDEV or _is_sharing_or_permission_error(move_error):
                            copy_and_promote(target)
                        else:
                            raise move_error
                return target
            finally:
                os.close(reservation_fd)
                try:
                    reservation.unlink(missing_ok=True)
                except OSError as exc:
                    logging.getLogger(__name__).warning(
                        "Could not remove result reservation %s: %s", reservation, exc,
                    )
    raise MediaError("Too many results with the same name")


def _is_sharing_or_permission_error(exc):
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 32
