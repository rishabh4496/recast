"""Perceptual video conversion jobs and their small HTTP API."""
import json
import os
import re
import shutil
import subprocess
import threading
import tempfile
import time
import traceback
import uuid
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from queue import Queue
from typing import Literal

from fastapi import HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import media
from .media import INPUT_OPTIONS, clean_name, save_result

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
MADE = re.compile(r" (recast|draft|edited|partial recast|compressed) \d{8}-\d{6}( \(\d+\))?$")
VIDEO_ENTRIES = (
    "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
    "nb_frames,pix_fmt,color_space,color_primaries,color_transfer,color_range,bit_rate:"
    "stream_disposition=attached_pic"
)


# The converter choices of the settings, as web/src/convert/helpers.ts shows them.
PROFILES = {
    "a": {"preset": "everywhere", "goal": "auto", "max_shrink": False, "smooth_gradients": False},
    "b": {"preset": "smallest", "goal": "auto", "max_shrink": False, "smooth_gradients": True},
    "c": {"preset": "smallest", "goal": "max_quality", "max_shrink": True, "smooth_gradients": False},
}
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac", "opus", "flac"}  # can go into an MP4 as they are


def audio_codecs(path: Path) -> list[str]:
    """The codec of every audio track."""
    try:
        found = subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-select_streams", "a",
                                "-show_entries", "stream=codec_name", str(path)],
                               capture_output=True, text=True, timeout=20, check=True, **NO_WINDOW)
        return [stream.get("codec_name") or "unknown" for stream in json.loads(found.stdout).get("streams", [])]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RuntimeError("ffprobe could not inspect the sound of this video") from exc


def check_replacement(source: Path, result: Path):
    """Raises unless `result` has everything `source` has. Only then may `source` be deleted."""
    before, after = probe_video(source), probe_video(result)
    if abs(after["frames"] - before["frames"]) > 2:
        raise RuntimeError(f"The converted video has {after['frames']} frames instead of {before['frames']}")
    if abs(after["duration"] - before["duration"]) > 0.5:
        raise RuntimeError("The converted video has another length")
    if abs(after["width"] - before["width"]) > 1 or abs(after["height"] - before["height"]) > 1:
        raise RuntimeError("The converted video has another picture size")
    if len(audio_codecs(result)) != len(audio_codecs(source)):
        raise RuntimeError("The converted video lost a sound track")


class ConvertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_kind: Literal["target", "result"]
    source_id: str
    preset: Literal["everywhere", "smallest", "older"] = "everywhere"
    goal: Literal["auto", "max_quality", "target_size"] = "auto"
    target_mb: float | None = Field(default=None, ge=1.0, le=50000.0)
    max_shrink: bool = False
    smooth_gradients: bool = False

    @model_validator(mode="after")
    def target_size_needs_a_size(self):
        if self.goal == "target_size" and self.target_mb is None:
            raise ValueError("target_mb is required for target_size")
        return self


def _fraction(value):
    try:
        result = Fraction(str(value))
        return result if result > 0 else None
    except (ValueError, ZeroDivisionError, TypeError):
        return None


def probe_video(path: Path) -> dict:
    """Read the main video/audio stream metadata, with stable defaults for sparse files."""
    command = [
        "ffprobe", "-v", "error", "-of", "json", "-show_entries", VIDEO_ENTRIES,
        *INPUT_OPTIONS, str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, **NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("ffprobe could not inspect this video") from exc
    if result.returncode:
        raise RuntimeError("ffprobe could not inspect this video")
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        raise RuntimeError("ffprobe returned invalid video information") from exc
    streams = data.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"
                  and not item.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise RuntimeError("This file has no video stream")
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    rate = _fraction(video.get("avg_frame_rate")) or _fraction(video.get("r_frame_rate"))
    fps = float(rate) if rate else 30.0
    if not 0 < fps < 1000:
        fps, rate = 30.0, Fraction(30, 1)
    format_info = data.get("format", {})
    try:
        duration = float(format_info.get("duration"))
    except (TypeError, ValueError):
        duration = 0
    try:
        frames = int(video.get("nb_frames"))
    except (TypeError, ValueError):
        frames = 0
    if duration <= 0 and frames > 0:
        duration = frames / fps
    if frames <= 0 and duration > 0:
        frames = max(1, round(duration * fps))
    try:
        size_bytes = path.stat().st_size
    except OSError:
        size_bytes = 0
    try:
        bitrate = int(video.get("bit_rate") or format_info.get("bit_rate") or 0)
    except (TypeError, ValueError):
        bitrate = 0
    if bitrate <= 0 and duration > 0:
        bitrate = round(size_bytes * 8 / duration)
    try:
        audio_bitrate = int(audio.get("bit_rate") or 0) if audio else 0
    except (TypeError, ValueError):
        audio_bitrate = 0
    color_transfer = video.get("color_transfer")
    color_primaries = video.get("color_primaries")
    return {
        "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
        "fps": fps, "duration": max(0.0, duration), "frames": max(0, frames), "size_bytes": size_bytes,
        "bitrate_bps": max(0, bitrate), "codec": video.get("codec_name") or "unknown", "pix_fmt": video.get("pix_fmt"),
        "color_space": video.get("color_space"), "color_primaries": color_primaries,
        "color_transfer": color_transfer, "color_range": video.get("color_range"),
        "is_hdr": color_transfer in ("smpte2084", "arib-std-b67") or color_primaries == "bt2020",
        "has_audio": audio is not None, "audio_codec": audio.get("codec_name") if audio else None,
        "audio_bitrate": audio_bitrate,
    }


def detect_capabilities(engine=None) -> dict:
    """Detect this FFmpeg build's encoders and filters once when Converter is constructed."""
    def listing(*args):
        try:
            result = subprocess.run(["ffmpeg", "-hide_banner", *args], capture_output=True,
                                    text=True, timeout=12, **NO_WINDOW)
            return (result.stdout or "") + (result.stderr or "")
        except (OSError, subprocess.TimeoutExpired):
            return ""

    encoders, filters = listing("-encoders"), listing("-filters")
    def has_encoder(name):
        return re.search(rf"(?m)^\s*[A-Z.]{{6}}\s+{re.escape(name)}(?:\s|$)", encoders) is not None

    gpu_name = None
    if engine is not None:
        for attr in ("gpu_name", "device_name", "adapter_name", "gpu"):
            value = getattr(engine, attr, None)
            if isinstance(value, str) and value.strip():
                gpu_name = value.strip()
                break
    if not gpu_name:
        try:
            result = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                    capture_output=True, text=True, timeout=3, **NO_WINDOW)
            if result.returncode == 0:
                gpu_name = next((line.strip() for line in result.stdout.splitlines() if line.strip()), None)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {
        "nvenc_av1": has_encoder("av1_nvenc"), "nvenc_hevc": has_encoder("hevc_nvenc"),
        "nvenc_h264": has_encoder("h264_nvenc"), "svtav1": has_encoder("libsvtav1"),
        "x265": has_encoder("libx265"), "x264": has_encoder("libx264"),
        "vmaf": "libvmaf" in filters, "gpu_name": gpu_name,
    }


@dataclass(frozen=True)
class EncoderSpec:
    key: str
    encoder: str
    label: str
    pix_fmt: str
    low_q: int
    high_q: int
    default_q: int
    tag: str
    profile: str


SPECS = {
    "hevc_nvenc": EncoderSpec("hevc_nvenc", "hevc_nvenc", "HEVC 10-bit (NVENC)", "p010le", 18, 36, 27, "hvc1", "main10"),
    "x265": EncoderSpec("x265", "libx265", "HEVC 10-bit (CPU)", "yuv420p10le", 18, 32, 23, "hvc1", "main10"),
    "svtav1": EncoderSpec("svtav1", "libsvtav1", "AV1 10-bit (Max shrink)", "yuv420p10le", 20, 42, 28, "av01", ""),
    "av1_nvenc": EncoderSpec("av1_nvenc", "av1_nvenc", "AV1 10-bit (NVENC)", "p010le", 22, 44, 31, "av01", ""),
    "h264_nvenc": EncoderSpec("h264_nvenc", "h264_nvenc", "H.264 8-bit (NVENC)", "yuv420p", 16, 34, 22, "avc1", "high"),
    "x264": EncoderSpec("x264", "libx264", "H.264 8-bit (CPU)", "yuv420p", 16, 30, 21, "avc1", "high"),
}


def select_encoder(preset: str, caps: dict, max_shrink: bool = False) -> EncoderSpec:
    if preset == "everywhere":
        candidates = ("hevc_nvenc", "x265")
    elif preset == "older":
        candidates = ("h264_nvenc", "x264")
    elif max_shrink:
        candidates = ("svtav1", "av1_nvenc", "hevc_nvenc", "x265")
    else:
        candidates = ("av1_nvenc", "svtav1", "hevc_nvenc", "x265")
    available = {
        "hevc_nvenc": caps.get("nvenc_hevc"), "av1_nvenc": caps.get("nvenc_av1"),
        "h264_nvenc": caps.get("nvenc_h264"), "svtav1": caps.get("svtav1"),
        "x265": caps.get("x265"), "x264": caps.get("x264"),
    }
    return next((SPECS[key] for key in candidates if available.get(key)), SPECS[candidates[-1]])


def _fallback_spec(spec: EncoderSpec, preset: str, caps: dict) -> EncoderSpec | None:
    if spec.key == "hevc_nvenc" and caps.get("x265"):
        return SPECS["x265"]
    if spec.key == "h264_nvenc" and caps.get("x264"):
        return SPECS["x264"]
    if spec.key == "av1_nvenc":
        if caps.get("svtav1"):
            return SPECS["svtav1"]
        if caps.get("nvenc_hevc"):
            return SPECS["hevc_nvenc"]
        if caps.get("x265"):
            return SPECS["x265"]
    return None


def _video_filter(info: dict, smooth_gradients: bool) -> list[str]:
    filters = []
    if info.get("width", 0) % 2 or info.get("height", 0) % 2:
        filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    if smooth_gradients:
        filters.extend(("hqdn3d=1.2:1.2:3:3", "gradfun=1.2:8"))
    return filters


def build_encoder_args(spec: EncoderSpec, info: dict, q: int | None = None, *, video_bps: int | None = None,
                       audio_bps: int | None = None, smooth_gradients=False, preset="everywhere",
                       audio: str | None = None) -> list[str]:
    """Build the reviewed video/audio/container arguments for a final encode."""
    args = []
    filters = _video_filter(info, smooth_gradients)
    if filters:
        args += ["-vf", ",".join(filters)]
    args += ["-c:v", spec.encoder, "-pix_fmt", spec.pix_fmt]
    if spec.profile:
        args += ["-profile:v", spec.profile]
    if spec.key.endswith("nvenc"):
        args += ["-preset", "p7", "-tune", "hq", "-multipass", "fullres", "-rc", "vbr"]
        if video_bps is None:
            args += ["-cq", str(q if q is not None else spec.default_q), "-b:v", "0"]
        else:
            args += ["-b:v", str(video_bps), "-maxrate", str(int(video_bps * 1.35)),
                     "-bufsize", str(video_bps * 2)]
        args += ["-rc-lookahead", "32", "-spatial-aq", "1", "-aq-strength", "8", "-bf", "3",
                 "-b_ref_mode", "middle"]
    elif spec.key == "svtav1":
        params = "tune=0" if video_bps is None else "tune=0:rc=1"
        args += ["-preset", "6", "-svtav1-params", params]
        args += (["-crf", str(q if q is not None else spec.default_q)] if video_bps is None
                 else ["-b:v", str(video_bps)])
    elif spec.key == "x265":
        args += ["-preset", "slow", "-x265-params", "aq-mode=3:aq-strength=1.0:psy-rd=2.0:psy-rdoq=1.0"]
        args += (["-crf", str(q if q is not None else spec.default_q)] if video_bps is None
                 else ["-b:v", str(video_bps), "-maxrate", str(int(video_bps * 1.35)), "-bufsize", str(video_bps * 2)])
    else:
        args += ["-preset", "slow"]
        args += (["-crf", str(q if q is not None else spec.default_q)] if video_bps is None
                 else ["-b:v", str(video_bps), "-maxrate", str(int(video_bps * 1.35)), "-bufsize", str(video_bps * 2)])
    args += ["-tag:v", spec.tag]
    if info.get("is_hdr") and preset != "older":
        args += ["-color_primaries", info.get("color_primaries") or "bt2020",
                 "-color_trc", info.get("color_transfer") or "smpte2084",
                 "-colorspace", info.get("color_space") or "bt2020nc",
                 "-color_range", info.get("color_range") or "tv"]
    else:
        args += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    fps = info.get("fps") or 30.0
    args += ["-g", str(max(24, min(240, round(fps * 2))))]
    args += ["-map", "0:v:0", "-map", "0:a:0?" if audio is None else "0:a?"]
    if audio == "copy":     # every track, untouched
        args += ["-c:a", "copy"]
    elif audio == "aac":    # every track, with its own number of channels
        args += ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192000"]
    elif info.get("has_audio"):
        rate = audio_bps if audio_bps is not None else 160_000
        args += ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", str(rate), "-ac", "2", "-ar", "48000"]
    args += ["-movflags", "+faststart"]
    return args


def _target_bitrate(req: ConvertRequest, info: dict) -> tuple[int, int]:
    duration = max(float(info.get("duration") or 0), 1.0)
    total_bps = int(req.target_mb * 1024 * 1024 * 8 / duration)
    audio_bps = 0 if not info.get("has_audio") else (128_000 if total_bps < 1_500_000 else 160_000)
    video_bps = max(250_000, int(total_bps * (1 - 0.015) - audio_bps))
    return video_bps, audio_bps


def estimate(info: dict, req: ConvertRequest, caps: dict) -> dict:
    spec = select_encoder(req.preset, caps, req.max_shrink)
    duration = max(info["duration"], 1.0)
    if req.goal == "target_size":
        estimated_bytes = round(req.target_mb * 1024 * 1024)
    else:
        factor = {"everywhere": 0.20, "smallest": 0.14 if req.max_shrink else 0.16, "older": 0.38}[req.preset]
        # A higher-quality target normally needs more bits than auto quality.
        # This remains a planning heuristic; the actual bitrate depends on the clip.
        if req.goal == "max_quality":
            factor = max(factor, 0.28)
        if info.get("codec") in {"hevc", "av1", "vp9"}:
            factor *= 1.25
        floor_bps = {"everywhere": 600_000, "smallest": 420_000, "older": 900_000}[req.preset]
        audio_bps = 160_000 if info["has_audio"] else 0
        estimated_bytes = max(round(info["size_bytes"] * factor), round((floor_bps + audio_bps) * duration / 8))
    target_bytes = req.target_mb * 1024 * 1024 if req.target_mb is not None else 0
    warning = None
    if req.goal == "target_size" and target_bytes >= info["size_bytes"] * 0.95:
        warning = "That target size is already close to or larger than the original file."
    elif req.goal == "target_size":
        audio_bps = 128_000 if info["has_audio"] and target_bytes * 8 / duration < 1_500_000 else 160_000 if info["has_audio"] else 0
        implied_video_bps = target_bytes * 8 / duration - audio_bps
        pixels = info["width"] * info["height"]
        baseline = {"smallest": 1_400_000, "everywhere": 1_800_000, "older": 2_600_000}[req.preset]
        min_good_bps = baseline * max(0.35, pixels / 2_073_600)
        if implied_video_bps < min_good_bps:
            warning = (f"At this length, {req.target_mb:g} MB may look soft on a TV or projector. "
                       "Try a slightly larger target or Auto quality.")
    elif req.preset == "older" and info["is_hdr"]:
        warning = "Older screens mode uses 8-bit video and may look flatter on HDR clips. Use Broad support to keep HDR."
    return {
        "input_bytes": info["size_bytes"], "duration": info["duration"], "width": info["width"],
        "height": info["height"], "fps": info["fps"], "codec": info["codec"], "is_hdr": info["is_hdr"],
        "has_audio": info["has_audio"], "encoder_label": spec.label, "estimated_bytes": estimated_bytes,
        "estimated_ratio": round(info["size_bytes"] / max(estimated_bytes, 1), 2), "warning": warning,
    }


class Stopped(Exception):
    pass


@dataclass
class ConvertJob:
    request: ConvertRequest
    source: Path
    source_name: str
    target_id: str | None
    input_bytes: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"
    stage: str = "waiting"
    message: str = "Waiting"
    progress: float = 0.0
    result: str | None = None
    output_bytes: int | None = None
    vmaf: float | None = None
    encoder_label: str | None = None
    chosen_cq: int | None = None
    warning: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None
    cancelled: bool = False
    replaces: str | None = None     # the result that this conversion takes the place of
    audio: str | None = None        # how a replacement carries the sound: "copy" or "aac"
    on_replaced: object = field(default=None, repr=False)   # told before the replaced file is deleted

    def info(self):
        return {
            "id": self.id, "name": self.source_name,
            "source_kind": self.request.source_kind, "source_id": self.request.source_id,
            "preset": self.request.preset, "goal": self.request.goal,
            "target_mb": self.request.target_mb, "max_shrink": self.request.max_shrink,
            "smooth_gradients": self.request.smooth_gradients,
            "state": self.state, "stage": self.stage, "message": self.message,
            "progress": round(self.progress, 4), "input_bytes": self.input_bytes,
            "output_bytes": self.output_bytes, "vmaf": self.vmaf,
            "encoder": self.encoder_label, "chosen_cq": self.chosen_cq,
            "warning": self.warning, "result": self.result, "replaces": self.replaces, "created": self.created,
            "elapsed": round(max(0.0, (self.finished or time.time()) - self.created), 2),
        }


class Converter:
    def __init__(self, ctx):
        self.ctx = ctx
        self.temp = Path(ctx.data) / "convert"
        self._temp_fallback = os.name == "nt" and len(str(self.temp)) > 160
        if self._temp_fallback:
            self.temp = Path(tempfile.gettempdir()) / f"recast-cvt-{uuid.uuid4().hex[:6]}"
        shutil.rmtree(self.temp, ignore_errors=True)
        self.temp.mkdir(parents=True, exist_ok=True)
        self.caps = detect_capabilities(ctx.engine)
        self.jobs: dict[str, ConvertJob] = {}
        self.waiting: Queue = Queue()
        self.lock = threading.RLock()
        self.process = None
        self.process_job = None
        self.thread = threading.Thread(target=self._work, name="convert", daemon=True)
        self.thread.start()

    def publish(self, job):
        self.ctx.publish({"type": "convert_job", "job": job.info()})

    def list_info(self):
        with self.lock:
            return [job.info() for job in sorted(self.jobs.values(), key=lambda item: item.created, reverse=True)]

    def uses(self, target):
        with self.lock:
            return any(job.state in ("queued", "running") and job.target_id == target.id for job in self.jobs.values())

    def resolve(self, req: ConvertRequest):
        if req.source_kind == "target":
            target = self.ctx.find(self.ctx.targets, req.source_id, "file")
            if target.kind != "video":
                raise HTTPException(422, "Only videos can be compressed")
            return target.path, target.name, target.id
        path = self.ctx.result_path(req.source_id)
        if path.suffix.lower() not in media.VIDEOS:
            raise HTTPException(422, "Only videos can be compressed")
        return path, path.name, None

    def add_replacement(self, name, profile, on_replaced):
        """Converts the result `name` and, once the new file is checked, deletes the old one."""
        return self.add(ConvertRequest(source_kind="result", source_id=name, **PROFILES[profile]),
                        replaces=name, on_replaced=on_replaced)

    def add(self, req: ConvertRequest, replaces=None, on_replaced=None):
        with self.ctx.keep:
            source, name, target_id = self.resolve(req)
            if source.suffix.lower() not in media.VIDEOS:
                raise HTTPException(422, "Only videos can be compressed")
            stem, _ = clean_name(name)
            stem = MADE.sub("", stem)
            try:
                size = source.stat().st_size
            except OSError as exc:
                raise HTTPException(404, "This video is no longer available") from exc
            try:
                info = probe_video(source)
            except RuntimeError as exc:
                if not source.exists():
                    raise HTTPException(404, "This file does not exist any more") from exc
                raise HTTPException(422, "Only videos can be compressed") from exc
            estimate_info = estimate(info, req, self.caps)
            job = ConvertJob(req, source, stem, target_id, size,
                             encoder_label=estimate_info["encoder_label"], warning=estimate_info["warning"],
                             replaces=replaces, on_replaced=on_replaced)
            if replaces:
                job.audio = "copy" if all(codec in MP4_AUDIO for codec in audio_codecs(source)) else "aac"
            with self.lock:
                self.jobs[job.id] = job
                self._prune_locked()
                self.publish(job)
                self.waiting.put(job)
        return job.info()

    def _prune_locked(self):
        terminal = sorted((job for job in self.jobs.values() if job.state not in ("queued", "running")),
                          key=lambda item: item.created)
        for job in terminal[:-30]:
            self.jobs.pop(job.id, None)

    def cancel(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise HTTPException(404, "This conversion job does not exist")
            if job.state in ("queued", "running"):
                job.cancelled = True
                if job.state == "queued":
                    job.state, job.message = "cancelled", "Stopped"
                    job.finished = time.time()
                elif self.process is not None and self.process_job == job.id:
                    try:
                        self.process.kill()
                    except OSError:
                        pass
                self.publish(job)
            return job.info()

    def delete(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise HTTPException(404, "This conversion job does not exist")
            if job.state in ("queued", "running"):
                raise HTTPException(409, "Stop this conversion before deleting it")
            del self.jobs[job_id]

    def close(self):
        with self.lock:
            for job in self.jobs.values():
                if job.state in ("queued", "running"):
                    job.cancelled = True
                    if job.state == "queued":
                        job.state, job.message = "cancelled", "Stopped"
                        job.finished = time.time()
                    elif self.process is not None:
                        try:
                            self.process.kill()
                        except OSError:
                            pass
            self.waiting.put(None)
        if self.thread.is_alive():
            self.thread.join(30)
        if self._temp_fallback:
            shutil.rmtree(self.temp, ignore_errors=True)

    def _run(self, job, args, cwd=None, progress=False):
        if progress:
            args = [*args[:-1], "-progress", "pipe:1", "-nostats", args[-1]]
        with self.lock:
            if job.cancelled:
                raise Stopped
            process = subprocess.Popen(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                                         *map(str, args)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, cwd=cwd, **NO_WINDOW)
            self.process, self.process_job = process, job.id
        try:
            if progress:
                stderr_chunks = []

                def drain_stderr():
                    while chunk := process.stderr.read(4096):
                        stderr_chunks.append(chunk)

                reader = threading.Thread(target=drain_stderr, name="convert-stderr", daemon=True)
                reader.start()
                values = {}
                last_publish = 0.0
                for raw_line in iter(process.stdout.readline, b""):
                    key, separator, value = raw_line.decode(errors="replace").strip().partition("=")
                    if not separator:
                        continue
                    values[key] = value
                    current = None
                    try:
                        if values.get("out_time_us") not in (None, "N/A"):
                            current = int(values["out_time_us"]) / 1_000_000
                        elif values.get("frame") not in (None, "N/A"):
                            current = int(values["frame"])
                    except (TypeError, ValueError):
                        current = None
                    if current is not None:
                        now = time.monotonic()
                        if now - last_publish >= 0.25:
                            duration = max(1.0, float(getattr(job, "_duration", 0) or 0))
                            if values.get("out_time_us") not in (None, "N/A"):
                                fraction = current / duration
                            else:
                                fraction = current / max(1, getattr(job, "_total_frames", 0))
                            value = min(0.94, 0.25 + max(0.0, min(1.0, fraction)) * 0.69)
                            with self.lock:
                                if not job.cancelled:
                                    job.progress = max(job.progress, value)
                                    self.publish(job)
                            last_publish = now
                process.wait()
                reader.join()
                stdout, stderr = b"", b"".join(stderr_chunks)
            else:
                stdout, stderr = process.communicate()
            if job.cancelled:
                raise Stopped
            if process.returncode:
                detail = stderr.decode(errors="replace").strip().splitlines()
                raise RuntimeError(detail[-1][:300] if detail else f"ffmpeg error {process.returncode}")
            return stdout
        except OSError as exc:
            if job.cancelled:
                raise Stopped from exc
            raise RuntimeError("ffmpeg could not run") from exc
        finally:
            with self.lock:
                if self.process is process:
                    self.process = None
                    self.process_job = None
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()

    def _encode_args(self, job, source, output, info, spec, q=None, video_bps=None, audio_bps=None, *, sample=False):
        args = [*INPUT_OPTIONS, "-i", str(source)]
        if sample:
            args += ["-map", "0:v:0", "-an"]
            video_args = build_encoder_args(spec, info, q, video_bps=video_bps, audio_bps=audio_bps,
                                            smooth_gradients=job.request.smooth_gradients,
                                            preset=job.request.preset, audio=job.audio)
            # Sample files have no audio and are MKV, so omit stream maps, AAC and MP4-only flags.
            end = video_args.index("-map")
            args += video_args[:end] + [str(output)]
        else:
            args += build_encoder_args(spec, info, q, video_bps=video_bps, audio_bps=audio_bps,
                                       smooth_gradients=job.request.smooth_gradients,
                                       preset=job.request.preset, audio=job.audio) + [str(output)]
        return args

    def _encode_with_fallback(self, job, source, output, info, spec, q=None, video_bps=None, audio_bps=None,
                              *, sample=False, progress=False):
        attempted = set()
        while True:
            attempted.add(spec.key)
            try:
                if progress:
                    job._duration = info.get("duration", 0)
                    job._total_frames = info.get("frames", 0)
                self._run(job, self._encode_args(job, source, output, info, spec, q, video_bps, audio_bps,
                                                 sample=sample), progress=progress)
                return spec
            except Stopped:
                raise
            except Exception:
                fallback = _fallback_spec(spec, job.request.preset, self.caps)
                if fallback is None or fallback.key in attempted:
                    raise
                output.unlink(missing_ok=True)
                spec = fallback
                job.encoder_label = fallback.label
                self.publish(job)

    def _samples(self, job, info, folder, max_samples=None):
        duration = info["duration"]
        if duration <= 0:
            return []
        if max_samples is not None:
            length = min(3.0, duration)
            starts = [max(0.0, (duration - length) / 2)]
        elif duration <= 15.0:
            length = min(4.0, duration)
            starts = [0.0 if duration <= 4.0 else min(duration * 0.25, max(0.0, duration - length))]
        else:
            length = 3.0
            starts = [min(duration * portion, max(0.0, duration - length - 0.2))
                      for portion in (0.1, 0.3, 0.5, 0.7, 0.9)]
        samples = []
        for index, start in enumerate(starts):
            self._check(job)
            sample = folder / f"reference-{index}.mkv"
            self._run(job, ["-ss", f"{start:.6f}", "-t", f"{length:.6f}", *INPUT_OPTIONS,
                            "-i", str(job.source), "-map", "0:v:0", "-an", "-c:v", "ffv1", str(sample)])
            if not sample.is_file() or sample.stat().st_size <= 0:
                raise RuntimeError("Could not prepare a video quality sample")
            samples.append(sample)
        return samples

    def _score(self, job, ref, info, spec, q, folder, index, video_bps=None):
        candidate = folder / f"candidate-{index}.mkv"
        chosen = self._encode_with_fallback(job, ref, candidate, info, spec, q, video_bps, sample=True)
        fps = _fraction(str(info["fps"])).limit_denominator(1001) if info["fps"] else Fraction(30, 1)
        fps_expr = str(fps.numerator) if fps.denominator == 1 else f"{fps.numerator}/{fps.denominator}"
        smooth_ref = "hqdn3d=1.2:1.2:3:3,gradfun=1.2:8," if job.request.smooth_gradients else ""
        graph = (f"[0:v]settb=expr=1/({fps_expr}),setpts=N,format=yuv420p10le[dist];"
                 f"[1:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,{smooth_ref}settb=expr=1/({fps_expr}),setpts=N,"
                 f"format=yuv420p10le[ref];[dist][ref]libvmaf=log_fmt=json:log_path=v{index}.json"
                 ":n_threads=4:shortest=1")
        self._run(job, [*INPUT_OPTIONS, "-i", str(candidate), *INPUT_OPTIONS, "-i", str(ref),
                        "-filter_complex", graph, "-an", "-f", "null", "-"], cwd=folder)
        try:
            data = json.loads((folder / f"v{index}.json").read_text("utf-8"))
            score = float(data["pooled_metrics"]["vmaf"]["mean"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("FFmpeg did not return a VMAF score") from exc
        return score, chosen

    def _tune(self, job, info, spec, folder, samples=None, _progress=None):
        target = 97.0 if job.request.goal == "max_quality" else 95.0
        if samples is None:
            samples = self._samples(job, info, folder)
        if not samples:
            return spec.default_q, None, spec
        if _progress is None:
            _progress = {"completed": 0, "total": max(1, len(samples) * 5)}

        def score_sample(sample, chosen_q, index, current_spec):
            score, chosen = self._score(job, sample, info, current_spec, chosen_q, folder, index)
            _progress["completed"] += 1
            value = 0.05 + 0.20 * min(1.0, _progress["completed"] / _progress["total"])
            with self.lock:
                job.progress = max(job.progress, value)
            self.publish(job)
            return score, chosen

        # Check the best-quality endpoint first. If it misses the target, no higher q can meet it.
        q, vmaf_sum, chosen = spec.low_q, 0.0, spec
        for index, sample in enumerate(samples):
            score, chosen = score_sample(sample, q, index, chosen)
            if chosen.key != spec.key:
                return self._tune(job, info, chosen, folder, samples, _progress)
            vmaf_sum += score
        low_score = vmaf_sum / len(samples)
        best_q, best_score = q, low_score
        spec = chosen
        if low_score >= target:
            low, high = best_q + 1, spec.high_q
            for iteration in range(4):
                if low > high:
                    break
                q = (low + high) // 2
                score_sum, chosen = 0.0, spec
                for index, sample in enumerate(samples):
                    score, chosen = score_sample(sample, q, index, chosen)
                    if chosen.key != spec.key:
                        return self._tune(job, info, chosen, folder, samples, _progress)
                    score_sum += score
                score = score_sum / len(samples)
                spec = chosen
                if score >= target:
                    best_q, best_score, low = q, score, q + 1
                else:
                    high = q - 1
        return best_q, best_score, spec

    def _check(self, job):
        if job.cancelled:
            raise Stopped

    def _make(self, job, folder):
        info = probe_video(job.source)
        if info["width"] <= 0 or info["height"] <= 0 or info["frames"] <= 0:
            raise RuntimeError("This file has no readable video stream")
        spec = select_encoder(job.request.preset, self.caps, job.request.max_shrink)
        job.encoder_label = spec.label
        job.stage, job.message, job.progress = "analyzing", "Preparing", 0.05
        self.publish(job)
        video_bps = audio_bps = None
        vmaf = None
        q = spec.default_q
        if job.request.goal == "target_size":
            video_bps, audio_bps = _target_bitrate(job.request, info)
        elif self.caps["vmaf"]:
            q, vmaf, spec = self._tune(job, info, spec, folder)
            job.encoder_label = spec.label
        job.chosen_cq = None if job.request.goal == "target_size" else q
        with self.lock:
            job.progress = max(job.progress, 0.25)
        result = folder / "result.mp4"
        with self.lock:
            job.stage, job.message, job.progress = "encoding", "Encoding", max(job.progress, 0.25)
        self.publish(job)
        spec = self._encode_with_fallback(job, job.source, result, info, spec, q, video_bps, audio_bps,
                                          progress=True)
        with self.lock:
            job.stage, job.progress = "verifying", 0.95
        self.publish(job)
        if self.caps["vmaf"] and job.request.goal == "target_size":
            samples = self._samples(job, info, folder, max_samples=1)
            if samples:
                length = min(3.0, info["duration"])
                start = max(0.0, (info["duration"] - length) / 2)
                vmaf = self._score_result(job, result, samples[0], info, folder, 9, start, length)
        self._check(job)
        verified = probe_video(result)
        output_bytes = result.stat().st_size
        if output_bytes <= 0 or verified["frames"] <= 0 or verified["width"] <= 0:
            raise RuntimeError("The converted video did not pass verification")
        return result, output_bytes, vmaf

    def _score_result(self, job, result, ref, info, folder, index, start, length):
        """Score the final encoded output segment without re-encoding or changing its encoder."""
        fps = _fraction(str(info["fps"])).limit_denominator(1001) if info["fps"] else Fraction(30, 1)
        fps_expr = str(fps.numerator) if fps.denominator == 1 else f"{fps.numerator}/{fps.denominator}"
        graph = (f"[0:v]settb=expr=1/({fps_expr}),setpts=N,format=yuv420p10le[dist];"
                 f"[1:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,settb=expr=1/({fps_expr}),setpts=N,"
                 f"format=yuv420p10le[ref];[dist][ref]libvmaf=log_fmt=json:log_path=v{index}.json:n_threads=4:shortest=1")
        self._run(job, [*INPUT_OPTIONS, "-ss", f"{start:.6f}", "-t", f"{length:.6f}", "-i", str(result),
                        *INPUT_OPTIONS, "-i", str(ref), "-filter_complex", graph,
                        "-an", "-f", "null", "-"], cwd=folder)
        try:
            data = json.loads((folder / f"v{index}.json").read_text("utf-8"))
            return float(data["pooled_metrics"]["vmaf"]["mean"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("FFmpeg did not return a VMAF score") from exc

    def _replace(self, job, saved, output_bytes):
        """Points everything at the new file, then deletes the old one. Returns what to say when a file stays."""
        replaced = saved != job.source
        if replaced and not job.source.is_file():   # deleted by hand meanwhile: do not bring it back
            saved.unlink(missing_ok=True)
            raise Stopped
        if job.on_replaced:
            job.on_replaced({"source": job.replaces, "result": saved.name, "input_bytes": job.input_bytes,
                             "output_bytes": output_bytes if replaced else job.input_bytes,
                             "encoder": job.encoder_label,
                             "kept_original": not replaced})
        if not replaced:
            return "Kept the swap as it was: converting would not have made it smaller"
        for attempt in range(20):   # a player in the window may still be reading it
            try:
                job.source.unlink(missing_ok=True)
                return None
            except PermissionError:
                time.sleep(0.5)
        return f"Converted, but {job.replaces} is open elsewhere and could not be deleted"

    def busy(self):
        with self.lock:
            return [job.id for job in self.jobs.values() if job.state in ("queued", "running")]

    def _work(self):
        while (job := self.waiting.get()) is not None:
            with self.lock:
                if job.cancelled:
                    continue
                job.state, job.stage, job.message = "running", "analyzing", "Preparing"
            self.publish(job)
            folder = self.temp / job.id[:8]
            if folder.exists():
                folder = self.temp / job.id[:12]
            status, message = "error", "Conversion failed"
            try:
                folder.mkdir(parents=True, exist_ok=False)
                result, output_bytes, vmaf = self._make(job, folder)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                smaller = True
                if job.replaces:
                    check_replacement(job.source, result)
                    smaller = output_bytes < job.input_bytes
                saved = (save_result(result, self.ctx.saved.output, f"{job.source_name} compressed {stamp}.mp4")
                         if smaller else job.source)
                with self.lock:
                    if job.cancelled:
                        if smaller:
                            saved.unlink(missing_ok=True)
                        raise Stopped
                kept_note = self._replace(job, saved, output_bytes) if job.replaces else None
                with self.lock:
                    job.result = saved.name
                    job.output_bytes = output_bytes if smaller else job.input_bytes
                    job.vmaf = vmaf if smaller else None
                    job.progress = 1.0
                    job.state = "done"
                    job.stage = "done"
                    job.finished = time.time()
                    job.message = kept_note or "Finished"
                    self._prune_locked()
                status, message = "done", "Finished"
                self.publish(job)
            except Stopped:
                status, message = "cancelled", "Stopped"
            except Exception as exc:
                if not isinstance(exc, HTTPException):
                    traceback.print_exc()
                message = str(exc) or type(exc).__name__
                if job.replaces:
                    message = f"{message}. The unconverted swap was kept"
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            if status != "done":
                with self.lock:
                    job.state, job.message = status, message
                    job.finished = time.time()
                    self._prune_locked()
                self.publish(job)


def add_routes(ctx):
    converter = Converter(ctx)
    ctx.app.state.converter = converter
    ctx.on_stop.append(converter.close)
    ctx.hello["converts"] = converter.list_info

    def resolve_and_probe(body):
        source, _, _ = converter.resolve(body)
        try:
            return probe_video(source)
        except RuntimeError as exc:
            if not source.exists():
                raise HTTPException(404, "This file does not exist any more") from exc
            raise HTTPException(422, "Only videos can be compressed") from exc

    @ctx.app.get("/api/convert/capabilities")
    def convert_capabilities():
        return dict(converter.caps)

    @ctx.app.post("/api/convert/estimate")
    def convert_estimate(body: ConvertRequest):
        info = resolve_and_probe(body)
        return estimate(info, body, converter.caps)

    @ctx.app.get("/api/convert/jobs")
    def convert_jobs():
        return converter.list_info()

    @ctx.app.post("/api/convert/jobs", status_code=202)
    def add_convert_job(body: ConvertRequest):
        return converter.add(body)

    @ctx.app.post("/api/convert/jobs/{job_id}/cancel")
    def cancel_convert_job(job_id: str):
        return converter.cancel(job_id)

    @ctx.app.delete("/api/convert/jobs/{job_id}", status_code=204)
    def delete_convert_job(job_id: str):
        converter.delete(job_id)
        return Response(status_code=204)
