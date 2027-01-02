"""Zero-model expression, blink, and open-mouth preservation in upright face space.

All three passes operate directly on the already-aligned `(size, size)` face
crops inside `ProcessMgr.paste_face` with zero extra neural network calls:

1. `preserve_relief`: mid-frequency luminance band-pass transfer (DoG at 128 px)
   with dead-zone and eye/nose/mouth identity guards so dynamic creases
   (smile folds, crow's feet, brow furrows, forehead-kiss contact shadows)
   survive swapping and enhancement. Runs before `steady()` for temporal smoothness.
2. `preserve_blinks`: per-eye closed-eyelid restoration using 68/106-pt Eye Aspect
   Ratio on frontal/3-4 faces and a `kps`-anchored sclera-hallucination detector
   on steep side profiles. Runs after GPEN and `steady()` so 3-frame blinks and
   closed-eye profiles are never painted open or smeared.
3. `preserve_open_mouth`: ROI-only inner-mouth cavity blend gated strictly on
   genuinely open mouths (`inner_mar > 0.16`), eroded inside the inner-lip ring
   so outer lips and lipstick stay untouched. Runs after `steady()` so fast
   talking/laughing mouth openings stay crisp.
"""
import cv2
import numpy as np

# Standard iBUG 68-point indices (HRFFA default landmarker)
_R_EYE_68 = [36, 37, 38, 39, 40, 41]
_L_EYE_68 = [42, 43, 44, 45, 46, 47]
_INNER_MOUTH_68 = [60, 61, 62, 63, 64, 65, 66, 67]
_NOSE_68 = [27, 28, 29, 30, 31, 32, 33, 34, 35]

# Verified InsightFace buffalo_l 106-point indices
_R_EYE_106 = [35, 41, 40, 42, 39, 37, 33, 36]
_L_EYE_106 = [89, 95, 94, 96, 93, 91, 87, 90]
_INNER_MOUTH_106 = [65, 66, 62, 70, 69, 57, 60, 54]
_NOSE_106 = [72, 76, 77, 78, 79, 80, 85, 84, 83, 82]

_RELIEF_SIZE = 128
_RELIEF_STRENGTH = 0.38
_RELIEF_DEADZONE = 2.5
_RELIEF_CLAMP = 18.0


def _landmark_groups(lm):
    """Return eye/mouth/nose index sets for 68-pt or 106-pt landmarks, or None."""
    if lm is None:
        return None
    n = len(lm)
    if n == 68:
        return {
            'r_eye': (_R_EYE_68, (36, 39), [37, 38], [41, 40]),
            'l_eye': (_L_EYE_68, (42, 45), [43, 44], [47, 46]),
            'inner_mouth': _INNER_MOUTH_68,
            'mouth_corners': (48, 54),
            'mouth_up': [61, 62, 63],
            'mouth_dn': [67, 66, 65],
            'nose': _NOSE_68,
        }
    if n == 106:
        return {
            'r_eye': (_R_EYE_106, (35, 39), [41, 40, 42], [36, 33, 37]),
            'l_eye': (_L_EYE_106, (89, 93), [95, 94, 96], [90, 87, 91]),
            'inner_mouth': _INNER_MOUTH_106,
            'mouth_corners': (52, 61),
            'mouth_up': [66, 62, 70],
            'mouth_dn': [54, 60, 57],
            'nose': _NOSE_106,
        }
    return None


def _is_profile(kps_crop, profile_dx, size):
    if abs(profile_dx) > 2.0:
        return True
    if kps_crop is not None and len(kps_crop) >= 2:
        return abs(float(kps_crop[1, 0] - kps_crop[0, 0])) < 32.0 * (size / 256.0)
    return False


def _eye_ear(lm, corners, up_idx, dn_idx):
    width = float(np.linalg.norm(lm[corners[1]] - lm[corners[0]]))
    if width < 1e-3:
        return 1.0
    heights = [float(np.linalg.norm(lm[u] - lm[d])) for u, d in zip(up_idx, dn_idx)]
    return float(np.mean(heights) / width)


def _dog_128(bgr):
    small = cv2.resize(bgr, (_RELIEF_SIZE, _RELIEF_SIZE), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return cv2.GaussianBlur(gray, (0, 0), 1.3) - cv2.GaussianBlur(gray, (0, 0), 7.0)


def preserve_relief(fake_face, original, matte, lm_crop=None, kps_crop=None, profile_dx=0.0,
                    strength=_RELIEF_STRENGTH, deadzone=_RELIEF_DEADZONE):
    """Transfer mid-frequency expression shading (cheek folds, brow furrows, contact shadow).

    Skips when neither landmarks nor keypoints are supplied so synthetic flat-square
    compositor tests stay exact.
    """
    if strength <= 0.0 or (lm_crop is None and kps_crop is None):
        return fake_face
    size = fake_face.shape[0]
    delta = np.clip(_dog_128(original) - _dog_128(fake_face), -_RELIEF_CLAMP, _RELIEF_CLAMP)
    if deadzone > 0.0:
        delta = np.sign(delta) * np.maximum(np.abs(delta) - deadzone, 0.0)
    if not np.any(delta):
        return fake_face

    # Protect source identity features (eyes, inner mouth, nose bridge/tip) at 128 px.
    scale_128 = _RELIEF_SIZE / float(size)
    weight = np.ones((_RELIEF_SIZE, _RELIEF_SIZE), dtype=np.float32)
    groups = _landmark_groups(lm_crop)
    profile = _is_profile(kps_crop, profile_dx, size)
    if profile and kps_crop is not None and len(kps_crop) >= 2:
        if profile_dx == 0.0 and len(kps_crop) >= 3:
            facing_right = float(kps_crop[2, 0] - 0.5 * (kps_crop[0, 0] + kps_crop[1, 0])) >= 0.0
        else:
            facing_right = profile_dx <= 0.0
        vis_idx = 0 if facing_right else 1
        cx = int(round(float(kps_crop[vis_idx, 0]) * scale_128))
        cy = int(round(float(kps_crop[vis_idx, 1]) * scale_128))
        cv2.ellipse(weight, (cx, cy), (9, 6), 0, 0, 360, 0.15, -1)
    elif groups is not None:
        lm_s = lm_crop * scale_128
        for key, keep_val in (('r_eye', 0.10), ('l_eye', 0.10)):
            pts = lm_s[groups[key][0]].astype(np.int32)
            cv2.fillConvexPoly(weight, cv2.convexHull(pts), keep_val)
        cv2.fillConvexPoly(weight, cv2.convexHull(lm_s[groups['inner_mouth']].astype(np.int32)), 0.10)
        cv2.fillConvexPoly(weight, cv2.convexHull(lm_s[groups['nose']].astype(np.int32)), 0.30)
    weight = cv2.GaussianBlur(weight, (0, 0), 2.0)

    shift = cv2.resize(delta * weight * np.float32(strength), (size, size), interpolation=cv2.INTER_LINEAR)
    shift *= matte
    pos = np.clip(shift, 0.0, 255.0).astype(np.uint8)
    neg = np.clip(-shift, 0.0, 255.0).astype(np.uint8)
    out = cv2.add(fake_face, cv2.merge((pos, pos, pos)))
    return cv2.subtract(out, cv2.merge((neg, neg, neg)))


def _blend_eye_roi(out_bgr, orig_bgr, mask_roi, x0, y0, x1, y1, weight, scale):
    if weight <= 0.01:
        return
    o_roi = cv2.cvtColor(orig_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2LAB).astype(np.float32)
    f_roi = cv2.cvtColor(out_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2LAB).astype(np.float32)
    inner = mask_roi > 0.25
    k = max(3, int(round(9.0 * scale)) | 1)
    ring = (cv2.dilate((mask_roi > 0.05).astype(np.uint8), np.ones((k, k), np.uint8)) > 0) & (mask_roi < 0.05)
    if inner.sum() < 8 or ring.sum() < 10:
        return
    shift = np.clip(f_roi[ring].mean(axis=0) - o_roi[ring].mean(axis=0), -18.0, 18.0)
    shift[0] *= 0.70  # preserve closed-eyelid lash/crease shadow depth
    matched = np.clip(o_roi + shift[None, None, :], 0.0, 255.0)
    alpha = (mask_roi * np.float32(weight))[:, :, None]
    blended = np.clip(f_roi * (1.0 - alpha) + matched * alpha, 0.0, 255.0).astype(np.uint8)
    out_bgr[y0:y1, x0:x1] = cv2.cvtColor(blended, cv2.COLOR_LAB2BGR)


def preserve_blinks(fake_face, original, matte, lm_crop=None, kps_crop=None, profile_dx=0.0):
    """Restore closed eyelids when the swapper/enhancer hallucinates open eyes.

    Frontal/3-4 faces use per-eye 68/106-pt EAR (early-exiting in ~0.03 ms when
    eyes are open); steep side profiles use a `kps`-anchored sclera-hallucination
    detector on the visible eye.
    """
    if lm_crop is None and kps_crop is None:
        return fake_face
    h, w = fake_face.shape[:2]
    scale = h / 256.0
    groups = _landmark_groups(lm_crop)
    profile = _is_profile(kps_crop, profile_dx, h) or groups is None

    if profile:
        if kps_crop is None or len(kps_crop) < 2:
            return fake_face
        if profile_dx == 0.0 and len(kps_crop) >= 3:
            facing_right = float(kps_crop[2, 0] - 0.5 * (kps_crop[0, 0] + kps_crop[1, 0])) >= 0.0
        else:
            facing_right = profile_dx <= 0.0
        vis_idx = 0 if facing_right else 1
        cx, cy = float(kps_crop[vis_idx, 0]), float(kps_crop[vis_idx, 1])
        # In a steep profile the visible eye's outer canthus extends backward toward the temple
        # (left for right-facing profile_dx <= 0, right for left-facing profile_dx > 0).
        temple_dir = -1.0 if facing_right else 1.0
        cx_bld = cx + temple_dir * 5.0 * scale
        rx_det, ry_det = max(4, round(15.0 * scale)), max(3, round(9.0 * scale))
        rx_bld, ry_bld = max(8, round(23.0 * scale)), max(5, round(14.0 * scale))
        pad = max(14, round(15.0 * scale))
        x0 = max(0, int(min(cx - rx_det, cx_bld - rx_bld) - pad))
        x1 = min(w, int(max(cx + rx_det, cx_bld + rx_bld) + pad + 1))
        y0, y1 = max(0, int(cy - ry_bld - pad)), min(h, int(cy + ry_bld + pad + 1))
        if x1 - x0 < 12 or y1 - y0 < 10:
            return fake_face

        o_gray = cv2.cvtColor(original[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
        f_gray = cv2.cvtColor(fake_face[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
        det_mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.ellipse(det_mask, (int(round(cx - x0)), int(round(cy - y0))), (rx_det, ry_det), 0, 0, 360, 255, -1)
        inner = det_mask > 0
        if inner.sum() < 16:
            return fake_face
        oi, fi = o_gray[inner], f_gray[inner]
        if float(np.median(oi)) < 10.0:
            return fake_face

        d_contrast = float((np.percentile(fi, 95) - np.percentile(fi, 5))
                           - (np.percentile(oi, 95) - np.percentile(oi, 5)))
        jump_p90 = float(np.percentile(fi - oi, 90))
        jump_frac = float((fi - oi > 16.0).mean())
        w_dc = float(np.clip((d_contrast - 6.0) / 8.0, 0.0, 1.0))
        w_jp = float(np.clip((jump_p90 - 12.0) / 14.0, 0.0, 1.0))
        w_jf = float(np.clip((jump_frac - 0.08) / 0.14, 0.0, 1.0))
        w_prof = float(np.clip(max(w_dc * w_jp, w_jf), 0.0, 1.0))
        if w_prof <= 0.01:
            return fake_face

        out = fake_face.copy()
        bld_mask = np.zeros((y1 - y0, x1 - x0), np.float32)
        cv2.ellipse(bld_mask, (int(round(cx_bld - x0)), int(round(cy - y0 + scale))),
                    (rx_bld, ry_bld), 0, 0, 360, 1.0, -1)
        bld_mask = cv2.GaussianBlur(bld_mask, (0, 0), 3.6 * scale) * matte[y0:y1, x0:x1]
        _blend_eye_roi(out, original, bld_mask, x0, y0, x1, y1, w_prof, scale)
        return out

    out = None
    for key in ('r_eye', 'l_eye'):
        ring_idx, corners, up_i, dn_i = groups[key]
        ear = _eye_ear(lm_crop, corners, up_i, dn_i)
        if ear >= 0.24:
            continue
        pts = lm_crop[ring_idx]
        ew = max(8.0 * scale, float(np.ptp(pts[:, 0])))
        pad_x = int(ew * 0.25) + max(10, round(12.0 * scale))
        pad_y = int(ew * 0.32) + max(10, round(12.0 * scale))
        x0 = max(0, int(np.floor(pts[:, 0].min()) - pad_x))
        y0 = max(0, int(np.floor(pts[:, 1].min()) - pad_y))
        x1 = min(w, int(np.ceil(pts[:, 0].max()) + pad_x))
        y1 = min(h, int(np.ceil(pts[:, 1].max()) + pad_y))
        if x1 - x0 < 8 or y1 - y0 < 8:
            continue
        cx, cy = float(pts[:, 0].mean() - x0), float(pts[:, 1].mean() - y0)
        rx, ry = max(4, int(ew * 0.62)), max(3, int(ew * 0.34))

        mask = np.zeros((y1 - y0, x1 - x0), np.float32)
        cv2.ellipse(mask, (int(round(cx)), int(round(cy))), (rx, ry), 0, 0, 360, 1.0, -1)

        w_ear = float(np.clip((0.20 - ear) / 0.07, 0.0, 1.0))
        w_sc = 0.0
        if w_ear < 1.0:
            o_g = cv2.cvtColor(original[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
            f_g = cv2.cvtColor(fake_face[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
            inner = mask > 0.5
            if inner.sum() >= 12:
                oi, fi = o_g[inner], f_g[inner]
                d_contrast = float((np.percentile(fi, 95) - np.percentile(fi, 5))
                                   - (np.percentile(oi, 95) - np.percentile(oi, 5)))
                jump_p90 = float(np.percentile(fi - oi, 90))
                w_sc = float(np.clip((d_contrast - 8.0) / 10.0, 0.0, 1.0)
                             * np.clip((jump_p90 - 14.0) / 14.0, 0.0, 1.0))

        w_eye = max(w_ear, w_sc)
        if w_eye <= 0.01:
            continue
        if out is None:
            out = fake_face.copy()
        mask = cv2.GaussianBlur(mask, (0, 0), 3.0 * scale) * matte[y0:y1, x0:x1]
        _blend_eye_roi(out, original, mask, x0, y0, x1, y1, w_eye, scale)
    return fake_face if out is None else out


def preserve_open_mouth(fake_face, original, matte, lm_crop=None, kps_crop=None, profile_dx=0.0):
    """Preserve inner teeth/tongue/cavity strictly when the target mouth is open.

    Eroded inside the inner-lip ring so outer lip shape and lipstick color are
    never overwritten. Returns `fake_face` untouched when the mouth is closed
    or on steep profiles where inner-lip polygons degrade.
    """
    groups = _landmark_groups(lm_crop)
    if groups is None:
        return fake_face
    h, w = fake_face.shape[:2]
    if _is_profile(kps_crop, profile_dx, h):
        return fake_face

    c0, c1 = groups['mouth_corners']
    mouth_w = float(np.linalg.norm(lm_crop[c1] - lm_crop[c0]))
    if mouth_w < 8.0 * (h / 256.0):
        return fake_face
    heights = [float(np.linalg.norm(lm_crop[u] - lm_crop[d]))
               for u, d in zip(groups['mouth_up'], groups['mouth_dn'])]
    inner_mar = float(np.mean(heights) / mouth_w)
    weight = float(np.clip((inner_mar - 0.16) / 0.14, 0.0, 1.0)) * 0.55
    if weight <= 0.01:
        return fake_face

    scale = h / 256.0
    pts = lm_crop[groups['inner_mouth']]
    pad = max(4, round(6.0 * scale))
    x0 = max(0, int(np.floor(pts[:, 0].min()) - pad))
    y0 = max(0, int(np.floor(pts[:, 1].min()) - pad))
    x1 = min(w, int(np.ceil(pts[:, 0].max()) + pad))
    y1 = min(h, int(np.ceil(pts[:, 1].max()) + pad))
    if x1 - x0 < 6 or y1 - y0 < 6:
        return fake_face

    local_pts = np.rint(pts - [x0, y0]).astype(np.int32)
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(mask, cv2.convexHull(local_pts), 255)
    erode_k = max(3, int(round(3.0 * scale)) | 1)
    mask = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (erode_k, erode_k)), iterations=1)
    if not mask.any():
        return fake_face
    alpha = (cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), 1.8 * scale)
             * matte[y0:y1, x0:x1] * np.float32(weight))[:, :, None]

    out = fake_face.copy()
    o_roi = original[y0:y1, x0:x1].astype(np.float32)
    f_roi = out[y0:y1, x0:x1].astype(np.float32)
    out[y0:y1, x0:x1] = np.clip(f_roi * (1.0 - alpha) + o_roi * alpha, 0.0, 255.0).astype(np.uint8)
    return out
