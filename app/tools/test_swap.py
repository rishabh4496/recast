"""Swap one face with the engine alone (no web UI) and measure the result.

    python tools/test_swap.py SOURCE TARGET OUTPUT

SOURCE is the face to use, TARGET is the picture it goes on. Only use pictures
of people who agreed to it, or of people who do not exist.
"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

import cv2
import numpy as np

import roop.core as core
import roop.globals as g
from roop.face_util import extract_face_images, get_first_face
from roop.FaceSet import FaceSet
from roop.ProcessOptions import ProcessOptions
from settings import Settings

# top, bottom, left, right, face blend, mouth blend, then the mouth box
MASK_OFFSETS = [0, 0, 0, 0, 20.0, 10.0, 1.0, 1.0, 1.0, 1.0]


def similarity(a, b):
    return float(np.dot(a.normed_embedding, b.normed_embedding))


def main(source, target, output):
    g.CFG = Settings(str(APP / "config.yaml"))
    g.execution_providers = core.decode_execution_providers(["cuda"])
    g.selected_enhancer = "GPEN"
    g.face_swap_mode = "all"
    g.autorotate_faces = True
    g.subsample_size = 256
    assert core.pre_check(), "engine pre-check failed"

    faces = extract_face_images(source, (False, 0))
    assert faces, "no face found in the source picture"
    source_face = faces[0][0]
    source_face.mask_offsets = list(MASK_OFFSETS)
    face_set = FaceSet()
    face_set.faces.append(source_face)
    g.INPUT_FACESETS = [face_set]

    frame = cv2.imdecode(np.fromfile(target, dtype=np.uint8), cv2.IMREAD_COLOR)
    before = get_first_face(frame)
    assert before is not None, "no face found in the target picture"

    def options():
        return ProcessOptions(
            core.get_processing_plugins("mask_xseg"), g.distance_threshold,
            g.blend_ratio, g.face_swap_mode, 0, None, None, 1, g.subsample_size,
            False, False)

    times = []
    for _ in range(4):  # the first run also loads the models
        start = time.perf_counter()
        result = core.live_swap(frame, options())
        times.append(time.perf_counter() - start)
    cv2.imencode(".png", result)[1].tofile(output)

    after = get_first_face(result)
    assert after is not None, "no face found in the result"
    x1, y1, x2, y2 = before.bbox.astype(int)
    print(f"size                      {result.shape[1]}x{result.shape[0]} (target {frame.shape[1]}x{frame.shape[0]})")
    print(f"likeness to source face   before {similarity(before, source_face):.3f}  after {similarity(after, source_face):.3f}")
    print(f"likeness to target face   after {similarity(after, before):.3f}")
    print(f"changed inside face box   {np.any(result != frame, axis=2)[max(y1, 0):y2, max(x1, 0):x2].mean():.1%}")
    print(f"changed in the top corners {np.any(result[:60, [*range(60), *range(-60, 0)]] != frame[:60, [*range(60), *range(-60, 0)]], axis=2).mean():.1%}")
    print(f"time                      first {times[0]:.2f}s, then {np.mean(times[1:]):.3f}s")
    for p in core._preview_process_mgr.processors:
        for value in vars(p).values():
            if hasattr(value, "get_providers"):
                print(f"{p.processorname:<12} runs on {value.get_providers()[0]}")
    loaded = sorted({m.split(".")[0] for m in sys.modules} & {"gradio", "ui"})
    assert not loaded, f"old UI modules were loaded: {loaded}"
    assert similarity(after, source_face) > similarity(after, before), "result still looks more like the target"
    core.release_resources()
    print("OK")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
