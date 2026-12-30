"""Benchmark Stage 2/3 Smart-Splice against the legacy full encode path.

Example::

    python scripts/bench_phase_c.py input.mp4 face.jpg --output bench-results

The engine and its normal model files must be available. Each mode writes to
its own output folder so the second run cannot resume the first run's parts.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _video_info(path):
    capture = cv2.VideoCapture(str(path))
    try:
        fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, first = capture.read()
    finally:
        capture.release()
    if not ok or count <= 0:
        raise RuntimeError(f"Could not read video frames from {path}")
    return fps, count, first


def _run(engine, source, face_path, output_root, mode, codec, quality):
    from server.options import SwapOptions

    fps, count, first = _video_info(source)
    face_image = cv2.imread(str(face_path))
    if face_image is None:
        raise RuntimeError(f"Could not read source face image {face_path}")
    detected_sources = engine.sources_from_pictures([face_image])
    if not detected_sources:
        raise RuntimeError(f"No usable face was found in {face_path}")
    face_sets = [one[0] for one in detected_sources]
    target_faces = engine.detect(first)
    if not target_faces:
        raise RuntimeError(f"No target face was found in the first frame of {source}")

    options = SwapOptions(enhancer="none", mask="none", skip_faceless=True,
                          no_face="keep", video_codec=codec, video_quality=quality)
    engine.g.splice_mode = mode
    stage_times, started = {}, {}

    def on_stage(stage, state, progress=None, detail="", stats=None):
        now = time.perf_counter()
        if state == "running":
            started.setdefault(stage, now)
        elif stage in started and state in ("done", "failed", "skipped"):
            stage_times[stage] = stage_times.get(stage, 0.0) + now - started.pop(stage)

    engine.on_stage = on_stage
    output_dir = output_root / mode
    output_dir.mkdir(parents=True, exist_ok=True)
    begin = time.perf_counter()
    engine.run([(str(source), 0, count, fps, ())], str(output_dir), options,
               face_sets, target_faces, lambda *_: None)
    elapsed = time.perf_counter() - begin
    manager = engine.core.process_mgr
    report = getattr(manager, "last_splice_report", None) or getattr(engine.g, "last_splice_report", None)
    if report is not None and hasattr(report, "to_json"):
        report = report.to_json()
    report = report or {}
    scanned = (getattr(manager, "scanned", ()) if manager is not None else ())
    scanned = scanned or getattr(engine.g, "last_scan_stats", ())
    scan_stats = scanned[-1] if scanned else {}
    counts = (getattr(manager, "stage_decode_counts", None) if manager is not None else None)
    counts = counts or getattr(engine.g, "last_stage_decode_counts", {})
    result = {
        "mode": mode,
        "wall_seconds": elapsed,
        "fps": count / elapsed if elapsed else 0.0,
        "stage_seconds": {stage: stage_times.get(stage, 0.0) for stage in ("scan", "prepass", "swap", "splice")},
        "decoded_frames": {stage: counts.get(stage, 0) for stage in ("scan", "prepass", "swap")},
        "copied_frames": report.get("copied_frames", 0),
        "encoded_frames": report.get("encoded_frames", count),
        "ai_frames": report.get("ai_frames", scan_stats.get("active", "unknown")),
        "splice": report or None,
    }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, help="video to benchmark")
    parser.add_argument("face", type=Path, help="source face image")
    parser.add_argument("--output", type=Path, default=Path("bench-phase-c"))
    parser.add_argument("--codec", default="libx264")
    parser.add_argument("--quality", type=int, default=18)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)

    from server.engine import Engine

    engine = Engine()
    engine.start()
    try:
        results = [_run(engine, args.video.resolve(), args.face.resolve(), args.output.resolve(), mode,
                        args.codec, args.quality) for mode in ("off", "auto")]
    finally:
        engine.core.release_resources()
    print(json.dumps(results, indent=2))
    print("mode      scan(s) prepass(s) swap(s) splice(s) decoded(scan/prepass/swap) copied encoded AI fps")
    for result in results:
        decoded = result["decoded_frames"]
        print(f"{result['mode']:<9} "
              f"{result['stage_seconds']['scan']:7.2f} "
              f"{result['stage_seconds']['prepass']:10.2f} "
              f"{result['stage_seconds']['swap']:7.2f} "
              f"{result['stage_seconds']['splice']:9.2f} "
              f"{decoded['scan']}/{decoded['prepass']}/{decoded['swap']} "
              f"{result['copied_frames']} {result['encoded_frames']} {result['ai_frames']} {result['fps']:.2f}")


if __name__ == "__main__":
    main()
