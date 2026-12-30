"""Background progress records for short face-angle capture scans."""
from dataclasses import dataclass, field
import threading
import time
import uuid


@dataclass
class CaptureJob:
    faceset_id: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"
    stage: str = "queued"
    message: str = "Waiting to start"
    scanned: int = 0
    total: int = 0
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    scan_started: float | None = None
    result: dict | None = None
    error: str | None = None
    error_status: int | None = None
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def update(self, stage, message, scanned=None, total=None):
        with self.lock:
            self.stage, self.message = stage, message
            if stage in {"scan", "detect"} and self.scan_started is None:
                self.scan_started = time.monotonic()
            if scanned is not None:
                self.scanned = max(self.scanned, int(scanned))
            if total is not None:
                self.total = max(0, int(total))

    def info(self):
        with self.lock:
            now = self.finished or time.time()
            began = self.started or self.created
            elapsed = max(0.0, now - began)
            remaining = max(0, self.total - self.scanned)
            scan_elapsed = max(0.0, time.monotonic() - self.scan_started) if self.scan_started is not None else 0.0
            rate = self.scanned / scan_elapsed if scan_elapsed > 0 else 0.0
            seconds_left = (remaining / rate if rate > 0 and self.state in {"queued", "running"}
                            and self.stage not in {"prepare", "save"} else None)
            return {
                "id": self.id, "faceset_id": self.faceset_id, "state": self.state,
                "stage": self.stage, "message": self.message,
                "scanned": self.scanned, "total": self.total,
                "progress": round(self.scanned / self.total, 4) if self.total else 0.0,
                "elapsed": round(elapsed, 1),
                "seconds_left": None if seconds_left is None else round(seconds_left, 1),
                "created": self.created, "started": self.started, "finished": self.finished,
                "result": self.result, "error": self.error, "error_status": self.error_status,
            }


class CaptureJobs:
    """Keep active and recent angle-capture jobs addressable while the app is open."""

    def __init__(self, keep=100):
        self.keep = keep
        self.lock = threading.RLock()
        self.jobs = {}
        self.closed = False

    def start(self, faceset_id, worker):
        job = CaptureJob(faceset_id)
        with self.lock:
            if self.closed:
                raise RuntimeError("Face-angle capture is shutting down")
            self._trim_locked()
            self.jobs[job.id] = job
        thread = threading.Thread(target=self._run, args=(job, worker), name=f"capture-{job.id[:8]}", daemon=True)
        thread.start()
        return job

    def _run(self, job, worker):
        with job.lock:
            if job.cancelled.is_set():
                self._finish(job, "cancelled", "cancelled", "Face-angle capture was cancelled")
                return
            job.state, job.stage, job.started = "running", "prepare", time.time()
        try:
            result = worker(job)
            if job.cancelled.is_set():
                self._finish(job, "cancelled", "cancelled", "Face-angle capture was cancelled")
            else:
                with job.lock:
                    job.result = result
                self._finish(job, "done", "done", "Angle capture complete")
        except Exception as exc:
            if job.cancelled.is_set():
                self._finish(job, "cancelled", "cancelled", "Face-angle capture was cancelled")
                return
            detail = getattr(exc, "detail", None) or str(exc) or "Face-angle capture failed"
            status = getattr(exc, "status_code", None)
            try:
                status = int(status) if status is not None else 500
            except (TypeError, ValueError):
                status = 500
            self._finish(job, "error", "error", detail, status)

    @staticmethod
    def _finish(job, state, stage, message, error_status=None):
        with job.lock:
            job.state, job.stage, job.message = state, stage, message
            job.error = message if state == "error" else None
            job.error_status = error_status if state == "error" else None
            job.finished = time.time()

    def get(self, faceset_id, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            return job if job is not None and job.faceset_id == faceset_id else None

    def cancel(self, faceset_id, job_id):
        job = self.get(faceset_id, job_id)
        if job is None:
            return None
        with job.lock:
            if job.state not in {"queued", "running"}:
                return job
            job.cancelled.set()
            if job.state == "queued":
                job.state, job.stage = "cancelled", "cancelled"
                job.message = "Face-angle capture was cancelled"
                job.error = None
                job.error_status = None
                job.finished = time.time()
        return job

    def close(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
        for job in jobs:
            if job.state in {"queued", "running"}:
                self.cancel(job.faceset_id, job.id)

    def _trim_locked(self):
        finished = sorted((job for job in self.jobs.values() if job.finished), key=lambda job: job.finished)
        for job in finished[:max(0, len(self.jobs) - self.keep + 1)]:
            self.jobs.pop(job.id, None)
