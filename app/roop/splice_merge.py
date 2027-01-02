"""Stage 4 Smart-Splice encoder matching and lossless/transcode merger (Day-0 frozen interface, implemented in WS-C)."""
from __future__ import annotations

from dataclasses import dataclass, field
from dataclasses import replace
import json
import os
from pathlib import Path
from bisect import bisect_right
import shutil
import subprocess
import tempfile
from typing import Any

import numpy as np

from .frame_times import key_index
from .ffmpeg_writer import quality_args, usable
from .util_ffmpeg import restore_audio, restore_subtitles

NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,avi,nut,webm"]


@dataclass(frozen=True)
class EncoderSettings:
    codec: str
    codec_family: str
    pix_fmt: str
    width: int
    height: int
    color_range: str | None = None
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    sample_entry_tag: str | None = None
    in_band_ps: bool = True
    closed_gop: bool = True
    extra_args: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {
            "codec": self.codec,
            "codec_family": self.codec_family,
            "pix_fmt": self.pix_fmt,
            "width": self.width,
            "height": self.height,
            "color_range": self.color_range,
            "color_space": self.color_space,
            "color_transfer": self.color_transfer,
            "color_primaries": self.color_primaries,
            "sample_entry_tag": self.sample_entry_tag,
            "in_band_ps": self.in_band_ps,
            "closed_gop": self.closed_gop,
            "extra_args": list(self.extra_args),
        }

    @classmethod
    def from_json(cls, data: dict) -> "EncoderSettings":
        return cls(
            codec=data["codec"],
            codec_family=data["codec_family"],
            pix_fmt=data["pix_fmt"],
            width=int(data["width"]),
            height=int(data["height"]),
            color_range=data.get("color_range"),
            color_space=data.get("color_space"),
            color_transfer=data.get("color_transfer"),
            color_primaries=data.get("color_primaries"),
            sample_entry_tag=data.get("sample_entry_tag"),
            in_band_ps=bool(data.get("in_band_ps", True)),
            closed_gop=bool(data.get("closed_gop", True)),
            extra_args=tuple(data.get("extra_args") or ()),
        )


@dataclass
class SpliceReport:
    mode: str
    reason: str
    copied_frames: int = 0
    encoded_frames: int = 0
    ai_frames: int = 0
    seams: list[int] = field(default_factory=list)
    sample_entry: str | None = None
    fallbacks: list[str] = field(default_factory=list)
    copy_ranges: list[tuple[int, int]] = field(default_factory=list)
    encode_ranges: list[tuple[int, int]] = field(default_factory=list)
    encoded_seam_hashes: dict[int, str] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "reason": self.reason,
            "copied_frames": int(self.copied_frames),
            "encoded_frames": int(self.encoded_frames),
            "ai_frames": int(self.ai_frames),
            "seams": [int(s) for s in self.seams],
            "sample_entry": self.sample_entry,
            "fallbacks": list(self.fallbacks),
            "copy_ranges": [[int(a), int(b)] for a, b in self.copy_ranges],
            "encode_ranges": [[int(a), int(b)] for a, b in self.encode_ranges],
            "encoded_seam_hashes": {str(k): v for k, v in self.encoded_seam_hashes.items()},
        }


def encoder_settings(source_path, output_path, preferred_codec: str, *,
                     quality: int = 18, draft: bool = False,
                     apple_safe: bool = False) -> EncoderSettings:
    """Compute source-matched encoder settings for Smart-Splice encode segments."""
    probe = _probe(source_path)
    stream = probe["video"]
    family = stream.get("codec_name")
    suffix = Path(output_path).suffix.lower()
    if suffix == ".webm":
        family = "vp9"
    elif family not in {"h264", "hevc"}:
        family = "h264"
    backend_nvenc = "_nvenc" in str(preferred_codec)
    codec = ("hevc_nvenc" if backend_nvenc else "libx265") if family == "hevc" else (
        "h264_nvenc" if backend_nvenc else "libx264")
    if family == "vp9":
        codec = "libvpx-vp9"
    size = (int(stream.get("width") or 2), int(stream.get("height") or 2))
    rotation = next((side.get("rotation") for side in stream.get("side_data_list") or ()
                     if side.get("rotation") is not None), (stream.get("tags") or {}).get("rotate", 0))
    try:
        if int(round(float(rotation or 0))) % 180 == 90:
            size = (size[1], size[0])
    except (TypeError, ValueError):
        pass
    if draft:
        scale = min(1, max(0.5, 360 / min(size)))
        size = tuple(max(2, 2 * round(side * scale / 2)) for side in size)
    codec = usable(codec, size)
    pix_fmt = stream.get("pix_fmt") or "yuv420p"
    if pix_fmt not in {"yuv420p", "yuvj420p", "yuv420p10le", "yuv422p", "yuv444p"}:
        pix_fmt = "yuv420p"
    tag = None
    in_band_ps = True
    if suffix in {".mp4", ".mov", ".m4v"}:
        if family == "h264" and apple_safe:
            tag, in_band_ps = "avc1", False
        elif family == "h264":
            tag, in_band_ps = "avc3", True
        elif family == "hevc":
            tag, in_band_ps = "hvc1", False
    return EncoderSettings(
        codec=codec, codec_family=family, pix_fmt=pix_fmt,
        width=size[0], height=size[1],
        color_range=stream.get("color_range"), color_space=stream.get("color_space"),
        color_transfer=stream.get("color_transfer"), color_primaries=stream.get("color_primaries"),
        sample_entry_tag=tag, in_band_ps=in_band_ps, closed_gop=True,
        extra_args=(),
    )


def merge(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
          kx, encoder: EncoderSettings, *, keep_audio: bool = True,
          quality: int = 18, work_dir: Path | None = None,
          _allow_partial: bool = False, on_progress=None) -> tuple[SpliceReport, list[tuple[float, float]]]:
    """Merge untouched source segments with encoded swap segments into *output_path*."""
    source_path, output_path = Path(source_path), Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if kx is None:
        kx = key_index(source_path)
    if kx is None:
        raise RuntimeError("source packet timing is unavailable")
    report = SpliceReport(plan.mode, plan.reason, plan.copied_frames, plan.encoded_frames, plan.ai_frames,
                          seams=[left.end for left, one in zip(plan.segments, plan.segments[1:])
                                 if left.kind != one.kind], sample_entry=encoder.sample_entry_tag,
                          copy_ranges=[(s.first, s.end) for s in plan.copy_segments()],
                          encode_ranges=[(s.first, s.end) for s in plan.encode_segments()])
    suffix = output_path.suffix.lower()
    if encoder.codec_family == "h264" and suffix in {".mp4", ".mov", ".m4v"} and plan.mode == "copy":
        matches = _parameter_sets_match(source_path, plan, segment_parts)
        if matches is True and not encoder.in_band_ps:
            active_tag, in_band = "avc1", False
        else:
            active_tag, in_band = "avc3", True
        encoder = replace(encoder, sample_entry_tag=active_tag, in_band_ps=in_band)
        report.sample_entry = active_tag
    parent = Path(work_dir) if work_dir is not None else output_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    legacy_done = False
    with tempfile.TemporaryDirectory(prefix="splice-", dir=parent) as temporary:
        folder = Path(temporary)
        seam_info = {}
        try:
            silent = _assemble(source_path, plan, segment_parts, folder / ("silent" + output_path.suffix),
                               kx, encoder, quality, transcode=False, allow_partial=_allow_partial,
                               seam_info=seam_info, on_progress=on_progress)
            report.mode = "copy" if plan.mode == "copy" else plan.mode
        except Exception as exc:
            report.fallbacks.append(f"copy -> transcode: {exc}")
            seam_info.clear()
            try:
                silent = _assemble(source_path, plan, segment_parts, folder / ("transcoded" + output_path.suffix),
                                   kx, encoder, quality, transcode=True, allow_partial=_allow_partial,
                                   seam_info=seam_info, on_progress=on_progress)
                report.mode = "transcode"
                report.copied_frames = 0
                report.encoded_frames = plan.total
                report.copy_ranges = []
                report.encode_ranges = [(plan.frame_start, plan.frame_end)] if plan.total else []
                report.seams = []
            except Exception as transcode_exc:
                report.fallbacks.append(f"transcode -> legacy: {transcode_exc}")
                try:
                    from server.splice import _legacy_splice_result
                    replacements = []
                    for segment in plan.encode_segments():
                        if not segment.ai:
                            continue
                        value = segment_parts.get(segment.first)
                        if value is None:
                            if _allow_partial:      # a partial save keeps the original there
                                continue
                            raise RuntimeError(f"legacy fallback has no AI part for {segment.first}:{segment.end}")
                        count = segment.length
                        if isinstance(value, tuple):
                            value, count = value
                            count = min(segment.length, int(count))
                        if isinstance(value, (list, tuple)):
                            value = _part_input(value, folder, segment.first)
                        replacements.append((segment.first, segment.first + count, Path(value)))
                    _legacy_splice_result(source_path, replacements, output_path,
                                          codec=encoder.codec, quality=quality,
                                          frame_start=plan.frame_start, frame_end=plan.frame_end,
                                          keep_audio=keep_audio)
                    legacy_done = True
                    report.mode = "legacy"
                    report.copied_frames = 0
                    report.encoded_frames = plan.total
                    report.copy_ranges = []
                    report.encode_ranges = [(plan.frame_start, plan.frame_end)] if plan.total else []
                    report.seams = []
                    report.encoded_seam_hashes.clear()
                    silent = output_path
                except Exception as legacy_exc:
                    raise RuntimeError(f"Smart-Splice merge failed after copy, transcode, and legacy: {legacy_exc}") from legacy_exc
        report.encoded_seam_hashes = {} if legacy_done else seam_info
        if legacy_done:
            pass
        elif keep_audio:
            if on_progress is not None:
                on_progress(len(plan.segments), len(plan.segments), "Muxing audio and final video")
            spans = [_source_span(kx, plan.frame_start, plan.frame_end)] if plan.total else []
            if spans and restore_audio(str(silent), str(source_path), spans, str(output_path)):
                pass
            else:
                shutil.copy2(silent, output_path)
        else:
            if on_progress is not None:
                on_progress(len(plan.segments), len(plan.segments), "Muxing final video")
            shutil.copy2(silent, output_path)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not produce the merged video")
    spans = [_source_span(kx, plan.frame_start, plan.frame_end)] if plan.total else []
    if spans:
        restore_subtitles(str(source_path), spans, str(output_path))
    report_path = output_path.with_name(output_path.name + ".splice.json")
    temporary_report = report_path.with_suffix(report_path.suffix + ".new")
    temporary_report.write_text(json.dumps(report.to_json(), separators=(",", ":")), "utf-8")
    os.replace(temporary_report, report_path)
    return report, spans


def merge_prefix(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
                 kx, encoder: EncoderSettings, *, work_dir: Path | None = None) -> Path | None:
    """Build a playable preview video up to the first incomplete segment point."""
    completed = []
    for segment in plan.segments:
        if segment.kind == "copy":
            completed.append(segment)
            continue
        if segment.first not in segment_parts:
            break
        completed.append(segment)
    if not completed:
        return None
    last = completed[-1].end
    from .splice_plan import Plan
    prefix = Plan(plan.frame_start, last, plan.mode, plan.reason, tuple(completed))
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    parent = Path(work_dir) if work_dir is not None else output_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="splice-preview-", dir=parent) as temporary:
        silent = _assemble(Path(source_path), prefix, segment_parts, Path(temporary) / ("preview" + output_path.suffix),
                           kx or key_index(source_path), encoder, 18, transcode=False)
        shutil.copy2(silent, output_path)
    return output_path


def merge_partial(source_path, plan, segment_parts: dict[int, Path | list[Path]], output_path,
                  kx, encoder: EncoderSettings, *, keep_audio: bool = True,
                  quality: int = 18, work_dir: Path | None = None) -> SpliceReport:
    """Save a partial render by bridging unfinished encode tails with original frames."""
    report, _ = merge(source_path, plan, segment_parts, output_path, kx, encoder,
                      keep_audio=keep_audio, quality=quality, work_dir=work_dir, _allow_partial=True)
    return report


def _probe(path):
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-show_streams", "-show_format", "-of", "json", str(path)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False, **NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or "ffprobe failed").strip())
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    video = next((one for one in streams if one.get("codec_type") == "video"), None)
    if not video:
        raise RuntimeError(f"{Path(path).name} has no video stream")
    return {"video": video, "streams": streams, "format": data.get("format") or {}}


def _color_args(stream):
    values = []
    for option, field in (("-color_range", "color_range"), ("-colorspace", "color_space"),
                          ("-color_trc", "color_transfer"), ("-color_primaries", "color_primaries")):
        value = stream.get(field)
        if value and value not in {"unknown", "unspecified", "reserved", "gbr"}:
            values.extend((option, str(value)))
    return values


def _source_span(kx, first, end):
    if first >= end or not kx.count:
        return 0.0, 0.0
    base = float(kx.time_base)
    start_pts = int(kx.pts[first])
    if end < kx.count:
        end_pts = int(kx.pts[end])
    elif getattr(kx, "last_duration", None):
        end_pts = int(kx.pts[-1]) + int(kx.last_duration)
    elif kx.count > 1:
        end_pts = int(kx.pts[-1]) + max(1, int(kx.pts[-1]) - int(kx.pts[-2]))
    else:
        end_pts = start_pts + 1
    origin = int(kx.pts[0])
    return max(0.0, (start_pts - origin) * base), max(0.0, (end_pts - origin) * base)


def _packet_count(path):
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", "-count_packets",
            "-show_entries", "stream=nb_read_packets", "-of", "default=nw=1:nk=1", str(path)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False, **NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or "could not count packets").strip())
    try:
        return int(result.stdout.strip().splitlines()[0])
    except (IndexError, ValueError):
        raise RuntimeError("ffprobe did not return a video packet count")


def _concat_listing(paths, durations, listing, folder):
    root = Path(folder).resolve()
    rows = []
    for path, duration in zip(paths, durations):
        path = Path(path).resolve()
        if path != root and root not in path.parents:
            raise RuntimeError("concat piece is outside the job folder")
        escaped = _concat_quote(path)
        rows.append(f"file '{escaped}'\nduration {max(0.000001, duration):.9f}\n")
    listing.write_text("".join(rows), "utf-8")


def _concat_quote(path):
    return str(path).replace("'", "'\\''")


def _segment_duration(kx, first, end):
    return _source_span(kx, first, end)[1] - _source_span(kx, first, end)[0]


def _segment_filter(encoder):
    family = encoder.codec_family
    if family == "h264":
        return "h264_mp4toannexb,dump_extra=freq=keyframe" if encoder.in_band_ps else "h264_mp4toannexb"
    if family == "hevc":
        return "hevc_mp4toannexb,dump_extra=freq=keyframe" if encoder.in_band_ps else "hevc_mp4toannexb"
    return None


def _make_encode_piece(source, segment, source_part, destination, kx, encoder, quality, native=False,
                       source_timing=None):
    if native:
        if source_part is None:
            start, _ = _source_span(kx, segment.first, segment.end)
            input_args = ["-ss", f"{start:.9f}", "-i", str(source)]
        else:
            input_args = ["-i", str(source_part)]
        pts_expression = _compact_expr([int(kx.pts[number]) for number in range(segment.first, segment.end)])
        filters = [f"settb=expr={kx.time_base.numerator}/{kx.time_base.denominator}", f"setpts={pts_expression}"]
        matrix = {"smpte170m": "bt601", "bt470bg": "bt601"}.get(encoder.color_space, encoder.color_space)
        color_range = {"pc": "full", "tv": "limited"}.get(encoder.color_range, encoder.color_range)
        scale = f"scale={encoder.width}:{encoder.height}"
        scale_opts = []
        if matrix and matrix not in {"unknown", "unspecified"}:
            scale_opts.append(f"out_color_matrix={matrix}")
        if color_range and color_range not in {"unknown", "unspecified"}:
            scale_opts.append(f"out_range={color_range}")
        if scale_opts:
            scale += ":" + ":".join(scale_opts)
        filters.insert(0, scale)
        setparams = []
        if color_range and color_range not in {"unknown", "unspecified"}:
            setparams.append(f"range={color_range}")
        for key, value in (("color_primaries", encoder.color_primaries),
                           ("color_trc", encoder.color_transfer), ("colorspace", encoder.color_space)):
            if value and value not in {"unknown", "unspecified", "reserved", "gbr"}:
                setparams.append(f"{key}={value}")
        if setparams:
            filters.insert(1, "setparams=" + ":".join(setparams))
        filter_script = Path(destination).with_suffix(".vf.txt")
        filter_script.write_text(",".join(filters), "utf-8")
        args = [*input_args, "-map", "0:v:0", "-frames:v", str(segment.length), "-an",
                "-filter_script:v", str(filter_script), "-fps_mode", "passthrough",
                "-enc_time_base", f"{kx.time_base.numerator}/{kx.time_base.denominator}",
                "-c:v", encoder.codec, *quality_args(encoder.codec, quality, (encoder.width, encoder.height)),
                "-pix_fmt", encoder.pix_fmt, "-bf", "0", "-flags", "+cgop", "-g", "300", "-keyint_min", "1", "-sc_threshold", "0"]
        args += _color_args({"color_range": encoder.color_range, "color_space": encoder.color_space,
                             "color_transfer": encoder.color_transfer, "color_primaries": encoder.color_primaries})
        if encoder.codec_family == "hevc" and not encoder.codec.endswith("_nvenc"):
            repeat = 1 if encoder.in_band_ps else 0
            args += ["-x265-params", f"open-gop=0:repeat-headers={repeat}"]
        elif encoder.codec_family == "h264" and not encoder.codec.endswith("_nvenc"):
            repeat = 1 if encoder.in_band_ps else 0
            args += ["-x264-params", f"open-gop=0:repeat-headers={repeat}"]
        elif encoder.codec.endswith("_nvenc"):
            args += ["-forced-idr", "1"]
        args += ["-force_key_frames", "expr:eq(n,0)", "-f", "nut", str(destination)]
    else:
        setts = _retime_filter(source_part, segment, source, kx, source_timing=source_timing)
        if setts and len(setts) > 16000:
            _retime_chunked(source, segment, source_part, destination, kx, encoder, source_timing)
            return
        args = ["-copyts", "-i", str(source_part), "-map", "0:v:0", "-an", "-c:v", "copy"]
        bsf = _segment_filter(encoder)
        if setts:
            bsf = setts + ("," + bsf if bsf else "")
        if bsf:
            args += ["-bsf:v", bsf]
        args += ["-f", "nut", str(destination)]
    _ffmpeg(args, copy=not native)


def _retime_chunked(source, segment, source_part, destination, kx, encoder, source_timing=None):
    """Retime a long non-linear VFR encoded part in <=200-frame closed-GOP chunks to stay below Windows CLI limits."""
    part_kx = key_index(source_part)
    if part_kx is None or part_kx.count != segment.length:
        raise RuntimeError("chunked VFR retime requires a matching encoded part index")
    safe = [int(k) for k in part_kx.safe if 0 < int(k) < segment.length]
    cuts, last = [], 0
    for k in safe:
        if k - last >= 180:
            cuts.append(k)
            last = k
    if not cuts:
        raise RuntimeError("encoded VFR segment has no interior safe keyframes for chunked retiming")
    folder = Path(destination).parent / (Path(destination).stem + "-vfr")
    folder.mkdir(parents=True, exist_ok=True)
    pattern = folder / "chunk-%05d.nut"
    _ffmpeg(["-i", str(source_part), "-map", "0:v:0", "-an", "-c:v", "copy",
             "-f", "segment", "-segment_format", "nut", "-segment_frames", ",".join(map(str, cuts)),
             "-reset_timestamps", "0", str(pattern)], copy=True)
    edges = [0, *cuts, segment.length]
    timed_pieces, durations = [], []
    bsf_tail = _segment_filter(encoder)
    for idx, (a, b) in enumerate(zip(edges, edges[1:])):
        chunk = folder / f"chunk-{idx:05d}.nut"
        sub_seg = type(segment)("encode", segment.first + a, segment.first + b, ())
        sub_setts = _retime_filter(chunk, sub_seg, source, kx, source_timing=source_timing)
        out_chunk = folder / f"timed-{idx:05d}.nut"
        bsf = (sub_setts + ("," + bsf_tail if bsf_tail else "")) if sub_setts else bsf_tail
        cmd = ["-copyts", "-i", str(chunk), "-map", "0:v:0", "-an", "-c:v", "copy"]
        if bsf:
            cmd += ["-bsf:v", bsf]
        cmd += ["-f", "nut", str(out_chunk)]
        _ffmpeg(cmd, copy=True)
        timed_pieces.append(out_chunk)
        durations.append(_segment_duration(kx, sub_seg.first, sub_seg.end))
    listing = folder / "concat.txt"
    _concat_listing(timed_pieces, durations, listing, folder)
    _ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,nut,mov,matroska",
             "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(destination)], copy=True)


def _assemble(source_path, plan, segment_parts, silent_path, kx, encoder, quality, transcode=False,
              allow_partial=False, seam_info=None, on_progress=None):
    if kx is None:
        raise RuntimeError("source packet timing is unavailable")
    folder = Path(silent_path).parent
    folder.mkdir(parents=True, exist_ok=True)
    pieces, durations = [], []
    source = Path(source_path)
    stream = _probe(source)["video"]
    family = stream.get("codec_name")
    if (not transcode and encoder.codec_family == "hevc" and
            Path(silent_path).suffix.lower() in {".mp4", ".mov", ".m4v"} and
            _parameter_sets_match(source, plan, segment_parts) is False):
        raise RuntimeError("HEVC parameter sets differ between copied and encoded segments")
    extracted = {}
    if not transcode and plan.copy_segments():
        extracted = _extract_copy_segments(source, plan, folder, family, kx.count)
    source_timing = None
    if not transcode and any(segment.kind == "encode" and segment.first in segment_parts
                             for segment in plan.segments):
        source_timing = _packet_timing(source)
    total_segments = len(plan.segments)
    for number, segment in enumerate(plan.segments):
        piece = folder / f"piece-{number:05d}.nut"
        if segment.kind == "copy" and not transcode:
            piece = extracted.get((segment.first, segment.end))
            if piece is None:
                raise RuntimeError(f"single-pass copy extraction missed {segment.first}:{segment.end}")
            found = _packet_count(piece)
            if found != segment.length:
                raise RuntimeError(f"copy piece {segment.first}:{segment.end} has {found} packets, expected {segment.length}")
        elif segment.kind == "encode" and segment.first in segment_parts and transcode:
            part_value = segment_parts[segment.first]
            explicit_count = None
            if isinstance(part_value, tuple):
                part_value, explicit_count = part_value
            if isinstance(part_value, (list, tuple)):
                part_value = _part_input(part_value, folder, number)
            part_value = Path(part_value)
            found_before = min(_packet_count(part_value), explicit_count) if explicit_count is not None else _packet_count(part_value)
            if found_before < segment.length and allow_partial and found_before > 0:
                head_segment = type(segment)("encode", segment.first, segment.first + found_before,
                                              tuple((a, min(b, segment.first + found_before))
                                                    for a, b in segment.ai if a < segment.first + found_before))
                head = folder / f"piece-{number:05d}-uniform-head.nut"
                _make_encode_piece(source, head_segment, part_value, head, kx, encoder, quality, native=True,
                                   source_timing=source_timing)
                tail_segment = type(segment)("encode", segment.first + found_before, segment.end,
                                              tuple((max(a, segment.first + found_before), b)
                                                    for a, b in segment.ai if b > segment.first + found_before))
                tail = folder / f"piece-{number:05d}-uniform-tail.nut"
                _make_encode_piece(source, tail_segment, None, tail, kx, encoder, quality, native=True,
                                   source_timing=source_timing)
                combined = folder / f"piece-{number:05d}-uniform.nut"
                listing = folder / f"piece-{number:05d}-uniform.txt"
                _concat_listing([head, tail], [_segment_duration(kx, head_segment.first, head_segment.end),
                                               _segment_duration(kx, tail_segment.first, tail_segment.end)],
                                listing, folder)
                _ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,nut,mov,matroska",
                         "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(combined)], copy=True)
                piece = combined
            else:
                _make_encode_piece(source, segment, part_value, piece, kx, encoder, quality, native=True,
                                   source_timing=source_timing)
            found = _packet_count(piece)
            if found != segment.length:
                raise RuntimeError(f"uniform encode piece {segment.first}:{segment.end} has {found} packets, expected {segment.length}")
        elif segment.kind == "encode" and segment.first in segment_parts:
            part_value = segment_parts[segment.first]
            explicit_count = None
            if isinstance(part_value, tuple) and len(part_value) == 2 and isinstance(part_value[1], int):
                part_value, explicit_count = part_value
            part_path = _part_input(part_value, folder, number)
            _make_encode_piece(source, segment, part_path, piece, kx, encoder, quality,
                               source_timing=source_timing)
            found = _packet_count(piece)
            if explicit_count is not None:
                found = min(found, explicit_count)
            if found < segment.length and allow_partial and found > 0:
                head = piece
                tail_segment = type(segment)("encode", segment.first + found, segment.end,
                                             tuple((max(a, segment.first + found), b) for a, b in segment.ai
                                                   if b > segment.first + found))
                tail = folder / f"piece-{number:05d}-tail.nut"
                _make_encode_piece(source, tail_segment, None, tail, kx, encoder, quality, native=True,
                                   source_timing=source_timing)
                combined = folder / f"piece-{number:05d}-combined.nut"
                listing = folder / f"piece-{number:05d}-concat.txt"
                _concat_listing([head, tail], [_segment_duration(kx, segment.first, segment.first + found),
                                               _segment_duration(kx, segment.first + found, segment.end)],
                                listing, folder)
                _ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,nut,mov,matroska",
                         "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(combined)], copy=True)
                piece = combined
                found = _packet_count(piece)
            if found != segment.length:
                raise RuntimeError(f"encoded piece {segment.first}:{segment.end} has {found} packets, expected {segment.length}")
        else:
            if segment.kind == "encode" and segment.ai and not allow_partial:
                raise RuntimeError(f"missing encoded part for frames {segment.first}:{segment.end}")
            _make_encode_piece(source, segment, None, piece, kx, encoder, quality, native=True,
                               source_timing=source_timing)
            found = _packet_count(piece)
            if found != segment.length:
                raise RuntimeError(f"transcoded piece {segment.first}:{segment.end} has {found} packets, expected {segment.length}")
        if segment.kind == "encode" and seam_info is not None:
            boundaries = [left.end for left, right in zip(plan.segments, plan.segments[1:])
                          if left.kind != right.kind]
            frame_numbers = sorted({frame for boundary in boundaries
                                    for frame in range(max(segment.first, boundary - 2),
                                                       min(segment.end, boundary + 2))})
            if frame_numbers:
                digests = _framemd5_piece(piece, [frame - segment.first for frame in frame_numbers])
                for frame, digest in zip(frame_numbers, digests):
                    seam_info[frame - plan.frame_start] = digest
        pieces.append(piece)
        durations.append(_segment_duration(kx, segment.first, segment.end))
        if on_progress is not None:
            on_progress(number + 1, total_segments,
                        f"Assembling segment {number + 1} / {total_segments}")
    if not pieces:
        raise RuntimeError("the plan contains no frames")
    if on_progress is not None:
        on_progress(total_segments, total_segments, "Muxing assembled segments")
    listing = folder / "concat.txt"
    _concat_listing(pieces, durations, listing, folder)
    args = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,nut,mov,matroska",
            "-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v:0", "-an", "-c:v", "copy"]
    if Path(silent_path).suffix.lower() in {".mp4", ".mov", ".m4v"}:
        args += ["-video_track_timescale", str(kx.time_base.denominator)]
        if encoder.sample_entry_tag:
            args += ["-tag:v", encoder.sample_entry_tag]
    args += [str(silent_path)]
    _ffmpeg(args, copy=True)
    made = _packet_count(silent_path)
    if made != plan.total:
        raise RuntimeError(f"merged output has {made} packets, expected {plan.total}")
    return Path(silent_path)


def _any_of(terms):
    """Balanced sum so FFmpeg does not hit its expression recursion limit."""
    while len(terms) > 1:
        terms = [f"({terms[i]}+{terms[i + 1]})" if i + 1 < len(terms) else terms[i]
                 for i in range(0, len(terms), 2)]
    return terms[0]


def _framemd5_piece(path, frames):
    """Hashes of the decoded `frames` (numbers in rising order), from one pass."""
    if not frames:
        return []
    expression = _any_of([f"eq(n\\,{int(frame)})" for frame in frames])
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", *_INPUT_OPTIONS,
               "-i", str(path), "-map", "0:v:0", "-an", "-vf", f"select='{expression}'",
               "-vsync", "0", "-frames:v", str(len(frames)), "-f", "framemd5", "-"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=max(120, int(frames[-1]) // 6),
                            check=False, **NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or "could not calculate encoded seam hash").strip())
    return [line.rsplit(",", 1)[-1].strip() for line in result.stdout.splitlines()
            if line and not line.startswith("#")]


def _extract_copy_segments(source, plan, folder, family, count):
    if family not in {"h264", "hevc"}:
        raise RuntimeError(f"cannot stream-copy {family or 'unknown'} video")
    copies = plan.copy_segments()
    boundaries = sorted({point for segment in copies for point in (segment.first, segment.end)
                         if 0 < point < count})
    bsf = "h264_mp4toannexb" if family == "h264" else "hevc_mp4toannexb"
    pattern = folder / "copy-piece-%05d.nut"
    args = ["-i", str(source), "-map", "0:v:0", "-an", "-c:v", "copy", "-bsf:v", bsf,
            "-f", "segment", "-segment_format", "nut"]
    if boundaries:
        args += ["-segment_frames", ",".join(map(str, boundaries))]
    args += ["-reset_timestamps", "0", str(pattern)]
    _ffmpeg(args, copy=True)
    result = {}
    for segment in copies:
        piece_number = bisect_right(boundaries, segment.first)
        piece = folder / f"copy-piece-{piece_number:05d}.nut"
        if not piece.is_file():
            raise RuntimeError(f"single-pass extraction did not write piece {piece_number}")
        count_found = _packet_count(piece)
        if count_found != segment.length:
            raise RuntimeError(f"copy piece {segment.first}:{segment.end} has {count_found} packets, expected {segment.length}")
        result[(segment.first, segment.end)] = piece
    return result


def _part_input(source_part, folder, number):
    if isinstance(source_part, (list, tuple)):
        if not source_part:
            raise RuntimeError("encoded segment has no part files")
        listing = folder / f"encoded-{number:05d}.txt"
        rows = []
        root = folder.resolve()
        for one in source_part:
            path = Path(one).resolve()
            # Parts can live in the job folder, outside this temp folder. Copy
            # them into the owned merge workspace before listing them.
            copied = folder / f"encoded-{number:05d}-{len(rows):04d}{path.suffix}"
            shutil.copy2(path, copied)
            if copied.resolve() != root and root not in copied.resolve().parents:
                raise RuntimeError("encoded part is outside the merge workspace")
            rows.append(f"file '{_concat_quote(copied.resolve())}'\n")
        listing.write_text("".join(rows), "utf-8")
        joined = folder / f"encoded-{number:05d}.mp4"
        _ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,mov,matroska,nut",
                 "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)], copy=True)
        return joined
    return Path(source_part)


def _ffmpeg(args, copy=False):
    command = ["ffmpeg", "-hide_banner", "-nostdin"]
    if not copy:
        command += ["-hwaccel", "auto"]
    command += ["-y", "-v", "error", *_INPUT_OPTIONS, *map(str, args)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=300,
                            check=False, **NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or f"ffmpeg exited with {result.returncode}").strip())


def _packet_timing(path):
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", "-show_packets",
            "-show_entries", "stream=time_base:packet=pts,dts,flags", "-of", "json", str(path)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=120, check=False, **NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or "could not inspect packet timing").strip())
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise RuntimeError("packet timing has no stream time base")
    from fractions import Fraction
    rows = []
    for packet in data.get("packets") or ():
        if "D" in str(packet.get("flags") or ""):
            continue
        try:
            pts = int(packet["pts"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            dts = int(packet.get("dts", pts))
        except (TypeError, ValueError):
            dts = pts
        rows.append({"pts": pts, "dts": dts})
    return Fraction(str(streams[0].get("time_base", "1/1"))), rows


def _parameter_sets_match(source, plan, segment_parts):
    """Compare codec extradata when an MP4 sample entry must stay uniform."""
    reference = _extradata(source)
    if reference is None:
        return None
    found_any = False
    for segment in plan.encode_segments():
        value = segment_parts.get(segment.first)
        if value is None:
            continue
        if isinstance(value, tuple):
            value = value[0]
        if isinstance(value, (list, tuple)):
            if not value:
                continue
            value = value[0]
        candidate = _extradata(value)
        if candidate is None:
            return False
        found_any = True
        if candidate != reference:
            return False
    return True if found_any or not plan.encode_segments() else None


def _extradata(path):
    args = ["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-select_streams", "V:0", "-show_data",
            "-show_entries", "stream=extradata", "-of", "json", str(path)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False, **NO_WINDOW)
    if result.returncode:
        return None
    try:
        stream = (json.loads(result.stdout or "{}").get("streams") or [])[0]
        data = stream.get("extradata") or ""
    except (ValueError, IndexError):
        return None
    chunks = []
    for line in data.splitlines():
        if ":" not in line:
            continue
        payload = line.split(":", 1)[1].split("  ", 1)[0]
        chunks.extend(token for token in payload.split() if token and all(c in "0123456789abcdefABCDEF" for c in token))
    try:
        return bytes.fromhex("".join(chunks)) if chunks else None
    except ValueError:
        return None


def _lookup_expr(values, first=0):
    if len(values) == 1:
        return str(values[0])
    half = len(values) // 2
    return f"if(lt(N\\,{first + half})\\,{_lookup_expr(values[:half], first)}\\,{_lookup_expr(values[half:], first + half)})"


def _compact_expr(values):
    """Use a constant-length linear formula for CFR segments (avoiding Windows's 32 KiB CLI limit)."""
    if len(values) == 1:
        return str(values[0])
    step = values[1] - values[0]
    if all(values[i] == values[0] + i * step for i in range(len(values))):
        if step == 0:
            return str(values[0])
        return f"{values[0]}+N*{step}" if step > 0 else f"{values[0]}-N*{-step}"
    return _lookup_expr(values)


def _retime_filter(part_path, segment, source_path, kx, source_timing=None):
    part_base, part_rows = _packet_timing(part_path)
    source_base, source_rows = source_timing if source_timing is not None else _packet_timing(source_path)
    if len(part_rows) != segment.length:
        return None
    first_pts = int(kx.pts[segment.first])
    if segment.end < kx.count:
        end_pts = int(kx.pts[segment.end])
        source_segment = [row for row in source_rows if first_pts <= row["pts"] < end_pts]
    else:
        source_segment = [row for row in source_rows if row["pts"] >= first_pts]
    source_segment.sort(key=lambda row: row["pts"])
    if len(source_segment) != segment.length:
        raise RuntimeError(f"source timing has {len(source_segment)} packets for segment length {segment.length}")
    # setts receives packets in decode order. Map each encoded packet's PTS to
    # presentation rank, and compute strictly monotonic DTS values that always
    # satisfy dts <= pts even when the encoded part has B-frame reordering that
    # the source lacked (otherwise MP4 muxers clamp pts up to dts).
    part_order = np.argsort(np.asarray([row["pts"] for row in part_rows], dtype=np.int64), kind="stable")
    packet_to_display = np.empty(len(part_order), dtype=np.int64)
    packet_to_display[part_order] = np.arange(len(part_order), dtype=np.int64)
    source_pts = [row["pts"] for row in source_segment]
    pts_for_decode = [source_pts[int(packet_to_display[index])] for index in range(segment.length)]
    max_lead = max(0, max(index - int(packet_to_display[index]) for index in range(segment.length)))
    if max_lead == 0:
        dts_for_decode = list(pts_for_decode)
    else:
        first_step = max(1, source_pts[1] - source_pts[0]) if segment.length > 1 else 1
        dts_for_decode = [
            source_pts[0] - (max_lead - index) * first_step if index < max_lead else source_pts[index - max_lead]
            for index in range(segment.length)
        ]
    pts_expr = _compact_expr(pts_for_decode)
    dts_expr = _compact_expr(dts_for_decode)
    return (f"setts=pts={pts_expr}:dts={dts_expr}:time_base={source_base.numerator}/{source_base.denominator}:"
            "prescale=1")
