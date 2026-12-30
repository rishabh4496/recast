"""Smart-Splice segment planning (Day-0 frozen interface, implemented in WS-C)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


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
    raise NotImplementedError("Implemented by WS-C")


def build_plan(mask, frame_start: int, frame_end: int, kx, fps: float, mode: SpliceMode,
               reason: str = "", min_copy_s: float = 2.0) -> Plan:
    """Build a contiguous, keyframe-aligned Smart-Splice :class:`Plan`."""
    raise NotImplementedError("Implemented by WS-C")


class PlanBuilder:
    """Incremental streaming planner emitting finalised segments while Stage 1 scans."""

    def __init__(self, frame_start: int, frame_end: int, kx, fps: float,
                 mode: SpliceMode, reason: str = "", min_copy_s: float = 2.0):
        self.frame_start = frame_start
        self.frame_end = frame_end
        self.kx = kx
        self.fps = fps
        self.mode = mode
        self.reason = reason
        self.min_copy_s = min_copy_s

    def feed(self, mask_prefix, decided_until: int) -> list[Segment]:
        raise NotImplementedError("Implemented by WS-C")

    def finish(self, full_mask) -> Plan:
        raise NotImplementedError("Implemented by WS-C")
