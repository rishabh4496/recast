"""The media editor: cuts, joins, crops, turns, resizes and speeds up files, and changes their sound.

An edit is a list of parts, each a stretch of an uploaded file with changes of its own. Every part is
encoded once, all with the same settings, so they can be joined without encoding them a second time.
The sound is put together separately, to the sample, so it stays in step however many parts there are.
"""
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from queue import Queue
from shutil import rmtree
from typing import Annotated, Literal

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .media import INPUT_OPTIONS, MediaError, clean_name, save_result

RATE = 48000                # samples per second of the finished sound
MAX_SIDE = 7680
PHOTO_QUALITY = {"high": 96, "medium": 90, "small": 78}
VIDEO_QUALITY = {"mp4": {"high": 16, "medium": 21, "small": 27}, "webm": {"high": 24, "medium": 31, "small": 38}}
MADE = re.compile(r" (recast|edited) \d{8}-\d{6}( \(\d+\))?$")  # what Recast adds to the name of a result
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}

Share = Annotated[float, Field(ge=0, le=1)]
Side = Annotated[int, Field(ge=16, le=MAX_SIDE)]


class Part(BaseModel):
    """A stretch of a file. Order of the changes: turn, mirror and flip, crop, speed."""
    model_config = ConfigDict(extra="forbid")
    target_id: str
    start: Annotated[int, Field(ge=0)] = 0
    end: Annotated[int, Field(ge=1)] | None = None  # exclusive
    speed: Annotated[float, Field(ge=0.25, le=4)] = 1
    volume: Annotated[float, Field(ge=0, le=2)] = 1
    turn: Literal[0, 90, 180, 270] = 0  # clockwise
    mirror: bool = False  # left and right
    flip: bool = False  # top and bottom
    crop: tuple[Share, Share, Share, Share] | None = None  # left, top, width, height of the turned picture

    @model_validator(mode="after")
    def crop_inside(self):
        if self.crop:
            x, y, w, h = self.crop
            if w < 0.01 or h < 0.01 or x + w > 1.0001 or y + h > 1.0001:
                raise ValueError("The crop does not fit in the picture")
        return self


class Music(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sound_id: str
    volume: Annotated[float, Field(ge=0, le=2)] = 1
    loop: bool = True  # start again until the video ends


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parts: Annotated[list[Part], Field(min_length=1, max_length=200)]
    width: Side | None = None  # both or none; without them the first part decides
    height: Side | None = None
    fit: Literal["bars", "fill"] = "bars"  # for a part with another shape than the result
    keep_sound: bool = True  # the sound of the videos themselves
    music: Music | None = None
    format: Literal["mp4", "webm", "gif", "png", "jpg", "webp"] = "mp4"
    quality: Literal["high", "medium", "small"] = "high"

    @model_validator(mode="after")
    def whole_size(self):
        if (self.width is None) != (self.height is None):
            raise ValueError("Give both the width and the height")
        return self


class FrameRequest(BaseModel):
    part: Part
    frame: Annotated[int, Field(ge=0)]
    to: Literal["photo", "target", "face"] = "photo"


# ── pictures ─────────────────────────────────────────────────────────────────
def whole(value):
    """Rounded like the page does it, a half always up, so both come to the same size."""
    return math.floor(value + 0.5)


def crop_box(part, width, height):
    """(x, y, width, height) in pixels of the turned picture."""
    if part.crop is None:
        return 0, 0, width, height
    left, top, w, h = part.crop
    x0, y0 = min(whole(left * width), width - 2), min(whole(top * height), height - 2)
    x1, y1 = min(max(whole((left + w) * width), x0 + 2), width), min(max(whole((top + h) * height), y0 + 2), height)
    return max(x0, 0), max(y0, 0), x1 - max(x0, 0), y1 - max(y0, 0)


def part_size(part, target):
    """Width and height of a part after turning and cropping."""
    width, height = (target.height, target.width) if part.turn % 180 else (target.width, target.height)
    return crop_box(part, width, height)[2:]


def change_picture(frame, part):
    """One frame, turned and cropped like the part."""
    frame = np.rot90(frame, -part.turn // 90)
    if part.mirror:
        frame = frame[:, ::-1]
    if part.flip:
        frame = frame[::-1]
    x, y, w, h = crop_box(part, frame.shape[1], frame.shape[0])
    return np.ascontiguousarray(frame[y:y + h, x:x + w])


def fit_picture(frame, width, height, fit):
    """Scale to exactly this size, with black bars or by cutting off what sticks out."""
    h, w = frame.shape[:2]
    if (w, h) == (width, height):
        return frame
    scale = (min if fit == "bars" else max)(width / w, height / h)
    size = max(1, whole(w * scale)), max(1, whole(h * scale))
    frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    if fit == "fill":
        x, y = (size[0] - width) // 2, (size[1] - height) // 2
        return frame[max(y, 0):max(y, 0) + height, max(x, 0):max(x, 0) + width]
    result = np.zeros((height, width, 3), np.uint8)
    x, y = (width - size[0]) // 2, (height - size[1]) // 2
    result[y:y + size[1], x:x + size[0]] = frame
    return result


def photo(edit, target, path):
    """Save the edited photo at `path`, whose ending says how."""
    frame = change_picture(target.frame(0), edit.parts[0])
    if edit.width:
        frame = fit_picture(frame, edit.width, edit.height, edit.fit)
    write_picture(path, frame, PHOTO_QUALITY[edit.quality])


def write_picture(path, frame, quality=96):
    suffix = path.suffix.lower()
    how = {".jpg": [cv2.IMWRITE_JPEG_QUALITY, quality], ".webp": [cv2.IMWRITE_WEBP_QUALITY, quality]}.get(suffix, [])
    ok, data = cv2.imencode(suffix, frame, how)
    if not ok:
        raise MediaError("The picture could not be saved")
    path.write_bytes(data.tobytes())


# ── files ────────────────────────────────────────────────────────────────────
def _probe_key(path):
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, None, None)


@lru_cache(maxsize=512)
def _probe_cached(path, mtime_ns, size):
    """What ffmpeg knows about a file: {audio, matrix, delay, duration}. `delay` is how much
    later than the file the picture starts, in seconds."""
    del mtime_ns, size
    try:
        answer = subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-show_entries",
                                 "format=start_time,duration:stream=codec_type,start_time,color_space,channels,channel_layout:stream_disposition=attached_pic",
                                 *INPUT_OPTIONS, path],
                                capture_output=True, timeout=20, **NO_WINDOW)
        stdout = answer.stdout or b"{}"
    except (OSError, subprocess.SubprocessError):
        stdout = b"{}"
    try:
        info = json.loads(stdout)
    except (TypeError, ValueError):
        info = {}
    if not isinstance(info, dict):
        info = {}

    def number(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return 0.0
        return value if math.isfinite(value) else 0.0
    streams = info.get("streams") or []
    file = info.get("format") or {}
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), {})
    audio_tracks = sum(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)
    try:
        first_picture = subprocess.run(
            ["ffprobe", "-v", "error", "-read_intervals", "%+#1", "-select_streams", "V:0",
             "-show_packets", "-show_entries", "packet=pts_time", "-of", "default=nw=1:nk=1",
             *INPUT_OPTIONS, path],
            capture_output=True, timeout=15, **NO_WINDOW,
        ).stdout.decode(errors="replace").split()[0]
        picture_start = float(first_picture)
        if not math.isfinite(picture_start):
            picture_start = None
    except (IndexError, OSError, ValueError, subprocess.SubprocessError):
        picture_start = None
    return {"audio": bool(audio_tracks), "audio_tracks": audio_tracks, "matrix": video.get("color_space"),
            "start": number(file.get("start_time")),
            "delay": max(0.0, (picture_start if picture_start is not None else number(video.get("start_time")))
                         - number(file.get("start_time"))),
            "duration": number(file.get("duration"))}


def probe(path):
    return _probe_cached(*_probe_key(path))


probe.cache_clear = _probe_cached.cache_clear
probe.cache_info = _probe_cached.cache_info


def real_times(target):
    """When each frame is shown, if that is not simply frame / fps, otherwise None."""
    from roop.frame_times import real_times
    return real_times(target.path, target.frames, target.fps)


def part_span(part, target, times):
    """Real timing of `part` as (duration, video_seek, video_t, audio_seek).

    Seeks are relative to `format.start_time`; None means start at the beginning without `-ss`.
    `video_t` None means read to the end of the file.
    """
    n = len(times)
    s = min(part.start, n - 1)
    e = min(max(part.end, 1), n)
    if e <= s:
        s = e - 1
    file_start = probe(str(target.path))["start"]
    frame_step = 1 / float(Fraction(target.fps).limit_denominator(1001))
    t_start = times[s]
    if e < n:
        t_end = times[e]
        video_end = (times[e - 1] + times[e]) / 2
    else:
        step = times[-1] - times[-2] if len(times) >= 2 else frame_step
        t_end = times[-1] + (step if 0 < step < 1 else frame_step)
        video_end = None
    duration = max(t_end - t_start, frame_step)
    if s == 0:
        video_seek = None
    else:
        mid = (times[s - 1] + times[s]) / 2 if times[s - 1] < times[s] else times[s] - 0.0005
        video_seek = max(0.0, mid - file_start)
    video_t = None if video_end is None else max(0.001, video_end - file_start - (video_seek or 0.0))
    audio_seek = t_start - file_start
    return duration, video_seek, video_t, audio_seek if audio_seek > 0 else None


def frame_rate(target):
    """As a fraction, so that 29.97 stays 30000/1001 and nothing drifts over a long video."""
    times = real_times(target)
    if times is not None and len(times) >= 2:  # the average would leave out frames wherever a phone was faster
        pace = 1 / max(float(np.percentile(np.diff(times), 25)), 1 / 120)
        if pace > target.fps * 1.01:
            return Fraction(min((24, 25, 30, 48, 50, 60, 90, 120), key=lambda rate: abs(math.log(rate / pace))) if pace > 22 else max(1, round(pace)))
    return min(max(Fraction(target.fps).limit_denominator(1001), Fraction(1)), Fraction(120))


def filters(part, target, width, height, fit, rate, count, pad=3):
    """The ffmpeg filters that turn a stretch of the file into `count` frames of the result."""
    turned = target.width, target.height
    steps = []
    if part.turn:
        steps += {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}[part.turn]
        turned = turned[::-1] if part.turn != 180 else turned
    steps += ["hflip"] * part.mirror + ["vflip"] * part.flip
    x, y, w, h = crop_box(part, *turned)
    if (w, h) != turned:
        steps.append(f"crop={w}:{h}:{x}:{y}:exact=1")
    # Browsers take HD video without a label for BT.709, ffmpeg does not.
    matrix = probe(str(target.path))["matrix"]
    known = matrix not in (None, "unknown", "gbr", "reserved")
    colours = "out_color_matrix=bt709:out_range=tv" + ("" if known else f":in_color_matrix={'bt709' if target.height >= 720 else 'bt601'}")
    scale = (min if fit == "bars" else max)(width / w, height / h)
    if abs(width / w / (height / h) - 1) < 0.02:
        inner = width, height       # only rounding to even numbers: no hairline bars
    else:
        inner = [max(2, 2 * whole(side * scale / 2)) for side in (w, h)]
    steps.append(f"scale={inner[0]}:{inner[1]}:flags=lanczos+accurate_rnd+full_chroma_int:{colours}")
    if fit == "fill":
        steps.append(f"crop={width}:{height}")
    elif tuple(inner) != (width, height):
        steps.append(f"pad={width}:{height}:-1:-1")
    # When frames are left out, the ones that are due stay: 0, 4, 8 at four times the speed. A little less than half
    # a frame does that, and leaves room for time stamps that are rounded to milliseconds.
    shift = f"+0.4/({rate})/TB" if target.fps * part.speed > float(rate) * 1.01 else ""
    # Without a successor `fps` would leave out the last frame of an uneven video.
    hold = ["tpad=stop_mode=clone:stop=3"] if pad > 3 else []
    return ",".join([*hold, f"setpts=(PTS-STARTPTS)/{part.speed}{shift}", f"fps={rate}", *steps, "setsar=1",
                     # The last frame may be missing by a hair, so there is one to spare.
                     f"tpad=stop_mode=clone:stop={pad},trim=end_frame={count}"])


class Stopped(Exception):
    pass


@dataclass
class EditJob:
    edit: Edit
    targets: dict  # id -> Target
    music: Path | None
    name: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"  # queued, running, done, cancelled or error
    message: str = "Waiting"
    progress: float = 0
    result: str | None = None
    created: float = field(default_factory=time.time)
    cancelled: bool = False

    def info(self):
        return {"id": self.id, "name": self.name, "state": self.state, "message": self.message,
                "progress": round(self.progress, 4), "result": self.result, "created": self.created}


class Editor:
    """Makes edited files one after another, next to the swaps: this needs the processor, not the graphics card."""

    def __init__(self, work_dir: Path, store, publish):
        self.work_dir, self.store, self.publish = work_dir, store, publish
        self.jobs, self.waiting = {}, Queue()
        self.lock, self.process = threading.Lock(), None
        self.thread = threading.Thread(target=self._work, name="edits", daemon=True)
        self.thread.start()

    def add(self, edit, targets, music=None):
        first = targets[edit.parts[0].target_id]
        job = EditJob(edit, targets, music, MADE.sub("", clean_name(first.name)[0]))
        with self.lock:
            self.jobs[job.id] = job
            for old in [key for key, other in self.jobs.items() if other.state not in ("queued", "running")][:-20]:
                del self.jobs[old]
        self._tell(job)
        self.waiting.put(job)
        return job

    def cancel(self, job):
        with self.lock:
            if job.state not in ("queued", "running"):
                return
            job.cancelled = True
            if job.state == "queued":
                job.state, job.message = "cancelled", "Stopped"
            elif self.process:
                try:
                    self.process.kill()
                except OSError:
                    pass
        self._tell(job)

    def uses(self, target):
        with self.lock:
            return any(job.state in ("queued", "running") and target.id in job.targets for job in self.jobs.values())

    def close(self):
        for job in list(self.jobs.values()):
            self.cancel(job)
        self.waiting.put(None)
        self.thread.join(20)

    def _tell(self, job):
        self.publish({"type": "edit", "edit": job.info()})

    def _work(self):
        while (job := self.waiting.get()) is not None:
            with self.lock:
                if job.cancelled:
                    continue
                job.state, job.message = "running", "Preparing"
            self._tell(job)
            folder = self.work_dir / job.id
            state, message = "error", "Something went wrong"
            try:
                folder.mkdir(parents=True)
                made = self._make(job, folder)
                self._check_stop(job)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                job.result = save_result(made, self.store.output, f"{job.name} edited {stamp}{made.suffix}").name
                state, message, job.progress = "done", "Finished", 1
            except Stopped:
                state, message = "cancelled", "Stopped"
            except Exception as exc:
                if not isinstance(exc, MediaError):
                    traceback.print_exc()
                message = str(exc) or type(exc).__name__
            finally:
                rmtree(folder, ignore_errors=True)
            with self.lock:
                job.state, job.message = state, message
            self._tell(job)

    # ── making the file ──────────────────────────────────────────────────────
    def _make(self, job, folder):
        edit, targets = job.edit, [job.targets[part.target_id] for part in job.edit.parts]
        result = folder / f"result.{edit.format}"
        if targets[0].kind == "image":
            photo(edit, targets[0], result)
            return result
        rate = frame_rate(targets[0])
        if edit.format == "gif":
            rate = min(rate, Fraction(50))  # no program shows them faster
        width, height = (edit.width, edit.height) if edit.width else part_size(edit.parts[0], targets[0])
        width, height = [max(2, 2 * whole(side / 2)) for side in (width, height)]

        all_times = [real_times(target) for target in targets]
        counts = [max(1, round((Fraction(part.end - part.start) / Fraction(target.fps).limit_denominator(1001)
                                / Fraction(part.speed).limit_denominator(1000) * rate)
                               if times is None else
                               (part_span(part, target, times)[0] / float(part.speed) * float(rate))))
                  for part, target, times in zip(edit.parts, targets, all_times)]
        total, done = sum(counts), 0
        source_tracks = max((probe(str(target.path)).get("audio_tracks", int(probe(str(target.path))["audio"]))
                             for part, target in zip(edit.parts, targets) if edit.keep_sound and part.volume), default=0)
        sound_track_count = max(source_tracks, 1 if edit.music else 0)
        sound = edit.format != "gif" and sound_track_count > 0
        ending = "webm" if edit.format == "webm" else "mp4"
        for index, (part, target, count, times) in enumerate(zip(edit.parts, targets, counts, all_times)):
            job.message = "Making the video" if len(counts) == 1 else f"Making part {index + 1} of {len(counts)}"

            def progress(frame):
                job.progress = 0.97 * (done + min(frame, count)) / total
                self._tell(job)
            self._video(job, part, target, folder / f"{index}.{ending}",
                        filters(part, target, width, height, edit.fit, rate, count, 3 if times is None else max(count, 4)),
                        rate, count, progress)
            done += count
        job.message, job.progress = "Finishing", 0.97
        self._tell(job)
        listing = folder / "parts.txt"
        listing.write_text("".join(f"file '{index}.{ending}'\n" for index in range(len(counts))), "utf-8")
        inputs, output = ["-protocol_whitelist", "file,pipe", "-f", "concat", "-safe", "0", "-i", str(listing)], ["-c:v", "copy"]
        if edit.format == "gif":
            output = ["-filter_complex", "[0:v]split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a", "-loop", "0"]
        elif sound:
            sound_paths = [folder / f"sound-{track}.raw" for track in range(sound_track_count)]
            self._sound(job, targets, counts, rate, sound_paths)
            for path in sound_paths:
                inputs += ["-f", "s16le", "-ar", str(RATE), "-ac", "2", "-protocol_whitelist", "file,pipe",
                           "-i", str(path)]
            audio_maps = ["-map", "0:v:0"]
            if edit.music:
                inputs += [*( ["-stream_loop", "-1"] if edit.music.loop else []), *INPUT_OPTIONS, "-i", str(job.music)]
                music_input = 1 + len(sound_paths)
                mix = (f"[1:a:0]aresample={RATE},aformat=channel_layouts=stereo[base];"
                       f"[{music_input}:a:0]aresample={RATE},aformat=channel_layouts=stereo,volume={edit.music.volume}[m];"
                       "[base][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.98:level=false:latency=true[out]")
                audio_maps += ["-filter_complex", mix, "-map", "[out]"]
                audio_maps += [arg for track in range(1, len(sound_paths))
                               for arg in ("-map", f"{track + 1}:a:0")]
            else:
                audio_maps += [arg for track in range(len(sound_paths))
                               for arg in ("-map", f"{track + 1}:a:0")]
            output = [*audio_maps, "-c:v", "copy",
                      *(["-c:a", "libopus", "-b:a", "160k"] if edit.format == "webm" else ["-c:a", "aac", "-b:a", "192k"]),
                      "-t", f"{float(total / rate):.6f}"]
        self._ffmpeg(job, [*inputs, *output, *(["-movflags", "+faststart"] if edit.format == "mp4" else []), str(result)])
        return result

    def _video(self, job, part, target, path, chain, rate, count, progress):
        edit, frames = job.edit, None
        fps, delay = Fraction(target.fps).limit_denominator(1001), probe(str(target.path))["delay"]
        suffix = target.path.suffix.lower()
        if suffix == ".webp":  # ffmpeg cannot read animated ones
            from roop import capturer
            with capturer._capture_lock:
                capturer._load_animated_webp(str(target.path))
                frames = (capturer._awebp_frames or [])[part.start:part.end]
            source = ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{target.width}x{target.height}", "-r", str(fps), "-i", "-"]
        elif suffix == ".gif":  # its frames can last differently long, but count as equally long everywhere in Recast
            source = [*INPUT_OPTIONS, "-i", str(target.path)]
            chain = f"trim=start_frame={part.start}:end_frame={part.end},settb=1/90000,setpts=N/({fps})/TB,{chain}"
        else:
            times = real_times(target)
            if times is None:  # half a frame early, so that rounded time stamps cannot drop the first one
                seek = ["-ss", f"{delay + (part.start - 0.5) / float(fps):.6f}"] if part.start else []
                source = [*seek, "-t", f"{(part.end - part.start) / float(fps) + (0 if part.start else delay):.6f}",
                          *INPUT_OPTIONS, "-i", str(target.path)]
            else:
                _, video_seek, video_t, _ = part_span(part, target, times)
                seek = ["-ss", f"{video_seek:.6f}"] if video_seek is not None else []
                limit = ["-t", f"{video_t:.6f}"] if video_t is not None else []
                source = [*seek, *limit, *INPUT_OPTIONS, "-i", str(target.path)]
        if edit.format == "webm":
            codec = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", VIDEO_QUALITY["webm"][edit.quality], "-deadline", "good", "-cpu-used", "4", "-row-mt", "1"]
        elif edit.format == "gif":
            codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", 6]
        else:
            codec = ["-c:v", "libx264", "-preset", "medium", "-crf", VIDEO_QUALITY["mp4"][edit.quality]]
        self._ffmpeg(job, [*source, "-map", "0:v:0", "-an", "-vf", chain, *codec, "-pix_fmt", "yuv444p" if edit.format == "gif" else "yuv420p",
                           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                           "-frames:v", count, "-r", str(rate), str(path)], progress, frames)

    def _sound(self, job, targets, counts, rate, paths):
        """Write one stereo stream per source track ordinal; a missing track is silence."""
        edit, frames, written = job.edit, 0, 0
        with ExitStack() as outputs:
            files = [outputs.enter_context(open(path, "wb")) for path in paths]
            for part, target, count in zip(edit.parts, targets, counts):
                frames += count
                wanted = round(frames / rate * RATE) - written
                written += wanted
                info = probe(str(target.path))
                audio_tracks = info.get("audio_tracks", int(info["audio"]))
                times = real_times(target) if edit.keep_sound and part.volume else None
                for track, out in enumerate(files):
                    left = wanted * 4  # stable stereo layout, two channels of two bytes
                    if edit.keep_sound and part.volume and track < audio_tracks:
                        if times is None:
                            fps = Fraction(target.fps).limit_denominator(1001)
                            seek = ["-ss", f"{info['delay'] + part.start / float(fps):.6f}"]
                            length = (part.end - part.start) / float(fps)
                        else:
                            length, _, _, audio_seek = part_span(part, target, times)
                            seek = ["-ss", f"{audio_seek:.6f}"] if audio_seek is not None else []
                        tempo = [2.0] * (part.speed > 2) + [0.5] * (part.speed < 0.5)
                        tempo.append(part.speed / (tempo[0] if tempo else 1))
                        chain = [f"aresample={RATE}:async=1:first_pts=0", "aformat=channel_layouts=stereo",
                                 *(f"atempo={value}" for value in tempo if value != 1), f"volume={part.volume}"]
                        args = [*seek, "-t", f"{length:.6f}",
                                *INPUT_OPTIONS, "-i", str(target.path), "-map", f"0:a:{track}", "-vn", "-af", ",".join(chain),
                                "-f", "s16le", "-ar", RATE, "-ac", "2", "-"]
                        with tempfile.TemporaryFile() as log, self._started(job, args, stdout=subprocess.PIPE, stderr=log) as process:
                            while left and (data := process.stdout.read(min(left, 1 << 20))):
                                out.write(data)
                                left -= len(data)
                            if left:    # otherwise the rest is not wanted
                                self._end(job, process, log)
                    while left:
                        self._check_stop(job)
                        silence = min(left, 1 << 20)
                        out.write(bytes(silence))
                        left -= silence

    def _check_stop(self, job):
        if job.cancelled:
            raise Stopped

    @contextmanager
    def _started(self, job, args, **pipes):
        """An ffmpeg that is gone when the block is left, whatever happens in it."""
        with self.lock:     # `cancel` finds either no process or this one
            self._check_stop(job)
            process = self.process = subprocess.Popen(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", *map(str, args)],
                                                      **{"stdin": subprocess.DEVNULL, **pipes}, **NO_WINDOW)
        try:
            yield process
        finally:
            with self.lock:
                self.process = None
            try:
                process.kill()  # does nothing to one that has ended
            except OSError:
                pass
            process.wait()
            process.stdout.close()

    def _end(self, job, process, log):
        code = process.wait()
        self._check_stop(job)
        if code:
            log.seek(0)
            text = log.read().decode(errors="replace").strip()
            print("ffmpeg failed:", process.args, text, sep="\n")
            raise MediaError(f"ffmpeg could not make this file: {text.splitlines()[-1][:200] if text else f'error {code}'}")

    def _ffmpeg(self, job, args, progress=None, frames=None):
        pipes = {"stdin": subprocess.PIPE} if frames is not None else {}
        with tempfile.TemporaryFile() as log, self._started(job, ["-progress", "pipe:1", *args], stdout=subprocess.PIPE, stderr=log, **pipes) as process:
            if frames is not None:
                def feed():
                    try:
                        with process.stdin as pipe:
                            for frame in frames:
                                pipe.write(frame.tobytes())
                    except OSError:
                        pass  # ffmpeg has stopped; its own message says why
                threading.Thread(target=feed, daemon=True).start()
            told = 0
            for line in process.stdout:
                if progress and line.startswith(b"frame=") and time.monotonic() - told > 0.2:
                    told = time.monotonic()
                    progress(int(line[6:].strip() or 0))
            self._end(job, process, log)
