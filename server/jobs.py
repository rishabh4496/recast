"""A queue that swaps files one job at a time on a background thread."""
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
    items: list  # [(target, start, end, paints)], end exclusive
    options: SwapOptions
    face_sets: list
    target_faces: list
    batch: str | None = None  # jobs started together share this name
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
        return sum(end - start for _, start, end, _ in self.items)

    def info(self):
        elapsed = (self.finished or time.time()) - self.started if self.started else 0
        swapping = (self.finished or time.time()) - self.first_frame if self.first_frame else 0
        fps = (self.done - 1) / swapping if self.done > 1 and swapping > 0 else 0
        left = (self.total - self.done) / fps if fps and self.state == "running" else None
        return {"id": self.id, "state": self.state, "message": self.message, "done": self.done,
                "total": self.total, "progress": round(self.done / self.total, 4) if self.total else 0,
                "fps": round(fps, 2), "elapsed": round(elapsed, 1),
                "seconds_left": None if left is None else round(left, 1),
                "targets": [target.name for target, *_ in self.items],
                "items": [{"target_id": t.id, "name": t.name, "kind": t.kind, "start": start, "end": end}
                          for t, start, end, _ in self.items],
                "batch": self.batch, "results": self.results, "created": self.created}


class JobQueue:
    def __init__(self, engine, work_dir: Path, store, publish):
        self.engine, self.work_dir, self.store, self.publish = engine, work_dir, store, publish
        self.jobs = {}
        self.waiting = []  # in the order they will run
        self.paused = self.closing = False
        self.lock = threading.Condition()
        self.thread = threading.Thread(target=self._work, name="jobs", daemon=True)
        self.thread.start()

    def state(self):
        return {"paused": self.paused, "order": [job.id for job in list(self.waiting)]}

    def add(self, *jobs):
        with self.lock:
            for job in jobs:
                self.jobs[job.id] = job
                self._tell(job)
            self.waiting += jobs
            self._changed()

    def pause(self, paused):
        """A paused queue finishes the running job, but starts no other one."""
        with self.lock:
            self.paused = paused
            self._changed()

    def reorder(self, ids):
        """False when the queue has changed in the meantime."""
        with self.lock:
            if sorted(ids) != sorted(job.id for job in self.waiting):
                return False
            self.waiting.sort(key=lambda job: ids.index(job.id))
            self._changed()
            return True

    def cancel(self, job):
        with self.lock:
            if job.state in FINISHED:
                return
            job.cancelled = True
            running = job.state == "running"
            if running:
                job.message = "Stopping"
            else:
                self.waiting.remove(job)
                job.state, job.message, job.finished = "cancelled", "Stopped", time.time()
                self._changed()
        if running:
            self.engine.cancel()
        self._tell(job)

    def forget(self, job):
        """Drop a finished job from the list; its results stay."""
        with self.lock:
            if job.state not in FINISHED:
                return False
            self.jobs.pop(job.id, None)
        self.publish({"type": "job_removed", "id": job.id})
        return True

    def uses(self, target):
        return any(job.state not in FINISHED and any(t is target for t, *_ in job.items)
                   for job in list(self.jobs.values()))

    def close(self):
        with self.lock:
            self.closing = True
            self.lock.notify_all()
        for job in list(self.jobs.values()):
            self.cancel(job)
        self.thread.join(30)

    def _changed(self):
        self.publish({"type": "queue", "queue": self.state()})
        self.lock.notify_all()

    def _next(self):
        with self.lock:
            self.lock.wait_for(lambda: self.closing or (self.waiting and not self.paused))
            if self.closing:
                return None
            job = self.waiting.pop(0)
            job.state, job.message, job.started = "running", "Loading the models", time.time()
            self._changed()
            return job

    def _tell(self, job):
        self.publish({"type": "job", "job": job.info()})

    def _work(self):
        while (job := self._next()) is not None:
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

        failed = self.engine.run([(t.path, start, end, t.fps, paints) for t, start, end, paints in job.items], folder,
                                 job.options, job.face_sets, job.target_faces, progress)
        if job.cancelled:
            return "cancelled", "Stopped"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        missing = []
        for target, *_ in job.items:
            # exactly one file per input; "__temp" files are leftovers of a failed step
            made = next((f for f in folder.glob(f"{target.path.stem}.*") if f.stat().st_size), None)
            if made is None:
                missing.append(target.name)
                continue
            result = save_result(made, self.store.output, f"{clean_name(target.name)[0]} recast {stamp}{made.suffix}")
            job.results.append(result.name)
        if missing:
            return "error", f"No result for: {', '.join(missing)}"
        job.done = job.total
        if failed:
            return "done", f"Finished, but {failed} frames were left unswapped because of GPU errors"
        return "done", "Finished"
