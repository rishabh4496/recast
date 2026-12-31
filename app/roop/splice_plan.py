"""Smart-Splice segment planning (Day-0 frozen interface, implemented in WS-C)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from typing import Literal

import numpy as np


SpliceMode = Literal["copy", "transcode", "legacy"]


def encode_rle(mask) -> list[list[int]]:
    """Compact run-length encoding of a 1-D boolean mask as [[start, end], ...]."""
    import numpy as np
    arr = np.asarray(mask, dtype=bool)
    if arr.size == 0:
        return []
    edges = np.flatnonzero(np.diff(np.concatenate([[0], arr.astype(np.int8), [0]])))
    return [[int(a), int(b)] for a, b in zip(edges[::2], edges[1::2])]


def decode_rle(runs, length: int):
    """Inverse of :func:`encode_rle`."""
    import numpy as np
    mask = np.zeros(max(0, int(length)), dtype=bool)
    for first, end in runs or ():
        a = max(0, int(first))
        b = min(mask.size, int(end))
        if a < b:
            mask[a:b] = True
    return mask


@dataclass(frozen=True)
class Segment:
    kind: Literal["copy", "encode"]
    first: int
    end: int
    ai: tuple[tuple[int, int], ...] = ()

    @property
    def length(self) -> int:
        return self.end - self.first

    def to_json(self) -> dict:
        return {
            "kind": self.kind,
            "first": int(self.first),
            "end": int(self.end),
            "ai": [[int(a), int(b)] for a, b in self.ai],
        }

    @classmethod
    def from_json(cls, data: dict) -> "Segment":
        return cls(
            kind=data["kind"],
            first=int(data["first"]),
            end=int(data["end"]),
            ai=tuple((int(a), int(b)) for a, b in (data.get("ai") or ())),
        )


@dataclass(frozen=True)
class Plan:
    frame_start: int
    frame_end: int
    mode: SpliceMode
    reason: str
    segments: tuple[Segment, ...]

    @property
    def total(self) -> int:
        return self.frame_end - self.frame_start

    @property
    def copied_frames(self) -> int:
        return sum(seg.length for seg in self.segments if seg.kind == "copy")

    @property
    def encoded_frames(self) -> int:
        return sum(seg.length for seg in self.segments if seg.kind == "encode")

    @property
    def ai_frames(self) -> int:
        return sum(b - a for seg in self.segments for a, b in seg.ai)

    def encode_segments(self) -> list[Segment]:
        return [seg for seg in self.segments if seg.kind == "encode"]

    def copy_segments(self) -> list[Segment]:
        return [seg for seg in self.segments if seg.kind == "copy"]

    def is_ai(self, frame_index: int) -> bool:
        for seg in self.segments:
            if seg.first <= frame_index < seg.end:
                if seg.kind == "copy":
                    return False
                return any(a <= frame_index < b for a, b in seg.ai)
        return False

    def to_json(self) -> dict:
        return {
            "frame_start": int(self.frame_start),
            "frame_end": int(self.frame_end),
            "mode": self.mode,
            "reason": self.reason,
            "segments": [seg.to_json() for seg in self.segments],
        }

    @classmethod
    def from_json(cls, data: dict) -> "Plan":
        return cls(
            frame_start=int(data["frame_start"]),
            frame_end=int(data["frame_end"]),
            mode=data["mode"],
            reason=str(data.get("reason") or ""),
            segments=tuple(Segment.from_json(item) for item in (data.get("segments") or ())),
        )


def compatibility(source_path, output_path, codec: str, *, draft: bool = False,
                  splice_mode: str = "auto", no_face_action: int = 0,
                  skip_faceless: bool = True, apple_safe: bool = False) -> tuple[SpliceMode, str]:
    """Inspect *source_path* and render options to decide copy / transcode / legacy mode."""
    def legacy(reason):
        return "legacy", reason

    if splice_mode == "off":
        return legacy("Smart-Splice is disabled")
    if not skip_faceless:
        return legacy("faceless-frame skipping is disabled")
    if no_face_action not in ("keep", "retry_rotated", 0, 1):
        return legacy("the no-face action can change or remove frames")
    suffix = Path(str(output_path)).suffix.lower()
    if suffix in (".gif", ".webp") or str(source_path).lower().endswith((".gif", ".webp")):
        return legacy("animated images use the legacy renderer")
    if draft:
        return "transcode", "draft output changes frame dimensions"
    if splice_mode == "transcode":
        return "transcode", "transcode requested"

    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-format_whitelist", "mov,matroska,avi,nut,webm", "-select_streams", "V:0",
             "-show_entries", "stream=codec_name,width,height,pix_fmt,field_order,sample_aspect_ratio,profile:stream_side_data=rotation:stream_tags=rotate",
             "-of", "json", str(source_path)], capture_output=True, text=True,
            timeout=60, check=False, creationflags=0x08000000 if os.name == "nt" else 0)
        streams = (json.loads(result.stdout or "{}").get("streams") or []) if result.returncode == 0 else []
        stream = streams[0] if streams else None
    except (OSError, subprocess.SubprocessError, ValueError):
        stream = None
    if not stream:
        return "transcode", "source stream properties could not be read"

    family = stream.get("codec_name")
    if family not in {"h264", "hevc"}:
        return "transcode", f"{family or 'unknown'} is not a supported copy codec"
    width, height = stream.get("width"), stream.get("height")
    if not width or not height or int(width) % 2 or int(height) % 2:
        return "transcode", "copy requires even frame dimensions"
    pix_fmt = str(stream.get("pix_fmt") or "")
    if pix_fmt not in {"yuv420p", "yuvj420p"}:
        return "transcode", f"{pix_fmt or 'unknown pixel format'} is not an 8-bit 4:2:0 format"
    if stream.get("field_order") != "progressive":
        return "transcode", "video field order is not confirmed progressive"
    sar = str(stream.get("sample_aspect_ratio") or "1:1")
    if sar not in {"1:1", "0:1", "N/A", "unknown"}:
        return "transcode", "non-square sample aspect ratio cannot be copied safely"
    rotation = next((side.get("rotation") for side in stream.get("side_data_list") or () if side.get("rotation") is not None),
                    (stream.get("tags") or {}).get("rotate", 0))
    try:
        turned = abs(float(rotation or 0)) % 360 > 0.01
    except (TypeError, ValueError):
        turned = True
    if turned:
        return "transcode", "display-matrix rotation requires upright re-encoding"

    from .frame_times import key_index
    kx = key_index(source_path)
    if kx is None or not len(kx.safe):
        return "transcode", "source has no safe random-access keyframe"
    preferred_family = ("hevc" if "265" in codec or "hevc" in codec else
                        "h264" if "264" in codec else "vp9" if "vp9" in codec else family)
    if preferred_family != family:
        return "transcode", "encoder codec family differs from the source"
    if apple_safe:
        return "transcode", "Apple-safe output requires one uniform parameter set"
    return "copy", "source codec and stream properties support keyframe-aligned copy"


def build_plan(mask, frame_start: int, frame_end: int, kx, fps: float, mode: SpliceMode,
               reason: str = "", min_copy_s: float = 2.0) -> Plan:
    """Build a contiguous, keyframe-aligned Smart-Splice :class:`Plan`."""
    from .prescan import ranges_of

    frame_start, frame_end = int(frame_start), int(frame_end)
    if frame_start < 0 or frame_end < frame_start or frame_end > int(kx.count):
        raise ValueError("frame range is outside the indexed source")
    total = frame_end - frame_start
    arr = np.asarray(mask, dtype=bool).reshape(-1)
    safe = np.asarray(kx.safe, dtype=np.int64)
    safe = safe[(safe >= frame_start) & (safe <= frame_end)]
    ai = [(frame_start + a, min(frame_end, frame_start + b)) for a, b in ranges_of(arr[:total])]
    if len(arr) < total:
        ai.append((frame_start + len(arr), frame_end))
    ai = [(a, b) for a, b in ai if a < b]

    def down(point):
        index = np.searchsorted(safe, point, side="right") - 1
        return int(safe[index]) if index >= 0 else frame_start

    def up(point):
        index = np.searchsorted(safe, point, side="left")
        return int(safe[index]) if index < len(safe) else frame_end

    if mode in {"legacy", "transcode"}:
        windows = [(frame_start, frame_end)] if total else []
    else:
        windows = [(max(frame_start, down(a)), min(frame_end, up(b))) for a, b in ai]
        if total and frame_start not in safe:
            windows.append((frame_start, min(frame_end, up(frame_start))))
        if total and frame_end != int(kx.count) and frame_end not in safe:
            windows.append((max(frame_start, down(frame_end)), frame_end))
        windows = [(a, b) for a, b in windows if a < b]
        windows.sort()
        minimum_gap = max(0, round(float(min_copy_s) * float(fps or 0)))
        merged = []
        for first, end in windows:
            if merged and first - merged[-1][1] < minimum_gap:
                merged[-1][1] = max(merged[-1][1], end)
            elif merged and first <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([first, end])
        windows = [(a, b) for a, b in merged]

    segments = []
    at = frame_start
    for first, end in windows:
        if first > at:
            segments.append(Segment("copy", at, first))
        active = tuple((max(first, a), min(end, b)) for a, b in ai if max(first, a) < min(end, b))
        segments.append(Segment("encode", first, end, active))
        at = end
    if at < frame_end:
        segments.append(Segment("copy", at, frame_end))

    result = Plan(frame_start, frame_end, mode, reason, tuple(segments))
    _assert_plan(result, kx, ai)
    return result


def _assert_plan(plan, kx, ai):
    """Keep planner guarantees close to construction; failures are programming bugs."""
    at = plan.frame_start
    covered_ai = []
    for segment in plan.segments:
        assert segment.first == at, "segments must be contiguous and ordered"
        assert segment.first < segment.end, "segments must have positive length"
        if segment.kind == "copy":
            assert segment.first in set(map(int, kx.safe)), "copy must start at a safe keyframe"
            assert segment.end in set(map(int, kx.safe)) or segment.end == kx.count, "copy must end at a safe keyframe or EOF"
        else:
            covered_ai.extend(segment.ai)
        at = segment.end
    assert at == plan.frame_end
    assert sum(segment.length for segment in plan.segments) == plan.frame_end - plan.frame_start
    for first, end in ai:
        cursor = first
        for segment in plan.encode_segments():
            if segment.first <= cursor < segment.end:
                cursor = min(end, segment.end)
                if cursor == end:
                    break
        assert cursor == end, "every AI frame must be inside an encode segment"


class PlanBuilder:
    """Incremental streaming planner emitting finalised segments while Stage 1 scans."""

    def __init__(self, frame_start: int, frame_end: int, kx, fps: float,
                 mode: SpliceMode, reason: str = "", min_copy_s: float = 2.0):
        self.frame_start = int(frame_start)
        self.frame_end = int(frame_end)
        self.kx = kx
        self.fps = fps
        self.mode = mode
        self.reason = reason
        self.min_copy_s = min_copy_s
        self._prefix = np.zeros(0, dtype=bool)
        self._emitted_until = self.frame_start
        self._emitted: list[Segment] = []
        safe = np.asarray(kx.safe, dtype=np.int64)
        points = np.concatenate(([self.frame_start], safe[(safe > self.frame_start) & (safe < self.frame_end)], [self.frame_end]))
        self._max_gop = int(np.diff(points).max()) if len(points) > 1 else max(0, self.frame_end - self.frame_start)

    @property
    def emitted_until(self) -> int:
        return self._emitted_until

    @property
    def emitted_segments(self) -> tuple[Segment, ...]:
        return tuple(self._emitted)

    def feed(self, mask_prefix, decided_until: int | None = None) -> list[Segment]:
        total = max(0, self.frame_end - self.frame_start)
        prefix = np.asarray(mask_prefix, dtype=bool).reshape(-1)[:total]
        if len(prefix) < len(self._prefix):
            raise ValueError("mask_prefix cannot shrink")
        self._prefix = prefix.copy()
        frontier = self.frame_start + len(self._prefix)
        if decided_until is not None:
            frontier = min(frontier, int(decided_until))
        cutoff = min(self.frame_end, frontier - max(0, round(self.min_copy_s * self.fps)) - self._max_gop)
        if cutoff <= self._emitted_until:
            return []
        plan = build_plan(self._prefix, self.frame_start, self.frame_end, self.kx,
                          self.fps, self.mode, self.reason, self.min_copy_s)
        emitted = [segment for segment in plan.segments
                   if segment.first >= self._emitted_until and segment.end <= cutoff]
        if emitted:
            self._emitted.extend(emitted)
            self._emitted_until = emitted[-1].end
        return emitted

    def finish_with_tail(self, full_mask) -> tuple[Plan, list[Segment]]:
        total = max(0, self.frame_end - self.frame_start)
        full = np.asarray(full_mask, dtype=bool).reshape(-1)[:total]
        if len(full) < len(self._prefix) or not np.array_equal(full[:len(self._prefix)], self._prefix):
            raise ValueError("full_mask does not match previously fed mask_prefix")
        plan = build_plan(full, self.frame_start, self.frame_end, self.kx,
                          self.fps, self.mode, self.reason, self.min_copy_s)
        prior = len(self._emitted)
        if list(plan.segments[:prior]) != self._emitted:
            raise AssertionError("final plan diverged from already-emitted streaming segments")
        tail = list(plan.segments[prior:])
        self._emitted.extend(tail)
        self._emitted_until = self.frame_end
        return plan, tail

    def finish(self, full_mask) -> Plan:
        plan, _ = self.finish_with_tail(full_mask)
        return plan
