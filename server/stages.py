"""The four steps of a video job, as the job views show them."""
import threading
import time

STEPS = (("scan", "Scan"), ("prepass", "Prepass"), ("swap", "Swap"), ("finalize", "Finalize"))


class Stages:
    """Filled from the render threads. A job without a video has none."""

    def __init__(self, video=False):
        self.lock = threading.Lock()
        self.steps = {key: {"id": key, "label": label, "state": "pending", "progress": 0.0, "detail": "",
                            "done": 0, "total": None, "remaining": None, "rate": None, "eta_s": None}
                      for key, label in STEPS} if video else {}
        self.began, self.wall = {}, {}
        self.scans = []     # what Stage 1 found, per video
        self.model_timings_ms, self.model_calls = {}, {}
        self.active_step, self.model_names = None, {}
        self.model_stats, self.pipeline, self.failed_frames = {}, {}, 0
        self.origin, self.spans = time.monotonic(), {}      # when each step began and ended, from the job's start
        self.preparing, self.preparing_since = "", None

    def set(self, key, state, progress=None, detail="", stats=None, done=None, total=None, baseline=0):
        """Whether the state of a step changed."""
        with self.lock:
            step = self.steps.get(key)
            if isinstance(stats, dict):
                self._metrics_locked(stats)
                if done is None and "done" in stats:
                    done = stats["done"]
                if total is None and "total" in stats:
                    total = stats["total"]
            if step is None:
                return False
            changed = step["state"] != state
            if changed and state == "running":
                self.began[key] = time.monotonic()
                self.spans.setdefault(key, [self.began[key] - self.origin, None])[1] = None
            elif changed and key in self.began:
                ended = time.monotonic()
                self.wall[key] = self.wall.get(key, 0) + ended - self.began.pop(key)
                self.spans[key][1] = ended - self.origin
            step["state"] = state
            if progress is not None:
                step["progress"] = round(min(1.0, max(0.0, progress)), 3)
            if detail or changed:
                step["detail"] = detail
            if stats and key == "scan":
                self.scans.append(stats)
            if done is not None:
                step["done"] = max(0, int(done))
            if total is not None:
                step["total"] = max(0, int(total))
            step["remaining"] = (max(0, step["total"] - step["done"])
                                 if step["total"] is not None else None)
            started = self.began.get(key)
            elapsed = max(0.0, time.monotonic() - started) if started is not None else self.wall.get(key, 0.0)
            worked = max(0, step["done"] - max(0, int(baseline or 0)))
            step["rate"] = round(worked / max(elapsed, 1e-6), 2) if worked > 0 else None
            step["eta_s"] = (round(step["remaining"] / step["rate"], 2)
                             if state == "running" and step["remaining"] is not None
                             and step["remaining"] > 0 and step["rate"] and step["rate"] > 0 else None)
            if state != "running":
                step["eta_s"] = None
            return changed

    def _metrics_locked(self, values):
        if isinstance(values.get("model_timings_ms"), dict):
            self.model_timings_ms = {str(name): round(max(0.0, float(value)), 2)
                                     for name, value in values["model_timings_ms"].items()}
        if isinstance(values.get("model_calls"), dict):
            self.model_calls = {str(name): max(0, int(value)) for name, value in values["model_calls"].items()}
        if "active_step" in values:
            self.active_step = values["active_step"]
        if isinstance(values.get("model_names"), dict):
            self.model_names = {str(name): str(value) for name, value in values["model_names"].items() if value}
        if isinstance(values.get("model_stats"), dict):
            self.model_stats = values["model_stats"]
        if isinstance(values.get("pipeline"), dict):
            self.pipeline = values["pipeline"]
        if values.get("failed_frames") is not None:
            self.failed_frames = max(0, int(values["failed_frames"]))

    def record_metrics(self, model_timings_ms=None, model_calls=None, active_step=None, model_names=None,
                       model_stats=None, pipeline=None, failed_frames=None):
        """Store processor telemetry, including for jobs that have no video stages."""
        values = {"model_timings_ms": model_timings_ms, "model_calls": model_calls,
                  "active_step": active_step, "model_names": model_names, "model_stats": model_stats,
                  "pipeline": pipeline, "failed_frames": failed_frames}
        with self.lock:
            self._metrics_locked(values)

    def detail_metrics(self):
        """The per-model percentiles, the pipeline's own timers and the frames left unswapped."""
        with self.lock:
            return {"model_stats": dict(self.model_stats), "pipeline": dict(self.pipeline),
                    "failed_frames": self.failed_frames}

    def timespans(self):
        """[start, end] of each step that ran, in seconds from the start of the job."""
        now = time.monotonic() - self.origin
        with self.lock:
            return {key: [round(start, 2), round(now if end is None else end, 2)]
                    for key, (start, end) in self.spans.items()}

    def set_preparing(self, text):
        """Set the exact model or preparation operation currently in progress."""
        text = str(text or "")
        with self.lock:
            if text and not self.preparing:
                self.preparing_since = time.monotonic()
            elif not text:
                self.preparing_since = None
            self.preparing = text

    def info(self):
        with self.lock:
            return [dict(step) for step in self.steps.values()] or None

    def current(self):
        """The step to name: the swap once it runs, else the latest that does."""
        with self.lock:
            running = [key for key, step in self.steps.items() if step["state"] == "running"]
        return "swap" if "swap" in running else running[-1] if running else None

    def durations(self):
        """Wall seconds per stage, including a stage that is still running."""
        now = time.monotonic()
        with self.lock:
            if not self.steps:
                return {}
            return {key: round(self.wall.get(key, 0.0) + (now - self.began[key] if key in self.began else 0.0), 3)
                    for key, _ in STEPS}

    def model_metrics(self):
        with self.lock:
            return {"model_timings_ms": dict(self.model_timings_ms), "model_calls": dict(self.model_calls),
                    "active_step": self.active_step, "model_names": dict(self.model_names)}

    def report(self, frames, seconds, finalize=None):
        with self.lock:
            skipped = sum(scan["total"] - scan["active"] for scan in self.scans)
            report = {
                "active_ranges": sum(scan["ranges"] for scan in self.scans),
                "active_frames": max(0, frames - skipped), "total_frames": frames,
                "skipped_frames_pct": round(100 * skipped / frames, 1) if frames else 0.0,
                "wall_s": {key: round(self.wall.get(key, 0.0), 2) for key, _ in STEPS},
                "model_timings_ms": dict(self.model_timings_ms),
                "model_calls": dict(self.model_calls),
                "effective_fps": round(frames / seconds, 2) if seconds > 0 else 0.0,
                "verified": bool(finalize and finalize.get("verified")),
                "warnings": list(finalize.get("warnings", ())) if finalize else [],
            }
            if finalize and finalize.get("splice") is not None:
                report["splice"] = finalize["splice"]
            return report
