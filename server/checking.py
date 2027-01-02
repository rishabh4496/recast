"""Looks through a finished swap for frames that went wrong.

A face recognition network tells how alike two faces are. In a good swap the face looks like the
source and no longer like the one in the same frame of the original, so that both videos are read
side by side. Every few frames all faces are looked for; around a frame with something wrong, in
every frame. In between only the pictures are compared: the difference between the two videos in
the place of the face hardly changes from one frame to the next, unless the swap jumps or flashes.
"""
import uuid
from dataclasses import dataclass, field

import cv2
import numpy as np

SAME = 0.85             # so alike are the faces of one frame in two videos if nobody swapped it
GAIN = 0.08             # a swap brings the face at least this much closer to the source
SURE = 0.6              # how certain the detector is of a face that must not get lost
LIKENESS_DROP = 0.25    # below what is usual for this person in this video
SMALL = 32              # pixels: faces below this width are not judged
CUT = 30                # average change of the brightness, 0 to 255, that is taken for a new scene
SIZE = 32               # side of the pictures of a face that are compared
REACH = 3               # frames before and after that a jump is compared with
JUMP, TIMES = 7, 4.5    # a jump is at least so many shades, and so many times the usual change
NEAR = 2                # findings of one kind that are at most this far apart are one
NOTES = {"missing": "The face is lost for", "unswapped": "The original face is still showing for",
         "likeness": "The face looks less like the source for", "flicker": "The face jumps or flashes for"}


@dataclass
class Seen:
    """One face in one frame."""
    box: np.ndarray             # in the original if there is one
    sure: float = 1             # how certain the detector is of the face in the result
    lost: bool = False          # found in the original, but not in the result
    same: float | None = None   # likeness of the result with the original in this frame
    source: float | None = None     # with the source face
    gain: float | None = None   # how much closer to the source than the original is
    steady: np.ndarray | None = None    # who it is in the original


@dataclass
class Track:
    """One face from its first frame to a cut, or until it is gone."""
    seen: dict = field(default_factory=dict)        # frame -> Seen
    pictures: dict = field(default_factory=dict)    # frame -> difference of the two videos there

    @property
    def last(self):
        return max(self.seen)


class Stopped(Exception):
    pass


def alike(one, two):
    one, two = np.asarray(one, np.float32).ravel(), np.asarray(two, np.float32).ravel()
    return float(one @ two / max(float(np.linalg.norm(one) * np.linalg.norm(two)), 1e-6))


def _middle(box):
    return (box[:2] + box[2:]) / 2


def _width(box):
    return float(max(box[2] - box[0], box[3] - box[1], 1))


def _nearest(box, others):
    """The number of the box that covers the same place, or None."""
    apart = [np.linalg.norm(_middle(box) - _middle(other)) for other in others]
    if not apart:
        return None
    best = int(np.argmin(apart))
    size = _width(others[best]) / _width(box)
    return best if apart[best] < 0.4 * _width(box) and 0.5 < size < 2 else None


def _picture(frame, box):
    """The place of a face as a small grey picture, with a little room around it."""
    height, width = frame.shape[:2]
    room = 0.1 * _width(box)
    x1, y1, x2, y2 = np.rint(box + [-room, -room, room, room]).astype(int)
    x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, width), min(y2, height)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    small = cv2.resize(frame[y1:y2, x1:x2], (SIZE, SIZE), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.int16)


class Checker:
    """`detect(frame)` finds the faces of a picture. `original` is None if it is no longer there."""
    def __init__(self, detect, result, original, offset, sources, swaps_all, stop, update):
        self.detect, self.result, self.original, self.offset = detect, result, original, offset
        self.sources, self.swaps_all, self.stop, self.update = sources, swaps_all, stop, update
        self.stride = 4 if (result.fps or 25) < 50 else 6
        self.tracks = []

    def frames(self, wanted=None):
        """(number, frame of the result, frame of the original). Without a jump, which would miss frames in
        videos with an uneven pace. Only those in `wanted` are decoded, all if it is None."""
        from . import engine  # noqa: F401, puts the engine on the path
        from roop.colour import Video

        videos = [Video(self.result.path)]
        if self.original is not None:
            videos.append(Video(self.original.path))
        try:
            for _ in range(self.offset if self.original is not None else 0):
                videos[1].grab()
            for number in range(self.result.frames):
                if self.stop.is_set():
                    raise Stopped
                if not all([video.grab() for video in videos]):
                    raise RuntimeError("The video could not be read completely")
                if wanted is not None and number not in wanted:
                    continue
                pictures = [video.retrieve()[1] for video in videos]
                if any(picture is None for picture in pictures):
                    raise RuntimeError("A video frame could not be decoded")
                if len(pictures) == 2 and pictures[1].shape != pictures[0].shape:
                    pictures[1] = cv2.resize(pictures[1], pictures[0].shape[1::-1], interpolation=cv2.INTER_AREA)
                yield number, pictures[0], pictures[1] if len(pictures) == 2 else None
        finally:
            for video in videos:
                video.release()

    def look(self, new, old):
        """All faces of one frame: [Seen]."""
        faces = self.detect(new)
        boxes = [np.float32(face.bbox[:4]) for face in faces]
        nearest = lambda face: max((alike(face.embedding, source) for source in self.sources), default=None)
        certain = lambda face: float(getattr(face, "det_score", 1))
        if old is None:
            return [Seen(box, certain(face), source=nearest(face)) for face, box in zip(faces, boxes) if _width(box) >= SMALL]
        found, taken = [], set()
        for face in sorted(self.detect(old), key=lambda face: -_width(np.float32(face.bbox[:4]))):
            box = np.float32(face.bbox[:4])
            free = [number for number in range(len(boxes)) if number not in taken]
            match = _nearest(box, [boxes[number] for number in free])
            if _width(box) < SMALL:
                continue
            if match is None:
                if certain(face) >= SURE:
                    found.append(Seen(box, lost=True, steady=face.embedding))
                continue
            taken.add(free[match])
            twin = faces[free[match]]
            source = nearest(twin)
            found.append(Seen(box, certain(twin), same=alike(twin.embedding, face.embedding), source=source,
                              gain=None if source is None else source - nearest(face), steady=face.embedding))
        return found

    # ── first time through ───────────────────────────────────────────────────
    def read(self):
        """Follow every face, and note how the videos differ in its place."""
        waiting, open_tracks, before = [], [], None
        last = self.result.frames - 1
        for number, new, old in self.frames():
            small = cv2.resize(cv2.cvtColor(new if old is None else old, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA)
            if before is not None and float(cv2.absdiff(small, before).mean()) > CUT:
                open_tracks, waiting = [], []       # a new scene
            before = small
            waiting.append((number, new, old))
            fresh = not open_tracks and len(waiting) == 1 and number % self.stride
            if number % self.stride and number != last and not fresh:
                continue
            seen, next_tracks = self.look(new, old), []
            for one in seen:
                free = [track for track in open_tracks if track not in next_tracks]
                match = _nearest(one.box, [track.seen[track.last].box for track in free])
                track = Track() if match is None else free[match]
                if match is None:
                    self.tracks.append(track)
                else:
                    self._between(track, one, waiting)
                track.seen[number] = one
                self._note(track, one.box, number, new, old)
                next_tracks.append(track)
            open_tracks, waiting = next_tracks, []
            self.update(number / (last + 1) * 0.8, number)

    def _between(self, track, one, waiting):
        """The frames since the face was last looked for: it moved evenly from there to here."""
        begin = track.last
        start, steps = track.seen[begin].box, waiting[-1][0] - begin
        for number, new, old in waiting[:-1]:
            share = (number - begin) / steps
            self._note(track, start * (1 - share) + one.box * share, number, new, old)

    def _note(self, track, box, number, new, old):
        picture = _picture(new, box)
        if picture is not None and old is not None:
            picture = picture - _picture(old, box)
        if picture is not None:
            track.pictures[number] = picture

    # ── judging ──────────────────────────────────────────────────────────────
    def usual(self, track):
        """What to expect of a face: (likeness with the source, who it is in the original)."""
        values = [one.source for one in track.seen.values() if one.source is not None and one.sure >= SURE and not self.unswapped(one)]
        steady = [np.asarray(one.steady, np.float32) / max(float(np.linalg.norm(one.steady)), 1e-6) for one in track.seen.values() if one.steady is not None]
        return (float(np.median(values)) if len(values) >= 5 else None), (np.mean(steady, axis=0) if steady else None)

    @staticmethod
    def unswapped(one):
        return one.same is not None and one.same > SAME and (one.gain is None or one.gain < GAIN)

    def judge(self, one, usual, steady):
        """What is wrong with a face in one frame: (kind, how sure), or None."""
        if one.lost:
            return "missing", 0.8
        if self.unswapped(one):
            return "unswapped", min(0.99, one.same)
        if one.source is None or usual is None or usual < 0.3 or one.sure < SURE:     # a face that is hard to see looks like nobody
            return None
        drop = usual - one.source
        if steady is not None and one.steady is not None:       # turned away or in the dark? Then the original is not itself, either
            drop -= max(0.0, 0.75 - alike(one.steady, steady))
        return ("likeness", min(0.95, 0.4 + drop)) if drop > LIKENESS_DROP else None

    def is_swapped(self, track):
        """Whether somebody asked for this face. Of a face that nobody swapped nothing can go wrong."""
        if self.swaps_all or self.original is None:
            return True
        good = [one for one in track.seen.values() if not one.lost and not self.unswapped(one)]
        return len(good) >= max(1, 0.3 * len(track.seen))

    def jumps(self, track):
        """[(frame, how sure)] in which the swap is unlike both the frames before and after."""
        numbers = sorted(track.pictures)
        if len(numbers) < 12:
            return []
        change = []
        for number in numbers:
            sides = []
            for side in (-1, 1):
                near = [track.pictures[number + side * step] for step in range(1, REACH + 1) if number + side * step in track.pictures]
                if near:
                    # compared with the frames beyond a short jump, not with those that jumped, too
                    sides.append(max(float(np.abs(track.pictures[number] - other).mean()) for other in near))
            change.append(min(sides) if len(sides) == 2 else 0.0)
        limit = max(JUMP * (1 if self.original is not None else 2), TIMES * float(np.median(change)))
        return [(number, min(0.9, 0.35 + 0.1 * value / limit)) for number, value in zip(numbers, change) if value > limit]

    def check(self):
        self.read()
        found, close, expected = {kind: {} for kind in NOTES}, set(), []
        wanted = [track for track in self.tracks if self.is_swapped(track)]
        for track in wanted:
            usual, steady = self.usual(track)
            expected.append((track, usual, steady))
            for number, one in track.seen.items():
                if self.judge(one, usual, steady):
                    close.update(range(number - self.stride + 1, number + self.stride))
        done = 0
        for number, new, old in self.frames(close) if close else ():       # exactly where it begins and ends
            done += 1
            self.update(0.8 + 0.2 * done / len(close), number)
            for one in self.look(new, old):
                near = [(track, usual, steady) for track, usual, steady in expected if min(track.seen) - self.stride < number < track.last + self.stride]
                match = _nearest(one.box, [min(track.seen.items(), key=lambda item: abs(item[0] - number))[1].box for track, *_ in near])
                verdict = self.judge(one, *near[match][1:]) if match is not None else None
                if verdict:
                    kind, sure = verdict
                    found[kind][number] = max(sure, found[kind].get(number, 0))
        elsewhere = {near for kind in found for number in found[kind] for near in range(number - NEAR, number + NEAR + 1)}
        for track in wanted:
            for number, sure in self.jumps(track):
                if number not in elsewhere:
                    found["flicker"][number] = max(sure, found["flicker"].get(number, 0))
        return self.stretches(found)

    @staticmethod
    def stretches(found):
        answer = []
        for kind, frames in found.items():
            group = []
            for number in [*sorted(frames), None]:
                if group and (number is None or number > group[-1] + NEAR):
                    # the detector blinks for a frame now and then; a jump may be as short as that
                    if len(group) > 1 or kind in ("flicker", "unswapped"):
                        first, end = group[0], group[-1] + 1
                        count = f"{end - first} frame{'s' if end - first > 1 else ''}"
                        answer.append({"id": uuid.uuid4().hex, "kind": kind, "start": first, "end": end,
                                       "score": round(max(frames[one] for one in group), 3), "note": f"{NOTES[kind]} {count}"})
                    group = []
                if number is not None:
                    group.append(number)
        return sorted(answer, key=lambda one: -one["score"])[:200]
