"""A queue that swaps files one job at a time on a background thread."""
import queue
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .media import clean_name, save_result
from .options import SwapOptions

FINISHED = {"done", "cancelled", "error"}


@dataclass
class Job:
    items: list  # [(target, start, end)], end exclusive
    options: SwapOptions
    face_sets: list
    target_faces: list
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "queued"  # queued, running, done, cancelled or error
    message: str = "Waiting"
    done: int = 0
    results: list = field(default_factory=list)
    created: float = field(default_factory=time.time)
    started: float = 0
    finished: float = 0
    first_frame: float = 0  # when it was done; loading the models before it says nothing about the speed
    cancelled: bool = False

    @property
    def total(self):
        return sum(end - start for _, start, end in self.items)

    def info(self):
        elapsed = (self.finished or time.time()) - self.started if self.started else 0
        swapping = (self.finished or time.time()) - self.first_frame if self.first_frame else 0
        fps = (self.done - 1) / swapping if self.done > 1 and swapping > 0 else 0
        left = (self.total - self.done) / fps if fps and self.state == "running" else None
        return {"id": self.id, "state": self.state, "message": self.message, "done": self.done,
                "total": self.total, "progress": round(self.done / self.total, 4) if self.total else 0,
                "fps": round(fps, 2), "elapsed": round(elapsed, 1),
                "seconds_left": None if left is None else round(left, 1),
                "targets": [target.name for target, _, _ in self.items],
                "results": self.results, "created": self.created}


class JobQueue:
    def __init__(self, engine, work_dir: Path, output_dir: Path, publish):
        self.engine, self.work_dir, self.output_dir, self.publish = engine, work_dir, output_dir, publish
        self.jobs = {}
        self.lock = threading.Lock()
        self.queue = queue.Queue()
        self.thread = threading.Thread(target=self._work, name="jobs", daemon=True)
        self.thread.start()

    def add(self, job):
        with self.lock:
            self.jobs[job.id] = job
        self._tell(job)
        self.queue.put(job)
        return job

    def cancel(self, job):
        with self.lock:
            if job.state in FINISHED:
                return
            job.cancelled = True
            running = job.state == "running"
            if running:
                job.message = "Stopping"
            else:
                job.state, job.message, job.finished = "cancelled", "Stopped", time.time()
        if running:
            self.engine.cancel()
        self._tell(job)

    def uses(self, target):
        return any(job.state not in FINISHED and any(t is target for t, _, _ in job.items)
                   for job in list(self.jobs.values()))

    def close(self):
        for job in list(self.jobs.values()):
            self.cancel(job)
        self.queue.put(None)
        self.thread.join(30)

    def _tell(self, job):
        self.publish({"type": "job", "job": job.info()})

    def _work(self):
        while (job := self.queue.get()) is not None:
            with self.lock:
                if job.cancelled:
                    continue
                job.state, job.message, job.started = "running", "Loading the models", time.time()
            self._tell(job)
            folder = self.work_dir / job.id
            state, message = "error", "Something went wrong"
            try:
                state, message = self._run(job, folder)
            except Exception as exc:
                traceback.print_exc()
                message = str(exc) or type(exc).__name__
            shutil.rmtree(folder, ignore_errors=True)
            with self.lock:
                if job.cancelled:
                    state, message = "cancelled", "Stopped"
                job.state, job.message, job.finished = state, message, time.time()
            self._tell(job)

    def _run(self, job, folder):
        folder.mkdir(parents=True)
        last_told = 0

        def progress(done):
            nonlocal last_told
            job.done = min(done, job.total)
            job.first_frame = job.first_frame or time.time()
            if not job.cancelled:
                job.message = "Swapping"
            if time.monotonic() - last_told > 0.1:
                last_told = time.monotonic()
                self._tell(job)

        failed = self.engine.run([(t.path, start, end, t.fps) for t, start, end in job.items], folder,
                                 job.options, job.face_sets, job.target_faces, progress)
        if job.cancelled:
            return "cancelled", "Stopped"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        missing = []
        for target, _, _ in job.items:
            # exactly one file per input; "__temp" files are leftovers of a failed step
            made = next((f for f in folder.glob(f"{target.path.stem}.*") if f.stat().st_size), None)
            if made is None:
                missing.append(target.name)
                continue
            result = save_result(made, self.output_dir, f"{clean_name(target.name)[0]} recast {stamp}{made.suffix}")
            job.results.append(result.name)
        if missing:
            return "error", f"No result for: {', '.join(missing)}"
        job.done = job.total
        if failed:
            return "done", f"Finished, but {failed} frames were left unswapped because of GPU errors"
        return "done", "Finished"
