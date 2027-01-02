"""Puts frames that were swapped again into a finished video, with its timing and sound."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from . import engine    # noqa: F401  puts the folder of roop on the path
from .media import INPUT_OPTIONS
from roop.ffmpeg_writer import quality_args, usable
from roop.frame_times import _frame_times, key_index, real_times
from roop.parts import Parts
from roop.util_ffmpeg import create_gif_from_video, restore_audio, run_ffmpeg

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
ENCODERS = {"h264": ("libx264", "h264_nvenc"), "hevc": ("libx265", "hevc_nvenc"), "vp9": ("libvpx-vp9",)}
NOTHING = np.zeros(1, np.uint8)     # nobody goes on with these parts, so there is no picture to recognise


def _details(path):
    """Size, codec and colours of the picture."""
    try:
        answer = subprocess.run(["ffprobe", "-v", "error", *INPUT_OPTIONS, "-select_streams", "V:0", "-show_entries",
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
            ["ffmpeg", "-v", "error", *INPUT_OPTIONS, "-i", str(path), "-map", "0:V:0", "-fps_mode", "passthrough", "-vf", f"scale={size[0]}:{size[1]}",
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


def splice_result(old, replacements, output, codec="", quality=14, keep_audio=True):
    """Merge stream-copy ranges and rendered replacement segments when boundaries align.

    The older frame-by-frame merger remains the compatibility path for codecs
    and sparse replacement layouts that cannot be represented by Stage 4's
    segment plan.
    """
    from roop.splice_merge import encoder_settings, merge
    from roop.splice_plan import build_plan

    old, output = Path(old), Path(output)
    try:
        same_target = output.exists() and old.exists() and os.path.samefile(old, output)
    except OSError:
        same_target = old.resolve() == output.resolve()
    if same_target:
        raise RuntimeError("Output path must be different from the source video")
    kx = key_index(old)
    if kx is not None and kx.count:
        probe = _details(old)
        capture = cv2.VideoCapture(str(old))
        fps = capture.get(cv2.CAP_PROP_FPS) or 25
        capture.release()
        ranges, entries, before = [], [], 0
        valid = True
        for replacement in sorted(replacements, key=lambda one: one[0]):
            first, end, video, *sparse = replacement
            if not before <= first < end <= kx.count:
                valid = False
                break
            before = end
            positions = None if not sparse else tuple(sparse[0])
            if positions is not None:
                valid = False
                break
            ranges.append((int(first), int(end)))
            entries.append((int(first), int(end), Path(video)))
        if valid:
            import numpy as np
            mask = np.zeros(kx.count, dtype=bool)
            for first, end in ranges:
                mask[first:end] = True
            plan = build_plan(mask, 0, kx.count, kx, fps, "copy", min_copy_s=0)
            parts = {}
            for segment in plan.encode_segments():
                matched = next((path for first, end, path in entries
                                if first == segment.first and end == segment.end), None)
                if matched is None:
                    valid = False
                    break
                parts[segment.first] = matched
            if valid:
                preferred = codec or ("hevc_nvenc" if probe.get("codec_name") == "hevc" else "h264_nvenc")
                settings = encoder_settings(old, output, preferred, quality=quality)
                output.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=f".{output.stem}.", suffix=output.suffix, dir=output.parent)
                os.close(fd)
                tmp_output = Path(tmp_name)
                try:
                    merge(old, plan, parts, tmp_output, kx, settings, keep_audio=keep_audio, quality=quality,
                          work_dir=output.parent)
                    os.replace(tmp_output, output)
                    report = Path(str(tmp_output) + ".splice.json")
                    if report.is_file():
                        os.replace(report, str(output) + ".splice.json")
                    return
                except (OSError, RuntimeError, ValueError):
                    pass
                finally:
                    tmp_output.unlink(missing_ok=True)
                    Path(str(tmp_output) + ".splice.json").unlink(missing_ok=True)
    return _legacy_splice_result(old, replacements, output, codec=codec, quality=quality, keep_audio=keep_audio)


def _legacy_splice_result(old, replacements, output, codec="", quality=14, frame_start=0, frame_end=None,
                          keep_audio=True):
    """Writes `output`: the video `old` with other pictures in some places. `replacements` is
    [(first frame, end, video with just these frames)] or, for sparse output,
    [(first frame, end, video, frame numbers represented by its frames)]. The whole video is
    encoded once more, as fine as `quality`, with `codec` if that suits the file."""
    old, output = Path(old), Path(output)
    found = _details(old)
    size = found["width"] // 2 * 2, found["height"] // 2 * 2
    capture = cv2.VideoCapture(str(old))
    fps = capture.get(cv2.CAP_PROP_FPS) or 25
    capture.release()
    indexed = key_index(old)
    if indexed is not None:
        frames = indexed.count
    else:
        fallback = cv2.VideoCapture(str(old))
        frames = int(fallback.get(cv2.CAP_PROP_FRAME_COUNT))
        fallback.release()
    times = real_times(old, frames, fps)
    if times is not None:
        frames, times = len(times), times - times[0]
    first_frame = max(0, int(frame_start))
    last_frame = frames if frame_end is None else min(frames, int(frame_end))
    expected_frames = last_frame - first_frame
    if expected_frames <= 0:
        raise RuntimeError("The requested range has no frames")
    fitting = ENCODERS["vp9"] if output.suffix.lower() == ".webm" else ENCODERS.get(found["codec_name"], ENCODERS["h264"])
    codec = usable(codec if codec in fitting else fitting[0], size)
    colours = [part for option, name in (("-color_range", "color_range"), ("-colorspace", "color_space"),
                                         ("-color_trc", "color_transfer"), ("-color_primaries", "color_primaries"))
               if (value := found.get(name)) and value not in ("unknown", "reserved", "gbr") for part in (option, value)]
    ranges, before = sorted(replacements, key=lambda one: one[0]), first_frame
    normalized = []
    for replacement in ranges:
        first, end, video, *sparse = replacement
        if not before <= first < end <= last_frame:
            raise RuntimeError("The stretches do not fit this video")
        before = end
        positions = None if not sparse else tuple(sparse[0])
        if positions is not None and (not positions or positions[0] != first or positions[-1] + 1 != end or
                                      any(a >= b for a, b in zip(positions, positions[1:]))):
            raise RuntimeError("The sparse frame numbers do not fit this video")
        normalized.append((first, end, video, positions))
    ranges = normalized

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True) as folder:
        parts = Parts(folder, "joined", lambda path: Writer(path, size, fps, codec, quality, colours))
        reader, other, waiting, active, position = Reader(old, size), None, list(ranges), None, 0
        try:
            for _ in range(first_frame):
                reader.next()
            for number in range(first_frame, last_frame):
                frame = reader.next()
                if waiting and number == waiting[0][0]:
                    active = waiting.pop(0)
                    other = Reader(active[2], size)
                    position = 0
                if other and active:
                    first, end, _, positions = active
                    if positions is None or (position < len(positions) and positions[position] == number):
                        frame = other.next()
                        if positions is not None:
                            position += 1
                    elif positions is not None and position < len(positions) and positions[position] < number:
                        raise RuntimeError("A sparse replacement frame was skipped")
                    if number + 1 == end:
                        other.close()
                        other, active = None, None
                parts.add(NOTHING, frame, [], time=None if times is None else float(times[number]))
        finally:
            for one in (reader, other):
                if one:
                    one.close()
            parts.close()
        silent = Path(folder, f"silent{'.mp4' if output.suffix.lower() == '.gif' else output.suffix}")
        spans = parts.join(run_ffmpeg, str(silent), fps, first_frame)
        if output.suffix.lower() == ".gif":
            create_gif_from_video(str(silent), str(output), target_fps=fps)
        elif not keep_audio or not restore_audio(str(silent), str(old), spans, str(output)):
            os.replace(silent, output)      # better without sound than not at all, as after a swap
        if not output.is_file():
            raise RuntimeError("ffmpeg could not put the video together")
        made = len(_frame_times(str(output), output.stat().st_mtime_ns))
        if made != expected_frames and output.suffix.lower() != ".gif":
            output.unlink()
            raise RuntimeError(f"The new video has {made} frames instead of {expected_frames}")
