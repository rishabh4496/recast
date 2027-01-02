"""Stage 4 verification for completed video renders.

This module only uses ffprobe/ffmpeg and the filesystem. A caller must verify a
temporary render before publishing it with :func:`promote`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
_SAFE_DEMUXERS = "mov,matroska,avi,nut,webm,concat,gif,webp_pipe,mp3,wav,aac,flac,ogg"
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


def _verification_cache_key(source_path, output_path, start, end, expect_audio, fps,
                            allowed_drop, draft, splice_summary):
    """Return a stable key for an unchanged source/output pair, or None if either is unavailable."""
    try:
        source_stat = source_path.stat()
        output_stat = output_path.stat()
    except OSError:
        return None
    context = {
        "version": 1,
        "source_path": str(source_path.resolve()),
        "source_size": source_stat.st_size,
        "source_mtime_ns": source_stat.st_mtime_ns,
        "output_size": output_stat.st_size,
        "output_mtime_ns": output_stat.st_mtime_ns,
        "start": start,
        "end": end,
        "expect_audio": bool(expect_audio),
        "fps": fps,
        "allowed_drop": allowed_drop,
        "draft": bool(draft),
        "splice": splice_summary,
    }
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_verification_cache(output_path, key):
    sidecar = output_path.with_name(output_path.name + ".verified.json")
    try:
        cached = json.loads(sidecar.read_text("utf-8"))
        report = cached.get("report")
        if cached.get("key") == key and isinstance(report, dict) and report.get("verified") is True:
            return FinalizeReport(report)
    except (OSError, TypeError, ValueError):
        pass
    return None


def _write_verification_cache(output_path, key, report):
    sidecar = output_path.with_name(output_path.name + ".verified.json")
    temporary = None
    try:
        handle, temporary_name = tempfile.mkstemp(prefix=f".{sidecar.name}.", suffix=".tmp",
                                                  dir=sidecar.parent)
        temporary = Path(temporary_name)
        with os.fdopen(handle, "w", encoding="utf-8") as cache_file:
            json.dump({"key": key, "report": report}, cache_file, separators=(",", ":"))
            cache_file.flush()
            os.fsync(cache_file.fileno())
        os.replace(temporary, sidecar)
    except (OSError, TypeError, ValueError):
        # The cache is an optimization; a read-only output directory or an
        # uncacheable report must not make an otherwise verified render fail.
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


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


def verify_output(source_path, output_path, start, end, expect_audio, fps, allowed_drop=0, draft=False,
                  splice=None) -> FinalizeReport:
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
        "packet_count": splice is None,
        "packet_pts": splice is None,
        "copy_lossless": splice is None,
        "seams": splice is None,
    }
    if splice is not None:
        try:
            splice_summary = splice.to_json() if hasattr(splice, "to_json") else dict(splice)
        except (TypeError, ValueError):
            splice_summary = {"mode": str(getattr(splice, "mode", "unknown"))}
    else:
        splice_summary = None
    report = FinalizeReport(
        verified=False, errors=errors, warnings=warnings, checks=checks,
        wall_s=0.0, output_bytes=0, sha256=None, splice=splice_summary,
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
    cache_key = _verification_cache_key(
        source_path, output_path, frame_start, frame_end, expect_audio, fps, drops, draft, splice_summary,
    )
    if cache_key is not None:
        cached_report = _read_verification_cache(output_path, cache_key)
        if cached_report is not None:
            cached_report["wall_s"] = round(time.perf_counter() - began, 3)
            return cached_report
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
    output_packet_data = None
    source_packet_data = None
    output_packet_error = None
    source_packet_error = None
    if splice is not None and output_video:
        summary = splice_summary if isinstance(splice_summary, dict) else {}
        copy_ranges = summary.get("copy_ranges") or ()
        copy_hashes_needed = (
            source_video is not None
            and summary.get("mode") == "copy"
            and bool(copy_ranges)
        )
        try:
            output_packet_data = _packet_rows(output_path, with_hash=copy_hashes_needed)
        except Exception as exc:
            output_packet_error = exc
        if source_video is not None:
            try:
                source_packet_data = _packet_rows(source_path, with_hash=copy_hashes_needed)
            except Exception as exc:
                source_packet_error = exc
    if output_video:
        checks["video_stream"] = True
    else:
        fail("output has no video stream")
    if source is not None and not source_video:
        fail("source has no video stream")
    elif splice is not None and source_video is None:
        fail("source could not be probed for splice verification")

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
            splice is None
            and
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
        if splice is not None:
            try:
                actual_frames = (len(output_packet_data[1]) if output_packet_data is not None
                                 else _count_packets(output_path))
                expected_frames = max(0, span_frames - drops)
                checks["packet_count"] = actual_frames == expected_frames
                if not checks["packet_count"]:
                    fail(f"output packet count {actual_frames} does not match expected {expected_frames}")
            except Exception as exc:
                fail(f"could not count output video packets: {exc}")
        if actual_frames is not None:
            expected_frames = max(0, span_frames - drops)
            # A file's header can overstate its frames by one, but in a clip of a
            # few frames a missing one is a real loss.
            slack = 0 if splice is not None else (1 if expected_frames >= 30 else 0)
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
                src_val = source_video.get(key)
                out_val = output_video.get(key)
                if splice is not None and splice_summary and splice_summary.get("mode") == "copy":
                    if out_val != src_val:
                        changed.append(key)
                elif src_val:
                    legacy_allowed = {src_val, "tv"} if key == "color_range" else {src_val, "bt709"}
                    if out_val not in legacy_allowed:
                        changed.append(key)
        checks["colour_tags"] = not changed
        if changed:
            warnings.append("colour tags differ from source: " + ", ".join(changed))

    if output_video is not None and splice is None:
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
    elif output_video is None:
        checks["tail_decode"] = False
    else:
        try:
            ranges = [(int(a), int(b)) for a, b in (splice_summary or {}).get("encode_ranges") or ()]
            if ranges and output_packet_data is None:
                raise ValueError(f"could not scan output packets: {output_packet_error}")
            with ThreadPoolExecutor(4) as pool:
                checks["tail_decode"] = all(list(pool.map(
                    lambda one: _decode_range(output_path, one[0] - frame_start, one[1] - frame_start,
                                              output_packet_data), ranges)))
            if not checks["tail_decode"]:
                fail("one or more encoded splice segments did not decode cleanly")
        except Exception as exc:
            checks["tail_decode"] = False
            fail(f"could not decode encoded splice segments: {exc}")

    if splice is not None and output_video is not None and source_video is not None:
        hashes = _FrameHashes()
        try:
            _prepare_hashes(hashes, source_path, output_path, frame_start, frame_end,
                            splice_summary if isinstance(splice_summary, dict) else {},
                            source_packet_data, output_packet_data)
        except Exception:
            # each check below decodes what it lacks, which is far slower, and reports why it could not
            logging.getLogger(__name__).warning("Could not read the frames to compare in one pass", exc_info=True)
        try:
            if source_packet_data is None:
                raise ValueError(f"could not scan source packets: {source_packet_error}")
            if output_packet_data is None:
                raise ValueError(f"could not scan output packets: {output_packet_error}")
            checks["packet_pts"] = _check_packet_pts(
                source_path, output_path, frame_start, frame_end,
                source_packet_data=source_packet_data, output_packet_data=output_packet_data,
            )
            if not checks["packet_pts"]:
                fail("output packet PTS differ from the source by more than one tick or are not monotonic")
        except Exception as exc:
            fail(f"could not verify output packet PTS: {exc}")
        try:
            if (isinstance(splice_summary, dict) and splice_summary.get("mode") == "copy"
                    and splice_summary.get("copy_ranges")):
                if source_packet_data is None:
                    raise ValueError(f"could not scan source packets: {source_packet_error}")
                if output_packet_data is None:
                    raise ValueError(f"could not scan output packets: {output_packet_error}")
            checks["copy_lossless"] = _check_copy_hashes(
                source_path, output_path, frame_start, splice_summary,
                source_packet_data=source_packet_data, output_packet_data=output_packet_data, hashes=hashes,
            )
            if not checks["copy_lossless"]:
                fail("one or more copied video packets differ from the source")
        except Exception as exc:
            fail(f"could not verify copied video packets: {exc}")
        try:
            checks["seams"] = _check_seams(source_path, output_path, frame_start, frame_end, splice_summary, hashes)
            if not checks["seams"]:
                fail("a copied frame at a splice seam differs from the source")
        except Exception as exc:
            fail(f"could not verify splice seams: {exc}")

    report["verified"] = not errors
    report["wall_s"] = round(time.perf_counter() - began, 3)
    if report["verified"] and cache_key is not None:
        _write_verification_cache(output_path, cache_key, report)
    return report


def _packet_rows(path, with_hash=False):
    packet_fields = "pts,dts,flags" + (",data_hash" if with_hash else "")
    command = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", "-show_packets"]
    if with_hash:
        command += ["-show_data_hash", "SHA256"]
    command += ["-show_entries", f"stream=time_base:packet={packet_fields}", "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False, **NO_WINDOW)
    if result.returncode:
        raise ValueError((result.stderr or "ffprobe packet scan failed").strip())
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise ValueError("ffprobe returned no video stream time base")
    from fractions import Fraction
    base = Fraction(str(streams[0].get("time_base", "0/1")))
    rows = []
    for packet in data.get("packets") or ():
        if "D" in str(packet.get("flags") or ""):
            continue
        try:
            pts = int(packet["pts"])
        except (KeyError, TypeError, ValueError):
            continue
        row = {"pts": pts, "dts": _integer(packet.get("dts")),
               "key": "K" in str(packet.get("flags") or "")}
        if with_hash:
            row["hash"] = packet.get("data_hash")
        rows.append(row)
    return base, rows


def _count_packets(path):
    result = subprocess.run(["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0",
                             "-count_packets", "-show_entries", "stream=nb_read_packets",
                             "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True,
                            timeout=180, check=False, **NO_WINDOW)
    if result.returncode:
        raise ValueError((result.stderr or "ffprobe packet count failed").strip())
    return int(result.stdout.strip().splitlines()[0])


def _check_packet_pts(source, output, start, end, source_packet_data=None, output_packet_data=None):
    source_base, source_rows = source_packet_data or _packet_rows(source)
    output_base, output_rows = output_packet_data or _packet_rows(output)
    source_rows.sort(key=lambda row: row["pts"])
    output_rows.sort(key=lambda row: row["pts"])
    source_rows = source_rows[start:end]
    if len(source_rows) != len(output_rows):
        return False
    if any(right["pts"] <= left["pts"] for left, right in zip(output_rows, output_rows[1:])):
        return False
    if not source_rows:
        return not output_rows
    source_origin, output_origin = source_rows[0]["pts"], output_rows[0]["pts"]
    return max(abs((out["pts"] - output_origin) * output_base -
                   (src["pts"] - source_origin) * source_base) / source_base for src, out in zip(source_rows, output_rows)) <= 1


def _check_copy_hashes(source, output, start, splice, source_packet_data=None, output_packet_data=None,
                       hashes=None):
    if not splice or splice.get("mode") != "copy":
        return True
    _, source_rows = source_packet_data or _packet_rows(source, with_hash=True)
    _, output_rows = output_packet_data or _packet_rows(output, with_hash=True)
    source_rows.sort(key=lambda row: row["pts"])
    output_rows.sort(key=lambda row: row["pts"])
    ranges = splice.get("copy_ranges") or []
    copied_keys = []
    for first, end in ranges:
        for source_index in range(int(first), int(end)):
            source_row = source_rows[source_index]
            output_index = source_index - start
            if not 0 <= output_index < len(output_rows):
                return False
            # Parameter sets are intentionally added to copied random-access packets,
            # so verify copied keyframes via decoded framemd5 below instead of raw packet bytes.
            if source_row["key"]:
                copied_keys.append((source_index, output_index))
                continue
            if source_row.get("hash") != output_rows[output_index].get("hash"):
                return False
    if copied_keys:
        src_indices = [pair[0] for pair in copied_keys]
        out_indices = [pair[1] for pair in copied_keys]
        hashes = hashes or _FrameHashes()
        src_hashes = hashes.get(source, src_indices)
        out_hashes = hashes.get(output, out_indices)
        if any(value is None for value in src_hashes) or any(value is None for value in out_hashes):
            return False
        if src_hashes != out_hashes:
            return False
    return True


# Windows takes 32,767 characters on a command line; leave room for the paths.
_SELECT_LIMIT = 24000


def _any_of(terms):
    """The terms added up as a balanced tree. FFmpeg refuses an expression more
    than about 100 operations deep, which a plain `a+b+c...` soon is."""
    while len(terms) > 1:
        terms = [f"({terms[i]}+{terms[i + 1]})" if i + 1 < len(terms) else terms[i]
                 for i in range(0, len(terms), 2)]
    return terms[0]


def _selections(indices):
    """`select` expressions that together match `indices`, each with its frames."""
    chunk, terms, size = [], [], 0
    runs = []
    for index in indices:
        if runs and index == runs[-1][-1] + 1:
            runs[-1].append(index)
        else:
            runs.append([index])
    for run in runs:
        term = f"eq(n\\,{run[0]})" if len(run) == 1 else f"between(n\\,{run[0]}\\,{run[-1]})"
        if terms and size + len(term) >= _SELECT_LIMIT:
            yield _any_of(terms), chunk
            chunk, terms, size = [], [], 0
        chunk = chunk + run
        terms.append(term)
        size += len(term) + 3     # the sign and the brackets around a pair
    if terms:
        yield _any_of(terms), chunk


def _framemd5(path, indices):
    """{frame number: hash of the decoded picture}. Decoding stops at the last
    frame asked for, and a frame past the end of the file is left out."""
    found = {}
    for selection, frames in _selections(sorted({int(index) for index in indices if index >= 0})):
        command = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", *_INPUT_OPTIONS,
                   "-i", str(path), "-map", "0:v:0", "-an", "-vf", f"select='{selection}'",
                   "-vsync", "0", "-frames:v", str(len(frames)), "-f", "framemd5", "-"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=max(180, frames[-1] // 6),
                                check=False, **NO_WINDOW)
        if result.returncode:
            raise ValueError((result.stderr or "framemd5 decode failed").strip())
        hashes = [line.rsplit(",", 1)[-1].strip() for line in result.stdout.splitlines()
                  if line and not line.startswith("#")]
        found.update(zip(frames, hashes))
    return found


class _FrameHashes:
    """The frame hashes already decoded, so one pass per file serves every check."""

    def __init__(self):
        self.seen = {}
        self.lock = threading.Lock()

    def load(self, path, indices):
        key = str(path)
        with self.lock:
            known = self.seen.setdefault(key, {})
            wanted = [index for index in indices if index not in known]
        if wanted:
            found = _framemd5(path, wanted)
            with self.lock:
                self.seen.setdefault(key, {}).update((index, found.get(index)) for index in wanted)

    def get(self, path, indices):
        indices = list(indices)
        self.load(path, indices)
        with self.lock:
            known = self.seen[str(path)]
            return [known.get(index) for index in indices]


def _seam_windows(start, end, splice):
    for seam in splice.get("seams") or ():
        yield max(start, int(seam) - 2), min(end, int(seam) + 2)


def _copied_keys(splice, start, source_rows, output_count):
    """(source, output) numbers of the copied keyframes. Rows are in display order."""
    pairs = []
    for first, end in splice.get("copy_ranges") or ():
        for index in range(int(first), int(end)):
            if index < len(source_rows) and 0 <= index - start < output_count and source_rows[index]["key"]:
                pairs.append((index, index - start))
    return pairs


def _prepare_hashes(hashes, source, output, start, end, splice, source_packet_data, output_packet_data):
    """Decode, at the same time, each file's frames for the copy and seam checks."""
    source_frames, output_frames = [], []
    for first, last in _seam_windows(start, end, splice):
        source_frames.extend(range(first, last))
        output_frames.extend(range(first - start, last - start))
    if splice.get("mode") == "copy" and source_packet_data and output_packet_data:
        source_rows = sorted(source_packet_data[1], key=lambda row: row["pts"])
        for source_index, output_index in _copied_keys(splice, start, source_rows, len(output_packet_data[1])):
            source_frames.append(source_index)
            output_frames.append(output_index)
    with ThreadPoolExecutor(2) as pool:
        for job in [pool.submit(hashes.load, source, source_frames),
                    pool.submit(hashes.load, output, output_frames)]:
            job.result()


def _check_seams(source, output, start, end, splice, hashes=None):
    if not splice:
        return True
    hashes = hashes or _FrameHashes()
    copy_ranges = [(int(a), int(b)) for a, b in splice.get("copy_ranges") or ()]
    encoded_hashes = {int(key): value for key, value in (splice.get("encoded_seam_hashes") or {}).items()}
    for first, last in _seam_windows(start, end, splice):
        source_hashes = hashes.get(source, range(first, last))
        output_hashes = hashes.get(output, range(first - start, last - start))
        expected_len = last - first
        if len(source_hashes) != expected_len or len(output_hashes) != expected_len:
            return False
        for source_index in range(first, last):
            offset = source_index - first
            if output_hashes[offset] is None:
                return False
            if any(copy_first <= source_index < copy_end for copy_first, copy_end in copy_ranges):
                if source_hashes[offset] is None or source_hashes[offset] != output_hashes[offset]:
                    return False
            else:
                expected = encoded_hashes.get(source_index - start)
                if expected is not None and expected != output_hashes[offset]:
                    return False
    return True


def _decode_range(path, first, end, packet_data=None):
    """Decode only a planned encode segment, seeking to its first packet."""
    if end <= first:
        return True
    base, rows = packet_data or _packet_rows(path)
    rows = sorted(rows, key=lambda row: row["pts"])
    if first < 0 or end > len(rows):
        return False
    start_time = rows[first]["pts"] * float(base)
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror", *_INPUT_OPTIONS,
               "-ss", f"{start_time:.9f}", "-i", str(path), "-map", "0:v:0", "-an",
               "-frames:v", str(end - first), "-fps_mode", "passthrough", "-f", "null", "-"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180,
                            check=False, **NO_WINDOW)
    return result.returncode == 0


def promote(tmp_path, final_path):
    """Atomically publish a verified temporary file on the same filesystem."""
    os.replace(tmp_path, final_path)
    return Path(final_path)
