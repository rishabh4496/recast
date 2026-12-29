"""Puts frames that were swapped again into a finished video, with its timing and sound."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from . import engine    # noqa: F401  puts the folder of roop on the path
from roop.ffmpeg_writer import quality_args, usable
from roop.frame_times import _frame_times, real_times
from roop.parts import Parts
from roop.util_ffmpeg import create_gif_from_video, restore_audio, run_ffmpeg

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
ENCODERS = {"h264": ("libx264", "h264_nvenc"), "hevc": ("libx265", "hevc_nvenc"), "vp9": ("libvpx-vp9",)}
NOTHING = np.zeros(1, np.uint8)     # nobody goes on with these parts, so there is no picture to recognise


def _details(path):
    """Size, codec and colours of the picture."""
    try:
        answer = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
                                 "stream=width,height,codec_name,color_range,color_space,color_transfer,color_primaries",
                                 "-of", "json", str(path)], capture_output=True, timeout=60, **NO_WINDOW)
        return json.loads(answer.stdout)["streams"][0]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        raise RuntimeError(f"Could not read {Path(path).name}") from exc


class Reader:
    """The frames of a video one by one, as they are stored: without a turn through RGB, which would shift the colours."""
    def __init__(self, path, size):
        self.name, self.bytes = Path(path).name, size[0] * size[1] * 3 // 2
        self.process = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:V:0", "-fps_mode", "passthrough", "-vf", f"scale={size[0]}:{size[1]}",
             "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=self.bytes, **NO_WINDOW)

    def next(self):
        frame = self.process.stdout.read(self.bytes)
        if len(frame) != self.bytes:
            raise RuntimeError(f"{self.name} has fewer frames than expected")
        return frame

    def close(self):
        self.process.kill()     # it may still have frames to give
        self.process.stdout.close()
        self.process.wait()


class Writer:
    """Encodes such frames. What `Parts` needs: `write_frame`, and `close`, which returns 0 when the file is good."""
    def __init__(self, path, size, fps, codec, quality, colours):
        self.process = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{size[0]}x{size[1]}", "-r", str(fps), *colours,
             "-i", "-", "-c:v", codec, *quality_args(codec, quality, size), *(("-b:v", "0") if codec == "libvpx-vp9" else ()),
             "-pix_fmt", "yuv420p", *colours, str(path)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NO_WINDOW)

    def write_frame(self, frame):
        try:
            self.process.stdin.write(frame)
        except OSError as exc:
            raise RuntimeError("ffmpeg could not write the video. Is the disk full?") from exc

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        return self.process.wait()


def splice_result(old, replacements, output, codec="", quality=14):
    """Writes `output`: the video `old` with other pictures in some places. `replacements` is
    [(first frame, end, video with just these frames)]. The whole video is encoded once more, as fine
    as `quality`, with `codec` if that suits the file. That is safer than to cut between
    encoded frames, and nothing of it can be seen."""
    old, output = Path(old), Path(output)
    found = _details(old)
    size = found["width"] // 2 * 2, found["height"] // 2 * 2
    capture = cv2.VideoCapture(str(old))
    fps, frames = capture.get(cv2.CAP_PROP_FPS) or 25, int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    times = real_times(old, frames, fps)
    if times is not None:
        frames, times = len(times), times - times[0]
    fitting = ENCODERS["vp9"] if output.suffix.lower() == ".webm" else ENCODERS.get(found["codec_name"], ENCODERS["h264"])
    codec = usable(codec if codec in fitting else fitting[0], size)
    colours = [part for option, name in (("-color_range", "color_range"), ("-colorspace", "color_space"),
                                         ("-color_trc", "color_transfer"), ("-color_primaries", "color_primaries"))
               if (value := found.get(name)) and value not in ("unknown", "reserved", "gbr") for part in (option, value)]
    ranges, before = sorted(replacements, key=lambda one: one[0]), 0
    for first, end, _ in ranges:
        if not before <= first < end <= frames:
            raise RuntimeError("The stretches do not fit this video")
        before = end

    with tempfile.TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as folder:
        parts = Parts(folder, "joined", lambda path: Writer(path, size, fps, codec, quality, colours))
        reader, other, waiting = Reader(old, size), None, list(ranges)
        try:
            for number in range(frames):
                frame = reader.next()
                if waiting and number == waiting[0][0]:
                    other = Reader(waiting[0][2], size)
                if other:
                    frame = other.next()
                    if number + 1 == waiting[0][1]:
                        other.close()
                        other = waiting.pop(0) and None
                parts.add(NOTHING, frame, [], time=None if times is None else float(times[number]))
        finally:
            for one in (reader, other):
                if one:
                    one.close()
            parts.close()
        silent = Path(folder, f"silent{'.mp4' if output.suffix.lower() == '.gif' else output.suffix}")
        spans = parts.join(run_ffmpeg, str(silent), fps)
        if output.suffix.lower() == ".gif":
            create_gif_from_video(str(silent), str(output), target_fps=fps)
        elif not restore_audio(str(silent), str(old), spans, str(output)):
            os.replace(silent, output)      # better without sound than not at all, as after a swap
        if not output.is_file():
            raise RuntimeError("ffmpeg could not put the video together")
        made = len(_frame_times(str(output), output.stat().st_mtime_ns))
        if made != frames and output.suffix.lower() != ".gif":
            output.unlink()
            raise RuntimeError(f"The new video has {made} frames instead of {frames}")
