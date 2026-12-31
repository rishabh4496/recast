"""Bring the light and skin tone of the scene onto a new face.

Swap models paint the new face a little in the light of their training
pictures: too even, too bright, or in colour in a film without any. Both faces
lie in the same upright square, so their skin can be compared place by place.
Only the broad differences are taken over, as a gain for each colour, which is
how light works: texture, make-up and the shape of the new face stay.
"""
import threading

import cv2
import numpy as np
import torch

from roop.gpu_composite import gaussian_blur_torch, gpu_composite_available, resize_torch

SMALL = 64              # size in pixels of the face in which light is compared
BROAD = 7.0             # spread in those pixels: less would copy the features of the old face
ODD = 0.45              # how far (natural logarithm) from the skin around it a pixel may be and count as skin
MOST = 0.75             # largest change (natural logarithm) of a colour
DARK = 8.0              # added to colours (0-255), or noise in the dark would count as a large difference
NO_COLOUR = 0.04, 0.065     # how much the colour varies in a face: below the first it is a film without colour
LIGHT_GPU_MIN_SIZE = 1024   # smaller NumPy crops run faster on CPU without default-stream syncs
_tls = threading.local()


def _broad(picture):
    return cv2.GaussianBlur(picture, (0, 0), BROAD, borderType=cv2.BORDER_CONSTANT)


def _skin(logs, inside):
    """How much each pixel looks like the skin around it (0-1): not hair, eyes, lips or glasses."""
    off = logs - np.median(logs[inside], axis=0)
    light = off.mean(2)
    colour = np.abs(off - light[:, :, None]).max(2)
    around = _broad(light * inside) / (_broad(inside.astype(np.float32)) + 1e-6)    # one side may lie in shadow
    return np.exp(-((light - around) / ODD) ** 2 - (colour / ODD) ** 2)


def _without_colour(tint, inside):
    """1 for a face in black and white, or in one tone like an old photo, 0 for one in colour."""
    varies = (tint - _broad(tint))[inside].std(0).max()
    return float(np.clip((NO_COLOUR[1] - varies) / (NO_COLOUR[1] - NO_COLOUR[0]), 0, 1))


def _broad_torch(picture):
    return gaussian_blur_torch(picture, 0, BROAD, border="constant")


def _skin_torch(logs, inside):
    """Tensor version of the 64x64 skin weighting calculation."""
    samples = logs[:, inside].transpose(0, 1)
    median = torch.quantile(samples, 0.5, dim=0)
    off = logs - median[:, None, None]
    light = off.mean(0)
    colour = (off - light.unsqueeze(0)).abs().amax(0)
    inside_f = inside.to(logs.dtype)
    around = _broad_torch((light * inside_f).unsqueeze(0))[0] / (_broad_torch(inside_f.unsqueeze(0))[0] + 1e-6)
    return torch.exp(-((light - around) / ODD) ** 2 - (colour / ODD) ** 2)


def _without_colour_torch(tint, inside):
    high = tint - _broad_torch(tint)
    values = high[:, inside].transpose(0, 1)
    varies = values.std(0, unbiased=False).amax()
    return ((NO_COLOUR[1] - varies) / (NO_COLOUR[1] - NO_COLOUR[0])).clamp(0, 1)


def match_light_torch(face_t, orig_t, matte_t, amount):
    """Match broad light and tone using CHW PyTorch tensors.

    Analysis remains at the same 64x64 resolution as ``match_light``. Inputs
    may live on CPU or CUDA; a positive amount returns uint8 pixels on the
    input device.
    """
    if face_t.ndim != 3 or orig_t.ndim != 3 or matte_t.ndim != 2:
        raise ValueError("face_t and orig_t must be CHW; matte_t must be HW")
    if face_t.shape != orig_t.shape:
        raise ValueError("face_t and orig_t must have the same shape")
    device = face_t.device
    face = face_t.to(torch.float32)
    original = orig_t.to(device=device, dtype=torch.float32)
    matte = matte_t.to(device=device, dtype=torch.float32)
    cover = resize_torch(matte.unsqueeze(0), (SMALL, SMALL), "area")[0]
    inside = cover > 0.5
    amount = float(amount) * min(float(inside.sum().item()) / 100, 1)
    if amount <= 0:
        return face_t

    new_small = resize_torch(face, (SMALL, SMALL), "area")
    old_small = resize_torch(original, (SMALL, SMALL), "area")
    new_logs = torch.log(new_small + DARK)
    old_logs = torch.log(old_small + DARK)
    weight = cover * _skin_torch(new_logs, inside) * _skin_torch(old_logs, inside)
    known = torch.cat(((old_logs - new_logs) * weight.unsqueeze(0), weight.unsqueeze(0)), dim=0)
    spread = _broad_torch(known) + known.mean((1, 2), keepdim=True) * 0.05
    gain_small = (spread[:3] / (spread[3:4] + 1e-6)).clamp(-MOST, MOST) * amount
    gain = resize_torch(torch.exp(gain_small), face.shape[-2:], "bilinear")
    lit = (face + DARK) * gain - DARK

    tint = old_logs - old_logs.mean(0, keepdim=True)
    plain = _without_colour_torch(tint, inside) * amount
    if float(plain.item()) > 0:
        tone_known = torch.cat((tint * cover.unsqueeze(0), cover.unsqueeze(0)), dim=0)
        tone = _broad_torch(tone_known) + tone_known.mean((1, 2), keepdim=True) * 0.05
        tone = resize_torch(torch.exp(tone[:3] / (tone[3:4] + 1e-6)), face.shape[-2:], "bilinear")
        # cv2.COLOR_BGR2GRAY coefficients, applied to a non-negative picture.
        positive = lit.clamp_min(0)
        grey = (positive[0] * 0.114 + positive[1] * 0.587 + positive[2] * 0.299).unsqueeze(0)
        lit = (grey * tone) * plain + lit * (1 - plain)
    return lit.clamp_min(0).abs().round().clamp(0, 255).to(torch.uint8)


def match_light(face, original, matte, amount):
    """`face` in the light of `original`, both upright squares of BGR pixels.
    `matte` (0-1) tells where the new face goes, `amount` (0-1) how much changes."""
    if amount <= 0:
        return face
    if face.shape[0] >= LIGHT_GPU_MIN_SIZE and gpu_composite_available():
        try:
            device = torch.device("cuda")
            stream = getattr(_tls, "cuda_stream", None)
            if stream is None:
                stream = torch.cuda.Stream(device=device)
                _tls.cuda_stream = stream
            with torch.cuda.stream(stream), torch.inference_mode():
                face_t = torch.from_numpy(np.ascontiguousarray(face.transpose(2, 0, 1))).to(device)
                original_t = torch.from_numpy(np.ascontiguousarray(original.transpose(2, 0, 1))).to(device)
                matte_t = torch.from_numpy(np.ascontiguousarray(matte)).to(device)
                out_t = match_light_torch(face_t, original_t, matte_t, amount)
                if out_t is face_t:
                    return face
                return out_t.permute(1, 2, 0).cpu().numpy()
        except RuntimeError:
            pass

    small, size = (SMALL, SMALL), face.shape[1::-1]
    cover = cv2.resize(matte, small, interpolation=cv2.INTER_AREA)
    inside = cover > 0.5
    amount *= min(inside.sum() / 100, 1)    # a few pixels of face say little about the light
    if amount <= 0:
        return face
    new = cv2.resize(face, small, interpolation=cv2.INTER_AREA).astype(np.float32)
    old = cv2.resize(original, small, interpolation=cv2.INTER_AREA).astype(np.float32)
    new += DARK
    old += DARK
    cv2.log(new, dst=new)
    cv2.log(old, dst=old)
    weight = cover * _skin(new, inside) * _skin(old, inside)
    known = np.empty((SMALL, SMALL, 4), np.float32)
    np.subtract(old, new, out=known[:, :, :3])
    known[:, :, :3] *= weight[:, :, None]
    known[:, :, 3] = weight
    spread = _broad(known)
    spread += known.mean((0, 1)) * 0.05      # where no skin is near, that of the whole face decides
    gain = spread[:, :, :3].copy()
    np.divide(gain, spread[:, :, 3:4] + 1e-6, out=gain)
    np.clip(gain, -MOST, MOST, out=gain)
    gain *= np.float32(amount)
    cv2.exp(gain, dst=gain)
    gain = cv2.resize(gain, size, interpolation=cv2.INTER_LINEAR)
    # One working picture for all three steps: these squares are up to 1024 pixels.
    lit = cv2.add(face, (DARK, DARK, DARK, 0), dtype=cv2.CV_32F)
    cv2.multiply(lit, gain, dst=lit)
    cv2.subtract(lit, (DARK, DARK, DARK, 0), dst=lit)

    tint = old.copy()
    tint -= old.mean(2, keepdims=True)
    plain = _without_colour(tint, inside) * amount
    if plain > 0:       # an even gain cannot take the colour out of eyes and lips
        tone = np.empty((SMALL, SMALL, 4), np.float32)
        np.multiply(tint, cover[:, :, None], out=tone[:, :, :3])
        tone[:, :, 3] = cover
        tone = _broad(tone)
        tone += tone.mean((0, 1)) * 0.05
        tone_rgb = np.ascontiguousarray(tone[:, :, :3])
        np.divide(tone_rgb, tone[:, :, 3:4] + 1e-6, out=tone_rgb)
        cv2.exp(tone_rgb, dst=tone_rgb)
        tone = cv2.resize(tone_rgb, size, interpolation=cv2.INTER_LINEAR)
        grey = cv2.merge([cv2.cvtColor(cv2.max(lit, 0), cv2.COLOR_BGR2GRAY)] * 3)
        cv2.multiply(grey, tone, dst=grey)
        cv2.addWeighted(grey, plain, lit, 1 - plain, 0, dst=lit)
    return cv2.convertScaleAbs(cv2.max(lit, 0, dst=lit))
