"""Make a normal-colour copy of HDR videos for Recast's 8-bit engine."""
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

import numpy as np

from .media import INPUT_OPTIONS, MediaError

USE_NVENC = False
THREADS = min(16, os.cpu_count() or 1)
LUT_VERSION = "v3"
LUT_SIZE = 33
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_lock = threading.Lock()
_lut_lock = threading.Lock()
_processes = {}
_cancelled = set()
_active = set()
_filters = None
_encoders = None
_stopping = False


class ConversionCancelled(MediaError):
    pass


def _publish(publish, target_id, name, progress, **extra):
    if publish:
        publish({"type": "converting", "id": target_id, "name": name,
                 "progress": max(0.0, min(1.0, float(progress))), **extra})


def _probe(path):
    """Read the video tags once, including Dolby Vision side data."""
    if not shutil.which("ffprobe"):
        return None
    entries = ("stream=index,codec_type,codec_name,profile,width,height,avg_frame_rate,"
               "nb_frames,duration,color_transfer,color_primaries,color_space,color_range:"
               "stream_side_data=side_data_type,dv_profile,dv_bl_signal_compatibility_id:format=duration")
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-show_entries", entries,
             "-of", "json", *INPUT_OPTIONS, str(path)], capture_output=True, check=True, timeout=30, **NO_WINDOW)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _hdr_details(info):
    info = info if isinstance(info, dict) else {}
    streams = info.get("streams") or []
    video = next((stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "video"), {})
    transfer = str(video.get("color_transfer", "")).lower()
    side = video.get("side_data_list") or []
    dolby = any("dolby vision" in str(item.get("side_data_type", "")).lower()
                 or item.get("dv_profile") is not None for item in side if isinstance(item, dict))
    profile = next((parsed for item in side if isinstance(item, dict) and item.get("dv_profile") is not None
                    and (parsed := _safe_int(item["dv_profile"])) is not None), None)
    compatible = next((parsed for item in side if isinstance(item, dict)
                       and item.get("dv_bl_signal_compatibility_id") is not None
                       and (parsed := _safe_int(item["dv_bl_signal_compatibility_id"])) is not None), None)
    if profile is None:
        profile = _safe_int(video.get("dv_profile"))
    hdr = transfer in {"arib-std-b67", "smpte2084"} or dolby
    return hdr, transfer, profile, compatible, sum(isinstance(stream, dict) and stream.get("codec_type") == "audio" for stream in streams), video, info.get("format") or {}


def _available_filters():
    global _filters
    with _lock:
        if _filters is not None:
            return _filters
        if not shutil.which("ffmpeg"):
            _filters = set()
            return _filters
        try:
            output = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=15, **NO_WINDOW).stdout or ""
        except (OSError, subprocess.SubprocessError):
            output = ""
        _filters = {name for name in ("zscale", "tonemap", "libplacebo", "lut3d")
                    if any(len(line.split()) > 1 and line.split()[1] == name for line in output.splitlines())}
        return _filters


def _estimate_bytes(path, video, fmt):
    try:
        width, height = int(video.get("width", 0)), int(video.get("height", 0))
        duration = float(video.get("duration") or fmt.get("duration") or 0)
        if not math.isfinite(duration) or duration < 0:
            duration = 0.0
    except (TypeError, ValueError, OverflowError):
        width = height = duration = 0
    pixels = max(0, width) * max(0, height)
    # CRF 15 can be much larger than phone HEVC; leave headroom for motion and audio.
    source_size = path.stat().st_size
    if pixels and duration:
        try:
            estimated = duration * pixels * 0.04
            guess = max(int(estimated), source_size * 4) if math.isfinite(estimated) else source_size * 4
        except (ValueError, OverflowError):
            guess = source_size * 4
    else:
        guess = source_size * 4
    return max(64 * 1024 * 1024, guess + 32 * 1024 * 1024)


def _pchip(x, y, at):
    """A monotone cubic through the measured SDR reference points."""
    h = np.diff(x)
    delta = np.diff(y) / h
    slope = np.zeros_like(y)
    slope[0], slope[-1] = delta[0], delta[-1]
    for index in range(1, len(y) - 1):
        if delta[index - 1] * delta[index] > 0:
            w1, w2 = 2 * h[index] + h[index - 1], h[index] + 2 * h[index - 1]
            slope[index] = (w1 + w2) / (w1 / delta[index - 1] + w2 / delta[index])
    first = ((2 * h[0] + h[1]) * delta[0] - h[0] * delta[1]) / (h[0] + h[1])
    slope[0] = np.clip(first, 0, 3 * delta[0])
    last = ((2 * h[-1] + h[-2]) * delta[-1] - h[-1] * delta[-2]) / (h[-1] + h[-2])
    slope[-1] = np.clip(last, 0, 3 * delta[-1])
    at = np.asarray(at)
    index = np.clip(np.searchsorted(x, at, side="right") - 1, 0, len(x) - 2)
    t = np.clip((at - x[index]) / h[index], 0, 1)
    return ((2 * t**3 - 3 * t**2 + 1) * y[index]
            + (t**3 - 2 * t**2 + t) * h[index] * slope[index]
            + (-2 * t**3 + 3 * t**2) * y[index + 1]
            + (t**3 - t**2) * h[index] * slope[index + 1])


def _linear_bt709(signal):
    """The light a normal screen makes of a signal (BT.1886). Not the camera curve of BT.709: with that one the
    colours come out a quarter too strong, although every grey is right."""
    return np.clip(signal, 0, 1) ** 2.4


def _bt709_signal(linear):
    return np.clip(linear, 0, 1) ** (1 / 2.4)


def _nits(rgb, transfer):
    rgb = np.clip(rgb, 0, 1)
    if transfer == "smpte2084":
        m1, m2 = 2610 / 16384, 2523 / 32
        c1, c2, c3 = 3424 / 4096, 2413 / 128, 2392 / 128
        power = rgb ** (1 / m2)
        return 10000 * (np.maximum(power - c1, 0) / np.maximum(c2 - c3 * power, 1e-12)) ** (1 / m1)
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    scene = np.where(rgb <= 0.5, rgb * rgb / 3, (np.exp((rgb - c) / a) + b) / 12)
    luma = scene[..., 0] * 0.2627 + scene[..., 1] * 0.6780 + scene[..., 2] * 0.0593
    ootf = np.where(luma > 0, luma**0.2, 0)
    return scene * ootf[..., None] * 1000


def _lut_rgb(rgb, transfer):
    light = _nits(rgb, transfer)
    luma2020 = light[..., 0] * 0.2627 + light[..., 1] * 0.6780 + light[..., 2] * 0.0593
    curve_nits = np.array([0, 1, 3, 10, 26, 60, 100, 150, 203, 500, 1000, 10000], np.float64)
    curve_signal = np.array([0, 0.11, 0.17, 0.29, 0.42, 0.60, 0.72, 0.82, 0.91, 0.99, 1, 1], np.float64)
    signal = _pchip(np.log1p(curve_nits), curve_signal, np.log1p(np.clip(luma2020, 0, None)))
    out_luma = _linear_bt709(signal)
    scale = np.divide(out_luma, luma2020, out=np.zeros_like(out_luma), where=luma2020 > 1e-12)
    rgb2020 = light * scale[..., None]
    to709 = np.array([[1.660491, -0.587641, -0.072850],
                      [-0.124550, 1.132900, -0.008349],
                      [-0.018151, -0.100579, 1.118730]])
    rgb709 = rgb2020 @ to709.T
    gray = np.clip(rgb709[..., 0] * 0.2126 + rgb709[..., 1] * 0.7152 + rgb709[..., 2] * 0.0722, 0, 1)
    delta = rgb709 - gray[..., None]
    upper = np.divide(1 - gray[..., None], delta, out=np.ones_like(delta), where=delta > 1e-12)
    lower = np.divide(gray[..., None], -delta, out=np.ones_like(delta), where=delta < -1e-12)
    chroma = np.clip(np.min(np.minimum(upper, lower), axis=-1), 0, 1)
    chroma = np.where(chroma < 1, chroma**1.15, 1)
    rgb709 = gray[..., None] + delta * chroma[..., None]
    return _bt709_signal(np.clip(rgb709, 0, 1))


def _lut_file(transfer, path, workspace=None):
    kind = "pq" if transfer == "smpte2084" else "hlg"
    if workspace is not None:
        folder = Path(workspace)
    elif path.parent.name == path.stem:
        folder = path.parent.parent
    else:
        folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"hdr-{kind}-{LUT_VERSION}-{LUT_SIZE}.cube"
    with _lut_lock:
        if destination.is_file() and destination.stat().st_size > 1000:
            return destination
        axis = np.linspace(0, 1, LUT_SIZE, dtype=np.float64)
        blue, green, red = np.meshgrid(axis, axis, axis, indexing="ij")
        colors = np.stack([red, green, blue], axis=-1)
        mapped = _lut_rgb(colors, transfer).reshape(-1, 3)
        temporary = destination.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="ascii", newline="\n") as file:
                file.write(f"TITLE \"Recast HDR {kind.upper()} to BT.709 {LUT_VERSION}\"\n")
                file.write(f"LUT_3D_SIZE {LUT_SIZE}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")
                np.savetxt(file, mapped, fmt="%.8f")
            os.replace(temporary, destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    return destination


def _tone_filter(color_range, lut_name):
    input_range = "full" if color_range == "pc" else "limited"
    lut = f"lut3d=file={lut_name}:interp=tetrahedral"
    return (f"scale=in_color_matrix=bt2020:in_range={input_range}:out_range=full,format=gbrp16le,{lut},"
            "scale=in_range=full:out_color_matrix=bt709:out_range=limited,format=yuv420p,"
            "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1")


def _command(source, destination, filter_graph, audio_count, audio_mode):
    global _encoders
    encoder = "libx264"
    if USE_NVENC:
        with _lock:
            encoders = _encoders
        if encoders is None:
            try:
                result = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                                        text=True, encoding="utf-8", errors="replace", timeout=15, **NO_WINDOW)
                encoders = result.stdout or ""
            except (OSError, subprocess.SubprocessError):
                encoders = ""
            with _lock:
                _encoders = encoders
        if "h264_nvenc" in encoders:
            encoder = "h264_nvenc"
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *INPUT_OPTIONS, "-i", str(source),
            "-map", "0:v:0", "-map", "0:a?", "-vf", filter_graph,
            "-fps_mode", "passthrough", "-enc_time_base", "1:90000", "-c:v", encoder]
    if encoder == "libx264":
        args += ["-preset", "fast", "-crf", "15", "-threads", str(THREADS)]
    else:
        args += ["-preset", "p5", "-cq", "17", "-threads", str(THREADS)]
    if audio_count:
        args += ["-c:a", "copy" if audio_mode == "copy" else "aac", "-b:a", "192k"]
    args += ["-map_metadata", "-1", "-metadata:s:v:0", "rotate=0",
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
             "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-movflags", "+faststart",
             "-progress", "pipe:1", "-nostats", str(destination)]
    return args


def _run(source, destination, filter_graph, duration, target_id, name, publish, audio_count, audio_mode, cwd,
         cancel_key=None):
    command = _command(source, destination, filter_graph, audio_count, audio_mode)
    stderr = tempfile.TemporaryFile()
    key = cancel_key if cancel_key is not None else os.path.normcase(str(Path(source).resolve()))
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr, cwd=str(cwd), **NO_WINDOW)
    except OSError:
        stderr.close()
        raise
    with _lock:
        _processes[key] = process
        if _stopping or key in _cancelled:
            process.terminate()
    last = -1.0
    try:
        for raw in process.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("out_time_us=") and duration > 0:
                try:
                    progress = min(0.98, int(line.partition("=")[2]) / (duration * 1_000_000))
                except ValueError:
                    continue
                if progress - last >= 0.01:
                    _publish(publish, target_id, name, progress, status="running")
                    last = progress
        code = process.wait()
        stderr.seek(0)
        detail = stderr.read()[-6000:].decode("utf-8", "replace")
    finally:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                process.wait()
        if process.stdout and hasattr(process.stdout, "close"):
            process.stdout.close()
        stderr.close()
        with _lock:
            if _processes.get(key) is process:
                _processes.pop(key, None)
            was_cancelled = _stopping or key in _cancelled
            _cancelled.discard(key)
    if was_cancelled:
        raise ConversionCancelled(f"Converting {name} was stopped")
    if code:
        raise RuntimeError(detail or f"ffmpeg exited with code {code}")


def cancel(path):
    """Stop a conversion when its upload request is no longer open."""
    key = os.path.normcase(str(Path(path).resolve()))
    with _lock:
        if key not in _active:
            return
        process = _processes.get(key)
        _cancelled.add(key)
    if process and process.poll() is None:
        process.terminate()


def finish(path):
    """Forget an upload's cancellation state after its worker has returned."""
    key = os.path.normcase(str(Path(path).resolve()))
    with _lock:
        _active.discard(key)
        _cancelled.discard(key)


def stop_all():
    global _stopping
    with _lock:
        _stopping = True
        processes = list(_processes.items())
        _cancelled.update(_active)
    for _, process in processes:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start():
    global _stopping
    with _lock:
        _stopping = False
        _cancelled.clear()
        _active.clear()


def begin(path):
    """Clear an earlier cancel before an upload worker starts opening its file."""
    key = os.path.normcase(str(Path(path).resolve()))
    with _lock:
        _cancelled.discard(key)
        _active.add(key)


def make_sdr_copy(path, target_id, name, publish=None, workspace=None):
    """Return (usable path, converted) and leave non-upload originals alone."""
    path = Path(path)
    original = path
    key = os.path.normcase(str(path.resolve()))
    with _lock:
        if _stopping:
            raise ConversionCancelled(f"Converting {name} was stopped")
    info = _probe(path)
    with _lock:
        stopped = _stopping or key in _cancelled
        if stopped:
            _cancelled.discard(key)
    if stopped:
        raise ConversionCancelled(f"Converting {name} was stopped")
    if info is None:
        _publish(publish, target_id, name, 1, status="unavailable",
                 message=f"Recast could not check whether {name} is HDR; it will open as it did before.")
        return path, False
    hdr, transfer, profile, compatible, audio_count, video, fmt = _hdr_details(info)
    if not hdr:
        return path, False
    if profile == 5 and compatible in (None, 0):
        raise MediaError(f"{name} uses Dolby Vision Profile 5, which has no compatible HDR base layer for Recast to read.")
    if "lut3d" not in _available_filters() or not shutil.which("ffmpeg"):
        _publish(publish, target_id, name, 1, status="unavailable",
                 message=f"Recast could not make a normal-colour copy of {name}; it will open as it did before.")
        return path, False
    required = _estimate_bytes(path, video, fmt)
    managed = path.parent.name == path.stem
    staged = None
    if workspace is not None and not managed:
        workspace = Path(workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        required += path.stat().st_size
        free = shutil.disk_usage(workspace).free
        if free < required:
            raise MediaError(f"There is not enough free space to make a normal-colour copy of {name}.")
        folder_id = uuid.uuid4().hex
        staged = workspace / folder_id
        staged.mkdir()
        path = staged / f"{folder_id}{path.suffix.lower()}"
        try:
            shutil.copyfile(original, path)
        except OSError:
            shutil.rmtree(staged, ignore_errors=True)
            raise MediaError(f"There is not enough free space to make a normal-colour copy of {name}.")
        managed = True
        required -= path.stat().st_size
    try:
        free = shutil.disk_usage(path.parent).free
    except OSError:
        free = required
    if free < required:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
        raise MediaError(f"There is not enough free space to make a normal-colour copy of {name}.")

    managed = managed and path.parent.name == path.stem
    final = path.with_suffix(".mp4") if managed else path.with_name(f"{path.stem}.recast-sdr.mp4")
    temporary = final.with_name(f".{final.stem}.{uuid.uuid4().hex}.partial.mp4")
    duration = 0.0
    try:
        duration = float(video.get("duration") or fmt.get("duration") or 0)
    except (TypeError, ValueError):
        pass
    if transfer not in {"arib-std-b67", "smpte2084"}:
        transfer = "arib-std-b67" if compatible == 4 else "smpte2084"
    try:
        lut_path = _lut_file(transfer, path, workspace)
    except OSError as error:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
        raise MediaError(f"The normal-colour copy for {name} could not be prepared.") from error
    _publish(publish, target_id, name, 0, status="running")
    filter_graph = _tone_filter(video.get("color_range", "tv"), lut_path.name)
    try:
        with _lock:
            stopped = _stopping or key in _cancelled
            if stopped:
                _cancelled.discard(key)
        if stopped:
            raise ConversionCancelled(f"Converting {name} was stopped")
        try:
            _run(path, temporary, filter_graph, duration, target_id, name, publish, audio_count, "copy", lut_path.parent,
                 cancel_key=key)
        except (OSError, RuntimeError):
            if not audio_count:
                raise
            temporary.unlink(missing_ok=True)
            _run(path, temporary, filter_graph, duration, target_id, name, publish, audio_count, "aac", lut_path.parent,
                 cancel_key=key)
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError("ffmpeg did not make a video")
        os.replace(temporary, final)
        if managed and path != final:
            path.unlink(missing_ok=True)
        _publish(publish, target_id, name, 1, status="done")
        return final, True
    except ConversionCancelled:
        temporary.unlink(missing_ok=True)
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
        raise
    except Exception as error:
        temporary.unlink(missing_ok=True)
        _publish(publish, target_id, name, 1, status="unavailable",
                 message=f"Recast could not make a normal-colour copy of {name}; it will open as it did before.")
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
            return original, False
        return path, False
