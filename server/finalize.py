"""Stage 4 verification for completed video renders.

This module only uses ffprobe/ffmpeg and the filesystem. A caller must verify a
temporary render before publishing it with :func:`promote`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import time
from pathlib import Path


NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
_SAFE_DEMUXERS = "mov,matroska,avi,gif,webp_pipe,mp3,wav,aac,flac,ogg"
_INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", _SAFE_DEMUXERS]
_UNSET = {"", "unknown", "unspecified", "reserved", "n/a", "na", "none"}
_COLOR_FIELDS = ("color_range", "color_space", "color_transfer", "color_primaries")
_SHORT_COUNT_SECONDS = 120.0


class FinalizeReport(dict):
    """Dictionary report returned by :func:`verify_output`."""


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _fps(value):
    if isinstance(value, (int, float)):
        result = _number(value)
    else:
        try:
            numerator, _, denominator = str(value).partition("/")
            result = float(numerator) / float(denominator or 1)
        except (TypeError, ValueError, ZeroDivisionError):
            result = None
    return result if result and result > 0 else None


def _integer(value):
    try:
        text = str(value).strip()
        return int(text) if text.isdigit() else None
    except (TypeError, ValueError):
        return None


def _color(value):
    text = str(value or "").strip().lower()
    return None if text in _UNSET else text


def _probe(path, count_frames=False, timeout=60):
    entries = (
        "format=duration:stream=codec_type,width,height,duration,nb_frames,nb_read_frames,avg_frame_rate,"
        "r_frame_rate,color_range,color_space,color_transfer,color_primaries:stream_side_data=rotation:stream_tags=rotate"
    )
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS]
    if count_frames:
        args.append("-count_frames")
    args += ["-show_entries", entries, "-of", "json", str(path)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False, **NO_WINDOW)
    if result.returncode:
        detail = (result.stderr or "").strip()
        raise ValueError(detail or f"ffprobe exited with code {result.returncode}")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    def reduce(stream):
        if not stream:
            return None
        reduced = {
            "width": _integer(stream.get("width")),
            "height": _integer(stream.get("height")),
            "duration": _number(stream.get("duration")),
            "fps": _fps(stream.get("avg_frame_rate")) or _fps(stream.get("r_frame_rate")),
            "frames": _integer(stream.get("nb_frames")),
            "read_frames": _integer(stream.get("nb_read_frames")),
        }
        for key in _COLOR_FIELDS:
            reduced[key] = _color(stream.get(key))
        turn = next((side.get("rotation") for side in stream.get("side_data_list") or () if side.get("rotation")),
                    (stream.get("tags") or {}).get("rotate"))
        reduced["turned"] = abs(int(_number(turn) or 0)) % 180 == 90
        average, base = _fps(stream.get("avg_frame_rate")), _fps(stream.get("r_frame_rate"))
        reduced["uneven"] = bool(average and base and abs(average - base) > base * 0.005)
        return reduced

    return {
        "video": reduce(video),
        "audio": reduce(audio),
        "audio_count": sum(stream.get("codec_type") == "audio" for stream in streams),
        "format_duration": _number(fmt.get("duration")),
    }


def _duration(stream, fallback):
    return stream.get("duration") or fallback if stream else fallback


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as media:
        for block in iter(lambda: media.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _tail_decode(path, full=False, timeout=120):
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror", *_INPUT_OPTIONS]
    if not full:
        command += ["-sseof", "-2"]
    command += ["-i", str(path), "-map", "0:v:0", "-an", "-fps_mode", "passthrough", "-f", "null", "-"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False, **NO_WINDOW)
    # the null output complains about uneven frame times, which says nothing about the file
    detail = "\n".join(line for line in (result.stderr or "").splitlines()
                       if "non monotonically increasing dts" not in line).strip()
    if result.returncode or detail:
        return False, detail or f"ffmpeg exited with code {result.returncode}"
    return True, ""


def verify_output(source_path, output_path, start, end, expect_audio, fps, allowed_drop=0, draft=False) -> FinalizeReport:
    """Probe and verify a finished render without raising for an invalid media file.

    ``start`` and ``end`` are source frame indices, with ``end`` exclusive.
    ``expect_audio`` is the keep-audio setting; audio is required only when the
    source itself contains an audio stream. ``allowed_drop`` adjusts the frame
    count expectation for render modes that intentionally leave frames out.
    Drafts use the app's half-size dimensions with a 360-pixel minimum short side.
    """
    began = time.perf_counter()
    errors, warnings = [], []
    checks = {
        "source_probe": False,
        "output_probe": False,
        "video_stream": False,
        "dimensions": False,
        "duration": False,
        "frame_count": False,
        "tail_decode": False,
        "audio_present": False,
        "audio_tracks": False,
        "av_alignment": False,
        "colour_tags": False,
    }
    report = FinalizeReport(
        verified=False, errors=errors, warnings=warnings, checks=checks,
        wall_s=0.0, output_bytes=0, sha256=None,
    )

    def fail(message):
        errors.append(str(message))

    source, output = None, None
    try:
        source_path, output_path = Path(source_path), Path(output_path)
        frame_start, frame_end = int(start), int(end)
        drops = max(0, int(allowed_drop or 0))
    except (TypeError, ValueError, OSError) as exc:
        fail(f"invalid finalize input: {exc}")
        report["wall_s"] = round(time.perf_counter() - began, 3)
        return report
    if output_path.is_file():
        try:
            report["output_bytes"] = output_path.stat().st_size
            report["sha256"] = _sha256(output_path)
        except OSError as exc:
            fail(f"could not read output file: {exc}")
    else:
        fail("output file does not exist")

    try:
        source = _probe(source_path)
        checks["source_probe"] = True
    except Exception as exc:
        warnings.append(f"the source could not be probed, so size and sound are not compared: {exc}")
    try:
        if output_path.is_file():
            output = _probe(output_path)
            checks["output_probe"] = True
    except Exception as exc:
        fail(f"could not probe output: {exc}")

    source_video = (source or {}).get("video")
    output_video = (output or {}).get("video")
    source_audio = (source or {}).get("audio")
    output_audio = (output or {}).get("audio")
    if output_video:
        checks["video_stream"] = True
    else:
        fail("output has no video stream")
    if source is not None and not source_video:
        fail("source has no video stream")

    if output_video:
        reference = source_video or {}
        expected_width, expected_height = reference.get("width"), reference.get("height")
        if reference.get("turned"):     # the result stands upright
            expected_width, expected_height = expected_height, expected_width
        if draft and expected_width and expected_height:
            scale = min(1, max(0.5, 360 / min(expected_width, expected_height)))
            expected_width, expected_height = (
                max(2, 2 * round(side * scale / 2)) for side in (expected_width, expected_height)
            )
        dimensions_match = expected_width is None or expected_height is None or all(
            # an odd side loses a pixel to the encoder
            got is not None and abs(got - wanted) <= 1
            for got, wanted in ((output_video.get("width"), expected_width), (output_video.get("height"), expected_height))
        )
        checks["dimensions"] = dimensions_match
        if not dimensions_match:
            fail(
                "output dimensions do not match the expected render size "
                f"({output_video.get('width')}x{output_video.get('height')} vs "
                f"{expected_width}x{expected_height})"
            )

        rate = _fps(fps) or output_video.get("fps")
        span_frames = max(0, frame_end - frame_start)
        expected_duration = max(0, span_frames - drops) / rate if rate else None
        actual_duration = _duration(output_video, output.get("format_duration"))
        if rate and expected_duration is not None and actual_duration is not None:
            tolerance = max(1.0 / rate, expected_duration * 0.01)
            checks["duration"] = abs(actual_duration - expected_duration) <= tolerance
            if not checks["duration"] and reference.get("uneven"):
                # frames keep the times of the source, which an average rate does not predict
                checks["duration"] = True
                warnings.append(f"uneven frame times: the length, {actual_duration:.3f}s, was not checked")
            elif not checks["duration"]:
                fail(
                    f"output duration {actual_duration:.3f}s is outside the expected "
                    f"{expected_duration:.3f}s span (tolerance {tolerance:.3f}s)"
                )
        else:
            fail("could not determine output duration and expected frame rate")

        # Matroska and WebM commonly omit nb_frames. Count their frames even
        # when the render is long; trusting absent metadata rejects a good file.
        needs_decoded_count = (
            actual_duration is not None
            and (actual_duration <= _SHORT_COUNT_SECONDS or output_video.get("frames") is None)
        )
        if needs_decoded_count:
            try:
                # counting decodes every frame, so a long video needs longer
                counted = _probe(output_path, count_frames=True, timeout=max(60, actual_duration * 4 + 60))
                counted_video = counted.get("video")
                actual_frames = (counted_video or {}).get("read_frames")
                if actual_frames is None:
                    actual_frames = (counted_video or {}).get("frames")
            except Exception as exc:
                actual_frames = None
                fail(f"could not count decoded output frames: {exc}")
        else:
            actual_frames = output_video.get("frames")
        if actual_frames is not None:
            expected_frames = max(0, span_frames - drops)
            # A file's header can overstate its frames by one, but in a clip of a
            # few frames a missing one is a real loss.
            slack = 1 if expected_frames >= 30 else 0
            checks["frame_count"] = abs(actual_frames - expected_frames) <= slack
            if not checks["frame_count"]:
                fail(f"decoded frame count {actual_frames} does not match expected {expected_frames}")
        else:
            fail("could not determine output frame count")

        expected_audio = bool(expect_audio and source_audio)
        checks["audio_present"] = not expected_audio or output_audio is not None
        if not expect_audio:
            expected_audio_tracks = 0
        elif source is not None:
            expected_audio_tracks = source.get("audio_count", int(source_audio is not None))
        else:
            expected_audio_tracks = None
        actual_audio_tracks = (output or {}).get("audio_count", int(output_audio is not None))
        checks["audio_tracks"] = (expected_audio_tracks is None or actual_audio_tracks == expected_audio_tracks)
        if expected_audio and output_audio is None:
            fail("source has audio and keep_audio is enabled, but output has no audio stream")
        elif not checks["audio_tracks"]:
            # Not a failure: when a track cannot be read, only the first one is kept.
            warnings.append(f"the result has {actual_audio_tracks} sound track(s), the source {expected_audio_tracks}")
            checks["audio_tracks"] = True
        if expected_audio and output_audio is not None:
            # WebM and MKV keep one length for the whole file
            audio_duration = _duration(output_audio, output.get("format_duration"))
            if audio_duration is not None and actual_duration is not None:
                checks["av_alignment"] = abs(audio_duration - actual_duration) <= 0.25
                if not checks["av_alignment"]:
                    warnings.append(
                        f"audio/video duration differs by {abs(audio_duration - actual_duration):.3f}s"
                    )
            else:
                checks["av_alignment"] = False
                warnings.append("audio/video duration could not be compared")
        else:
            checks["av_alignment"] = True

        changed = []
        if source_video:  # nothing to compare with otherwise
            for key in _COLOR_FIELDS:
                # an untagged source says nothing, so tagging the result is no change
                # the encoder converts to BT.709 on purpose
                if source_video.get(key) and output_video.get(key) not in (source_video.get(key), "bt709", "tv"):
                    changed.append(key)
        checks["colour_tags"] = not changed
        if changed:
            warnings.append("colour tags differ from source: " + ", ".join(changed))

    if output_video is not None:
        try:
            # For long MP4s, nb_frames can remain plausible when a middle packet
            # is corrupt. Decode the full render before publishing it.
            full_decode = actual_duration is not None and actual_duration > _SHORT_COUNT_SECONDS
            decode_timeout = max(120, actual_duration * 4 + 60) if full_decode else 120
            checks["tail_decode"], detail = _tail_decode(output_path, full=full_decode, timeout=decode_timeout)
            if not checks["tail_decode"]:
                scope = "output video" if full_decode else "final 2 seconds"
                fail(f"{scope} did not decode cleanly" + (f": {detail}" if detail else ""))
        except Exception as exc:
            fail(f"final 2 seconds could not be decoded: {exc}")
    else:
        checks["tail_decode"] = False

    report["verified"] = not errors
    report["wall_s"] = round(time.perf_counter() - began, 3)
    return report


def promote(tmp_path, final_path):
    """Atomically publish a verified temporary file on the same filesystem."""
    os.replace(tmp_path, final_path)
    return Path(final_path)
