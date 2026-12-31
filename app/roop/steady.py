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
import torch

from roop.gpu_composite import gaussian_blur_torch, gpu_composite_available, remap_torch, resize_torch

KEEP = 0.8          # most of the average that stays from one frame to the next
WORK = 256          # size in pixels of the face in which motion is measured
MATCH = 8.0         # colour difference (0-255) of the original at which the average lets go
LOOP = 1.0          # error in pixels of motion followed there and back at which it lets go
CHANGE = 14.0       # difference (0-255) between change and average at which it lets go
FINE = 16           # steps per colour value, or small changes would never fade away
STEADY_GPU_MIN_SIZE = 1024  # smaller crops stay in CPU L2 cache and avoid default-stream syncs

_mine = local()
_grid = np.dstack(np.meshgrid(np.arange(WORK, dtype=np.float32), np.arange(WORK, dtype=np.float32)))


class Link:
    """One face in one frame, and what the next frame needs to know about it."""

    def __init__(self, before=None):
        self.before = before
        self.small = self.gray = self.change = None
        self._seen, self._done = Event(), Event()

    def show(self, small):
        self.small = small
        self.gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        self._seen.set()

    def finish(self, change=None):
        """Always has to be called in the end, or the next frame waits forever."""
        if not self._done.is_set():
            self.change = change
            self.before = None      # or the whole video would stay in memory
            self._seen.set()
            self._done.set()


def _motion(now, before, now_gray=None, before_gray=None):
    if not hasattr(_mine, 'flow'):      # cannot be shared between threads
        _mine.flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
    now_gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY) if now_gray is None else now_gray
    before_gray = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY) if before_gray is None else before_gray
    return _mine.flow.calc(now_gray, before_gray, None)


def _follow(now, before, now_gray=None, before_gray=None):
    """Where each pixel was in the frame before, and how far that can be trusted (0-1)."""
    now_gray = cv2.cvtColor(now, cv2.COLOR_BGR2GRAY) if now_gray is None else now_gray
    before_gray = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY) if before_gray is None else before_gray
    there = _motion(now, before, now_gray, before_gray)
    back = _motion(before, now, before_gray, now_gray)
    where = _grid + there
    found = cv2.remap(before, where, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    off = cv2.GaussianBlur(cv2.absdiff(found, now).astype(np.float32).mean(2), (0, 0), 2)
    loop = there + cv2.remap(back, where, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return where, np.exp(-(off / MATCH) ** 2 - (loop ** 2).sum(2) / LOOP ** 2)


def _steady_tensor(original, change, old, where, trust, size, device=None):
    """GPU implementation of the size-dependent blend in ``steady``."""
    device = torch.device('cuda') if device is None else torch.device(device)
    factor = size / WORK
    stream_ctx = None
    if device.type == 'cuda':
        stream = getattr(_mine, 'cuda_stream', None)
        if stream is None:
            stream = torch.cuda.Stream(device=device)
            _mine.cuda_stream = stream
        stream_ctx = torch.cuda.stream(stream)
    from contextlib import nullcontext
    with (stream_ctx or nullcontext()), torch.inference_mode():
        old_t = torch.as_tensor(np.ascontiguousarray(old), device=device).permute(2, 0, 1)[None]
        if old_t.shape[-2:] != (size, size):
            old_t = resize_torch(old_t, (size, size), 'bilinear')
        old_t = old_t.to(torch.float32)
        change_t = torch.as_tensor(np.ascontiguousarray(change), device=device, dtype=torch.float32).permute(2, 0, 1)[None]
        where_t = torch.as_tensor(np.ascontiguousarray(where), device=device, dtype=torch.float32)
        where_t = resize_torch(where_t.permute(2, 0, 1)[None], (size, size), 'bilinear')[0]
        where_t = where_t * factor + (factor - 1) / 2
        warped = remap_torch(old_t, where_t.permute(1, 2, 0), mode='bicubic', padding_mode='border').round()
        apart = resize_torch((warped - change_t).abs(), (WORK, WORK), 'area').round().mean(1, keepdim=True) / FINE
        apart = gaussian_blur_torch(apart, 0, 2)[0, 0]
        trust_t = torch.as_tensor(np.ascontiguousarray(trust), device=device, dtype=torch.float32)
        stay = (KEEP * trust_t * torch.exp(-((apart / CHANGE) ** 2))).unsqueeze(0).unsqueeze(0)
        stay = resize_torch(stay, (size, size), 'bilinear')
        blended = (warped * stay + change_t * (1 - stay)) / (stay + (1 - stay) + 1e-5)
        blended = blended.round().clamp(-32768, 32767).to(torch.int16)
        original_t = torch.as_tensor(np.ascontiguousarray(original), device=device, dtype=torch.float32).permute(2, 0, 1)
        result = (original_t + blended[0] / FINE).round().clamp(0, 255).to(torch.uint8)
        out_face = result.permute(1, 2, 0).cpu().numpy()
        out_change = blended[0].permute(1, 2, 0).cpu().numpy()
    return out_face, out_change


def steady(face, original, link):
    """`face` with its change to `original` averaged over time. Both are the same
    upright square of BGR pixels, `link` belongs to this face in this frame."""
    change = None
    try:
        size = face.shape[0]
        small = cv2.resize(original, (WORK, WORK), interpolation=cv2.INTER_AREA)
        link.show(small)
        change = cv2.addWeighted(face, FINE, original, -FINE, 0, dtype=cv2.CV_16S)
        before = link.before
        if before is not None:
            before._seen.wait()
            if before.small is not None:
                where, trust = _follow(small, before.small, link.gray, before.gray)
                before._done.wait()
                if before.change is not None:
                    old = before.change
                    used_gpu = False
                    if size >= STEADY_GPU_MIN_SIZE and gpu_composite_available():
                        try:
                            face, change = _steady_tensor(original, change, old, where, trust, size)
                            used_gpu = True
                        except RuntimeError:
                            used_gpu = False
                    if not used_gpu:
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
        return face
    finally:
        link.finish(change)
