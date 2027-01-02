"""Builds the audit of a swap job, both while it runs and once it has ended, from the same places."""
import time

from . import diagnose
from .jobs import attempt_video_counts

TIMING_BASIS = ("Wall time around model processor calls; includes processor-side preparation and output conversion, "
                "not GPU-kernel-only time. Waiting for a turn on the graphics card is counted on its own.")


def _video(job):
    for target, *_ in job.items:
        if target.kind == "video":
            return {"width": getattr(target, "width", None), "height": getattr(target, "height", None),
                    "fps": getattr(target, "fps", None)}
    return None


def _video_profile(job):
    """Preserve each video's resolution and frame share for mixed-size batch comparisons."""
    return [{"height": getattr(target, "height", None), "frames": max(0, int(end) - int(start))}
            for target, start, end, *_ in job.items if target.kind == "video"]


def build(job, engine, faster_note, history, auto_convert=False):
    """The record of `job`. `history` gives the earlier records, newest first; it is asked once per job."""
    running = job.state in ("queued", "running")
    report = dict(job.report or {})
    stages = job.stages
    measured, detail = stages.model_metrics(), stages.detail_metrics()
    runtime = getattr(engine, "runtime_settings", None)
    runtime = runtime if isinstance(runtime, dict) else {}
    engine_choice = runtime.get("engine_choice", getattr(engine, "engine_choice", "cuda"))
    now = time.time()
    finished = now if running or not job.finished else job.finished
    monitor = job.monitor
    host, timeline, live = monitor.snapshot() if monitor is not None else ({}, {}, {})
    run_frames = attempt_video_counts(job) if job.has_video else {"done": 0, "total": 0}
    record = {
        "id": job.id,
        "created": job.created,
        "started": job.started or None,
        "finished": finished,
        "outcome": "running" if running else job.state,
        "message": job.message,
        "kind": job.kind,
        "batch": job.batch,
        "run_frame_counts": run_frames,
        "targets": [{"name": target.name, "kind": target.kind, "start": start, "end": end,
                     "frames": end - start} for target, start, end, _ in job.items],
        "video": _video(job),
        "video_profile": _video_profile(job),
        "frame_counts": {"done": job.done, "total": job.total, "saved": job.kept},
        "models": {"swapper": job.options.swapper, "enhancer": job.options.enhancer, "mask": job.options.mask},
        "provider": engine.provider,
        "runtime": {
            "engine_choice": engine_choice,
            "precision": runtime.get("precision", getattr(engine, "precision", "mixed")),
            "threads": runtime.get("threads", getattr(engine, "threads", 3)),
            "keep_models": runtime.get("keep_models", getattr(engine, "keep_models", True)),
            "faster_note": faster_note if engine_choice == "tensorrt" else "off",
        },
        "settings": job.options.model_dump(mode="json"),
        "prepare_s": round(job.first_frame - job.started, 2) if job.first_frame and job.started else None,
        "stage_wall_s": stages.durations(),
        "stage_spans": stages.timespans(),
        "model_timings_ms": report.get("model_timings_ms") or measured["model_timings_ms"],
        "model_calls": report.get("model_calls") or measured["model_calls"],
        "model_names": measured["model_names"],
        "active_step": measured["active_step"] if running else None,
        **detail,
        "timing_basis": TIMING_BASIS,
        "stage_details": stages.info() or [],
        "results": list(job.results),
        "report": report,
        "host": host,
        "telemetry": timeline,
    }
    if job.usual is None:
        job.usual = diagnose.baseline(history(), record)
    recent = monitor.recent_rate() if monitor is not None else None
    record["analysis"] = diagnose.analyse(
        record, job.usual, live=live if running else None, recent_fps=recent,
        elapsed=finished - job.started if job.started else 0.0,
        converting=auto_convert and job.kind != "draft")
    return record
