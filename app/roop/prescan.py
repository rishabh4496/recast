"""Stage 1: find the stretches of a video without a face to swap.

Every frame is read once. A detector looks at a sample every quarter second, and
every third frame while nobody is there.
TransNetV2 (roop/shots.py) then says
where the shots begin, so that what was seen in one shot says nothing about the
next one. A frame is left out only when the samples on both sides of it, in its
own shot, found nobody. When in doubt a frame stays in.
"""
from dataclasses import dataclass, field
import numpy as np

from roop import shots
from roop.splice_plan import decode_rle, encode_rle


@dataclass(frozen=True)
class ScanResult:
    """Persisted Stage 1 prescan output for Smart-Splice planning and resume."""
    mask: np.ndarray
    cuts: list[int] = field(default_factory=list)
    seen: dict[int, bool] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "length": int(len(self.mask)),
            "mask_rle": encode_rle(self.mask),
            "cuts": [int(c) for c in self.cuts],
            "seen": [[int(k), bool(v)] for k, v in sorted(self.seen.items())],
        }

    @classmethod
    def from_json(cls, data: dict) -> "ScanResult":
        length = int(data.get("length") or 0)
        mask = decode_rle(data.get("mask_rle") or (), length)
        cuts = [int(c) for c in (data.get("cuts") or ())]
        seen = {int(k): bool(v) for k, v in (data.get("seen") or ())}
        return cls(mask=mask, cuts=cuts, seen=seen)

STRIDE_SECONDS = 0.25   # samples are this far apart,
STRIDE_MAX = 8          # but never more frames than this
EMPTY_STRIDE = 3        # closer while nobody is there: a face the tracker would keep lasts 3 frames
PAD = 4                 # frames swapped beyond what the samples ask for
SHORT_GAP = 6           # a shorter stretch without faces is not worth leaving out


def stride_of(fps):
    return max(1, min(STRIDE_MAX, round(STRIDE_SECONDS * (fps or 25))))


def active_mask(seen, cuts, total):
    """Mask of `total` frames from `seen` {frame: was anyone there} and the first
    frames of the shots."""
    mask = np.zeros(total, dtype=bool)
    edges = sorted({0, total, *(c for c in cuts if 0 < c < total)})
    samples = np.array(sorted(n for n in seen if 0 <= n < total), dtype=int)
    for first, end in zip(edges, edges[1:]):
        inside = samples[np.searchsorted(samples, first):np.searchsorted(samples, end)]
        if not len(inside):
            mask[first:end] = True      # nobody looked at this shot
            continue
        ends = [first, *inside, end - 1]
        hits = [seen[inside[0]], *(seen[n] for n in inside), seen[inside[-1]]]
        for a, b, one, other in zip(ends, ends[1:], hits, hits[1:]):
            if one or other:
                mask[max(first, a - (PAD if one else 0)):min(end, b + 1 + (PAD if other else 0))] = True
    for start, end in ranges_of(~mask):
        if end - start < SHORT_GAP:
            mask[start:end] = True
    return mask


def ranges_of(mask):
    """[(first, end)] of the runs of True, `end` exclusive."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(np.int8), [0]])))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


def scan(frames, has_face, total, fps, stopped=lambda: False, progress=None, cuts=None, decided=None):
    """Read `frames` (pictures in order). Returns (mask of the frames to swap,
    first frames of the shots), or None if stopped. `has_face(picture)` answers
    for one sample. `decided(mask of the first frames)` is called whenever more
    of the answer is certain, so that the next stage can start on it."""
    stride = stride_of(fps)
    margin = stride + PAD + SHORT_GAP      # what comes later can still change this much
    cuts = cuts or shots.Cuts()
    seen, last, told, count, due = {}, None, 0, 0, 0
    for number, picture in enumerate(frames):
        if stopped():
            return None
        cuts.add(shots.small(picture))
        if number >= due:
            seen[number] = bool(has_face(picture))
            due = number + (stride if seen[number] else min(stride, EMPTY_STRIDE))
        last, count = picture, number + 1
        if number % 10 == 0:
            if progress:
                progress(number, max(total, count))
            if decided:
                sure = min(cuts.known, max(seen)) - margin
                if sure >= told + 10:
                    decided(active_mask(seen, cuts.starts(), count)[:sure])
                    told = sure
    if not count:
        return np.zeros(0, dtype=bool), []
    if count - 1 not in seen:
        seen[count - 1] = bool(has_face(last))
    cuts.finish()
    mask = active_mask(seen, cuts.starts(), count)
    if decided:
        decided(mask)
    if progress:
        progress(count, count)
    return mask, cuts.starts()


def scan_video(path, frame_start: int, frame_end: int, fps: float, has_face,
               *, long_side: int = 960, hw: str = "auto",
               stopped=lambda: False, progress=None, cuts=None,
               decided=None) -> ScanResult | None:
    """Fast Stage 1 scan directly from *path* returning a :class:`ScanResult`."""
    raise NotImplementedError("Implemented by WS-A")
