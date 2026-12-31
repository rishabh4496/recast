"""Small-frame source reader used by the Stage 1 face scan."""
from __future__ import annotations

import os
import subprocess

import cv2
import numpy as np
from roop.utilities import ffmpeg_executable

from roop import frame_times


NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_FORMATS = frame_times._SAFE_DEMUXERS


def _source_size(path):
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise RuntimeError(f"could not open video: {path}")
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if width < 1 or height < 1:
            raise RuntimeError(f"could not read video dimensions: {path}")
        return width, height
    finally:
        capture.release()


def _output_size(width, height, long_side):
    long_side = int(long_side)
    if long_side < 2:
        raise ValueError("long_side must be at least 2 pixels")
    scale = min(1.0, long_side / max(width, height))
    out_width = max(2, int(width * scale) // 2 * 2)
    out_height = max(2, int(height * scale) // 2 * 2)
    return out_width, out_height


def _seek_seconds(path, start):
    if start <= 0:
        return 0.0
    capture = cv2.VideoCapture(str(path))
    try:
        fps = float(capture.get(cv2.CAP_PROP_FPS)) if capture.isOpened() else 0.0
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) if capture.isOpened() else 0
    finally:
        capture.release()
    if fps <= 0:
        return None
    times = frame_times.real_times(str(path), count, fps)
    if times is not None and start < len(times):
        return max(0.0, float(times[start] - times[0]))
    return start / fps


def _is_rotated(path):
    """True when display-matrix rotation metadata is non-zero (scale_cuda does not auto-rotate)."""
    try:
        raw = frame_times._ffprobe(
            str(path),
            "-show_entries", "stream_side_data=rotation:stream_tags=rotate",
            "-of", "default=nw=1:nk=1",
        )
        for token in raw.decode("utf-8", errors="ignore").split():
            try:
                if abs(int(float(token))) % 360 != 0:
                    return True
            except ValueError:
                continue
    except OSError:
        pass
    return False


def _command(path, remaining, dimensions, seek, use_cuda):
    width, height = dimensions
    args = [
        ffmpeg_executable("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-protocol_whitelist", "file,pipe", "-format_whitelist", _FORMATS,
    ]
    if use_cuda:
        args += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    else:
        args += ["-hwaccel", "auto"]
    if seek is not None and seek > 0:
        args += ["-ss", f"{seek:.9f}"]
    args += ["-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn"]
    if use_cuda:
        args += ["-vf", f"scale_cuda=w={width}:h={height}:format=nv12,hwdownload,format=nv12,format=bgr24"]
    else:
        args += ["-vf", f"scale=w={width}:h={height}:flags=fast_bilinear,format=bgr24"]
    args += ["-frames:v", str(remaining), "-vsync", "0", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    return args


def _stop_process(process):
    if process is None:
        return
    if process.stdout is not None:
        try:
            process.stdout.close()
        except OSError:
            pass
    if process.stderr is not None:
        try:
            process.stderr.close()
        except OSError:
            pass
    try:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except (subprocess.TimeoutExpired, TimeoutError):
            process.kill()
            process.wait(timeout=2)
    except (OSError, ProcessLookupError):
        pass


def _opencv_remainder(path, start, end, dimensions):
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise RuntimeError(f"could not open video with OpenCV: {path}")
        frame_times.go_to(capture, start, str(path), end - 1)
        width, height = dimensions
        for number in range(start, end):
            ok, frame = capture.read()
            if not ok or frame is None:
                raise RuntimeError(
                    f"video ended at frame {number}; expected frames through {end - 1}"
                )
            if frame.shape[1] != width or frame.shape[0] != height:
                frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
            yield frame
    finally:
        capture.release()


def small_frames(path, start, end, long_side=960, hw="auto"):
    """Yield BGR frames from ``[start, end)`` at a small, even resolution.

    FFmpeg is tried first.  A short or unavailable pipe continues from the
    exact next frame with OpenCV, so the caller never receives a silently
    truncated prefix.  Closing this generator always terminates and reaps an
    FFmpeg child that is still running.
    """
    start, end = int(start), int(end)
    if start < 0 or end < start:
        raise ValueError("expected 0 <= start <= end")
    if end == start:
        return
    source_width, source_height = _source_size(path)
    dimensions = _output_size(source_width, source_height, long_side)
    seek_base = _seek_seconds(path, start)
    frame_bytes = dimensions[0] * dimensions[1] * 3
    expected = end - start
    emitted = 0

    attempts = []
    hw = str(hw or "auto").lower()
    if hw != "cpu" and not _is_rotated(path):
        attempts.append(True)
    attempts.append(False)

    for use_cuda in attempts:
        if emitted >= expected:
            break
        seek = _seek_seconds(path, start + emitted) if emitted else seek_base
        if start + emitted > 0 and seek is None:
            break
        process = None
        try:
            process = subprocess.Popen(
                _command(path, expected - emitted, dimensions, seek, use_cuda),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **NO_WINDOW,
            )
            if process.stdout is None:
                continue
            while emitted < expected:
                raw = process.stdout.read(frame_bytes)
                if len(raw) != frame_bytes:
                    break
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(
                    (dimensions[1], dimensions[0], 3)
                ).copy()
                emitted += 1
                yield frame
            if emitted == expected:
                # Close stdout before waiting so FFmpeg never blocks flushing trailing data.
                try:
                    process.stdout.close()
                except OSError:
                    pass
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    _stop_process(process)
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            _stop_process(process)

    if emitted < expected:
        yield from _opencv_remainder(path, start + emitted, end, dimensions)
