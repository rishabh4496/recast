"""Masks that the user has painted on a face.

Strokes are stored in the upright square of the face, 0 to 1 in both directions,
so the paint sticks to the face wherever it goes. A video may have several
masks one after another: each is valid from its own frame up to the next one.
Frame numbers always count from the start of the whole file, also in a trimmed one.
"""
from threading import Lock

import cv2
import numpy as np

SIZE = 512          # pixels of the painted square
SOFT = 4            # pixels by which the edge of a stroke fades out
SAME_PERSON = 0.8   # largest ArcFace cosine distance to the person that was painted
STAY = 0.15         # head start of the person a mask was on in the frame before
_FINE = 4           # bits after the point in stroke coordinates


def draw(strokes):
    """(keep, new): where the original has to stay and where the new face has to
    show, 0 to 1, or None without any paint. `strokes` is [(kind, size, points)]."""
    keep, new = np.zeros((2, SIZE, SIZE), np.uint8)
    for kind, size, points in strokes:
        if len(points) == 1:
            points = [*points, *points]     # or a single dab would draw nothing
        line = np.rint((np.asarray(points, np.float64) * SIZE - 0.5) * (1 << _FINE)).astype(np.int32).reshape(-1, 1, 2)
        for mask, value in ((keep, 255 * (kind == "original")), (new, 255 * (kind == "swapped"))):
            cv2.polylines(mask, [line], False, value, max(1, round(size * SIZE)), cv2.LINE_AA, _FINE)
    if not keep.any() and not new.any():
        return None
    return tuple(cv2.GaussianBlur(mask, (0, 0), SOFT).astype(np.float32) / 255 for mask in (keep, new))


class Paint:
    """All the paint on one person in one file. `keys` is [(first frame, strokes)]."""

    def __init__(self, embedding, keys):
        self.embedding = np.asarray(embedding, np.float32)
        self.keys = sorted(keys, key=lambda key: key[0])
        self._drawn, self._lock = {}, Lock()

    def __reduce__(self):       # a lock cannot be saved with an unfinished job
        return Paint, (self.embedding, self.keys)

    def at(self, frame):
        index = sum(first <= frame for first, _ in self.keys) - 1
        if index < 0:
            return None
        with self._lock:
            if index not in self._drawn:    # frames come in order: the masks further back are done
                self._drawn = {i: mask for i, mask in self._drawn.items() if abs(i - index) < 2}
                self._drawn[index] = draw(self.keys[index][1])
            return self._drawn[index]


def _distance(a, b):
    return 1 - float(np.dot(a, b)) / max(float(np.linalg.norm(a) * np.linalg.norm(b)), 1e-6)


def match(paints, people, before=None):
    """Which paint belongs to whom: {index in people: index in paints}. `people`
    holds embeddings, `before` the same answer for the frame before, if any."""
    before = before or {}
    ranked = sorted((_distance(paint.embedding, person) - STAY * (before.get(p) == i), i, p)
                    for i, paint in enumerate(paints) for p, person in enumerate(people) if person is not None)
    found = {}
    for distance, i, p in ranked:
        if distance <= SAME_PERSON and p not in found and i not in found.values():
            found[p] = i
    return found
