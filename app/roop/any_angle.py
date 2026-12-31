"""Find and measure faces at any angle.

The detector and the models behind it only work well on upright faces, so every
face goes through two steps:

1. Scan: a large detector that knows turned faces looks once at a small copy of
   the frame and says where a face could be. Without its file the small detector
   looks at it turned by 0, 90, 180 and 270 degrees: any face is within 45
   degrees of upright in one of them.
2. Measure: each hit is cut out turned upright and at one fixed size, straight
   from the full frame, and detected again there. That gives landmarks that do
   not depend on how the head is turned in the picture or how big it is, and
   rejects things that only look like a face from one side.

All coordinates are returned in the original frame.
"""
import cv2
import numpy as np
from insightface.app.common import Face

SCAN = 640                 # detector input for the whole frame
CLOSE_UP_BORDER = 0.6      # border, relative to the longer side, for faces that fill the frame
CLOSE_UP_SCAN = 320        # a face like that needs no more than this
CLOSE_UP_SIZE = 0.3        # a face with a box this large, relative to the shorter side, leaves no room for one
TURNED_MIN_SCORE = 0.6     # the turned views need more confidence
TURNED_MAX_ROLL = 70.0     # and a face that looks upright in them
ROLL_PENALTY = 0.3         # quality = score - penalty * |roll| / 90

SCANNER_SHARE = 0.6        # the large detector may be this unsure: every hit is measured anyway

CROP = 384                 # upright cut-out: the face takes about half of it
FACE_SCALE = 1.75          # size of the 112 px ArcFace template inside the cut-out
CONFIRM = 0.6              # share of the detection threshold needed in the cut-out
LEAST = 0.25               # but never less than this, or a blurred light counts as a face
SIDEWAYS = (45.0, 65.0)    # yaw over which the 68 landmarks lose their say to the detector
MIRROR_SKIP_SCORE = 0.9    # a canonical, very sure frontal crop needs no second detector pass
MIRROR_SKIP_ROLL = 3.0
MIRROR_SKIP_YAW = 8.0

TEMPLATE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                     [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float64)
_TEMPLATE_EYE_SPAN = float(TEMPLATE[1, 0] - TEMPLATE[0, 0])
_TEMPLATE_MOUTH_SPAN = float(TEMPLATE[4, 0] - TEMPLATE[3, 0])
_PROFILE_MAX_SHIFT = 14.0
_CROP_TEMPLATE = (TEMPLATE - 56) * FACE_SCALE + CROP / 2


# ── geometry ─────────────────────────────────────────────────────────────────
def similarity(points, template):
    """Least-squares scale, rotation and shift (never a mirror image) as a 2x3 matrix."""
    p, q = np.asarray(points, np.float64), np.asarray(template, np.float64)
    pc, qc = p.mean(0), q.mean(0)
    x, y = p - pc, q - qc
    size = (x ** 2).sum()
    if size < 1e-9:
        return np.array([[1.0, 0, qc[0] - pc[0]], [0, 1.0, qc[1] - pc[1]]])
    a = (x * y).sum() / size
    b = (x[:, 0] * y[:, 1] - x[:, 1] * y[:, 0]).sum() / size
    m = np.array([[a, -b], [b, a]])
    return np.hstack([m, (qc - m @ pc)[:, None]])


def scale_of(matrix):
    return float(np.hypot(matrix[0, 0], matrix[1, 0]))


def roll_of(matrix):
    """Degrees the matrix turns the picture clockwise on screen."""
    return float(np.degrees(np.arctan2(matrix[1, 0], matrix[0, 0])))


def move(points, matrix):
    points = np.asarray(points, np.float64)
    return points @ matrix[:, :2].T + matrix[:, 2]


def warp_shrinking(image, matrix, size, border=cv2.BORDER_CONSTANT):
    """warpAffine that averages when it shrinks. Plain bilinear sampling skips
    pixels then, which shimmers from frame to frame."""
    scale = scale_of(matrix)
    if scale >= 0.6:
        return cv2.warpAffine(image, matrix, size, borderMode=border)
    # Only the part of the picture that lands in the result matters.
    back = cv2.invertAffineTransform(matrix)
    corners = move([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]], back)
    h, w = image.shape[:2]
    margin = 2 / scale
    x0, y0 = np.clip(np.floor(corners.min(0) - margin), 0, [w - 1, h - 1]).astype(int)
    x1, y1 = np.clip(np.ceil(corners.max(0) + margin), [x0 + 1, y0 + 1], [w, h]).astype(int)
    part = image[y0:y1, x0:x1]
    new_w, new_h = max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale))
    small = cv2.resize(part, (new_w, new_h), interpolation=cv2.INTER_AREA)
    fx, fy = (x1 - x0) / new_w, (y1 - y0) / new_h
    # small pixel centre -> full pixel centre
    grow = np.array([[fx, 0, x0 + fx / 2 - 0.5], [0, fy, y0 + fy / 2 - 0.5], [0, 0, 1]])
    return cv2.warpAffine(small, (np.vstack([matrix, [0, 0, 1]]) @ grow)[:2], size, borderMode=border)


# ── detector ─────────────────────────────────────────────────────────────────
# Side of the box against the size of the template fitted to the five points.
# Faces at any angle measured 1.9 to 4.8. Points in a heap or a line fit badly
# and give more than 10: a ghost that the detector sees inside a real face.
LARGEST_BOX = 7


def _detect(model, image, threshold):
    """[(score, box, five points)], best first, in pixels of `image` (sides are multiples of 32)."""
    scores, boxes, points = (np.concatenate(part) for part in model.forward(image, threshold))
    if not len(scores):
        return []
    scores = scores.ravel()
    order = scores.argsort()[::-1]
    keep = model.nms(np.column_stack([boxes, scores])[order])
    return [(float(scores[i]), boxes[i].astype(np.float64), points[i].astype(np.float64)) for i in order[keep]]


def _scan(model, frame, border, threshold, side=SCAN, views=4, cancelled=None):
    """Hits of the turned views in frame coordinates: (strong ones, uncertain ones)."""
    h, w = frame.shape[:2]
    longest = max(h, w)
    fit = side / (longest * (1 + 2 * border))
    small_w, small_h = max(1, round(w * fit)), max(1, round(h * fit))
    small = cv2.resize(frame, (small_w, small_h), interpolation=cv2.INTER_AREA if fit < 0.5 else cv2.INTER_LINEAR)
    x0, y0 = ((side - small_w) // 2, (side - small_h) // 2) if border else (0, 0)
    square = np.zeros((side, side, 3), np.uint8)
    square[y0:y0 + small_h, x0:x0 + small_w] = small

    strong, weak = [], []
    for turns in range(views):
        # ONNX inference itself cannot be interrupted. Check between views so
        # an obsolete interactive preview does not keep scanning the rest of
        # the frame after the user has moved on.
        if cancelled is not None and cancelled():
            break
        view = np.ascontiguousarray(np.rot90(square, turns)) if turns else square
        for score, _, points in _detect(model, view, threshold):
            roll = abs(roll_of(similarity(points, TEMPLATE)))
            for _ in range(turns):  # undo one counter-clockwise quarter turn at a time
                points = np.column_stack([side - 1 - points[:, 1], points[:, 0]])
            points = (points - [x0, y0]) * [w / small_w, h / small_h]
            centre = points.mean(0)
            if border and not (0 <= centre[0] < w and 0 <= centre[1] < h):
                continue
            hit = (score - ROLL_PENALTY * min(roll, 90) / 90, points)
            sure = turns == 0 or (score >= max(threshold, TURNED_MIN_SCORE) and roll <= TURNED_MAX_ROLL)
            (strong if sure else weak).append(hit)
        if turns == 0 and strong and getattr(model, 'stop_after_upright', False):
            break
    return strong, weak


class _UprightFirst:
    """Let a clear upright hit end the broad detector's otherwise four-view scan."""

    stop_after_upright = True

    def __init__(self, model):
        self.model = model

    def forward(self, image, threshold):
        return self.model.forward(image, threshold)

    def nms(self, boxes):
        return self.model.nms(boxes)


def _same_place(a, b):
    """Whether two sets of five points sit on the same face."""
    size = min(np.ptp(a, 0).max(), np.ptp(b, 0).max())
    return np.hypot(*(a.mean(0) - b.mean(0))) < 0.75 * size


def _overlap(a, b):
    """Shared part of two boxes, 1 when they are the same."""
    sides = np.clip(np.minimum(a[2:4], b[2:4]) - np.maximum(a[:2], b[:2]), 0, None)
    shared = sides.prod()
    return shared / max((a[2:4] - a[:2]).prod() + (b[2:4] - b[:2]).prod() - shared, 1e-6)


def _best_per_place(hits):
    kept = []
    for quality, points in sorted(hits, key=lambda hit: -hit[0]):
        if not any(_same_place(points, other) for other in kept):
            kept.append(points)
    return kept


# ── measuring ────────────────────────────────────────────────────────────────
def measure(analyser, frame, points, threshold, skip=(), cancelled=None,
            cached_embedding=None, cached_normed_embedding=None, expected_score=None):
    """The face near `points`, measured upright, or None if there is none."""
    model = analyser.det_model
    seed_points = np.asarray(points, dtype=np.float64).copy()
    enough = max(threshold * CONFIRM, min(threshold, LEAST))
    multiple_in_crop = False
    for attempt in range(3):
        if cancelled is not None and cancelled():
            return None
        matrix = similarity(points, _CROP_TEMPLATE)
        if not 1e-3 < scale_of(matrix) < 100:
            return None
        crop = warp_shrinking(frame, matrix, (CROP, CROP))
        raw_hits = _detect(model, crop, enough)
        if len(raw_hits) > 1:
            multiple_in_crop = True
        hits = [hit for hit in raw_hits
                if _same_place(hit[2], _CROP_TEMPLATE)]
        if cancelled is not None and cancelled():
            return None
        if not hits:
            return None
        score, box, found = max(hits, key=lambda hit: hit[0])
        step = similarity(found, _CROP_TEMPLATE)
        back = cv2.invertAffineTransform(matrix)
        points = move(found, back)
        if abs(roll_of(step)) < 8 and 0.85 < scale_of(step) < 1.18:
            break
    fitted = scale_of(similarity(_CROP_TEMPLATE, found)) * np.ptp(_CROP_TEMPLATE, 0).max()
    if max(box[2:4] - box[:2]) > LARGEST_BOX * fitted:
        return None

    # A canonical, high-confidence frontal result is already a strong confirmation.
    # Keep the mirrored check for profiles, tilt, low confidence and asymmetry.
    candidate_yaw = _kps_yaw(found)
    mirror_is_redundant = _mirror_is_redundant(score, found, threshold)
    mirrored = None if mirror_is_redundant else _with_mirror(model, crop, found, enough)
    if cancelled is not None and cancelled():
        return None
    if not mirror_is_redundant and mirrored is None and score < TURNED_MIN_SCORE * threshold / 0.5:
        return None     # an ear or a hand looks like a face from one side only
    found = found if mirrored is None else mirrored
    visible = _visible(found)
    if not visible:
        return None
    outline = _outline(analyser, crop) if cancelled is None or not cancelled() else None
    if cancelled is not None and cancelled():
        return None
    if outline is not None:
        other = five_of(outline)
        if _outline_fits(found, outline, other):
            low, high = SIDEWAYS
            yaw = max(abs(yaw_of(outline)), _kps_yaw(found))
            share = 0.5 * np.clip((high - yaw) / (high - low), 0, 1)
            apart = abs(np.log(scale_of(similarity(other, TEMPLATE)) / scale_of(similarity(found, TEMPLATE))))
            share *= np.clip((0.2 - apart) / 0.12, 0, 1)
            found = found * (1 - share) + other * share
        else:
            outline = None
    points = move(found, back)
    face = Face(bbox=box.astype(np.float32), kps=found.astype(np.float32), det_score=score, visible=visible)
    skip_names = set(skip)
    skip_recognition = 'recognition' in skip_names
    if skip_recognition and cached_embedding is not None:
        expected = float(expected_score) if expected_score is not None else None
        confidence_drop = expected is not None and score < expected * 0.8
        input_align = similarity(seed_points, TEMPLATE)
        output_align = similarity(points, TEMPLATE)
        input_scale = scale_of(input_align)
        output_scale = scale_of(output_align)
        expected_size = 112 / max(input_scale, 1e-6)
        observed_size = 112 / max(output_scale, 1e-6)
        area_jump = abs((observed_size / max(expected_size, 1e-6)) ** 2 - 1) > 0.25
        position_jump = np.hypot(*(points.mean(0) - seed_points.mean(0))) > 0.25 * expected_size
        roll_jump = abs((roll_of(output_align) - roll_of(input_align) + 180.0) % 360.0 - 180.0) > 12.0
        pose_yaw = max(candidate_yaw, _kps_yaw(found),
                       abs(yaw_of(outline)) if outline is not None else 0.0)
        if multiple_in_crop or confidence_drop or area_jump or position_jump or roll_jump or pose_yaw >= 18.0:
            skip_recognition = False
    if not skip_recognition:
        skip_names.discard('recognition')
    for name, other in analyser.models.items():
        if name != 'detection' and name not in skip_names:
            if cancelled is not None and cancelled():
                return None
            other.get(crop, face)
            if cancelled is not None and cancelled():
                return None
    if skip_recognition and cached_embedding is not None:
        face.embedding = np.asarray(cached_embedding).copy()
        # InsightFace exposes normed_embedding as a property of embedding.
        # Keeping both cached vectors in the track still avoids recomputing it
        # elsewhere, while setting embedding restores the same Face API here.
        face['_recognition_skipped'] = True
    corners = move([[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]], back)
    face.bbox = np.concatenate([corners.min(0), corners.max(0)]).astype(np.float32)
    face.kps = points.astype(np.float32)
    if outline is not None:
        face.landmark_68 = move(outline, back).astype(np.float32)
        face.pose = np.array([0, yaw_of(outline), 0])
    if face.landmark_2d_106 is not None:
        face.landmark_2d_106 = move(face.landmark_2d_106, back).astype(np.float32)
    if face.landmark_3d_68 is not None:
        solid = face.landmark_3d_68
        face.landmark_3d_68 = np.column_stack([move(solid[:, :2], back), solid[:, 2] * scale_of(back)]).astype(np.float32)
    return face


def _mirror_is_redundant(score, found, threshold=0.5):
    """Whether the crop detector has an exceptionally clear frontal result."""
    if score < max(MIRROR_SKIP_SCORE, TURNED_MIN_SCORE * threshold / 0.5):
        return False
    align = similarity(found, _CROP_TEMPLATE)
    if abs(roll_of(align)) > MIRROR_SKIP_ROLL or _kps_yaw(found) > MIRROR_SKIP_YAW:
        return False
    # A noticeably off-centre crop is ambiguous even when its five points look frontal.
    return np.hypot(*(np.asarray(found).mean(0) - _CROP_TEMPLATE.mean(0))) <= 1.0


def _with_mirror(model, crop, found, threshold):
    """`found` averaged with what the detector sees in the mirrored cut-out, None if it does not agree."""
    hits = [points for _, _, points in _detect(model, np.ascontiguousarray(crop[:, ::-1]), threshold)]
    hits = [np.column_stack([CROP - 1 - p[:, 0], p[:, 1]])[[1, 0, 2, 4, 3]] for p in hits]
    apart = [np.hypot(*(p - found).T).mean() for p in hits]
    if not hits or min(apart) > 0.1 * 112 * FACE_SCALE:
        return None
    return (found + hits[int(np.argmin(apart))]) / 2


def _visible(points):
    """1 up to a full profile, falling to 0 while the head turns further away.

    From there on the detector still reports a face, but only cheek and ear are
    left of it, and a swap would paint an eye onto them. Both eyes are then in
    the same place and the nose hardly sticks out in front of them any more.
    """
    upright = move(points, similarity(points, TEMPLATE))
    nose = upright[2, 0] - upright[[0, 1], 0].mean()
    eyes = (upright[1, 0] - upright[0, 0]) * np.sign(nose)
    return float(max(np.clip((abs(nose) - 10.5) / 2, 0, 1), np.clip((abs(eyes) - 5) / 5, 0, 1)))


def _kps_yaw(points):
    """Approximate yaw magnitude (degrees) from 5-point foreshortening."""
    upright = move(points, similarity(points, TEMPLATE))
    nose_off = abs(float(upright[2, 0] - 0.5 * (upright[0, 0] + upright[1, 0])))
    if nose_off <= 4.0:
        return 0.0
    eye_span = abs(float(upright[1, 0] - upright[0, 0]))
    yaw = float(np.degrees(np.arccos(np.clip(eye_span / _TEMPLATE_EYE_SPAN, 0.0, 1.0))))
    return yaw * float(np.clip((nose_off - 4.0) / 4.0, 0.0, 1.0))


def _outline_fits(found, outline, other):
    """Whether the 68-landmark outline agrees with the 5-point detector well enough to keep."""
    errors = np.hypot(*(other - found).T)
    limit = 112 * FACE_SCALE
    if errors.mean() >= 0.15 * limit or errors.max() >= 0.22 * limit:
        return False
    align = similarity(found, TEMPLATE)
    f_up = move(found, align)
    o_up = move(other, align)
    f_eye = abs(float(f_up[1, 0] - f_up[0, 0]))
    f_mouth = abs(float(f_up[4, 0] - f_up[3, 0]))
    f_nose = abs(float(f_up[2, 0] - 0.5 * (f_up[0, 0] + f_up[1, 0])))
    # In deep profile the 68-point landmarker often collapses toward a frontal mesh,
    # twisting roll or pulling the visible mouth corner backward onto the cheek.
    if f_eye < 14.0 and f_nose > 9.0:
        o_eye = abs(float(o_up[1, 0] - o_up[0, 0]))
        o_mouth = abs(float(o_up[4, 0] - o_up[3, 0]))
        roll_diff = abs((roll_of(similarity(other, TEMPLATE)) - roll_of(align) + 180.0) % 360.0 - 180.0)
        if (o_eye > f_eye + 8.0 or o_mouth > f_mouth + 8.0
                or abs(yaw_of(outline)) < 38.0 or roll_diff > 12.0):
            return False
    return True


def profile_offset(points, align=None):
    """Horizontal shift in 112-px template space correcting 5-point Umeyama bias on deep profiles.

    In a steep side profile the occluded eye and mouth corner collapse onto the visible side,
    pulling the 5-point similarity fit toward the crop centre. Swap models then see cheek skin
    in the frontal eye/mouth slots and hallucinate a shifted 3/4 nose and lips onto the cheek.
    Shifting the crop smoothly back toward the visible eye/mouth template side keeps the profile
    aligned without changing frontal or moderate-angle crops (returns 0.0 for them).
    """
    pts = np.asarray(points, dtype=np.float64)
    if pts.shape != (5, 2):
        return 0.0
    if align is None:
        align = similarity(pts, TEMPLATE)
    up = move(pts, align)
    eye_mid = 0.5 * (float(up[0, 0]) + float(up[1, 0]))
    nose_off = float(up[2, 0]) - eye_mid
    if abs(nose_off) <= 5.0:
        return 0.0
    eye_span = abs(float(up[1, 0]) - float(up[0, 0]))
    mouth_span = abs(float(up[4, 0]) - float(up[3, 0]))
    span = 0.5 * (eye_span / _TEMPLATE_EYE_SPAN + mouth_span / _TEMPLATE_MOUTH_SPAN)
    w_span = float(np.clip((0.55 - span) / 0.40, 0.0, 1.0))
    w_nose = float(np.clip((abs(nose_off) - 5.0) / 6.0, 0.0, 1.0))
    weight = w_span * w_nose
    if weight <= 0.0:
        return 0.0
    if nose_off > 0.0:
        excess = 0.5 * ((float(up[0, 0]) - float(TEMPLATE[0, 0])) + (float(up[3, 0]) - float(TEMPLATE[3, 0])))
        dx = -weight * max(0.0, excess)
    else:
        excess = 0.5 * ((float(TEMPLATE[1, 0]) - float(up[1, 0])) + (float(TEMPLATE[4, 0]) - float(up[4, 0])))
        dx = weight * max(0.0, excess)
    return float(np.clip(dx, -_PROFILE_MAX_SHIFT, _PROFILE_MAX_SHIFT))


def _outline(analyser, crop):
    """68 landmarks (iBUG order) in the pixels of the upright cut-out, or None."""
    model = getattr(analyser, 'landmarker', None)
    if model is None:
        return None
    small = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_AREA)
    picture = (small[:, :, ::-1].astype(np.float32) / 127.5 - 1).transpose(2, 0, 1)[None]
    points = model.run(None, {model.get_inputs()[0].name: picture})[0][0].astype(np.float64)
    return points * CROP - 0.5


def five_of(outline):
    """Eye centres, nose tip and mouth corners out of 68 landmarks."""
    return np.array([outline[36:42].mean(0), outline[42:48].mean(0), outline[30], outline[48], outline[54]])


def yaw_of(outline):
    """Rough degrees an upright face is turned to the side, + is towards the right of the picture.

    The nose reaches the outline of the cheek at about 60 degrees, so more than
    that cannot be told apart. The scale was measured on a turning 3D head.
    """
    left, right = outline[:17, 0].min(), outline[:17, 0].max()
    nose = (outline[30, 0] - left) / max(right - left, 1e-6)
    return float(np.degrees(np.arcsin(np.clip(2 * nose - 1, -1, 1)))) * 0.7


def anyone(analyser, frame, threshold, turned=True):
    """Whether the detector sees a face: True, False, or None when it only has
    doubtful hits. Much cheaper than `find_faces`, nothing is measured, and the
    first sure hit ends the search."""
    doubt = False
    # upright, then a face that fills the frame, then turned: the last two at
    # half the size, which is a quarter of the work and enough to say "look closer"
    for border, side, views in ((0, SCAN, 1), (CLOSE_UP_BORDER, SCAN // 2, 1), (0, SCAN // 2, 4)):
        if views > 1 and not turned:
            continue
        strong, weak = _scan(analyser.det_model, frame, border, threshold, side=side, views=views)
        if strong:
            return True
        doubt = doubt or bool(weak)
    return None if doubt else False


def find_faces(analyser, frame, threshold, lenient=False, skip=(), side_by_side=map, cancelled=None):
    """All faces from left to right. `lenient` also accepts less certain sideways hits."""
    scanner, guesses = getattr(analyser, 'scanner', None), []
    for border in (0, CLOSE_UP_BORDER):
        if cancelled is not None and cancelled():
            return []
        if scanner is not None:
            if cancelled is None:
                strong, weak = _scan(scanner, frame, border, threshold * SCANNER_SHARE, views=1)
            else:
                strong, weak = _scan(scanner, frame, border, threshold * SCANNER_SHARE, views=1, cancelled=cancelled)
        else:
            # The broad detector still gets turned views when an upright pass
            # misses, but a strong upright hit makes the other three views redundant.
            primary = _UprightFirst(analyser.det_model)
            if cancelled is None:
                strong, weak = _scan(primary, frame, border, threshold)
            else:
                strong, weak = _scan(primary, frame, border, threshold, cancelled=cancelled)
        if cancelled is not None and cancelled():
            return []
        guesses += weak
        if cancelled is None:
            faces = _measured(analyser, frame, strong, threshold, skip, side_by_side)
        else:
            faces = _measured(analyser, frame, strong, threshold, skip, side_by_side, cancelled=cancelled)
        if cancelled is not None and cancelled():
            return []
        if faces:
            if border:
                return faces
            if cancelled is None:
                return _with_close_up(analyser, frame, faces, threshold, skip, side_by_side)
            return _with_close_up(analyser, frame, faces, threshold, skip, side_by_side, cancelled=cancelled)
        if scanner is None and strong:
            # An upright scanner hit that failed close-up validation leaves the
            # expected face missing, so spend the turned-view retry here.
            if cancelled is not None and cancelled():
                return []
            if cancelled is None:
                turned_strong, turned_weak = _scan(analyser.det_model, frame, border, threshold)
            else:
                turned_strong, turned_weak = _scan(analyser.det_model, frame, border, threshold, cancelled=cancelled)
            guesses += turned_weak
            if cancelled is None:
                faces = _measured(analyser, frame, turned_strong, threshold, skip, side_by_side)
            else:
                faces = _measured(analyser, frame, turned_strong, threshold, skip, side_by_side, cancelled=cancelled)
            if faces:
                if border:
                    return faces
                if cancelled is None:
                    return _with_close_up(analyser, frame, faces, threshold, skip, side_by_side)
                return _with_close_up(analyser, frame, faces, threshold, skip, side_by_side, cancelled=cancelled)
    if not lenient:
        return []
    if scanner is not None:     # the turned views of the other detector are one more chance
        if cancelled is not None and cancelled():
            return []
        if cancelled is None:
            guesses = sum(_scan(analyser.det_model, frame, 0, threshold), [])
        else:
            guesses = sum(_scan(analyser.det_model, frame, 0, threshold, cancelled=cancelled), [])
    if cancelled is None:
        return _measured(analyser, frame, guesses, threshold, skip, side_by_side)
    if cancelled():
        return []
    return _measured(analyser, frame, guesses, threshold, skip, side_by_side, cancelled=cancelled)


def _with_close_up(analyser, frame, faces, threshold, skip, side_by_side=map, cancelled=None):
    """The detector can miss a face that fills the frame and see only an ear, or somebody small behind it.
    When all faces are small, one quick look with a border around the frame tells."""
    room = CLOSE_UP_SIZE * min(frame.shape[:2])
    if max(np.ptp(face.bbox.reshape(2, 2), 0).max() for face in faces) >= room:
        return faces
    if cancelled is None:
        strong, _ = _scan(analyser.det_model, frame, CLOSE_UP_BORDER, threshold, CLOSE_UP_SCAN)
        large_faces = _measured(analyser, frame, strong, threshold, skip, side_by_side)
    else:
        if cancelled():
            return []
        strong, _ = _scan(analyser.det_model, frame, CLOSE_UP_BORDER, threshold, CLOSE_UP_SCAN, cancelled=cancelled)
        if cancelled():
            return []
        large_faces = _measured(analyser, frame, strong, threshold, skip, side_by_side, cancelled=cancelled)
    large = [face for face in large_faces
             if np.ptp(face.bbox.reshape(2, 2), 0).max() >= room]
    # The large face comes first: what was seen in it, or uncertainly at its edge, like the ear, goes.
    kept = large + [face for face in faces if not any(
        _covered(face.bbox, other.bbox) > (0.5 if face.det_score >= TURNED_MIN_SCORE else 0) for other in large)]
    return sorted(_one_per_head(kept), key=lambda face: face.bbox[0])


def _covered(small, large):
    """The part of one box that lies in the other."""
    sides = np.clip(np.minimum(small[2:4], large[2:4]) - np.maximum(small[:2], large[:2]), 0, None)
    return sides.prod() / max((small[2:4] - small[:2]).prod(), 1e-6)


def _measured(analyser, frame, hits, threshold, skip, side_by_side=map, cancelled=None):
    if cancelled is None:
        faces = list(side_by_side(lambda points: measure(analyser, frame, points, threshold, skip), _best_per_place(hits)))
    else:
        faces = []
        for points in _best_per_place(hits):
            if cancelled():
                break
            face = measure(analyser, frame, points, threshold, skip, cancelled=cancelled)
            if cancelled():
                break
            if face is not None:
                faces.append(face)
    return sorted(_one_per_head([face for face in faces if face is not None]), key=lambda face: face.bbox[0])


def _one_per_head(faces):
    """The first face of those that lie on each other, so the best hit of the scan.
    Sometimes the detector also sees a tilted face within a real one. Its score
    in the close-up can be the higher one, which is why that does not count."""
    kept = []
    for face in faces:
        if not any(_same_place(face.kps, other.kps) or _overlap(face.bbox, other.bbox) > 0.6 for other in kept):
            kept.append(face)
    return kept
