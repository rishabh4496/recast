"""Stage 1: find the stretches of a video without a face to swap.

Every frame is read once. A detector looks at a sample every quarter second, and
every third frame while nobody is there.
TransNetV2 (roop/shots.py) then says
where the shots begin, so that what was seen in one shot says nothing about the
next one. A frame is left out only when the samples on both sides of it, in its
own shot, found nobody. When in doubt a frame stays in.
"""
from dataclasses import dataclass, field
from bisect import bisect_left, bisect_right
import json
import os
from pathlib import Path
import threading
import time
import numpy as np

from roop import shots
from roop.splice_plan import decode_rle, encode_rle


SCAN_PROGRESS_FILE = "scan_progress.json"


def source_fingerprint(path) -> dict:
    """File size + nanosecond mtime fingerprint matching Smart-Splice plan.json."""
    stat = os.stat(path)
    return {"size": int(stat.st_size), "mtime_ns": int(stat.st_mtime_ns)}


@dataclass(frozen=True)
class ScanProgress:
    """Incremental stable Stage 1 scan prefix keyed by source fingerprint + range."""
    source: dict
    frame_start: int
    frame_end: int
    decided_until: int
    mask: np.ndarray
    cuts: list[int] = field(default_factory=list)
    mode: str = ""
    safe_keys_digest: str = ""
    settings_digest: str = ""
    fps: float = 0.0

    def to_json(self) -> dict:
        decided = min(max(0, int(self.decided_until)), int(len(self.mask)))
        return {
            "version": 1,
            "source": {
                "size": int(self.source["size"]),
                "mtime_ns": int(self.source["mtime_ns"]),
            },
            "frame_start": int(self.frame_start),
            "frame_end": int(self.frame_end),
            "fps": round(float(self.fps or 0.0), 6),
            "mode": str(self.mode or ""),
            "safe_keys_digest": str(self.safe_keys_digest or ""),
            "settings_digest": str(self.settings_digest or ""),
            "decided_until": decided,
            "mask_rle": encode_rle(self.mask[:decided]),
            "cuts": [int(c) for c in self.cuts if 0 < int(c) <= decided],
        }

    @classmethod
    def from_json(cls, data: dict) -> "ScanProgress":
        decided = max(0, int(data.get("decided_until") or 0))
        mask = decode_rle(data.get("mask_rle") or (), decided)
        cuts = [int(c) for c in (data.get("cuts") or ()) if 0 < int(c) <= decided]
        src = data.get("source") or {}
        return cls(
            source={"size": int(src["size"]), "mtime_ns": int(src["mtime_ns"])},
            frame_start=int(data["frame_start"]),
            frame_end=int(data["frame_end"]),
            decided_until=decided,
            mask=mask,
            cuts=cuts,
            mode=str(data.get("mode") or ""),
            safe_keys_digest=str(data.get("safe_keys_digest") or ""),
            settings_digest=str(data.get("settings_digest") or ""),
            fps=float(data.get("fps") or 0.0),
        )


def save_scan_progress(path, progress: ScanProgress) -> None:
    """Atomically persist an incremental stable scan prefix to *path*."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    payload = json.dumps(progress.to_json(), separators=(",", ":"))
    try:
        temporary.write_text(payload, encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(temporary, target)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.02)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def load_scan_progress(path, *, source: dict, frame_start: int, frame_end: int,
                       mode: str = "", safe_keys_digest: str = "",
                       settings_digest: str = "", fps: float = 0.0) -> ScanProgress | None:
    """Load persisted scan progress if its source fingerprint and range match."""
    target = Path(path)
    try:
        data = json.loads(target.read_text("utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            return None
        expected_source = {"size": int(source["size"]), "mtime_ns": int(source["mtime_ns"])}
        if data.get("source") != expected_source:
            return None
        if int(data.get("frame_start", -1)) != int(frame_start) or int(data.get("frame_end", -1)) != int(frame_end):
            return None
        if mode and data.get("mode") and str(data.get("mode")) != str(mode):
            return None
        if safe_keys_digest and data.get("safe_keys_digest") and str(data.get("safe_keys_digest")) != str(safe_keys_digest):
            return None
        if settings_digest and data.get("settings_digest") and str(data.get("settings_digest")) != str(settings_digest):
            return None
        saved_fps = float(data.get("fps") or 0.0)
        if fps > 0.0 and saved_fps > 0.0 and abs(saved_fps - float(fps)) > 0.01:
            return None
        total = max(0, int(frame_end) - int(frame_start))
        decided = int(data.get("decided_until", 0))
        if decided <= 0 or decided > total or not isinstance(data.get("mask_rle"), list):
            return None
        return ScanProgress.from_json(data)
    except (OSError, ValueError, TypeError, KeyError):
        return None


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


class _IncrementalMask:
    """Build the stable prefix without reprocessing the scan history.

    A published prefix is at least ``stride + PAD + SHORT_GAP`` behind the
    newest known frame.  Only that newly stable slice and enough nearby
    context to close short gaps can affect its answer.
    """

    def __init__(self, total):
        self.mask = np.zeros(total, dtype=bool)
        self.samples = []
        self.values = []
        self.starts = []
        self._cut_cursor = 0
        self.told = 0

    def add(self, number, value):
        self.samples.append(number)
        self.values.append(bool(value))

    def _ensure_capacity(self, needed):
        if needed <= len(self.mask):
            return
        grown = np.zeros(max(needed, len(self.mask) * 2, 1), dtype=bool)
        if len(self.mask):
            grown[:len(self.mask)] = self.mask
        self.mask = grown

    def _view(self, size):
        view = self.mask[:size].view()
        view.setflags(write=False)
        return view

    def update(self, cuts, count, sure):
        if sure <= self.told:
            return self._view(self.told)
        self._ensure_capacity(sure)
        raw_starts = getattr(cuts, "_starts", None)
        if raw_starts is None:
            starts = sorted(set(cuts.starts()))
            self.starts = starts
            self._cut_cursor = len(starts)
        else:
            self.starts.extend(raw_starts[self._cut_cursor:])
            self._cut_cursor = len(raw_starts)

        context_first = max(0, self.told - SHORT_GAP)
        context_end = min(count, sure + SHORT_GAP)
        cut_first = max(0, bisect_right(self.starts, context_first) - 1)
        cut_end = min(len(self.starts), bisect_right(self.starts, context_end) + 1)
        local = _active_mask_window(self.samples, self.values, self.starts[cut_first:cut_end],
                                    count, context_first, context_end)
        lo = self.told - context_first
        hi = sure - context_first
        self.mask[self.told:sure] = local[lo:hi]
        self.told = sure
        return self._view(sure)


def _active_mask_window(samples, values, cuts, total, first, end):
    """Compute ``active_mask`` over a local window using its nearest samples.

    Unlike calling ``active_mask`` on a growing prefix, this visits only the
    samples whose intervals can touch the requested window.  Shot edges stay
    absolute so a window boundary never acts like a fake cut.
    """
    first = max(0, int(first))
    end = min(int(total), int(end))
    if end <= first:
        return np.zeros(0, dtype=bool)
    out = np.zeros(end - first, dtype=bool)

    def mark(mark_first, mark_end):
        mark_first = max(first, int(mark_first))
        mark_end = min(end, int(mark_end))
        if mark_first < mark_end:
            out[mark_first - first:mark_end - first] = True

    edges = [0, *(c for c in cuts if 0 < c < total), total]
    for shot_first, shot_end in zip(edges, edges[1:]):
        a, b = max(first, shot_first), min(end, shot_end)
        if a >= b:
            continue
        left = bisect_left(samples, shot_first)
        right = bisect_left(samples, shot_end)
        if left == right:
            out[a - first:b - first] = True
            continue

        first_sample, last_sample = samples[left], samples[right - 1]
        if values[left]:
            mark_first, mark_end = shot_first, first_sample + 1 + PAD
            mark(mark_first, mark_end)

        # Include every adjacent sample pair whose ±PAD reach can touch [a, b).
        pair_first = max(left, bisect_left(samples, a - PAD) - 1)
        pair_end = min(right - 1, bisect_left(samples, b + PAD))
        for index in range(pair_first, pair_end):
            sample_a, sample_b = samples[index], samples[index + 1]
            hit_a, hit_b = values[index], values[index + 1]
            if hit_a or hit_b:
                mark_first = sample_a - (PAD if hit_a else 0)
                mark_end = sample_b + 1 + (PAD if hit_b else 0)
                mark_first = max(shot_first, mark_first)
                mark_end = min(shot_end, mark_end)
                if mark_first < mark_end:
                    mark(mark_first, mark_end)

        if values[right - 1]:
            mark_first = max(shot_first, last_sample - PAD)
            mark(mark_first, shot_end)

    # Match active_mask(): short inactive gaps are filled once across the whole mask.
    for gap_first, gap_end in ranges_of(~out):
        if gap_end - gap_first < SHORT_GAP:
            out[gap_first:gap_end] = True
    return out


def scan(frames, has_face, total, fps, stopped=lambda: False, progress=None, cuts=None, decided=None):
    """Read `frames` (pictures in order). Returns (mask of the frames to swap,
    first frames of the shots), or None if stopped. `has_face(picture)` answers
    for one sample. `decided(mask of the first frames)` is called whenever more
    of the answer is certain, so that the next stage can start on it."""
    stride = stride_of(fps)
    margin = stride + PAD + SHORT_GAP      # what comes later can still change this much
    cuts = cuts or shots.Cuts()
    seen, last, count, due = {}, None, 0, 0
    incremental = _IncrementalMask(total)
    last_decided_frame = -250
    for number, picture in enumerate(frames):
        if stopped():
            if decided and seen:
                sure = min(cuts.known, max(seen)) - margin
                if sure > incremental.told:
                    decided(incremental.update(cuts, count, sure))
            return None
        cuts.add(shots.small(picture))
        if number >= due:
            seen[number] = bool(has_face(picture))
            incremental.add(number, seen[number])
            due = number + (stride if seen[number] else min(stride, EMPTY_STRIDE))
        last, count = picture, number + 1
        if number % 10 == 0:
            if progress:
                progress(number, max(total, count))
            if decided and number - last_decided_frame >= 250:
                sure = min(cuts.known, max(seen)) - margin
                if sure > incremental.told:
                    decided(incremental.update(cuts, count, sure))
                    last_decided_frame = number
    if stopped():
        if decided and seen:
            sure = min(cuts.known, max(seen)) - margin
            if sure > incremental.told:
                decided(incremental.update(cuts, count, sure))
        return None
    if not count:
        return np.zeros(0, dtype=bool), []
    if count - 1 not in seen:
        seen[count - 1] = bool(has_face(last))
        incremental.add(count - 1, seen[count - 1])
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
    from roop.scan_source import small_frames

    if frame_end < frame_start:
        raise ValueError("frame_end must be greater than or equal to frame_start")
    seen = {}
    current = [-1]
    source = small_frames(path, frame_start, frame_end, long_side=long_side, hw=hw)

    def tracked_frames():
        for current[0], frame in enumerate(source):
            yield frame

    def tracked_detector(frame):
        value = bool(has_face(frame))
        seen[current[0]] = value
        return value

    try:
        result = scan(tracked_frames(), tracked_detector, frame_end - frame_start, fps,
                      stopped=stopped, progress=progress, cuts=cuts, decided=decided)
    finally:
        close = getattr(source, "close", None)
        if close:
            close()
    if result is None:
        return None
    mask, cut_starts = result
    return ScanResult(mask=mask, cuts=cut_starts, seen=seen)
