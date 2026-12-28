"""A queue that swaps files one job at a time on a background thread."""
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .media import clean_name, save_result
from .options import SwapOptions
from .unfinished import is_done, kept_frames, load, mark, prepare, result_of

FINISHED = {"done", "cancelled", "error"}


@dataclass
class Job:
    items: list  # [(target, start, end, paints)], end exclusive
    options: SwapOptions
    face_sets: list
    target_faces: list
    batch: str | None = None  # jobs started together share this name
    kind: str = "swap"  # swap, draft or redo
    finish: Callable | None = field(default=None, repr=False)   # finish(job, {target id: file}) hands out the results its own way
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
    folder: Path | None = field(default=None, repr=False)
    start_done: int = 0
    shutting_down: bool = False
    resuming: bool = False
    finishing: bool = False
    kept: int = 0
    made: list = field(default_factory=list)  # [(result name, target id, start, end)]
    pausing: bool = False  # stopped to pause the queue: it waits again at the front
    again: Callable | None = field(default=None, repr=False)  # makes this job anew, for one with files of its own

    @property
    def lasts(self):
        """Whether it can go on after a stop. A `finish` function cannot be saved."""
        return self.has_video and self.finish is None

    @property
    def total(self):
        return sum(end - start for _, start, end, _ in self.items)

    @property
    def has_video(self):
        return any(target.kind == "video" for target, *_ in self.items)

    @property
    def can_resume(self):
        return self.state in {"cancelled", "error"} and self.lasts and self.folder is not None and self.folder.is_dir()

    def info(self, can_resume=None):
        elapsed = (self.finished or time.time()) - self.started if self.started else 0
        swapping = (self.finished or time.time()) - self.first_frame if self.first_frame else 0
        new_frames = self.done - self.start_done
        fps = (new_frames - 1) / swapping if new_frames > 1 and swapping > 0 else 0
        left = (self.total - self.done) / fps if fps and self.state == "running" else None
        if can_resume is None:
            can_resume = self.can_resume
        return {"id": self.id, "state": self.state, "message": self.message, "done": self.done,
                "total": self.total, "progress": round(self.done / self.total, 4) if self.total else 0,
                "fps": round(fps, 2), "elapsed": round(elapsed, 1),
                "seconds_left": None if left is None else round(left, 1),
                "can_resume": can_resume, "kept": self.kept,
                "targets": [target.name for target, *_ in self.items],
                "items": [{"target_id": t.id, "name": t.name, "kind": t.kind, "start": start, "end": end}
                          for t, start, end, _ in self.items],
                "batch": self.batch, "kind": self.kind, "results": self.results, "created": self.created}


class JobQueue:
    def __init__(self, engine, work_dir: Path, store, publish, restored=()):
        self.engine, self.work_dir, self.store, self.publish = engine, work_dir, store, publish
        self.jobs = {job.id: job for job in restored}
        self.waiting = []  # in the order they will run
        self.paused = self.closing = False
        self.on_change = None  # called after every change, from any thread: it must not wait for a lock
        self.lock = threading.Condition()
        self.thread = threading.Thread(target=self._work, name="jobs", daemon=True)
        self.thread.start()

    def state(self):
        return {"paused": self.paused, "order": [job.id for job in list(self.waiting)]}

    def add(self, *jobs):
        for job in jobs:
            if job.lasts:
                folder = self.work_dir / job.id
                try:
                    prepare(job, folder)
                except Exception:   # it can still run, only not after a restart
                    traceback.print_exc()
                    shutil.rmtree(folder, ignore_errors=True)
        infos = [job.info() for job in jobs]
        with self.lock:
            for job in jobs:
                self.jobs[job.id] = job
            self.waiting += jobs
            for info in infos:
                self.publish({"type": "job", "job": info})
            self._changed()

    def pause(self, paused, now=False):
        """A paused queue finishes the running job, but starts no other one. `now` also stops the
        running job at once: it waits at the front again and goes on from its last checkpoint."""
        stopping = False
        with self.lock:
            self.paused = paused
            running = next((job for job in self.jobs.values() if job.state == "running"), None)
            if paused and now and running and not (running.cancelled or running.finishing):
                running.pausing = running.cancelled = stopping = True
                running.message = "Stopping"
                self._tell(running)
            if not paused:
                for job in self.waiting:
                    if job.message == "Paused":
                        job.message = "Waiting"
                        self._tell(job)
            self._changed()
        if stopping:
            self.engine.cancel()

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
            if job.state in FINISHED or job.resuming or job.finishing:
                return
            job.cancelled = True
            job.pausing = False     # a stop to pause becomes a plain stop
            running = job.state == "running"
            if running:
                job.message = "Stopping"
            else:
                self.waiting.remove(job)
                job.state, job.message, job.finished = "cancelled", "Stopped", time.time()
                self._changed()
        if running:
            self.engine.cancel()
        elif not job.lasts:
            shutil.rmtree(self.work_dir / job.id, ignore_errors=True)
        elif job.folder:
            mark(job.folder, "Stopped")
        self._tell(job)

    def forget(self, job):
        """Drop a finished job from the list; its results stay."""
        with self.lock:
            if job.state not in FINISHED or job.resuming:
                return False
            self.jobs.pop(job.id, None)
        if job.folder:
            shutil.rmtree(job.folder, ignore_errors=True)
        self.publish({"type": "job_removed", "id": job.id})
        return True

    def uses(self, target):
        return any(job.state not in FINISHED and any(t.id == target.id for t, *_ in job.items)
                   for job in list(self.jobs.values()))

    def close(self):
        running = None
        with self.lock:
            self.closing = True
            running = next((job for job in self.jobs.values() if job.state == "running" and not job.finishing), None)
            if running:
                running.cancelled = running.shutting_down = True
                running.pausing = False
            self.lock.notify_all()
        if running:
            self.engine.cancel()
        self.thread.join(30)

    def _changed(self):
        self.publish({"type": "queue", "queue": self.state()})
        self.lock.notify_all()
        if self.on_change:
            self.on_change()

    def _next(self):
        with self.lock:
            self.lock.wait_for(lambda: self.closing or (self.waiting and not self.paused))
            if self.closing:
                return None
            job = self.waiting.pop(0)
            job.state, job.message, job.started = "running", "Loading the models", time.time()
            job.start_done = job.done
            job.first_frame = 0
            self._changed()
            return job

    def _tell(self, job):
        self.publish({"type": "job", "job": job.info()})
        if self.on_change:
            self.on_change()

    def _work(self):
        while (job := self._next()) is not None:
            self._tell(job)
            folder = self.work_dir / job.id
            job.folder = folder
            if not job.cancelled:
                mark(folder, "Interrupted")     # unless it gets any further
            state, message = "error", "Something went wrong"
            try:
                state, message = self._run(job, folder)
            except Exception as exc:
                traceback.print_exc()
                message = str(exc) or type(exc).__name__
            kept = kept_frames(job, folder) if job.has_video else 0
            with self.lock:
                if job.cancelled:
                    state, message = "cancelled", "Interrupted" if job.shutting_down else "Stopped"
                job.finishing = True
                if job.has_video:
                    job.kept = kept
                    if state in {"cancelled", "error"}:
                        job.done = kept
                elif state == "done":
                    job.kept = job.done = job.total
            if job.pausing:
                self._wait_again(job, folder)
                continue
            if job.lasts and state in {"cancelled", "error"}:
                mark(folder, "Stopped" if message == "Stopped" else "Interrupted")
            else:
                shutil.rmtree(folder, ignore_errors=True)
                job.folder = None
            with self.lock:
                job.state, job.message, job.finished, job.finishing = state, message, time.time(), False
            self._tell(job)

    def _wait_again(self, job, folder):
        """Stopped to pause the queue. A video keeps its checkpoint and goes on from it; anything else starts again."""
        if job.lasts:
            mark(folder, "Stopped")
        else:
            if not (folder / "inputs").is_dir():    # files that were made for this job alone
                shutil.rmtree(folder, ignore_errors=True)
            else:
                for path in folder.iterdir():
                    if path.is_file():
                        path.unlink(missing_ok=True)
                    elif path.name != "inputs":
                        shutil.rmtree(path, ignore_errors=True)
            job.folder, job.done, job.kept = None, 0, 0
        with self.lock:
            job.pausing = job.cancelled = job.finishing = False
            job.state, job.message, job.finished, job.first_frame = "queued", "Paused" if self.paused else "Waiting", 0, 0
            self.waiting.insert(0, job)
            self._tell(job)
            self._changed()

    def resume(self, job):
        """Load heavy state outside the queue lock, then publish once."""
        with self.lock:
            if job.state not in {"cancelled", "error"} or not job.lasts or not job.folder:
                return False
            if job.resuming or job in self.waiting:
                return False
            job.resuming = True
        try:
            if not job.face_sets:
                load(job)
        except Exception:
            traceback.print_exc()
            with self.lock:
                job.resuming = False
            return False
        folder_present = job.folder.is_dir()
        with self.lock:
            if self.jobs.get(job.id) is not job or self.closing:
                job.resuming = False
                return False
            job.state, job.message, job.finished = "queued", "Waiting", 0
            job.cancelled, job.shutting_down, job.resuming = False, False, False
            job.start_done = job.done = job.kept
            job.first_frame = 0
            self.waiting.append(job)
            self.publish({"type": "job", "job": job.info(folder_present)})
            self._changed()
        return True

    def _run(self, job, folder):
        folder.mkdir(parents=True, exist_ok=True)
        last_told = 0

        def progress(done):
            nonlocal last_told
            job.done = min(max(done, job.start_done), job.total)
            if job.done > job.start_done:
                job.first_frame = job.first_frame or time.time()
            if not job.cancelled:
                job.message = "Swapping"
            if time.monotonic() - last_told > 0.1:
                last_told = time.monotonic()
                if job.has_video:
                    job.kept = kept_frames(job, folder)
                self._tell(job)

        # A video that is done but has no file was handed out just before the computer went off.
        handed_out = {target.id for target, *_ in job.items if is_done(target, folder) and not result_of(target, folder)}
        failed = self.engine.run([(t.path, start, end, t.fps, paints) for t, start, end, paints in job.items], folder,
                                 job.options, job.face_sets, job.target_faces, progress, draft=job.kind == "draft")
        with self.lock:
            if job.cancelled:
                return "cancelled", "Stopped"
            job.finishing = True    # too late to stop: the results are handed out
        stamp = time.strftime("%Y%m%d-%H%M%S")
        missing = []
        if job.finish:
            job.message = "Putting it together"
            self._tell(job)
            job.results += job.finish(job, {target.id: result_of(target, folder) for target, *_ in job.items})
            job.done = job.total
            return "done", "Finished"
        word = "draft" if job.kind == "draft" else "recast"
        for target, start, end, _ in job.items:
            made = result_of(target, folder)
            if made is None:
                if target.id not in handed_out:
                    missing.append(target.name)
                continue
            result = save_result(made, self.store.output, f"{clean_name(target.name)[0]} {word} {stamp}{made.suffix}")
            job.results.append(result.name)
            job.made.append((result.name, target.id, start, end))
        if missing:
            shutil.rmtree(folder, ignore_errors=True)   # the results are out, so there is nothing to go on with
            return "error", f"No result for: {', '.join(missing)}"
        job.done = job.total
        if failed:
            return "done", f"Finished, but {failed} frames were left unswapped because of GPU errors"
        return "done", "Finished"
