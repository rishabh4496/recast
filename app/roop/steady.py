"""Hold a swapped face steady through a video.

Swap models and enhancers look at every frame on its own, so skin texture and
light change a little from frame to frame. What they add to a frame, the
difference between the finished and the original face, is averaged over time
here. The average follows the motion of the original video, and lets go wherever
the original or the change itself really becomes something else: a blink, an
opening mouth, a hand in front of the face, a cut.

The swap workers finish frames in any order, so every face carries a `Link` to
the same face in the frame before and waits for it where it has to.
"""
from threading import Event, local

import cv2
import numpy as np

KEEP = 0.8          # most of the average that stays from one frame to the next
WORK = 256          # size in pixels of the face in which motion is measured
MATCH = 8.0         # colour difference (0-255) of the original at which the average lets go
LOOP = 1.0          # error in pixels of motion followed there and back at which it lets go
CHANGE = 14.0       # difference (0-255) between change and average at which it lets go
FINE = 16           # steps per colour value, or small changes would never fade away

_mine = local()
_grid = np.dstack(np.meshgrid(np.arange(WORK, dtype=np.float32), np.arange(WORK, dtype=np.float32)))


class Link:
    """One face in one frame, and what the next frame needs to know about it."""

    def __init__(self, before=None):
        self.before = before
        self.small = self.change = None
        self._seen, self._done = Event(), Event()

    def show(self, small):
        self.small = small
        self._seen.set()

    def finish(self, change=None):
        """Always has to be called in the end, or the next frame waits forever."""
        if not self._done.is_set():
            self.change = change
            self.before = None      # or the whole video would stay in memory
            self._seen.set()
            self._done.set()


def _motion(now, before):
    if not hasattr(_mine, 'flow'):      # cannot be shared between threads
        _mine.flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
    return _mine.flow.calc(cv2.cvtColor(now, cv2.COLOR_BGR2GRAY), cv2.cvtColor(before, cv2.COLOR_BGR2GRAY), None)


def _follow(now, before):
    """Where each pixel was in the frame before, and how far that can be trusted (0-1)."""
    there, back = _motion(now, before), _motion(before, now)
    where = _grid + there
    found = cv2.remap(before, where, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    off = cv2.GaussianBlur(cv2.absdiff(found, now).astype(np.float32).mean(2), (0, 0), 2)
    loop = there + cv2.remap(back, where, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return where, np.exp(-(off / MATCH) ** 2 - (loop ** 2).sum(2) / LOOP ** 2)


def steady(face, original, link):
    """`face` with its change to `original` averaged over time. Both are the same
    upright square of BGR pixels, `link` belongs to this face in this frame."""
    size = face.shape[0]
    small = cv2.resize(original, (WORK, WORK), interpolation=cv2.INTER_AREA)
    link.show(small)
    change = cv2.addWeighted(face, FINE, original, -FINE, 0, dtype=cv2.CV_16S)
    before = link.before
    if before is not None:
        before._seen.wait()
        if before.small is not None:
            where, trust = _follow(small, before.small)
            before._done.wait()
            if before.change is not None:
                old = before.change
                if old.shape[0] != size:
                    old = cv2.resize(old, (size, size), interpolation=cv2.INTER_LINEAR)
                factor = size / WORK
                where = cv2.resize(where, (size, size), interpolation=cv2.INTER_LINEAR) * factor + (factor - 1) / 2
                old = cv2.remap(old, where, None, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
                apart = cv2.resize(cv2.absdiff(old, change), (WORK, WORK), interpolation=cv2.INTER_AREA)
                apart = cv2.GaussianBlur(apart.astype(np.float32).mean(2) / FINE, (0, 0), 2)
                stay = KEEP * trust * np.exp(-(apart / CHANGE) ** 2)
                stay = cv2.resize(stay.astype(np.float32), (size, size), interpolation=cv2.INTER_LINEAR)
                change = cv2.blendLinear(old.astype(np.float32), change.astype(np.float32), stay, 1 - stay)
                change = np.rint(change, out=change).astype(np.int16)
                face = cv2.addWeighted(original, 1, change, 1 / FINE, 0, dtype=cv2.CV_8U)
    link.finish(change)
    return face
