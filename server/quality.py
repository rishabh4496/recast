"""Checks the pictures of a face set: how sharp, lit and large each face is, from which side it looks,
and whether it is a copy or may be somebody else. Nothing here changes a set.
"""
import asyncio
import math
from collections import Counter
from itertools import combinations

import cv2
import numpy as np
from fastapi import Request

from .engine import MAX_FACESET_IMAGES, read_image  # first: it makes roop importable
from roop.identity import shares

SIDE = 256            # a face is scaled to this many pixels before it is measured; 256 px counts as large
TURNED, TILTED = 20, 28   # degrees; faces differ by about 20 in how far their nose is from the eyes, which looks like a tilt
SIDEWAYS = 35         # from here on half of the face is hidden, so light and likeness say less
VIEWS = ("front", "left", "right", "up", "down")
WEIGHT = {"front": 3, "left": 2.5, "right": 2.5, "up": 1, "down": 1}  # how much each view matters for the score
VIEW_HINT = {
    "front": "looking straight at the camera",
    "left": "with the face turned to the left side of the picture",
    "right": "with the face turned to the right side of the picture",
    "up": "looking up",
    "down": "looking down",
}
REASON = {"no face": "without a face", "another person": "maybe another person", "duplicate": "duplicate",
          "blurry": "blurry", "bad light": "bad light", "too small": "face too small"}
KEEPABLE = {"blurry", "bad light", "too small"}  # weak in these ways, but still the only picture of its view
LIGHT = {"dark": ("Too dark", "A bit dark"), "burnt": ("Burnt out", "A bit bright"), "uneven": ("", "Light from one side")}

# Cosine similarity of a face to the others: the engine's own limit for "the same person" is 0.2 (roop/paint.py),
# and two photos of one person usually reach 0.5 to 0.7, a side view and a front view less.
LIKE_LOW, LIKE_HIGH = 0.0, 0.6
STRANGER, UNLIKE = 0.2, 0.35
DUPLICATE_LIKE, DUPLICATE_BITS = 0.85, 10   # near copy: alike in face, and the picture's hash differs in 10 bits at most
SAME_PHOTO = 0.97                           # only another cut of the same photo is that alike

# A head as 5 points: eyes 6.4 apart, nose tip 4.5 in front of the eye line and 3 below it, mouth 6 below and 1.5 in front.
# Turning the head moves the nose to the side; the same numbers turn that movement back into angles.
EYE_SPACING, NOSE_FORWARD, NOSE_DOWN, MOUTH_DOWN, MOUTH_FORWARD = 6.4, 4.5, 3.0, 6.0, 1.5

UNSEEN = object()   # not measured yet; a picture deleted meanwhile is left out


def add_routes(ctx):
    cache = {}  # picture id -> measure() result, or None without a face. Pictures never change under their id.

    @ctx.app.get("/api/facesets/{key}/check")
    async def check_faceset(key: str, request: Request):
        ctx.engine.require_ready()
        facesets = ctx.facesets
        with facesets.lock:
            pictures = list(ctx.find(facesets.sets, key, "face set")["pictures"])[:MAX_FACESET_IMAGES]
            kept = {picture for data in facesets.sets.values() for picture in data["pictures"]}
        for old in [picture for picture in cache if picture not in kept]:
            cache.pop(old, None)
        results = []
        for picture in pictures:
            if await request.is_disconnected():   # the page closed the set: stop here, one picture at a time
                break
            value = cache.get(picture, UNSEEN)
            if value is UNSEEN:
                value = await asyncio.to_thread(look_at, key, picture)   # one engine turn per picture
                if value is UNSEEN:
                    continue
                cache[picture] = value
            results.append((picture, value))
        with facesets.lock:
            now = set(ctx.find(facesets.sets, key, "face set")["pictures"])  # 404 when the set was deleted meanwhile
        return facesets.remember_quality(key, judge(key, [(picture, value) for picture, value in results if picture in now]))

    def look_at(key, picture):
        try:
            frame = read_image(ctx.facesets.file(key, picture).read_bytes())
        except OSError:
            return UNSEEN
        face = ctx.engine.main_face(frame) if frame is not None else None
        return None if face is None else measure(frame, face)


# ── what one picture shows ────────────────────────────────────────────────────

def measure(frame, face, identity=True):
    """Sharpness, light, size, angles and embedding of the main face in a picture. None when the box is unusable,
    or when `identity` is asked for and the face has no usable embedding.
    """
    h, w = frame.shape[:2]
    try:
        x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])
    except (TypeError, ValueError, IndexError):
        return None
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    side = max(x2 - x1, y2 - y1, 1.0)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    a, b = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    c, d = int(min(w, cx + side / 2)), int(min(h, cy + side / 2))
    if c <= a or d <= b:
        return None
    gray = cv2.resize(cv2.cvtColor(frame[b:d, a:c], cv2.COLOR_BGR2GRAY), (SIDE, SIDE), interpolation=cv2.INTER_AREA)
    parts = _light(gray)
    yaw, pitch, roll = 0.0, 0.0, 0.0
    keypoints = getattr(face, "kps", None)
    if keypoints is not None:
        try:
            points = np.asarray(keypoints, float)
            if points.ndim == 2 and points.shape[0] >= 5 and points.shape[1] >= 2 and np.isfinite(points[:5, :2]).all():
                yaw, pitch, roll = angles(points[:5, :2])
        except (TypeError, ValueError, IndexError):
            # A usable face box still gives us a crop when its landmarks are absent or malformed.
            pass
    vector = None
    if identity:
        vector = getattr(face, "normed_embedding", None)
        raw_vector = getattr(face, "embedding", None) if vector is None else vector
        if raw_vector is None:
            return None
        vector = np.array(raw_vector, np.float32).ravel()
        if vector.size == 0 or not np.isfinite(vector).all():
            return None
        norm = float(np.linalg.norm(vector))
        if not math.isfinite(norm) or norm < 1e-6:
            return None
        vector = vector / norm
    return {
        "sharp": _sharp(gray), "light": min(parts["dark"], parts["burnt"], 0.5 + parts["uneven"] / 2), "light_parts": parts,
        "size": min(1.0, side / SIDE), "yaw": yaw, "pitch": pitch, "roll": roll,
        "vector": vector, "hash": _hash(frame),
    }


def clearness(frame, face):
    """How clear the face in a picture is, 0 to 1: how much the picture may count in a face set, see roop/identity.py."""
    return _clear(measure(frame, face))


def _clear(m):
    if m is None:
        return 0.0
    # Light from one side is fine for this. A weak picture still counts a little: it may be all there is.
    return (0.3 + 0.7 * m["sharp"]) * (0.5 + 0.5 * min(m["light_parts"]["dark"], m["light_parts"]["burnt"]))


def _sharp(gray):
    """Edge strength of the face, against its own contrast, so a dark picture does not look blurred.
    Grain is smoothed away first, so it does not look sharp."""
    low, high = np.percentile(gray, [2, 98])
    soft = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.2)
    edges = float(np.percentile(np.abs(cv2.Laplacian(soft, cv2.CV_32F)), 99))
    return _scale(edges / max(float(high - low), 40), 0.02, 0.09)


def _light(gray):
    """How good the light is, 0 to 1 per part: dark, burnt out (very bright), and uneven left against right."""
    # The brightest spots tell about the light. The average would tell about the skin.
    bright, burnt = float(np.percentile(gray, 98)), float((gray >= 245).mean())
    half = gray.shape[1] // 2
    left, right = float(gray[:, :half].mean()), float(gray[:, half:].mean())
    uneven = abs(left - right) / max(left, right, 1.0)
    return {"dark": _scale(bright, 60, 130), "burnt": _scale(0.15 - burnt, 0, 0.13),
            "uneven": _scale(0.5 - uneven, 0, 0.3)}


def _hash(frame):
    """A 64-bit difference hash of the whole picture: copies and small changes keep it nearly the same."""
    small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (9, 8), interpolation=cv2.INTER_AREA)
    return sum(1 << i for i, bit in enumerate((small[:, 1:] > small[:, :-1]).ravel()) if bit)


def angles(points):
    """Yaw (+ is turned to the right side of the picture), pitch (+ looks down) and roll (+ right eye lower), in degrees.
    `points` are the 5 points: two eyes, nose tip, two mouth corners. The eyes may come in any order."""
    a, b = points[0], points[1]     # the detector names the eyes by where they are in an upright face
    middle = (a + b) / 2
    span = b - a
    distance = float(np.linalg.norm(span))
    if distance < 1e-6:
        return 0.0, 0.0, 0.0        # no face looks like this: the detector was wrong
    across = span / distance                          # along the eyes, pointing to the picture's right
    down = np.array([-across[1], across[0]])          # down the face
    nose = points[2] - middle
    sideways = float(nose @ across) / distance
    ratio = float(nose @ down) / max(float(((points[3] + points[4]) / 2 - middle) @ down), 1e-6)
    forward = ratio * MOUTH_FORWARD - NOSE_FORWARD
    tilt = (NOSE_DOWN - ratio * MOUTH_DOWN) / (forward if abs(forward) > 1e-6 else 1e-6)
    yaw = float(np.degrees(np.arctan(sideways * EYE_SPACING / NOSE_FORWARD)))
    return yaw, float(np.degrees(np.arctan(tilt))), float(np.degrees(np.arctan2(across[1], across[0])))


def view_of(yaw, pitch):
    if abs(yaw) < TURNED and abs(pitch) < TILTED:
        return "front"
    if abs(yaw) / TURNED >= abs(pitch) / TILTED:
        return "right" if yaw > 0 else "left"
    return "down" if pitch > 0 else "up"


def _scale(value, low, high):
    return float(np.clip((value - low) / (high - low), 0, 1))


# ── the set ───────────────────────────────────────────────────────────────────

def judge(key, pictures):
    """The check of a set. `pictures` is [(picture id, measure() or None)] in the order of the set."""
    faced = [(picture, m) for picture, m in pictures if m is not None]
    likeness, duplicate = _alike(faced)
    rows = [_row(picture, m, likeness.get(picture), duplicate.get(picture), len(faced)) for picture, m in pictures]
    counts = shares([m["vector"] for _, m in faced], [_clear(m) for _, m in faced]) if faced else []
    share = {picture: round(float(value), 3) for (picture, _), value in zip(faced, counts)}
    for row in rows:
        row["share"] = share.get(row["id"], 0.0)
    _keep_one_per_view(rows)
    views = {view: sum(1 for r in rows if r["view"] == view and r["grade"] != "poor") for view in VIEWS}
    return {
        "id": key, "score": _score(rows, views), "views": views, "advice": _advice(rows, views),
        "pictures": [{k: v for k, v in r.items() if k not in ("reason", "quality")} for r in rows],
    }


def _alike(faced):
    """How much each face looks like the others (0 to 1), and which pictures are near copies of a better one."""
    if not faced:
        return {}, {}
    vectors = np.stack([m["vector"] for _, m in faced])
    total = vectors.sum(axis=0)
    likeness = {}
    for (picture, _), vector in zip(faced, vectors):
        if len(faced) == 1:
            likeness[picture] = 1.0
            continue
        others = total - vector
        likeness[picture] = _scale(float(vector @ others) / max(float(np.linalg.norm(others)), 1e-6), LIKE_LOW, LIKE_HIGH)
    parent = list(range(len(faced)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    similar = vectors @ vectors.T
    for i, j in combinations(range(len(faced)), 2):
        if similar[i, j] >= SAME_PHOTO or similar[i, j] >= DUPLICATE_LIKE and bin(faced[i][1]["hash"] ^ faced[j][1]["hash"]).count("1") <= DUPLICATE_BITS:
            parent[root(j)] = root(i)
    groups = {}
    for i in range(len(faced)):
        groups.setdefault(root(i), []).append(i)
    duplicate = {}
    for members in groups.values():
        best = max(members, key=lambda i: (_quality(faced[i][1]), -i))
        for i in members:
            if i != best:
                duplicate[faced[i][0]] = faced[best][0]
    return likeness, duplicate


def _quality(m):
    """Which picture of a copy group is kept: sharpness counts most."""
    return 2 * m["sharp"] + m["light"] + m["size"]


def _row(picture, m, like, copy_of, several):
    """One picture: its grade, notes, and why it may go (`reason`)."""
    if m is None:
        return {"id": picture, "grade": "poor", "sharpness": 0.0, "light": 0.0, "size": 0.0, "yaw": 0.0, "pitch": 0.0,
                "roll": 0.0, "view": "unknown", "likeness": 0.0, "duplicate_of": None, "notes": ["No face found"],
                "reason": "no face", "quality": 0.0}
    marks = []  # (level, note, reason): level is "poor" or "ok"
    if m["sharp"] < 0.15:
        marks.append(("poor", "Blurry", "blurry"))
    elif m["sharp"] < 0.45:
        marks.append(("ok", "A bit soft", None))
    side = abs(m["yaw"]) >= SIDEWAYS
    for name, value in m["light_parts"].items():
        if name == "uneven" and side:
            continue
        if value < 0.3 and name != "uneven":    # light from one side is a matter of taste
            marks.append(("poor", LIGHT[name][0], "bad light"))
        elif value < 0.55:
            marks.append(("ok", LIGHT[name][1], None))
    if m["size"] < 0.4:
        marks.append(("poor", "Face too small", "too small"))
    elif m["size"] < 0.85:
        marks.append(("ok", "Face a bit small", None))
    ease = 0.1 if side else 0
    alike = LIKE_LOW + like * (LIKE_HIGH - LIKE_LOW)
    if several > 2 and alike < STRANGER - ease:     # of two pictures nobody knows which one is wrong
        marks.append(("poor", "May be another person", "another person"))
    elif several > 1 and alike < UNLIKE - ease:
        marks.append(("ok", "Looks a bit different", None))
    if copy_of is not None:
        marks.append(("poor", "Same as another picture", "duplicate"))
    poor_reasons = [reason for level, _, reason in marks if level == "poor"]
    reason = next((r for r in poor_reasons if r not in KEEPABLE), poor_reasons[0] if poor_reasons else None)
    grade = "poor" if poor_reasons else "ok" if marks else "good"
    return {"id": picture, "grade": grade, "sharpness": round(m["sharp"], 2), "light": round(m["light"], 2),
            "size": round(m["size"], 2), "yaw": round(m["yaw"], 1) + 0.0, "pitch": round(m["pitch"], 1) + 0.0, "roll": round(m["roll"], 1) + 0.0,
            "view": view_of(m["yaw"], m["pitch"]), "likeness": round(like, 2), "duplicate_of": copy_of,
            "notes": [note for _, note, _ in marks],
            "reason": reason, "quality": _quality(m)}


def _keep_one_per_view(rows):
    """A view must not lose its last picture by removing the weak ones: its best weak picture stays, marked ok."""
    for view in VIEWS:
        mates = [r for r in rows if r["view"] == view]
        if not mates or any(r["grade"] != "poor" for r in mates):
            continue
        kept = [r for r in mates if r["reason"] in KEEPABLE]
        if kept:
            best = max(kept, key=lambda r: r["quality"])
            best.update(grade="ok", reason=None, notes=best["notes"] + ["Only picture of this view, kept"])


def _score(rows, views):
    """0 to 100: about 5 clear pictures, the views (front, left and right most), and few weak pictures."""
    good = sum(r["grade"] == "good" for r in rows)
    ok = sum(r["grade"] == "ok" for r in rows)
    count = min(good + 0.5 * ok, 5) / 5
    cover = sum(WEIGHT[view] for view in VIEWS if views[view]) / sum(WEIGHT.values())
    quality = good / len(rows) if rows else 0
    return round(100 * (0.45 * count + 0.4 * cover + 0.15 * quality))


def _advice(rows, views):
    """Most useful first: the views that are missing, too few clear pictures, what to remove, then up and down."""
    if not rows:
        return ["Add a few clear pictures of this person to start."]
    advice = []
    good = sum(r["grade"] == "good" for r in rows)
    for view in ("front", "left", "right"):
        if not views[view]:
            advice.append(f"Add a picture {VIEW_HINT[view]}.")
    if good < 5:
        advice.append(f"Add {5 - good} more clear {'picture' if 5 - good == 1 else 'pictures'}: five make a good set.")
    weak = [r for r in rows if r["grade"] == "poor"]
    if weak:
        reasons = Counter(r["reason"] for r in weak)
        listed = ", ".join(f"{count} {REASON[reason]}" for reason, count in reasons.most_common())
        advice.append(f"Remove {len(weak)} weak {'picture' if len(weak) == 1 else 'pictures'}: {listed}.")
    for view in ("up", "down"):
        if not views[view]:
            advice.append(f"Add a picture {VIEW_HINT[view]}, if you can. It helps a little.")
    return advice or ["This set looks good. Nothing to add or remove."]
