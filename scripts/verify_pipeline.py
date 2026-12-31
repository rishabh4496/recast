"""Check the video pipeline against the saved baseline.

Runs the fixed clip through the engine twice in one process (cold = first job, warm = second job), compares each
output with the matching baseline output frame by frame (SSIM and PSNR), checks frame counts and failed frames,
and writes side-by-side strips for the frames that matter most.

Run it with the app's own Python (it has OpenCV, ONNX Runtime and the engine packages). From any other Python the
script hands over to <assets>\\app\\env\\Scripts\\python.exe automatically:

    python scripts\\verify_pipeline.py                       test this repo, assets from F:\\Recast
    python scripts\\verify_pipeline.py --code <folder>       test another code folder
    python scripts\\verify_pipeline.py --compare A.mp4 B.mp4  compare two videos only (no GPU)
    python scripts\\verify_pipeline.py --self-check           prove that broken comparisons exit non-zero (no GPU)

The code folder needs no models: its app\\models is linked to the assets folder for the run (a directory junction,
removed with rmdir afterwards). The TensorRT runtime is copied to a new work folder first, so the original
app\\optional\\tensorrt-rtx\\cache is never written. The run snapshots the cache and the models folder before and
after and fails if either changed. The code folder is only read.

Exit codes: 0 every gating check passed; 1 a gating check failed; 2 the run could not be set up.
Gating checks: failed frames, frame-count mismatch against the input or the baseline, SSIM below 0.99, a TensorRT
model that silently stayed on CUDA, a thread count other than requested, and changes to the cache or models folder.
Warm FPS is compared with the baseline and reported; it does not change the exit code.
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
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
for _thread_env in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")
os.environ.setdefault("KMP_BLOCKTIME", "0")
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

CODE_DEFAULT = Path(__file__).resolve().parent.parent
ASSETS_DEFAULT = Path(r"F:\Recast")
CLIP_NAME = "3d-two-heads-crossing recast 20261228-074513.mp4"
CLIP_REL = Path("data") / "output" / CLIP_NAME
SOURCE_REL = Path("app") / "env" / "insightface" / "data" / "images" / "t1.jpg"
APP_PYTHON_REL = Path("app") / "env" / "Scripts" / "python.exe"
MODELS_REL = Path("app") / "models"
TRT_REL = Path("app") / "optional" / "tensorrt-rtx"
TRT_TREES = ("tensorrt_rtx_bindings", "tensorrt_rtx_libs", "onnxconverter_common")
TRT_MARKER = ".recast-setup-tensorrt.json"
SSIM_MIN = 0.99
FPS_TOLERANCE = 0.10
PSNR_CAP_DB = 100.0  # identical frames have infinite PSNR; report this cap instead
MIB = 1024 * 1024
EXIT_PASS, EXIT_FAILED, EXIT_SETUP = 0, 1, 2
STAGE_NAMES = ("decode", "detect", "landmarks_recognition", "swap", "mask", "enhance", "composite", "encode")


class SetupError(RuntimeError):
    """The run cannot start: a file or folder is missing, or the environment is wrong."""


# ── arguments and hand-over ──────────────────────────────────────────────────

def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check the video pipeline against the saved baseline.")
    parser.add_argument("--code", type=Path, default=CODE_DEFAULT, help="folder with the code to test (default: this repo)")
    parser.add_argument("--assets", type=Path, default=ASSETS_DEFAULT,
                        help="folder with app\\env, app\\models, app\\optional and data\\output (default: F:\\Recast)")
    parser.add_argument("--baseline", type=Path, help="baseline folder (default: <assets>\\.swarm\\baseline)")
    parser.add_argument("--work", type=Path,
                        help="new folder for this run's outputs, strips and report (default: <assets>\\.swarm\\verify\\<time>)")
    parser.add_argument("--engine", choices=("tensorrt", "cuda"), default="tensorrt")
    parser.add_argument("--threads", type=int, default=5)
    parser.add_argument("--baseline-cold", type=int, default=5, help="baseline run number used as the cold reference")
    parser.add_argument("--baseline-warm", type=int, default=6, help="baseline run number used as the warm reference")
    parser.add_argument("--compare", nargs=2, metavar=("CANDIDATE", "REFERENCE"),
                        help="compare two videos only; no GPU, no engine")
    parser.add_argument("--self-check", action="store_true",
                        help="build synthetic videos and prove that broken comparisons exit non-zero; no GPU")
    return parser.parse_args(argv)


def hand_over_to_app_python(assets: Path, argv: list[str]) -> None:
    """Re-run this script under the app's Python when another interpreter started it."""
    app_python = assets / APP_PYTHON_REL
    if os.environ.get("RECAST_VERIFY_CHILD") == "1" or not app_python.is_file():
        return
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(os.path.abspath(app_python)):
        return
    print(f"Running under {app_python}", flush=True)
    env = dict(os.environ, RECAST_VERIFY_CHILD="1")
    sys.exit(subprocess.call([str(app_python), str(Path(__file__).resolve()), *argv], env=env))


# ── video comparison (SSIM / PSNR, frame by frame, no full-clip buffering) ───

def ssim_frame(a, b, np, cv2) -> float:
    """SSIM averaged over the three colour channels: 11x11 Gaussian window, sigma 1.5, K1 0.01, K2 0.03."""
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2

    def blur(z):
        return cv2.GaussianBlur(z, (11, 11), 1.5)

    total = 0.0
    for channel in range(3):
        x = a[:, :, channel].astype(np.float32)
        y = b[:, :, channel].astype(np.float32)
        mx, my = blur(x), blur(y)
        vx = np.maximum(blur(x * x) - mx * mx, 0)
        vy = np.maximum(blur(y * y) - my * my, 0)
        cxy = blur(x * y) - mx * my
        ssim_map = ((2 * mx * my + c1) * (2 * cxy + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
        total += float(ssim_map.mean())
    return total / 3


def psnr_frame(a, b, np) -> float:
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return PSNR_CAP_DB if mse == 0 else min(PSNR_CAP_DB, 10 * float(np.log10(255.0 ** 2 / mse)))


def save_strip(path: Path, reference, candidate, np, cv2, caption: str) -> None:
    """One PNG: baseline | candidate | difference (x8), each 640x360."""
    diff = np.clip(np.abs(reference.astype(np.int16) - candidate.astype(np.int16)) * 8, 0, 255).astype(np.uint8)
    tiles = []
    for panel, name in ((reference, "baseline"), (candidate, "candidate"), (diff, "difference x8")):
        tile = cv2.resize(panel, (640, 360), interpolation=cv2.INTER_AREA)
        cv2.putText(tile, name, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    strip = np.hstack(tiles)
    cv2.putText(strip, caption, (10, 352), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), strip):
        raise SetupError(f"Could not save {path}")


def compare_videos(candidate: Path, reference: Path, strips_dir: Path | None, tag: str) -> dict:
    """Stream both videos together. Reports decoded frame counts, SSIM and PSNR per frame, and strips."""
    import cv2
    import numpy as np

    cap_c, cap_r = cv2.VideoCapture(str(candidate)), cv2.VideoCapture(str(reference))
    if not cap_c.isOpened():
        raise SetupError(f"Could not open candidate video: {candidate}")
    if not cap_r.isOpened():
        raise SetupError(f"Could not open reference video: {reference}")
    reference_container = int(cap_r.get(cv2.CAP_PROP_FRAME_COUNT))
    rates = {"reference": cap_r.get(cv2.CAP_PROP_FPS), "candidate": cap_c.get(cv2.CAP_PROP_FPS)}
    strip_at = {0, reference_container // 2, reference_container - 1} if reference_container > 0 else {0}

    ssims: list[float] = []
    psnrs: list[float] = []
    size_match = True
    worst = None  # (ssim, index, reference frame, candidate frame)
    kept = []     # (index, reference frame, candidate frame) for the first / middle / last frames
    counts = {"reference": 0, "candidate": 0}
    index = 0
    try:
        while True:
            ok_r, frame_r = cap_r.read()
            ok_c, frame_c = cap_c.read()
            counts["reference"] += int(ok_r)
            counts["candidate"] += int(ok_c)
            if not ok_r and not ok_c:
                break
            if ok_r and ok_c:
                if frame_r.shape != frame_c.shape:
                    size_match = False
                else:
                    score = ssim_frame(frame_r, frame_c, np, cv2)
                    ssims.append(score)
                    psnrs.append(psnr_frame(frame_r, frame_c, np))
                    if index in strip_at:
                        kept.append((index, frame_r.copy(), frame_c.copy()))
                    if worst is None or score < worst[0]:
                        worst = (score, index, frame_r.copy(), frame_c.copy())
            index += 1
    finally:
        cap_c.release()
        cap_r.release()

    strips = []
    if strips_dir is not None and ssims:
        for position, ref_frame, cand_frame in kept:
            name = {0: "first", reference_container // 2: "middle", reference_container - 1: "last"}.get(position, "frame")
            path = strips_dir / f"{tag}_{name}_frame{position:04d}.png"
            save_strip(path, ref_frame, cand_frame, np, cv2, f"{tag} {name} frame {position}")
            strips.append(str(path))
        path = strips_dir / f"{tag}_worst_frame{worst[1]:04d}.png"
        save_strip(path, worst[2], worst[3], np, cv2, f"{tag} lowest SSIM {worst[0]:.5f} at frame {worst[1]}")
        strips.append(str(path))

    ssim_array = np.array(ssims, dtype=np.float64)
    return {
        "candidate": str(candidate),
        "reference": str(reference),
        "reference_frames_container": reference_container,
        "reference_frames_decoded": counts["reference"],
        "candidate_frames_decoded": counts["candidate"],
        "frames_compared": len(ssims),
        "resolution_match": size_match,
        "reference_fps": round(rates["reference"], 4),
        "candidate_fps": round(rates["candidate"], 4),
        "ssim_mean": round(float(ssim_array.mean()), 6) if ssims else None,
        "ssim_min": round(float(ssim_array.min()), 6) if ssims else None,
        "ssim_min_frame": int(np.argmin(ssim_array)) if ssims else None,
        "ssim_p05": round(float(np.percentile(ssim_array, 5)), 6) if ssims else None,
        "frames_below_ssim_min": int((ssim_array < SSIM_MIN).sum()) if ssims else None,
        "psnr_mean_db": round(float(np.mean(psnrs)), 3) if psnrs else None,
        "psnr_min_db": round(float(np.min(psnrs)), 3) if psnrs else None,
        "per_frame_ssim": [round(value, 6) for value in ssims],
        "strips": strips,
    }


def comparison_checks(result: dict, tag: str) -> list[dict]:
    """Gating checks for one candidate against one reference."""
    return [
        check(f"{tag}: decoded frames match the reference",
              result["candidate_frames_decoded"] == result["reference_frames_decoded"] and result["frames_compared"] > 0,
              f"candidate {result['candidate_frames_decoded']}, reference {result['reference_frames_decoded']}"),
        check(f"{tag}: resolution matches the reference", result["resolution_match"], ""),
        check(f"{tag}: plays at the same frame rate", abs(result["candidate_fps"] - result["reference_fps"]) < 0.01,
              f"candidate {result['candidate_fps']}, reference {result['reference_fps']}"),
        check(f"{tag}: SSIM mean >= {SSIM_MIN}",
              result["ssim_mean"] is not None and result["ssim_mean"] >= SSIM_MIN,
              f"mean {result['ssim_mean']}"),
        check(f"{tag}: SSIM of every frame >= {SSIM_MIN}",
              result["ssim_min"] is not None and result["ssim_min"] >= SSIM_MIN,
              f"lowest {result['ssim_min']} at frame {result['ssim_min_frame']}; "
              f"{result['frames_below_ssim_min']} frame(s) below"),
    ]


def check(name: str, passed: bool, detail: str, gating: bool = True) -> dict:
    return {"name": name, "passed": bool(passed), "gating": gating, "detail": detail}


# ── engine instrumentation (same wrappers as .swarm/baseline/run_baseline.py) ─

class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.enabled = False
        self.seconds = defaultdict(float)
        self.calls = defaultdict(int)
        self.model_seconds = defaultdict(float)
        self.model_calls = defaultdict(int)
        self.per_model_seconds = defaultdict(float)
        self.per_model_calls = defaultdict(int)
        self.per_model_stage = {}
        self.model_backends = defaultdict(lambda: defaultdict(int))
        self.model_fallbacks = []
        self.models = []

    def reset(self):
        with self.lock:
            for table in (self.seconds, self.calls, self.model_seconds, self.model_calls,
                          self.per_model_seconds, self.per_model_calls, self.per_model_stage, self.model_backends):
                table.clear()
            self.model_fallbacks.clear()

    def add(self, stage, elapsed):
        if not self.enabled:
            return
        with self.lock:
            self.seconds[stage] += elapsed
            self.calls[stage] += 1

    def model_add(self, model, stage, backend, elapsed, before, after):
        if not self.enabled:
            return
        with self.lock:
            self.model_seconds[stage] += elapsed
            self.model_calls[stage] += 1
            self.per_model_seconds[model] += elapsed
            self.per_model_calls[model] += 1
            self.per_model_stage[model] = stage
            self.model_backends[model][backend] += 1
            if before.startswith("TensorRT") and not after.startswith("TensorRT"):
                self.model_fallbacks.append({"model": model, "from": before, "to": after})


METRICS = Metrics()


def model_stage(path) -> str:
    name = Path(path).name.lower()
    if "det_10g" in name or "scrfd_34g_gnkps" in name:
        return "detect"
    if any(tag in name for tag in ("2d106det", "1k3d68", "w600k_r50", "hrffa")):
        return "landmarks_recognition"
    if "hyperswap_zero_256" in name:
        return "swap"
    if "xseg" in name:
        return "mask"
    if "gpen-bfr" in name:
        return "enhance"
    return "other"


def backend_name(raw) -> str:
    # faster._Fallback holds the native TensorRT session until its first error.
    if hasattr(raw, "fast") and hasattr(raw, "make_plain"):
        if raw.fast is not None:
            return "TensorRT-RTX"
        if raw.plain is not None:
            return backend_name(raw.plain)
        return "TensorRT-RTX (not run yet)"
    if hasattr(raw, "_session"):
        return backend_name(raw._session)
    if type(raw).__name__ == "TensorRTSession":
        return "TensorRT-RTX"
    try:
        providers = raw.get_providers()
        if providers:
            return "+".join(p.replace("ExecutionProvider", "") for p in providers)
    except Exception:
        pass
    return type(raw).__name__


class TrackedSession:
    def __init__(self, raw, model_path):
        self.raw = raw
        self.model = Path(model_path).name
        self.stage = model_stage(model_path)

    def __getattr__(self, name):
        attr = getattr(self.raw, name)
        if name in ("run_torch", "run_cuda") and callable(attr):
            return lambda *args, **kwargs: self._timed(attr, args, kwargs)
        return attr

    def _timed(self, method, args, kwargs):
        before = backend_name(self.raw)
        started = time.perf_counter()
        try:
            return method(*args, **kwargs)
        finally:
            after = backend_name(self.raw)
            METRICS.model_add(self.model, self.stage, before, time.perf_counter() - started, before, after)

    def run(self, *args, **kwargs):
        return self._timed(self.raw.run, args, kwargs)

    def run_with_iobinding(self, *args, **kwargs):
        return self._timed(self.raw.run_with_iobinding, args, kwargs)


def query_gpu(fields: str) -> list[str] | None:
    """One row of nvidia-smi values, or None when nvidia-smi cannot be read."""
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=6, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.strip().splitlines()
    return [part.strip() for part in lines[0].split(",")] if lines else None


GPU_TELEMETRY_FIELDS = "memory.used,utilization.gpu,utilization.memory,power.draw"


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"n/a", "[n/a]", "[not supported]", "not supported"}:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_int(value: str | None) -> int | None:
    parsed = _parse_float(value)
    return None if parsed is None else int(round(parsed))


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Linear-interpolation percentile matching numpy.percentile."""
    if not sorted_values:
        raise ValueError("Cannot compute percentile of an empty series")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


def summarize_series(values: list[float | int | None], digits: int = 1) -> dict[str, float | None]:
    """Compute mean, p50, p95, and max over valid numeric samples."""
    clean = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not clean:
        return {"mean": None, "p50": None, "p95": None, "max": None}
    return {
        "mean": round(sum(clean) / len(clean), digits),
        "p50": round(_percentile(clean, 50.0), digits),
        "p95": round(_percentile(clean, 95.0), digits),
        "max": round(clean[-1], digits),
    }


def summarize_telemetry(samples: list[dict]) -> dict:
    """Aggregate GPU utilization/memory/power and system/process-tree CPU telemetry."""
    return {
        "sample_count": len(samples),
        "gpu_util_pct": summarize_series([s.get("gpu_util_pct") for s in samples], digits=1),
        "gpu_mem_util_pct": summarize_series([s.get("gpu_mem_util_pct") for s in samples], digits=1),
        "gpu_power_w": summarize_series([s.get("gpu_power_w") for s in samples], digits=1),
        "sys_cpu_pct": summarize_series([s.get("sys_cpu_pct") for s in samples], digits=1),
        "proc_cpu_pct": summarize_series([s.get("proc_cpu_pct") for s in samples], digits=1),
    }


def projected_minutes(target_frames: int, fps: float | None) -> float | None:
    """Project wall-clock minutes required to process target_frames at the given FPS."""
    if fps is None or not math.isfinite(fps) or fps <= 0:
        return None
    return round((target_frames / fps) / 60.0, 2)


def format_telemetry_line(label: str, telemetry: dict,
                          projected_50k: float | None = None,
                          projected_55k: float | None = None) -> str:
    """Format a compact 1-line GPU/CPU telemetry summary for console output."""
    def fmt_val(val: float | None, suffix: str = "") -> str:
        return "n/a" if val is None else f"{val:.1f}{suffix}"

    gpu = telemetry.get("gpu_util_pct") or {}
    mem = telemetry.get("gpu_mem_util_pct") or {}
    pwr = telemetry.get("gpu_power_w") or {}
    sys_cpu = telemetry.get("sys_cpu_pct") or {}
    proc_cpu = telemetry.get("proc_cpu_pct") or {}
    parts = [
        f"GPU util {fmt_val(gpu.get('mean'), '%')} (p50 {fmt_val(gpu.get('p50'), '%')}, "
        f"p95 {fmt_val(gpu.get('p95'), '%')}, max {fmt_val(gpu.get('max'), '%')})",
        f"mem {fmt_val(mem.get('mean'), '%')}",
        f"power {fmt_val(pwr.get('mean'), 'W')} (max {fmt_val(pwr.get('max'), 'W')})",
        f"sys CPU {fmt_val(sys_cpu.get('mean'), '%')} (max {fmt_val(sys_cpu.get('max'), '%')})",
        f"proc CPU {fmt_val(proc_cpu.get('mean'), '%')} (max {fmt_val(proc_cpu.get('max'), '%')})",
    ]
    if projected_50k is not None or projected_55k is not None:
        p50k = "n/a" if projected_50k is None else f"{projected_50k:.2f}"
        p55k = "n/a" if projected_55k is None else f"{projected_55k:.2f}"
        parts.append(f"proj 50k/55k: {p50k}/{p55k} min")
    return f"[{label}] telemetry: " + " | ".join(parts)


class ResourceMonitor:
    """Samples GPU VRAM/util/power (nvidia-smi), system CPU %, and process-tree RAM/CPU every 0.4 s."""

    def __init__(self, interval_s: float = 0.4, gpu_query=None, process=None,
                 sys_cpu_fn=None, clock=None, wall_clock=None):
        if process is None or sys_cpu_fn is None:
            import psutil
            if process is None:
                process = psutil.Process(os.getpid())
            if sys_cpu_fn is None:
                sys_cpu_fn = psutil.cpu_percent
        self.interval_s = max(0.05, float(interval_s))
        self._gpu_query = gpu_query
        self.process = process
        self._sys_cpu_fn = sys_cpu_fn
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self.lock = threading.Lock()
        self._sample_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.latest = {
            "gpu": None,
            "gpu_util_pct": None,
            "gpu_mem_util_pct": None,
            "gpu_power_w": None,
            "sys_cpu_pct": None,
            "proc_cpu_pct": None,
            "rss": 0.0,
            "tree": 0.0,
        }
        self.gpu_peak = self.rss_peak = self.tree_peak = None
        self._prev_proc_cpu_s: dict[tuple[int, float], float] | None = None
        self._last_cpu_wall: float | None = None
        self._last_wall_epoch: float | None = None
        self._sys_cpu_primed = False
        self._window_active = False
        self._window_start_t: float | None = None
        self._window_samples: list[dict] = []
        self._last_window_samples: list[dict] = []
        self._last_telemetry_summary: dict = summarize_telemetry([])
        self.thread = None

    def _read_gpu(self) -> tuple[int | None, float | None, float | None, float | None]:
        fetcher = self._gpu_query if self._gpu_query is not None else query_gpu
        row = fetcher(GPU_TELEMETRY_FIELDS)
        if not row:
            return None, None, None, None
        gpu_mib = _parse_int(row[0]) if len(row) > 0 else None
        gpu_util = _parse_float(row[1]) if len(row) > 1 else None
        gpu_mem_util = _parse_float(row[2]) if len(row) > 2 else None
        gpu_power = _parse_float(row[3]) if len(row) > 3 else None
        return gpu_mib, gpu_util, gpu_mem_util, gpu_power

    def _read_process_tree(self) -> tuple[float, float, dict[tuple[int, float], float]]:
        rss = self.process.memory_info().rss / MIB
        tree = rss
        cpu_times: dict[tuple[int, float], float] = {}
        try:
            root_ct = self.process.cpu_times()
            root_created = float(self.process.create_time()) if hasattr(self.process, "create_time") else 0.0
            cpu_times[(int(self.process.pid), root_created)] = float(root_ct.user) + float(root_ct.system)
        except Exception:
            pass
        try:
            children = self.process.children(recursive=True)
        except Exception:
            children = []
        for child in children:
            try:
                tree += child.memory_info().rss / MIB
                ct = child.cpu_times()
                created = float(child.create_time()) if hasattr(child, "create_time") else 0.0
                cpu_times[(int(child.pid), created)] = float(ct.user) + float(ct.system)
            except Exception:
                continue
        return rss, tree, cpu_times

    def sample(self, record: bool = True):
        with self._sample_lock:
            gpu_mib, gpu_util, gpu_mem_util, gpu_power = self._read_gpu()
            now_mono = float(self._clock())
            now_epoch = float(self._wall_clock())
            rss, tree, current_cpu_s = self._read_process_tree()
            try:
                sys_cpu_raw = self._sys_cpu_fn(interval=None)
            except TypeError:
                sys_cpu_raw = self._sys_cpu_fn()
            except Exception:
                sys_cpu_raw = None

            with self.lock:
                if not self._sys_cpu_primed:
                    self._sys_cpu_primed = True
                    sys_cpu_pct = None
                else:
                    sys_cpu_pct = _parse_float(sys_cpu_raw)

                proc_cpu_pct: float | None = None
                if self._prev_proc_cpu_s is not None and self._last_cpu_wall is not None:
                    dt = now_mono - self._last_cpu_wall
                    if dt > 1e-6:
                        delta_cpu = 0.0
                        for key, total_s in current_cpu_s.items():
                            if key in self._prev_proc_cpu_s:
                                delta_cpu += max(0.0, total_s - self._prev_proc_cpu_s[key])
                            else:
                                created = key[1]
                                if created > 0.0 and self._last_wall_epoch is not None and created >= self._last_wall_epoch - 0.05:
                                    delta_cpu += max(0.0, total_s)
                        proc_cpu_pct = (delta_cpu / dt) * 100.0

                self._prev_proc_cpu_s = current_cpu_s
                self._last_cpu_wall = now_mono
                self._last_wall_epoch = now_epoch

                self.latest = {
                    "gpu": gpu_mib,
                    "gpu_util_pct": gpu_util,
                    "gpu_mem_util_pct": gpu_mem_util,
                    "gpu_power_w": gpu_power,
                    "sys_cpu_pct": sys_cpu_pct,
                    "proc_cpu_pct": proc_cpu_pct,
                    "rss": rss,
                    "tree": tree,
                }
                if gpu_mib is not None:
                    self.gpu_peak = gpu_mib if self.gpu_peak is None else max(self.gpu_peak, gpu_mib)
                self.rss_peak = rss if self.rss_peak is None else max(self.rss_peak, rss)
                self.tree_peak = tree if self.tree_peak is None else max(self.tree_peak, tree)
                if record and self._window_active:
                    t_s = 0.0 if self._window_start_t is None else max(0.0, now_mono - self._window_start_t)
                    self._window_samples.append({
                        "t_s": round(t_s, 3),
                        "gpu_used_mib": gpu_mib,
                        "gpu_util_pct": None if gpu_util is None else round(gpu_util, 1),
                        "gpu_mem_util_pct": None if gpu_mem_util is None else round(gpu_mem_util, 1),
                        "gpu_power_w": None if gpu_power is None else round(gpu_power, 2),
                        "sys_cpu_pct": None if sys_cpu_pct is None else round(sys_cpu_pct, 1),
                        "proc_cpu_pct": None if proc_cpu_pct is None else round(proc_cpu_pct, 1),
                        "process_rss_mib": round(rss, 1),
                        "process_tree_rss_mib": round(tree, 1),
                    })

    def _loop(self):
        while not self.stop_event.is_set():
            self.sample(record=True)
            self.stop_event.wait(self.interval_s)

    def start(self):
        self.sample(record=False)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def begin_window(self) -> dict:
        self.sample(record=False)
        with self.lock:
            start = dict(self.latest)
            self.gpu_peak, self.rss_peak, self.tree_peak = start["gpu"], start["rss"], start["tree"]
            self._window_samples = []
            self._window_start_t = float(self._clock())
            self._window_active = True
        return start

    def end_window(self, start: dict) -> dict:
        self.sample(record=True)
        with self.lock:
            self._window_active = False
            gpu_start = start["gpu"]
            gpu_end = self.latest["gpu"]
            samples = list(self._window_samples)
            telemetry = summarize_telemetry(samples)
            self._last_window_samples = samples
            self._last_telemetry_summary = telemetry
            return {
                "gpu_used_start_mib": gpu_start,
                "gpu_used_peak_mib": self.gpu_peak,
                "gpu_used_end_mib": gpu_end,
                "gpu_used_delta_mib": None if self.gpu_peak is None or gpu_start is None else self.gpu_peak - gpu_start,
                "process_rss_peak_mib": round(self.rss_peak, 1),
                "process_tree_rss_peak_mib": round(self.tree_peak, 1),
                "process_tree_rss_delta_mib": round(self.tree_peak - start["tree"], 1),
                "telemetry_summary": telemetry,
            }

    def last_window_samples(self) -> list[dict]:
        with self.lock:
            return list(self._last_window_samples)

    def last_telemetry_summary(self) -> dict:
        with self.lock:
            return dict(self._last_telemetry_summary)

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)


def install_stage_wrappers() -> None:
    from roop import faster
    from roop.ProcessMgr import ProcessMgr
    from roop.ffmpeg_writer import FFMPEG_VideoWriter
    from roop.parts import Parts
    from roop.processors.Enhance_GPEN import Enhance_GPEN
    from roop.processors.FaceSwapInsightFace import FaceSwapInsightFace

    original_session = faster.session

    def tracked_session(model_path, providers, make_plain, folder):
        tracked = TrackedSession(original_session(model_path, providers, make_plain, folder), model_path)
        METRICS.models.append(tracked)
        return tracked

    faster.session = tracked_session

    original_frames = ProcessMgr._full_frames

    def timed_frames(*args, **kwargs):
        generator = original_frames(*args, **kwargs)
        while True:
            started = time.perf_counter()
            try:
                frame = next(generator)
            except StopIteration:
                return
            METRICS.add("decode", time.perf_counter() - started)
            yield frame

    ProcessMgr._full_frames = staticmethod(timed_frames)

    def wrap(owner, name, stage):
        original = getattr(owner, name)

        def timed(self, *args, **kwargs):
            started = time.perf_counter()
            try:
                return original(self, *args, **kwargs)
            finally:
                METRICS.add(stage, time.perf_counter() - started)

        setattr(owner, name, timed)

    wrap(ProcessMgr, "process_mask", "mask")
    wrap(ProcessMgr, "paste_face", "composite")
    wrap(FaceSwapInsightFace, "Run", "swap")
    wrap(Enhance_GPEN, "Run", "enhance")
    wrap(FFMPEG_VideoWriter, "write_frame", "encode")
    wrap(FFMPEG_VideoWriter, "close", "encode")
    wrap(Parts, "join", "encode")


def patch_face_analysis_cuda_sessions(engine, models_dir: Path) -> None:
    """InsightFace builds its own ONNX Runtime sessions on the CUDA path; wrap those too."""
    analyser = engine.faces.get_face_analyser()
    mapping = {
        "detection": "det_10g.onnx",
        "recognition": "w600k_r50.onnx",
        "landmark_2d_106": "2d106det.onnx",
        "landmark_3d_68": "1k3d68.onnx",
    }
    for key, model in analyser.models.items():
        locked = getattr(model, "session", None)
        raw = getattr(locked, "_session", None)
        if raw is None or isinstance(raw, TrackedSession):
            continue
        path = getattr(model, "model_file", None) or models_dir / "buffalo_l" / mapping.get(key, key)
        tracked = TrackedSession(raw, path)
        METRICS.models.append(tracked)
        locked._session = tracked


def stage_report(frame_count: int) -> dict:
    with METRICS.lock:
        seconds = dict(METRICS.seconds)
        calls = dict(METRICS.calls)
        model_seconds = dict(METRICS.model_seconds)
        model_calls = dict(METRICS.model_calls)
        per_model_seconds = dict(METRICS.per_model_seconds)
        per_model_calls = dict(METRICS.per_model_calls)
        per_model_stage = dict(METRICS.per_model_stage)
        fallbacks = list(METRICS.model_fallbacks)
        models = list(METRICS.models)
    denom = frame_count if frame_count > 0 else 1
    for stage in ("detect", "landmarks_recognition"):
        seconds[stage] = model_seconds.get(stage, 0.0)
        calls[stage] = model_calls.get(stage, 0)
    summed = sum(seconds.get(stage, 0.0) for stage in STAGE_NAMES)
    stages = {}
    for stage in STAGE_NAMES:
        total = seconds.get(stage, 0.0)
        stages[stage] = {
            "total_ms": round(total * 1000, 3),
            "ms_per_frame": round(total * 1000 / denom, 3) if frame_count > 0 else 0.0,
            "share_of_summed_stage_time_pct": round(100 * total / summed, 2) if summed else 0,
            "calls": calls.get(stage, 0),
        }
    backends, engine_metadata = {}, {}
    for tracked in models:
        backends[tracked.model] = backend_name(tracked.raw)
        raw = tracked.raw
        if hasattr(raw, "fast") and raw.fast is not None:
            raw = raw.fast
        elif hasattr(raw, "_session"):
            raw = raw._session
        engine_metadata[tracked.model] = {
            "backend": backend_name(tracked.raw),
            "precision": getattr(raw, "precision", None),
            "precision_method": getattr(raw, "precision_method", None),
            "engine_cache_hit": getattr(raw, "engine_cache_hit", None),
            "engine_build_s": round(getattr(raw, "build_seconds", 0.0), 3) if hasattr(raw, "build_seconds") else None,
            "engine_load_s": round(getattr(raw, "engine_load_seconds", 0.0), 3) if hasattr(raw, "engine_load_seconds") else None,
        }
    summed_models = sum(per_model_seconds.values())
    model_timings = {}
    for model_name in sorted(set(per_model_seconds) | set(backends)):
        total = per_model_seconds.get(model_name, 0.0)
        model_timings[model_name] = {
            "stage": per_model_stage.get(model_name, model_stage(model_name)),
            "backend": backends.get(model_name),
            "total_ms": round(total * 1000, 3),
            "ms_per_frame": round(total * 1000 / denom, 3) if frame_count > 0 else 0.0,
            "share_of_summed_model_time_pct": round(100 * total / summed_models, 2) if summed_models else 0.0,
            "calls": per_model_calls.get(model_name, 0),
        }
    return {
        "stages": stages,
        "models": model_timings,
        "summed_stage_ms_per_frame": round(summed * 1000 / denom, 3) if frame_count > 0 else 0.0,
        "summed_model_ms_per_frame": round(summed_models * 1000 / denom, 3) if frame_count > 0 else 0.0,
        "model_backends_final": backends,
        "engine_metadata": engine_metadata,
        "silent_or_logged_cuda_fallbacks": fallbacks,
    }


# ── folders, snapshots and the models link ──────────────────────────────────

def same_folder(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Size and modification time of every file under folder."""
    found = {}
    for root, _dirs, files in os.walk(folder):
        for name in files:
            path = Path(root) / name
            stat = path.stat()
            found[str(path.relative_to(folder))] = (stat.st_size, stat.st_mtime_ns)
    return found


def describe_snapshot_change(before: dict, after: dict) -> str:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(name for name in set(before) & set(after) if before[name] != after[name])
    if not (added or removed or changed):
        return "unchanged"
    return f"added {added[:5]}, removed {removed[:5]}, changed {changed[:5]}"


def link_models(code: Path, assets: Path) -> Path | None:
    """Give the code folder the assets' models. Returns the junction to remove afterwards, if one was made."""
    if same_folder(code, assets):
        return None
    link = code / MODELS_REL
    if os.path.lexists(link):
        if not link.is_dir():
            raise SetupError(f"{link} exists and is not a folder")
        return None  # the code folder brings its own models; they are used as they are
    target = assets / MODELS_REL
    try:
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    except BaseException:   # Ctrl+C here can come after Windows made the junction and before anyone knows of it
        if os.path.lexists(link):
            os.rmdir(link)  # takes away the junction only, never what it points to
        raise
    if made.returncode != 0 or not link.is_dir():
        raise SetupError(f"Could not create the models junction {link}: {made.stdout}{made.stderr}".strip())
    return link


def unlink_models(link: Path | None, assets: Path) -> None:
    if link is None:
        return
    os.rmdir(link)  # removes the junction only; the models folder is not touched
    if os.path.lexists(link):
        raise SetupError(f"The models junction {link} could not be removed")
    if not (assets / MODELS_REL).is_dir():
        raise SetupError("The models folder is missing after the run")


def copy_runtime(source: Path, destination: Path) -> None:
    """Copy the TensorRT runtime and the mixed-precision plans (the same set the baseline used)."""
    (destination / "cache").mkdir(parents=True, exist_ok=False)
    shutil.copy2(source / TRT_MARKER, destination / TRT_MARKER)
    for tree in TRT_TREES:
        shutil.copytree(source / tree, destination / tree)
    for entry in (source / "cache").iterdir():
        if entry.is_file() and ".mixed." in entry.name:
            shutil.copy2(entry, destination / "cache" / entry.name)


def git_commit(folder: Path) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(folder), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(folder), "status", "--porcelain"],
                               capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        return out + (" (uncommitted changes)" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return None


def baseline_run(results: list[dict], run_number: int) -> dict:
    for item in results:
        if Path(item["output_file"]).parent.name == f"run-{run_number}":
            return item
    raise SetupError(f"The baseline results have no run-{run_number}")


def expected_tensorrt_backend(model: str, baseline_backends: dict[str, str]) -> bool:
    """Return True if `model` should finish on a TensorRT backend in --engine tensorrt runs."""
    if model in baseline_backends:
        return baseline_backends[model].startswith("TensorRT")
    # TransNetV2 uses opset-17 ScatterElements(reduction="add"), intentionally kept on CUDA ORT.
    return not model.lower().startswith("transnetv2")


def baseline_paths(baseline: Path, engine: str, cold_run: int, warm_run: int) -> tuple[Path, dict[str, Path]]:
    """Select results and reference videos from the requested engine's baseline."""
    if engine not in {"cuda", "tensorrt"}:
        raise SetupError(f"Unsupported engine baseline: {engine}")
    results = baseline / f"{engine}_results.json"
    videos = {
        "cold": baseline / "outputs" / engine / f"run-{cold_run}" / CLIP_NAME,
        "warm": baseline / "outputs" / engine / f"run-{warm_run}" / CLIP_NAME,
    }
    return results, videos


# ── the engine run ──────────────────────────────────────────────────────────

def run_engine(args, code: Path, assets: Path, work: Path, models_dir: Path) -> dict:
    import cv2
    import numpy as np

    # The same import order as run_baseline.py, so the code under test resolves the same way.
    sys.path.insert(0, str(code))
    sys.path.insert(0, str(code / "app"))
    sys.path.insert(0, str(code / "server"))
    os.environ["NO_ALBUMENTATIONS_UPDATE"] = "1"
    os.environ["RECAST_DATA"] = str(work / "data")
    os.environ["RECAST_TRT_PACKAGE_DIR"] = str(work / "trt_package")
    (work / "data").mkdir(parents=True, exist_ok=True)

    from server.engine import Engine
    from server.options import SwapOptions

    install_stage_wrappers()
    monitor = ResourceMonitor()
    monitor.start()
    try:
        engine = Engine()
        engine.engine_choice = args.engine
        engine.precision = "mixed"
        engine.threads = args.threads
        engine.keep_models = True

        started = time.perf_counter()
        engine.start()
        engine_start_seconds = time.perf_counter() - started
        patch_face_analysis_cuda_sessions(engine, models_dir)

        clip = assets / CLIP_REL
        source_path = assets / SOURCE_REL
        cap = cv2.VideoCapture(str(clip))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        source_img = cv2.imread(str(source_path), cv2.IMREAD_COLOR)
        sources = engine.source_from_pictures([source_img])
        if not sources:
            raise SetupError(f"{source_path} did not produce a usable source face")
        face_sets = [sources[0][0]]
        options = SwapOptions(keep_audio=False)

        runs = []
        for label in ("cold", "warm"):
            output_dir = work / "outputs" / label
            output_dir.mkdir(parents=True, exist_ok=False)
            METRICS.reset()
            gpu_util = query_gpu("utilization.gpu")
            window = monitor.begin_window()
            gpu_util_before = _parse_int(gpu_util[0]) if gpu_util else None
            METRICS.enabled = True
            run_started = time.perf_counter()
            failed = engine.run([(str(clip), 0, frame_count, fps, ())], str(output_dir), options,
                                face_sets, [], lambda _position: None, draft=False)
            METRICS.enabled = False
            runtime = time.perf_counter() - run_started
            resources = monitor.end_window(window)
            output = output_dir / clip.name
            if not output.is_file():
                candidates = list(output_dir.glob("*.mp4"))
                if len(candidates) != 1:
                    raise SetupError(f"Expected one output video in {output_dir}, found {candidates}")
                output = candidates[0]
            measured = stage_report(frame_count)
            total_fps = frame_count / runtime if runtime > 0 else 0.0
            proj_50k = projected_minutes(50_000, total_fps)
            proj_55k = projected_minutes(55_000, total_fps)
            telemetry_summary = resources["telemetry_summary"]
            runs.append({
                "label": label,
                "engine_requested": args.engine,
                "precision_requested": "mixed",
                "threads_requested": args.threads,
                "threads_used": engine.g.execution_threads,
                "provider_setting": engine.provider,
                "faster_note": __import__("roop.faster", fromlist=["note"]).note,
                "engine_start_s": round(engine_start_seconds, 3),
                "gpu_utilization_before_pct": gpu_util_before,
                "runtime_s": round(runtime, 3),
                "total_fps": round(total_fps, 3),
                "projected_50k_minutes": proj_50k,
                "projected_55k_minutes": proj_55k,
                "input_frames": frame_count,
                "failed_frames": failed,
                "output_file": str(output),
                "stage_measurements": measured,
                "resources": resources,
                "telemetry_summary": telemetry_summary,
            })
            print(f"[{label}] {total_fps:.3f} FPS, {runtime:.3f} s, failed frames {failed}, "
                  f"peak GPU {resources['gpu_used_peak_mib']} MiB", flush=True)
            print(format_telemetry_line(label, telemetry_summary, proj_50k, proj_55k), flush=True)
    finally:
        monitor.close()
    return {"runs": runs, "engine_start_s": round(engine_start_seconds, 3), "input_frames": frame_count}


# ── run mode ────────────────────────────────────────────────────────────────

def run_mode(args) -> int:
    code = args.code.resolve()
    assets = args.assets.resolve()
    baseline = (args.baseline or assets / ".swarm" / "baseline").resolve()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = (args.work or assets / ".swarm" / "verify" / f"{stamp}-{args.engine}").resolve()

    for folder, label in ((code / "app" / "roop", "code (app\\roop)"), (code / "server", "code (server)"),
                          (assets / MODELS_REL, "assets models"), (assets / TRT_REL / "cache", "TensorRT cache"),
                          (baseline, "baseline folder")):
        if not folder.is_dir():
            raise SetupError(f"Missing {label}: {folder}")
    baseline_results_file, base_videos = baseline_paths(baseline, args.engine, args.baseline_cold, args.baseline_warm)
    for file, label in ((assets / CLIP_REL, "fixed clip"), (assets / SOURCE_REL, "source face"),
                        (baseline_results_file, "baseline results")):
        if not file.is_file():
            raise SetupError(f"Missing {label}: {file}")
    if args.engine == "tensorrt" and not (assets / TRT_REL / TRT_MARKER).is_file():
        raise SetupError(f"TensorRT is not installed in {assets / TRT_REL}")
    for protected in (assets / MODELS_REL, assets / "app" / "optional", code / MODELS_REL):
        inside, outer = (os.path.normcase(os.path.realpath(path)) for path in (work, protected))
        if inside == outer or inside.startswith(outer + os.sep):
            raise SetupError(f"The work folder must not be inside {protected}: {work}")
    if work.exists():
        raise SetupError(f"The work folder already exists; choose a new one: {work}")
    work.mkdir(parents=True)

    baseline_results = json.loads(baseline_results_file.read_text(encoding="utf-8"))
    base_cold = baseline_run(baseline_results, args.baseline_cold)
    base_warm = baseline_run(baseline_results, args.baseline_warm)
    for video in base_videos.values():
        if not video.is_file():
            raise SetupError(f"Missing baseline output: {video}")

    cache_source = assets / TRT_REL / "cache"
    cache_before = snapshot(cache_source)
    models_before = snapshot(assets / MODELS_REL)
    print(f"Code under test: {code} ({git_commit(code) or 'not a git checkout'})", flush=True)
    print(f"Assets: {assets}; work folder: {work}", flush=True)

    link = None
    report: dict = {"started": stamp, "code": str(code), "code_commit": git_commit(code), "assets": str(assets),
                    "work": str(work), "engine": args.engine, "baseline_engine": args.engine,
                    "baseline_results": str(baseline_results_file), "threads": args.threads,
                    "gpu": query_gpu("name,driver_version"), "baseline": str(baseline)}
    checks: list[dict] = []
    try:
        link = link_models(code, assets)
        report["models_junction_made"] = link is not None
        report["models_folder_used"] = str(code / MODELS_REL)
        if args.engine == "tensorrt":
            print("Copying the TensorRT runtime to the work folder (the original cache is not written)...", flush=True)
            copy_runtime(assets / TRT_REL, work / "trt_package")
        engine_result = run_engine(args, code, assets, work, assets / MODELS_REL)
        report["engine"] = engine_result

        strips_dir = work / "strips"
        comparisons = {}
        for label in ("cold", "warm"):
            run = next(item for item in engine_result["runs"] if item["label"] == label)
            comparisons[label] = compare_videos(Path(run["output_file"]), base_videos[label], strips_dir, label)
            run["comparison_vs_baseline"] = {key: value for key, value in comparisons[label].items()
                                             if key != "per_frame_ssim"}
            run["per_frame_ssim_vs_baseline"] = comparisons[label]["per_frame_ssim"]
            run["baseline_run"] = args.baseline_cold if label == "cold" else args.baseline_warm
            checks.append(check(f"{label}: failed frames = 0", run["failed_frames"] == 0,
                                f"failed frames {run['failed_frames']}"))
            checks.append(check(f"{label}: output frames = input frames",
                                comparisons[label]["candidate_frames_decoded"] == engine_result["input_frames"],
                                f"decoded {comparisons[label]['candidate_frames_decoded']}, input {engine_result['input_frames']}"))
            checks.append(check(f"{label}: input frames = baseline input frames",
                                engine_result["input_frames"] == int(base_cold["input_frames"]),
                                f"input {engine_result['input_frames']}, baseline {base_cold['input_frames']}"))
            checks.extend(comparison_checks(comparisons[label], f"{label} vs baseline run-{run['baseline_run']}"))
            if args.engine == "tensorrt":
                fallbacks = run["stage_measurements"]["silent_or_logged_cuda_fallbacks"]
                checks.append(check(f"{label}: no TensorRT model stayed on CUDA", not fallbacks and run["faster_note"] == "on",
                                    f"faster note {run['faster_note']!r}, fallbacks {fallbacks}"))
                # A model that fell back before the measuring began leaves no fallback to record, only its backend.
                base = base_warm.get("stage_measurements", {}).get("model_backends_final", {})
                slow = {model: backend for model, backend in run["stage_measurements"]["model_backends_final"].items()
                        if not backend.startswith("TensorRT") and expected_tensorrt_backend(model, base)}
                checks.append(check(f"{label}: every model ends on the backend of the baseline", not slow, f"{slow or 'all'}"))
            checks.append(check(f"{label}: threads used = requested", run["threads_used"] == args.threads,
                                f"used {run['threads_used']}, requested {args.threads}"))

        # Reference only: how much two unchanged baseline runs differ from each other.
        noise = compare_videos(base_videos["warm"], base_videos["cold"], None, "noise")
        report["baseline_repeat_noise"] = {key: value for key, value in noise.items() if key != "per_frame_ssim"}

        warm = next(item for item in engine_result["runs"] if item["label"] == "warm")
        base_fps = float(base_warm["total_fps"])
        ratio = warm["total_fps"] / base_fps - 1
        checks.append(check("warm FPS within 10% of baseline", abs(ratio) <= FPS_TOLERANCE,
                            f"now {warm['total_fps']:.3f} FPS, baseline {base_fps:.3f} FPS ({ratio:+.1%})", gating=False))
        report["fps"] = {"now_warm": warm["total_fps"], "baseline_warm": base_fps, "change_pct": round(100 * ratio, 2)}
    finally:
        unlink_error = None
        try:
            unlink_models(link, assets)
        except SetupError as exc:
            unlink_error = str(exc)

    cache_after = snapshot(cache_source)
    models_after = snapshot(assets / MODELS_REL)
    checks.append(check("TensorRT cache unchanged", cache_before == cache_after,
                        describe_snapshot_change(cache_before, cache_after)))
    checks.append(check("models folder unchanged", models_before == models_after,
                        describe_snapshot_change(models_before, models_after)))
    checks.append(check("models junction removed", unlink_error is None, unlink_error or "removed or not needed"))

    gating_failed = [item for item in checks if item["gating"] and not item["passed"]]
    report["checks"] = checks
    report["verdict"] = "PASS" if not gating_failed else "FAIL"
    (work / "verify_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\nChecks:")
    for item in checks:
        mark = "PASS" if item["passed"] else ("FAIL" if item["gating"] else "info")
        print(f"  [{mark}] {item['name']}: {item['detail']}")
    print(f"\nVerdict: {report['verdict']}  (report: {work / 'verify_report.json'})")
    return EXIT_PASS if not gating_failed else EXIT_FAILED


# ── compare mode and self-check ─────────────────────────────────────────────

def compare_mode(args) -> int:
    candidate, reference = Path(args.compare[0]).resolve(), Path(args.compare[1]).resolve()
    for path in (candidate, reference):
        if not path.is_file():
            raise SetupError(f"Missing video: {path}")
    work = args.work.resolve() if args.work else None
    if work is not None:
        work.mkdir(parents=True, exist_ok=True)
    result = compare_videos(candidate, reference, work / "strips" if work else None, "compare")
    checks = comparison_checks(result, "compare")
    result = {key: value for key, value in result.items() if key != "per_frame_ssim"} | {"checks": checks}
    print(json.dumps(result, indent=2))
    failed = [item for item in checks if not item["passed"]]
    print("PASS" if not failed else "FAIL: " + "; ".join(item["name"] for item in failed))
    return EXIT_PASS if not failed else EXIT_FAILED


def self_check() -> int:
    """Synthetic clips: an identical copy must pass; a dropped frame and a noisy copy must each fail."""
    import cv2
    import numpy as np

    folder = Path(tempfile.mkdtemp(prefix="verify-self-check-"))
    width, height, count = 320, 180, 30
    xs = np.arange(width)
    rng = np.random.default_rng(7)

    def frame(i):
        ramp = ((xs + 4 * i) % 256).astype(np.uint8)
        return np.dstack([np.tile(ramp, (height, 1)), np.tile(ramp[::-1], (height, 1)),
                          np.full((height, width), 40 + i, np.uint8)])

    def write(path, frames):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (width, height))
        if not writer.isOpened():
            raise SetupError("OpenCV cannot write MJPG video here")
        for item in frames:
            writer.write(item)
        writer.release()

    frames = [frame(i) for i in range(count)]
    reference = folder / "reference.avi"
    write(reference, frames)
    identical = folder / "identical.avi"
    shutil.copy2(reference, identical)
    dropped = folder / "dropped.avi"
    write(dropped, [item for i, item in enumerate(frames) if i != 10])
    noisy = folder / "noisy.avi"
    write(noisy, [np.clip(item.astype(np.int16) + rng.integers(-60, 61, item.shape), 0, 255).astype(np.uint8)
                  for item in frames])

    expectations = [("identical copy", identical, 0), ("one frame dropped", dropped, EXIT_FAILED),
                    ("heavy noise", noisy, EXIT_FAILED)]
    env = dict(os.environ, RECAST_VERIFY_CHILD="1")
    ok = True
    for name, candidate, expected in expectations:
        code = subprocess.call([sys.executable, str(Path(__file__).resolve()), "--compare", str(candidate),
                                str(reference), "--work", str(folder / name.replace(" ", "-"))],
                               env=env, stdout=subprocess.DEVNULL)
        good = code == expected
        ok = ok and good
        print(f"  {name}: exit {code}, expected {expected} -> {'ok' if good else 'WRONG'}")
    print("Self-check " + ("PASS" if ok else "FAIL"))
    return EXIT_PASS if ok else EXIT_FAILED


# ── entry point ─────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    hand_over_to_app_python(args.assets.resolve(), argv)
    try:
        if args.self_check:
            return self_check()
        if args.compare:
            return compare_mode(args)
        return run_mode(args)
    except SetupError as exc:
        print(f"SETUP ERROR: {exc}", file=sys.stderr)
        return EXIT_SETUP
    except ImportError as exc:
        print(f"SETUP ERROR: {exc}. Run this with {ASSETS_DEFAULT / APP_PYTHON_REL} (the app's Python).",
              file=sys.stderr)
        return EXIT_SETUP


if __name__ == "__main__":
    sys.exit(main())
