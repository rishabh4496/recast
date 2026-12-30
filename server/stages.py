"""The four steps of a video job, as the job views show them."""
import threading
import time

STEPS = (("scan", "Scan"), ("prepass", "Prepass"), ("swap", "Swap"), ("finalize", "Finalize"))


class Stages:
    """Filled from the render threads. A job without a video has none."""

    def __init__(self, video=False):
        self.lock = threading.Lock()
        self.steps = {key: {"id": key, "label": label, "state": "pending", "progress": 0.0, "detail": ""}
                      for key, label in STEPS} if video else {}
        self.began, self.wall = {}, {}
        self.scans = []     # what Stage 1 found, per video

    def set(self, key, state, progress=None, detail="", stats=None):
        """Whether the state of a step changed."""
        with self.lock:
            step = self.steps.get(key)
            if step is None:
                return False
            changed = step["state"] != state
            if changed and state == "running":
                self.began[key] = time.monotonic()
            elif changed and key in self.began:
                self.wall[key] = self.wall.get(key, 0) + time.monotonic() - self.began.pop(key)
            step["state"] = state
            if progress is not None:
                step["progress"] = round(min(1.0, max(0.0, progress)), 3)
            if detail or changed:
                step["detail"] = detail
            if stats:
                self.scans.append(stats)
            return changed

    def info(self):
        with self.lock:
            return [dict(step) for step in self.steps.values()] or None

    def current(self):
        """The step to name: the swap once it runs, else the latest that does."""
        with self.lock:
            running = [key for key, step in self.steps.items() if step["state"] == "running"]
        return "swap" if "swap" in running else running[-1] if running else None

    def report(self, frames, seconds, finalize=None):
        with self.lock:
            skipped = sum(scan["total"] - scan["active"] for scan in self.scans)
            report = {
                "active_ranges": sum(scan["ranges"] for scan in self.scans),
                "active_frames": max(0, frames - skipped), "total_frames": frames,
                "skipped_frames_pct": round(100 * skipped / frames, 1) if frames else 0.0,
                "wall_s": {key: round(self.wall.get(key, 0.0), 2) for key, _ in STEPS},
                "effective_fps": round(frames / seconds, 2) if seconds > 0 else 0.0,
                "verified": bool(finalize and finalize.get("verified")),
                "warnings": list(finalize.get("warnings", ())) if finalize else [],
            }
            if finalize and finalize.get("splice") is not None:
                report["splice"] = finalize["splice"]
            return report
