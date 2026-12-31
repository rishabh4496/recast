"""Standalone multi-minute soak benchmark for the Recast video pipeline.

Runs a full video (or the first ``--max-frames`` frames) through the real engine
in an isolated temporary working directory with a copied TensorRT runtime, so
``app/optional/tensorrt-rtx/cache`` is never modified.

Examples::

    python scripts\\bench_soak.py --video F:\\sample\\3d6.mp4 --face F:\\Recast\\app\\env\\insightface\\data\\images\\t1.jpg --output soak_3d6.json
    python scripts\\bench_soak.py --video F:\\sample\\3d2.mp4 --engine tensorrt --threads 5 --splice auto --output soak_3d2.json
    python scripts\\bench_soak.py --self-check
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
for _thread_env in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")
os.environ.setdefault("KMP_BLOCKTIME", "0")
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.verify_pipeline import (
    APP_PYTHON_REL,
    ASSETS_DEFAULT,
    CODE_DEFAULT,
    EXIT_FAILED,
    EXIT_PASS,
    EXIT_SETUP,
    METRICS,
    MIB,
    MODELS_REL,
    SOURCE_REL,
    TRT_MARKER,
    TRT_REL,
    ResourceMonitor,
    SetupError,
    _percentile,
    copy_runtime,
    describe_snapshot_change,
    format_telemetry_line,
    git_commit,
    install_stage_wrappers,
    link_models,
    patch_face_analysis_cuda_sessions,
    projected_minutes,
    query_gpu,
    snapshot,
    stage_report,
    summarize_telemetry,
    unlink_models,
)

SOAK_STAGES = ("scan", "prepass", "swap", "splice")
STAGE_ALIASES = {"finalize": "splice"}
VRAM_LEAK_THRESHOLD_MIB = 256.0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-minute soak benchmark for the Recast video pipeline.")
    parser.add_argument("--video", type=Path, help="input video file to benchmark (e.g. F:\\sample\\3d6.mp4)")
    parser.add_argument("--face", type=Path, default=None,
                        help="source face image (default: <assets>\\app\\env\\insightface\\data\\images\\t1.jpg)")
    parser.add_argument("--engine", choices=("tensorrt", "cuda"), default="tensorrt",
                        help="inference backend to run (default: tensorrt)")
    parser.add_argument("--threads", type=int, default=5, help="worker thread count (default: 5)")
    parser.add_argument("--splice", choices=("auto", "off"), default="auto",
                        help="smart-splice mode (default: auto)")
    parser.add_argument("--max-frames", type=int, default=None,
                        help="optional cap on frames processed from the start of the video")
    parser.add_argument("--output", type=Path, default=None,
                        help="path to write the JSON soak benchmark report")
    parser.add_argument("--code", type=Path, default=CODE_DEFAULT,
                        help="folder with the code to benchmark (default: this repo)")
    parser.add_argument("--assets", type=Path, default=ASSETS_DEFAULT,
                        help="folder with app\\env, app\\models, app\\optional (default: F:\\Recast)")
    parser.add_argument("--sample-interval", type=float, default=0.5,
                        help="GPU/CPU telemetry sampling interval in seconds (default: 0.5)")
    parser.add_argument("--keep-work", action="store_true",
                        help="keep the temporary working directory after the run")
    parser.add_argument("--self-check", action="store_true",
                        help="run CPU-only math and aggregation checks without needing a GPU")
    return parser.parse_args(argv)


def hand_over_to_app_python(assets: Path, argv: list[str]) -> None:
    """Re-run this script under the app's Python when another interpreter started it."""
    app_python = assets / APP_PYTHON_REL
    if os.environ.get("RECAST_SOAK_CHILD") == "1" or not app_python.is_file():
        return
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(os.path.abspath(app_python)):
        return
    print(f"Running under {app_python}", flush=True)
    env = dict(os.environ, RECAST_SOAK_CHILD="1")
    sys.exit(subprocess.call([str(app_python), str(Path(__file__).resolve()), *argv], env=env))


# ── stage wall-time tracker & VRAM leak analysis ─────────────────────────────

class StageTimer:
    """Tracks wall-clock duration of scan, prepass, swap, and splice stages."""

    def __init__(self, clock=None):
        self._clock = clock or time.perf_counter
        self._lock = threading.Lock()
        self._open: dict[str, float] = {}
        self._totals: dict[str, float] = {stage: 0.0 for stage in SOAK_STAGES}
        self._states: dict[str, str] = {}

    def on_stage(self, stage: str, state: str, progress=None, detail="", stats=None, done=None, total=None) -> None:
        canonical = STAGE_ALIASES.get(stage, stage)
        now = float(self._clock())
        with self._lock:
            if canonical not in self._totals:
                self._totals[canonical] = 0.0
            if state == "running":
                if canonical == "swap" and self._states.get(canonical) in ("done", "failed", "skipped"):
                    return
                self._open.setdefault(canonical, now)
                self._states[canonical] = "running"
            elif state in ("done", "failed", "skipped"):
                started = self._open.pop(canonical, None)
                if started is not None:
                    self._totals[canonical] += max(0.0, now - started)
                self._states[canonical] = state

    def finish(self, now: float | None = None) -> dict[str, float]:
        end_t = float(self._clock()) if now is None else float(now)
        with self._lock:
            for stage, started in list(self._open.items()):
                self._totals[stage] += max(0.0, end_t - started)
                if self._states.get(stage) == "running":
                    self._states[stage] = "done"
            self._open.clear()
            return {stage: round(self._totals.get(stage, 0.0), 3) for stage in SOAK_STAGES}

    def states(self) -> dict[str, str]:
        with self._lock:
            return {stage: self._states.get(stage, "not_run") for stage in SOAK_STAGES}


def _median(values: list[float]) -> float:
    return _percentile(sorted(values), 50.0)


def _linear_slope_per_minute(points: list[tuple[float, float]]) -> float | None:
    """Ordinary least squares slope of value vs minutes (MiB/min)."""
    if len(points) < 2:
        return None
    xs = [t / 60.0 for t, _ in points]
    ys = [v for _, v in points]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 1e-12:
        return None
    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return numer / denom


def analyze_vram_trend(samples: list[dict], leak_threshold_mib: float = VRAM_LEAK_THRESHOLD_MIB) -> dict:
    """Analyze VRAM usage over time (start vs mid vs end delta) to detect leaks."""
    points: list[tuple[float, float]] = []
    for index, sample in enumerate(samples):
        vram = sample.get("gpu_used_mib")
        if vram is None:
            continue
        val = float(vram)
        if not math.isfinite(val):
            continue
        t_val = sample.get("t_s")
        t_s = float(t_val) if t_val is not None and math.isfinite(float(t_val)) else float(index)
        points.append((t_s, val))

    if not points:
        return {
            "sample_count": 0,
            "start_mib": None,
            "mid_mib": None,
            "end_mib": None,
            "min_mib": None,
            "peak_mib": None,
            "start_to_mid_delta_mib": None,
            "mid_to_end_delta_mib": None,
            "start_to_end_delta_mib": None,
            "early_third_median_mib": None,
            "mid_third_median_mib": None,
            "late_third_median_mib": None,
            "early_to_late_delta_mib": None,
            "slope_mib_per_minute": None,
            "leak_threshold_mib": round(float(leak_threshold_mib), 1),
            "leak_suspected": False,
        }

    points.sort(key=lambda item: item[0])
    values = [v for _, v in points]
    n = len(values)
    start_mib = values[0]
    mid_mib = values[n // 2]
    end_mib = values[-1]
    start_to_mid = mid_mib - start_mib
    mid_to_end = end_mib - mid_mib
    start_to_end = end_mib - start_mib

    third = max(1, n // 3)
    early_slice = values[:third]
    mid_start = max(0, (n - third) // 2)
    mid_slice = values[mid_start:mid_start + third]
    late_slice = values[-third:]

    early_med = _median(early_slice)
    mid_med = _median(mid_slice)
    late_med = _median(late_slice)
    early_to_late = late_med - early_med
    mid_to_late_med = late_med - mid_med

    slope = _linear_slope_per_minute(points)

    # Initial lazy allocations between start and mid are normal warmup.
    # Require >= 3 samples (distinct early/mid/late thirds) and sustained median growth past the midpoint.
    leak_suspected = bool(
        n >= 3 and mid_to_late_med > leak_threshold_mib and early_to_late > leak_threshold_mib
    )

    return {
        "sample_count": n,
        "start_mib": round(start_mib, 1),
        "mid_mib": round(mid_mib, 1),
        "end_mib": round(end_mib, 1),
        "min_mib": round(min(values), 1),
        "peak_mib": round(max(values), 1),
        "start_to_mid_delta_mib": round(start_to_mid, 1),
        "mid_to_end_delta_mib": round(mid_to_end, 1),
        "start_to_end_delta_mib": round(start_to_end, 1),
        "early_third_median_mib": round(early_med, 1),
        "mid_third_median_mib": round(mid_med, 1),
        "late_third_median_mib": round(late_med, 1),
        "early_to_late_delta_mib": round(early_to_late, 1),
        "slope_mib_per_minute": None if slope is None else round(slope, 2),
        "leak_threshold_mib": round(float(leak_threshold_mib), 1),
        "leak_suspected": leak_suspected,
    }


def build_soak_report(
    *,
    wall_seconds: float,
    frames_processed: int,
    video_total_frames: int,
    video_fps: float,
    stage_wall_seconds: dict[str, float],
    stage_states: dict[str, str],
    stage_measurements: dict,
    resources: dict,
    time_series: list[dict],
    splice_info: dict,
    metadata: dict,
    safety: dict,
    leak_threshold_mib: float = VRAM_LEAK_THRESHOLD_MIB,
) -> dict:
    """Assemble the complete soak benchmark JSON report from measured data."""
    end_to_end_fps = frames_processed / wall_seconds if wall_seconds > 0 and frames_processed > 0 else 0.0
    telemetry = summarize_telemetry(time_series)
    vram_trend = analyze_vram_trend(time_series, leak_threshold_mib=leak_threshold_mib)
    proj_50k = projected_minutes(50_000, end_to_end_fps)
    proj_55k = projected_minutes(55_000, end_to_end_fps)

    # Keep resources concise at top level (telemetry_summary lives in its own top-level section too).
    resources_clean = {k: v for k, v in resources.items() if k != "telemetry_summary"}
    normalized_stage_wall = {stage: round(float(stage_wall_seconds.get(stage, 0.0)), 3) for stage in SOAK_STAGES}

    return {
        "metadata": metadata,
        "frames_processed": int(frames_processed),
        "video_total_frames": int(video_total_frames),
        "video_fps": round(float(video_fps), 4),
        "wall_seconds": round(float(wall_seconds), 3),
        "end_to_end_fps": round(end_to_end_fps, 3),
        "wall_ms_per_frame": round(wall_seconds * 1000.0 / frames_processed, 3) if frames_processed > 0 else None,
        "projected_50k_minutes": proj_50k,
        "projected_55k_minutes": proj_55k,
        "stage_wall_seconds": normalized_stage_wall,
        "stage_states": dict(stage_states),
        "stage_measurements": stage_measurements,
        "telemetry_summary": telemetry,
        "vram_trend": vram_trend,
        "resources": resources_clean,
        "time_series": time_series,
        "splice": splice_info,
        "safety": safety,
    }


def format_soak_summary(report: dict) -> list[str]:
    """Build compact human-readable summary lines for console output."""
    sw = report["stage_wall_seconds"]
    sm = report["stage_measurements"]
    vt = report["vram_trend"]
    tel = report["telemetry_summary"]
    p50k = report["projected_50k_minutes"]
    p55k = report["projected_55k_minutes"]
    p50k_s = "n/a" if p50k is None else f"{p50k:.2f}"
    p55k_s = "n/a" if p55k is None else f"{p55k:.2f}"
    lines = [
        f"[soak] {report['frames_processed']} frames in {report['wall_seconds']:.2f}s "
        f"({report['end_to_end_fps']:.2f} FPS) | proj 50k/55k: {p50k_s}/{p55k_s} min | "
        f"failed: {report['metadata'].get('failed_frames', 0)}",
        f"[soak] stage wall (s): scan={sw['scan']:.2f} prepass={sw['prepass']:.2f} "
        f"swap={sw['swap']:.2f} splice={sw['splice']:.2f} | "
        f"summed ms/frame: stages={sm.get('summed_stage_ms_per_frame', 0.0):.2f} "
        f"models={sm.get('summed_model_ms_per_frame', 0.0):.2f}",
        format_telemetry_line("soak", tel, p50k, p55k),
        f"[soak] VRAM (MiB): start={vt['start_mib']} mid={vt['mid_mib']} end={vt['end_mib']} "
        f"peak={vt['peak_mib']} | delta start->mid={vt['start_to_mid_delta_mib']} "
        f"mid->end={vt['mid_to_end_delta_mib']} start->end={vt['start_to_end_delta_mib']} "
        f"| slope={vt['slope_mib_per_minute']} MiB/min | leak_suspected={vt['leak_suspected']}",
    ]
    return lines


# ── real soak run ────────────────────────────────────────────────────────────

def _video_info(video_path: Path) -> tuple[float, int]:
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise SetupError(f"Could not open video: {video_path}")
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    finally:
        cap.release()
    if frame_count <= 0:
        raise SetupError(f"Video reported no frames: {video_path}")
    return fps, frame_count


def run_soak(args: argparse.Namespace) -> int:
    if args.video is None:
        raise SetupError("--video is required unless --self-check is used")
    if args.threads < 1:
        raise SetupError(f"--threads must be >= 1, got {args.threads}")
    if args.max_frames is not None and args.max_frames < 1:
        raise SetupError(f"--max-frames must be >= 1, got {args.max_frames}")

    code = args.code.resolve()
    assets = args.assets.resolve()
    video = args.video.resolve()
    face = (args.face or (assets / SOURCE_REL)).resolve()

    for folder, label in ((code / "app" / "roop", "code (app\\roop)"),
                          (code / "server", "code (server)"),
                          (assets / MODELS_REL, "assets models")):
        if not folder.is_dir():
            raise SetupError(f"Missing {label}: {folder}")
    for file_path, label in ((video, "input video"), (face, "source face")):
        if not file_path.is_file():
            raise SetupError(f"Missing {label}: {file_path}")

    cache_source = assets / TRT_REL / "cache"
    if args.engine == "tensorrt":
        if not (assets / TRT_REL / TRT_MARKER).is_file():
            raise SetupError(f"TensorRT is not installed in {assets / TRT_REL}")
        if not cache_source.is_dir():
            raise SetupError(f"Missing TensorRT cache: {cache_source}")

    cache_before = snapshot(cache_source) if cache_source.is_dir() else None
    models_before = snapshot(assets / MODELS_REL)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # Keep temp root short on Windows so 197-char TRT cache .plan paths stay under MAX_PATH (260).
    short_base = Path(assets.anchor) if os.name == "nt" and assets.anchor else Path(tempfile.gettempdir())
    try:
        work = Path(tempfile.mkdtemp(prefix="rs-", dir=str(short_base))).resolve()
    except OSError:
        work = Path(tempfile.mkdtemp(prefix="rs-")).resolve()

    print(f"Soak benchmark: video={video} face={face} engine={args.engine} "
          f"threads={args.threads} splice={args.splice}", flush=True)
    print(f"Code: {code} ({git_commit(code) or 'not a git checkout'}) | work temp: {work}", flush=True)

    link = None
    unlink_error = None
    report = None
    try:
        link = link_models(code, assets)
        if args.engine == "tensorrt":
            print("Copying TensorRT runtime to temp work dir (original cache will not be modified)...", flush=True)
            copy_runtime(assets / TRT_REL, work / "trt")

        import cv2

        sys.path.insert(0, str(code))
        sys.path.insert(0, str(code / "app"))
        sys.path.insert(0, str(code / "server"))
        os.environ["NO_ALBUMENTATIONS_UPDATE"] = "1"
        os.environ["RECAST_DATA"] = str(work / "data")
        if args.engine == "tensorrt":
            os.environ["RECAST_TRT_PACKAGE_DIR"] = str(work / "trt")
        (work / "data").mkdir(parents=True, exist_ok=True)
        output_dir = work / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        from server.engine import Engine
        from server.options import SwapOptions

        video_fps, video_total_frames = _video_info(video)
        frames_to_process = (min(video_total_frames, args.max_frames)
                             if args.max_frames is not None else video_total_frames)

        install_stage_wrappers()
        monitor = ResourceMonitor(interval_s=args.sample_interval)
        monitor.start()
        engine = None
        try:
            engine = Engine()
            engine.engine_choice = args.engine
            engine.precision = "mixed"
            engine.threads = args.threads
            engine.keep_models = True

            start_t = time.perf_counter()
            engine.start()
            engine_start_s = time.perf_counter() - start_t
            patch_face_analysis_cuda_sessions(engine, assets / MODELS_REL)

            source_img = cv2.imread(str(face), cv2.IMREAD_COLOR)
            if source_img is None:
                raise SetupError(f"Could not read source face image: {face}")
            sources = engine.source_from_pictures([source_img])
            if not sources:
                raise SetupError(f"No usable face found in {face}")
            face_sets = [sources[0][0]]

            options = SwapOptions(keep_audio=False, splice_mode=args.splice)
            stage_timer = StageTimer()
            engine.on_stage = stage_timer.on_stage

            METRICS.reset()
            window = monitor.begin_window()
            METRICS.enabled = True
            run_started = time.perf_counter()
            failed_frames = engine.run(
                [(str(video), 0, frames_to_process, video_fps, ())],
                str(output_dir),
                options,
                face_sets,
                [],
                lambda _position: None,
                draft=False,
            )
            wall_seconds = time.perf_counter() - run_started
            METRICS.enabled = False
            stage_wall = stage_timer.finish()
            stage_states = stage_timer.states()
            resources = monitor.end_window(window)
            time_series = monitor.last_window_samples()
            measured = stage_report(frames_to_process)

            manager = getattr(engine.core, "process_mgr", None)
            splice_rep = (getattr(manager, "last_splice_report", None) if manager is not None else None)
            splice_rep = splice_rep or getattr(engine.g, "last_splice_report", None)
            if splice_rep is not None and hasattr(splice_rep, "to_json"):
                splice_rep = splice_rep.to_json()
            splice_rep = splice_rep or {}
            scanned = (getattr(manager, "scanned", ()) if manager is not None else ())
            scanned = scanned or getattr(engine.g, "last_scan_stats", ())
            scan_stats = scanned[-1] if scanned else {}
            decode_counts = (getattr(manager, "stage_decode_counts", None) if manager is not None else None)
            decode_counts = decode_counts or getattr(engine.g, "last_stage_decode_counts", {})
            splice_info = {
                "mode": args.splice,
                "decoded_frames": {stage: int(decode_counts.get(stage, 0)) for stage in ("scan", "prepass", "swap")},
                "copied_frames": splice_rep.get("copied_frames", 0),
                "encoded_frames": splice_rep.get("encoded_frames", frames_to_process),
                "ai_frames": splice_rep.get("ai_frames", scan_stats.get("active")),
                "scan_stats": scan_stats or None,
                "report": splice_rep or None,
            }
            metadata = {
                "started": stamp,
                "code": str(code),
                "code_commit": git_commit(code),
                "assets": str(assets),
                "video": str(video),
                "face": str(face),
                "engine": args.engine,
                "precision": "mixed",
                "threads_requested": args.threads,
                "threads_used": engine.g.execution_threads,
                "splice_mode": args.splice,
                "max_frames": args.max_frames,
                "provider_setting": engine.provider,
                "faster_note": __import__("roop.faster", fromlist=["note"]).note,
                "engine_start_s": round(engine_start_s, 3),
                "failed_frames": int(failed_frames),
                "sample_interval_s": args.sample_interval,
                "gpu": query_gpu("name,driver_version"),
            }
        finally:
            monitor.close()
            if engine is not None and hasattr(engine, "core"):
                try:
                    engine.core.release_resources()
                except Exception:
                    pass
    finally:
        try:
            unlink_models(link, assets)
        except SetupError as exc:
            unlink_error = str(exc)
        if not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)
            if work.exists():
                print(f"Warning: could not fully delete temp work dir: {work}", file=sys.stderr, flush=True)

    cache_after = snapshot(cache_source) if cache_source.is_dir() else None
    models_after = snapshot(assets / MODELS_REL)
    cache_ok = (cache_before == cache_after)
    models_ok = (models_before == models_after)
    safety = {
        "trt_cache_unchanged": cache_ok,
        "trt_cache_detail": ("not present" if cache_before is None
                             else describe_snapshot_change(cache_before, cache_after)),
        "models_unchanged": models_ok,
        "models_detail": describe_snapshot_change(models_before, models_after),
        "models_junction_removed": unlink_error is None,
        "models_junction_detail": unlink_error or "removed or not needed",
    }

    report = build_soak_report(
        wall_seconds=wall_seconds,
        frames_processed=frames_to_process,
        video_total_frames=video_total_frames,
        video_fps=video_fps,
        stage_wall_seconds=stage_wall,
        stage_states=stage_states,
        stage_measurements=measured,
        resources=resources,
        time_series=time_series,
        splice_info=splice_info,
        metadata=metadata,
        safety=safety,
    )

    if args.output is not None:
        out_path = args.output.resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote soak report to {out_path}", flush=True)

    for line in format_soak_summary(report):
        print(line, flush=True)

    if not (cache_ok and models_ok and unlink_error is None):
        print(f"SAFETY CHECK FAILED: {json.dumps(safety)}", file=sys.stderr, flush=True)
        return EXIT_FAILED
    return EXIT_PASS


# ── CPU-only self-check ──────────────────────────────────────────────────────

def self_check() -> int:
    """Verify all soak math, telemetry aggregation, stage timing, and VRAM leak detection on CPU."""
    checks: list[tuple[str, bool, str]] = []

    def record(name: str, passed: bool, detail: str = "") -> None:
        checks.append((name, bool(passed), detail))

    # 1. Projected 50k / 55k minutes math
    p50 = projected_minutes(50_000, 50.0)
    p55 = projected_minutes(55_000, 50.0)
    record("projected_minutes math (50 FPS -> 16.67 / 18.33 min)",
           p50 == 16.67 and p55 == 18.33 and projected_minutes(50_000, 0.0) is None,
           f"50k={p50}, 55k={p55}")

    # 2. StageTimer across scan, multi-segment prepass, swap, finalize->splice, and auto-close
    t_now = [0.0]
    timer = StageTimer(clock=lambda: t_now[0])
    timer.on_stage("scan", "running")
    t_now[0] = 4.0
    timer.on_stage("scan", "done")
    timer.on_stage("prepass", "running")
    timer.on_stage("swap", "running")
    t_now[0] = 6.5
    timer.on_stage("prepass", "done")
    t_now[0] = 10.0
    timer.on_stage("prepass", "running")
    t_now[0] = 11.5
    timer.on_stage("prepass", "done")
    t_now[0] = 14.0
    timer.on_stage("swap", "done")
    timer.on_stage("finalize", "running")
    t_now[0] = 16.5
    stage_wall = timer.finish()
    record("StageTimer accumulates scan/prepass/swap/splice (finalize alias)",
           stage_wall == {"scan": 4.0, "prepass": 4.0, "swap": 10.0, "splice": 2.5},
           f"got {stage_wall}")

    # 3. Telemetry summary (mean/p50/p95/max + None filtering)
    synth_samples = [
        {"t_s": 0.0, "gpu_used_mib": 4000, "gpu_util_pct": 80.0, "gpu_mem_util_pct": 40.0,
         "gpu_power_w": 200.0, "sys_cpu_pct": 20.0, "proc_cpu_pct": 200.0},
        {"t_s": 30.0, "gpu_used_mib": 4010, "gpu_util_pct": 90.0, "gpu_mem_util_pct": 50.0,
         "gpu_power_w": 250.0, "sys_cpu_pct": 30.0, "proc_cpu_pct": 300.0},
        {"t_s": 60.0, "gpu_used_mib": 4005, "gpu_util_pct": 100.0, "gpu_mem_util_pct": 60.0,
         "gpu_power_w": 300.0, "sys_cpu_pct": 40.0, "proc_cpu_pct": 400.0},
        {"t_s": 90.0, "gpu_used_mib": 4002, "gpu_util_pct": None, "gpu_mem_util_pct": None,
         "gpu_power_w": None, "sys_cpu_pct": 50.0, "proc_cpu_pct": 500.0},
    ]
    tel = summarize_telemetry(synth_samples)
    record("summarize_telemetry computes mean/p50/p95/max and skips None",
           tel["sample_count"] == 4
           and tel["gpu_util_pct"] == {"mean": 90.0, "p50": 90.0, "p95": 99.0, "max": 100.0}
           and tel["gpu_power_w"]["mean"] == 250.0
           and tel["gpu_power_w"]["max"] == 300.0
           and tel["sys_cpu_pct"]["mean"] == 35.0
           and tel["proc_cpu_pct"]["max"] == 500.0,
           f"gpu_util={tel['gpu_util_pct']}, proc_cpu={tel['proc_cpu_pct']}")

    # 4. VRAM leak detection: stable vs warmup vs monotonic leak vs empty
    stable_trend = analyze_vram_trend(synth_samples)
    record("analyze_vram_trend: stable VRAM does not trigger leak",
           stable_trend["start_mib"] == 4000.0
           and stable_trend["end_mib"] == 4002.0
           and stable_trend["start_to_end_delta_mib"] == 2.0
           and not stable_trend["leak_suspected"],
           f"stable={stable_trend}")

    warmup_samples = [
        {"t_s": 0.0, "gpu_used_mib": 3200},
        {"t_s": 10.0, "gpu_used_mib": 4200},
        {"t_s": 20.0, "gpu_used_mib": 4210},
        {"t_s": 30.0, "gpu_used_mib": 4205},
        {"t_s": 40.0, "gpu_used_mib": 4215},
    ]
    warmup_trend = analyze_vram_trend(warmup_samples)
    record("analyze_vram_trend: one-time warmup jump is not flagged as leak",
           warmup_trend["start_to_mid_delta_mib"] == 1010.0
           and warmup_trend["mid_to_end_delta_mib"] == 5.0
           and not warmup_trend["leak_suspected"],
           f"warmup={warmup_trend}")

    leak_samples = [
        {"t_s": float(i * 30), "gpu_used_mib": 4000 + i * 200}
        for i in range(7)  # 0..180s -> 4000..5200 MiB (+400 MiB/min)
    ]
    leak_trend = analyze_vram_trend(leak_samples)
    record("analyze_vram_trend: continuous growth triggers leak_suspected and slope",
           leak_trend["start_mib"] == 4000.0
           and leak_trend["mid_mib"] == 4600.0
           and leak_trend["end_mib"] == 5200.0
           and leak_trend["start_to_mid_delta_mib"] == 600.0
           and leak_trend["mid_to_end_delta_mib"] == 600.0
           and leak_trend["start_to_end_delta_mib"] == 1200.0
           and leak_trend["slope_mib_per_minute"] == 400.0
           and leak_trend["leak_suspected"],
           f"leak={leak_trend}")

    empty_trend = analyze_vram_trend([])
    record("analyze_vram_trend: empty series handled gracefully",
           empty_trend["sample_count"] == 0 and empty_trend["start_mib"] is None and not empty_trend["leak_suspected"],
           f"empty={empty_trend}")

    # 5. Synthetic ResourceMonitor (1-core = 100% process-tree CPU % + GPU util/power/VRAM)
    class _Mem:
        def __init__(self, rss_bytes: int):
            self.rss = rss_bytes

    class _Cpu:
        def __init__(self, user: float, system: float):
            self.user = user
            self.system = system

    class _FakeProc:
        def __init__(self, pid: int, rss_mib: float, user: float, system: float, created: float, children=None):
            self.pid = pid
            self._rss_mib = rss_mib
            self._user = user
            self._system = system
            self._created = created
            self._children = children or []

        def memory_info(self):
            return _Mem(int(self._rss_mib * MIB))

        def cpu_times(self):
            return _Cpu(self._user, self._system)

        def create_time(self):
            return self._created

        def children(self, recursive=True):
            return list(self._children)

    clock_t = [100.0]
    epoch_t = [1_700_000_000.0]
    child_proc = _FakeProc(2002, rss_mib=150.0, user=0.5, system=0.0, created=1_700_000_000.5)
    root_proc = _FakeProc(1001, rss_mib=500.0, user=10.0, system=2.0, created=1_699_999_900.0, children=[])
    gpu_rows = iter([
        ["4000", "5", "2", "45.0"],       # begin_window priming
        ["4200", "85", "40", "220.5"],    # sample 1 (+1.0s)
        ["4350", "95", "48", "260.0"],    # end_window (+2.0s)
    ])
    sys_cpu_vals = iter([0.0, 25.0, 35.0])

    mon = ResourceMonitor(
        gpu_query=lambda _fields: next(gpu_rows),
        process=root_proc,
        sys_cpu_fn=lambda interval=None: next(sys_cpu_vals),
        clock=lambda: clock_t[0],
        wall_clock=lambda: epoch_t[0],
    )
    win = mon.begin_window()
    # Advance 1.0s: root burns 1.5s CPU (150%), new child spawns and burns 0.5s CPU (50%) -> 200% total
    clock_t[0] += 1.0
    epoch_t[0] += 1.0
    root_proc._user = 11.5
    root_proc._children = [child_proc]
    mon.sample()
    # Advance 1.0s: root burns 1.0s CPU, child burns 1.0s CPU -> 200% total
    clock_t[0] += 1.0
    epoch_t[0] += 1.0
    root_proc._user = 12.5
    child_proc._user = 1.5
    res = mon.end_window(win)
    mon_samples = mon.last_window_samples()
    mon_ok = (
        res["gpu_used_start_mib"] == 4000
        and res["gpu_used_peak_mib"] == 4350
        and res["gpu_used_end_mib"] == 4350
        and res["gpu_used_delta_mib"] == 350
        and res["process_rss_peak_mib"] == 500.0
        and res["process_tree_rss_peak_mib"] == 650.0
        and res["process_tree_rss_delta_mib"] == 150.0
        and res["telemetry_summary"]["gpu_util_pct"]["mean"] == 90.0
        and res["telemetry_summary"]["gpu_mem_util_pct"]["mean"] == 44.0
        and res["telemetry_summary"]["gpu_power_w"]["max"] == 260.0
        and res["telemetry_summary"]["sys_cpu_pct"]["mean"] == 30.0
        and res["telemetry_summary"]["proc_cpu_pct"]["mean"] == 200.0
        and len(mon_samples) == 2
    )
    record("ResourceMonitor samples GPU/CPU/process-tree CPU (1-core=100%) and preserves legacy fields",
           mon_ok, f"res={res}")

    # 6. Per-stage and per-model summed ms/frame via Metrics + stage_report
    saved_models = list(METRICS.models)
    try:
        METRICS.reset()
        METRICS.models.clear()
        METRICS.enabled = True
        METRICS.add("decode", 0.5)
        METRICS.add("swap", 1.5)
        METRICS.add("encode", 0.5)
        METRICS.model_add("det_10g.onnx", "detect", "TensorRT-RTX", 0.25, "TensorRT-RTX", "TensorRT-RTX")
        METRICS.model_add("hyperswap_zero_256.onnx", "swap", "TensorRT-RTX", 1.25, "TensorRT-RTX", "TensorRT-RTX")
        METRICS.enabled = False
        sr = stage_report(frame_count=100)
    finally:
        METRICS.reset()
        METRICS.models[:] = saved_models

    sr_ok = (
        sr["stages"]["decode"]["ms_per_frame"] == 5.0
        and sr["stages"]["detect"]["ms_per_frame"] == 2.5
        and sr["stages"]["swap"]["ms_per_frame"] == 15.0
        and sr["summed_stage_ms_per_frame"] == 27.5
        and sr["models"]["det_10g.onnx"]["ms_per_frame"] == 2.5
        and sr["models"]["hyperswap_zero_256.onnx"]["ms_per_frame"] == 12.5
        and sr["summed_model_ms_per_frame"] == 15.0
    )
    record("stage_report computes per-stage and per-model summed ms/frame",
           sr_ok, f"summed_stage={sr['summed_stage_ms_per_frame']}, summed_model={sr['summed_model_ms_per_frame']}")

    # 7. Full report assembly + JSON serialization + summary formatting
    report = build_soak_report(
        wall_seconds=120.0,
        frames_processed=6000,
        video_total_frames=6000,
        video_fps=30.0,
        stage_wall_seconds=stage_wall,
        stage_states=timer.states(),
        stage_measurements=sr,
        resources=res,
        time_series=mon_samples,
        splice_info={"mode": "auto", "copied_frames": 1000, "encoded_frames": 5000, "ai_frames": 4800},
        metadata={"engine": "tensorrt", "threads_requested": 5, "failed_frames": 0},
        safety={"trt_cache_unchanged": True, "models_unchanged": True, "models_junction_removed": True},
    )
    encoded = json.dumps(report)
    decoded = json.loads(encoded)
    summary_lines = format_soak_summary(decoded)
    report_ok = (
        decoded["end_to_end_fps"] == 50.0
        and decoded["projected_50k_minutes"] == 16.67
        and decoded["projected_55k_minutes"] == 18.33
        and decoded["stage_wall_seconds"]["splice"] == 2.5
        and len(decoded["time_series"]) == 2
        and len(summary_lines) == 4
    )
    record("build_soak_report + JSON round-trip + summary lines",
           report_ok, f"fps={decoded['end_to_end_fps']}, 50k={decoded['projected_50k_minutes']}")

    all_ok = True
    for name, passed, detail in checks:
        all_ok = all_ok and passed
        status = "ok" if passed else "FAIL"
        suffix = f" ({detail})" if detail and not passed else ""
        print(f"  [{status}] {name}{suffix}")
    print("Self-check " + ("PASS" if all_ok else "FAIL"))
    return EXIT_PASS if all_ok else EXIT_FAILED


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    if not args.self_check:
        hand_over_to_app_python(args.assets.resolve(), argv)
    try:
        if args.self_check:
            return self_check()
        return run_soak(args)
    except SetupError as exc:
        print(f"SETUP ERROR: {exc}", file=sys.stderr)
        return EXIT_SETUP
    except ImportError as exc:
        print(f"SETUP ERROR: {exc}. Run this with {ASSETS_DEFAULT / APP_PYTHON_REL} (the app's Python).",
              file=sys.stderr)
        return EXIT_SETUP


if __name__ == "__main__":
    sys.exit(main())
