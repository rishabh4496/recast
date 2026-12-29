"""Uploaded pictures and videos: what they are, and how to read one frame."""
import os
import re
import shutil
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEOS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".gif"}


# The timeline, the picture and the preview each ask for single frames, often several at once. Uncapped, every one of
# them starts a decoder on every core, and the page stalls while they fight over the processor.
DECODE_THREADS = 4
_SINGLE_READS = threading.BoundedSemaphore(4)


class MediaError(Exception):
    pass


def clean_name(name):
    """The bare file name, without anything Windows does not allow in one."""
    name = unicodedata.normalize("NFC", os.path.basename((name or "").replace("\\", "/")))
    stem, ext = os.path.splitext(name)
    stem = re.sub(r'[<>:"/|?*\x00-\x1f]', "_", stem).strip(" .")[:120] or "file"
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
        stem = f"_{stem}"
    return stem, ext.lower()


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

    def info(self):
        return {"id": self.id, "name": self.name, "kind": self.kind, "width": self.width,
                "height": self.height, "frames": self.frames, "fps": round(self.fps, 3),
                "duration": round(self.length(), 3), "timed": self.times is not None, "hdr": self.hdr}

    def length(self):
        """Seconds from the start of the file to the end of its last frame, as the frames are timed."""
        if not self.fps:
            return 0
        if self.times and len(self.times) >= self.frames:
            return self.times[self.frames - 1] + 1 / self.fps
        return self.frames / self.fps

    def frame(self, index):
        """Frame `index`, counting from 0."""
        if not 0 <= index < self.frames:
            raise MediaError(f"This file has frames 0 to {self.frames - 1}")
        if self.path.suffix == ".webp" and self.kind == "video":
            from roop.capturer import get_video_frame
            frame = get_video_frame(str(self.path), index + 1)
        elif self.kind == "image":
            frame = cv2.imdecode(np.fromfile(self.path, np.uint8), cv2.IMREAD_COLOR)
        else:
            from roop.colour import Video
            from roop.frame_times import go_to
            with _SINGLE_READS:
                capture = Video(self.path, DECODE_THREADS)
                try:
                    go_to(capture, index, str(self.path))
                    frame = capture.read()[1]
                finally:
                    capture.release()
        if frame is None:
            raise MediaError("This frame could not be read")
        return frame

    def frames_at(self, indices):
        """Read a small ordered selection of video frames using one decoder."""
        numbers = sorted({int(index) for index in indices})
        if any(index < 0 or index >= self.frames for index in numbers):
            raise MediaError(f"This file has frames 0 to {self.frames - 1}")
        if self.kind != "video" or self.path.suffix.lower() == ".webp":
            for index in numbers:
                try:
                    yield index, self.frame(index)
                except MediaError:
                    continue
            return

        from roop.colour import Video
        from roop.frame_times import go_to

        capture = Video(self.path)
        try:
            for position, index in enumerate(numbers):
                following = numbers[position + 1] if position + 1 < len(numbers) else None
                try:
                    go_to(capture, index, str(self.path), following)
                    ok, frame = capture.read()
                except (cv2.error, OSError, ValueError):
                    continue
                if ok and frame is not None:
                    yield index, frame
        finally:
            capture.release()


def open_target(target_id, name, path: Path, publish=None, workspace=None):
    """Check that an uploaded file really is a picture or video we can read."""
    from roop.utilities import detect_fps, is_animated_webp
    ext = path.suffix
    if ext in IMAGES and not is_animated_webp(str(path)):
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise MediaError(f"{name} is not a readable picture")
        return Target(target_id, name, path, "image", frame.shape[1], frame.shape[0], 1, 0)
    if ext not in VIDEOS | {".webp"}:
        raise MediaError(f"{name}: this file type is not supported")
    from . import hdr
    path, was_hdr = hdr.make_sdr_copy(path, target_id, name, publish, workspace)
    from roop.capturer import get_video_frame_total
    from roop.frame_times import player_times
    frames = get_video_frame_total(str(path))
    fps = detect_fps(str(path)) or 0
    times = player_times(path, frames, fps) if frames > 0 else None
    if times:       # some files claim more frames than they have, or 1000 per second
        frames = min(frames, len(times))
        pace = (len(times) - 1) / (times[-1] - times[0]) if times[-1] > times[0] else fps
        fps = pace if fps > 1.5 * pace else fps
    if frames < 1 or not 0 < fps < 1000:
        raise MediaError(f"{name} is not a readable video")
    target = Target(target_id, name, path, "video", 0, 0, frames, fps, hdr=was_hdr, times=times)
    target.height, target.width = target.frame(0).shape[:2]
    return target


def save_result(source: Path, folder: Path, name: str):
    """Move a finished file to `folder` as `name`, never replacing another one."""
    folder.mkdir(parents=True, exist_ok=True)
    stem, ext = os.path.splitext(name)
    for number in range(1, 10000):
        target = folder / (name if number == 1 else f"{stem} ({number}){ext}")
        if not target.exists():
            shutil.move(source, target)
            return target
    raise MediaError("Too many results with the same name")
