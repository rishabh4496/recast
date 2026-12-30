"""Bring the light and skin tone of the scene onto a new face.

Swap models paint the new face a little in the light of their training
pictures: too even, too bright, or in colour in a film without any. Both faces
lie in the same upright square, so their skin can be compared place by place.
Only the broad differences are taken over, as a gain for each colour, which is
how light works: texture, make-up and the shape of the new face stay.
"""
import cv2
import numpy as np

SMALL = 64              # size in pixels of the face in which light is compared
BROAD = 7.0             # spread in those pixels: less would copy the features of the old face
ODD = 0.45              # how far (natural logarithm) from the skin around it a pixel may be and count as skin
MOST = 0.75             # largest change (natural logarithm) of a colour
DARK = 8.0              # added to colours (0-255), or noise in the dark would count as a large difference
NO_COLOUR = 0.04, 0.065     # how much the colour varies in a face: below the first it is a film without colour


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


def match_light(face, original, matte, amount):
    """`face` in the light of `original`, both upright squares of BGR pixels.
    `matte` (0-1) tells where the new face goes, `amount` (0-1) how much changes."""
    small, size = (SMALL, SMALL), face.shape[1::-1]
    cover = cv2.resize(matte, small, interpolation=cv2.INTER_AREA)
    inside = cover > 0.5
    amount *= min(inside.sum() / 100, 1)    # a few pixels of face say little about the light
    if amount <= 0:
        return face
    new, old = (cv2.log(cv2.resize(picture, small, interpolation=cv2.INTER_AREA).astype(np.float32) + DARK) for picture in (face, original))
    weight = cover * _skin(new, inside) * _skin(old, inside)
    known = np.dstack([(old - new) * weight[:, :, None], weight]).astype(np.float32)
    spread = _broad(known) + known.mean((0, 1)) * 0.05      # where no skin is near, that of the whole face decides
    gain = np.clip(spread[:, :, :3] / (spread[:, :, 3:] + 1e-6), -MOST, MOST) * np.float32(amount)
    gain = cv2.resize(cv2.exp(gain), size, interpolation=cv2.INTER_LINEAR)
    # One working picture for all three steps: these squares are up to 1024 pixels.
    lit = cv2.add(face, (DARK, DARK, DARK, 0), dtype=cv2.CV_32F)
    cv2.multiply(lit, gain, dst=lit)
    cv2.subtract(lit, (DARK, DARK, DARK, 0), dst=lit)

    tint = old - old.mean(2, keepdims=True)
    plain = _without_colour(tint, inside) * amount
    if plain > 0:       # an even gain cannot take the colour out of eyes and lips
        tone = np.dstack([tint * cover[:, :, None], cover]).astype(np.float32)
        tone = _broad(tone) + tone.mean((0, 1)) * 0.05
        tone = cv2.resize(cv2.exp(tone[:, :, :3] / (tone[:, :, 3:] + 1e-6)), size, interpolation=cv2.INTER_LINEAR)
        grey = cv2.merge([cv2.cvtColor(cv2.max(lit, 0), cv2.COLOR_BGR2GRAY)] * 3)
        lit = cv2.addWeighted(cv2.multiply(grey, tone), plain, lit, 1 - plain, 0)
    return cv2.convertScaleAbs(cv2.max(lit, 0, dst=lit))
