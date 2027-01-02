"""A queue that swaps files one job at a time on a background thread."""
import errno
import shutil
import json
import logging
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .finalize import promote, verify_output
from .monitor import Machine, Monitor
from .stages import Stages
from .media import clean_name, save_result
from .options import SwapOptions
from .unfinished import (
    FACES_FILE, JOB_FILE, _parts, frame_counts, is_done, load, mark, prepare, record_published,
    result_of, reopen_unverified, repair_missing_parts,
)


def _cleanup_preview_artifacts(folder):
    """Remove temporary previews and old v2 segment joins from a job folder."""
    if not folder:
        return
    logger = logging.getLogger(__name__)
    for pattern in ("preview-*.mp4", "splice-seg-*.mp4"):
        try:
            paths = list(Path(folder).glob(pattern))
        except OSError as exc:
            logger.warning("Could not list %s files in %s: %s", pattern, folder, exc)
            continue
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                # A browser may still have a preview open on Windows.
                logger.warning("Could not remove temporary job file %s: %s", path.name, exc)


def _prune_preview_files(folder, keep):
    """Keep only the preview returned to the current request when Windows permits."""
    logger = logging.getLogger(__name__)
    try:
        paths = list(Path(folder).glob("preview-*.mp4"))
    except OSError as exc:
        logger.warning("Could not list old previews in %s: %s", folder, exc)
        return
    for path in paths:
        if path == keep:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            # A browser may still be streaming the older preview.
            logger.warning("Could not remove older preview %s: %s", path.name, exc)


class UserFacingError(RuntimeError):
    """An error whose message is safe to show directly to the user."""


def _failure_message(exc, can_resume=True):
    """Turn common finalization failures into concise instructions for the user."""
    if isinstance(exc, UserFacingError):
        return str(exc) or "This job could not be completed. Try again."
    if (isinstance(exc, PermissionError) or
            isinstance(exc, OSError) and
            (getattr(exc, "winerror", None) in (5, 32) or exc.errno in (errno.EACCES, errno.EPERM))):
        next_step = "click Carry on." if can_resume else "retry this result."
        return ("Could not save the finished file because Windows reported it is in use by another program. "
                f"Close any preview or media player, then {next_step}")
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "Not enough free disk space to save the finished file."

    # Engine/media/runtime text can include paths or implementation details, so
    # keep the concise fallback unless it matches one of the actionable cases above.
    return "This job could not be completed. Try again."

FINISHED = {"done", "cancelled", "error"}
PROGRESS_PUBLISH_SECONDS = 0.6
FRAME_COUNTS_SECONDS = 3.0


def _v2_splice(folder, target, options=None, *, join_dir=None, load_parts=True):
    """Load a persisted v2 plan and, when needed, its available checkpoint files."""
    from roop.splice_plan import Plan

    root = Path(folder) / "parts" / target.path.stem
    path = root / "plan.json"
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict) or int(data.get("version", 0)) != 2:
            return None
        plan_payload = data.get("plan") if isinstance(data.get("plan"), dict) else data
        plan = Plan.from_json(plan_payload)
        if not plan.segments:
            return None
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None
    # Finalize needs only this plan to construct its verification summary. In
    # particular, it must not probe media, open Parts, or perform any joins.
    if not load_parts:
        return {"root": root, "data": data, "plan": plan, "kx": None,
                "encoder": None, "parts": {}}

    from roop.parts import Parts
    from roop.frame_times import key_index
    from roop.splice_merge import EncoderSettings, encoder_settings

    try:
        kx = key_index(target.path)
    except (OSError, RuntimeError, ValueError):
        return None
    if kx is None:
        return None
    try:
        if isinstance(data.get("encoder"), dict):
            encoder = EncoderSettings.from_json(data["encoder"])
        elif options is not None:
            encoder = encoder_settings(target.path, f"out.{options.video_format}", options.video_codec,
                                       quality=options.video_quality, draft=False, apple_safe=options.apple_safe)
        else:
            return None
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None
    parts_by_start = {}
    for segment in plan.encode_segments():
        stem = f"{target.path.stem}/seg-{segment.first:08d}"
        parts = None
        try:
            parts = Parts(folder, stem)
            if parts.frames <= 0:
                continue
            part_files = []
            root_parts = parts.folder.resolve()
            for saved_part in parts.state.get("parts", ()):
                filename = saved_part.get("file") if isinstance(saved_part, dict) else None
                if not isinstance(filename, str) or not filename:
                    continue
                candidate = (parts.folder / filename).resolve()
                if candidate != root_parts and root_parts not in candidate.parents:
                    raise RuntimeError("an encoded part is outside its job folder")
                if candidate.is_file():
                    part_files.append(candidate)
            if part_files:
                parts_by_start[segment.first] = part_files
            else:
                logging.getLogger(__name__).warning(
                    "Could not load encoded segment %s:%s for preview or partial save", segment.first, segment.end)
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            logging.getLogger(__name__).warning(
                "Could not load encoded segment %s:%s for preview or partial save: %s",
                segment.first, segment.end, exc)
        finally:
            if parts is not None:
                parts.closer.shutdown(wait=False)
    return {"root": root, "data": data, "plan": plan, "kx": kx,
            "encoder": encoder, "parts": parts_by_start}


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
    start_images: int = 0
    shutting_down: bool = False
    resuming: bool = False
    resume_after_audit: bool = False
    finishing: bool = False
    kept: int = 0
    preview_frames: int = 0
    partial_result: str | None = None
    preview_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    made: list = field(default_factory=list)  # [(result name, target id, start, end)]
    published_reports: dict = field(default_factory=dict, repr=False)  # verified target id -> per-output report
    report: dict = field(default_factory=dict)
    audit_saved: bool = field(default=False, repr=False)
    wrapping_up: bool = field(default=False, repr=False)  # done, but what follows it has not started yet
    stages: Stages = field(default_factory=Stages, repr=False)
    monitor: Monitor | None = field(default=None, repr=False)      # watches it while it runs, see server/monitor.py
    usual: dict | None = field(default=None, repr=False)           # what earlier runs like it did, see diagnose.py
    pausing: bool = False  # stopped to pause the queue: it waits again at the front
    again: Callable | None = field(default=None, repr=False)  # makes this job anew, for one with files of its own
    frame_counts_at: float | None = field(default=None, repr=False)
    resume_broken: bool = field(default=False, repr=False)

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
        return (self.state in {"cancelled", "error"} and not self.finishing and not self.resume_broken
                and self.lasts and self.folder is not None and self.folder.is_dir()
                and (bool(self.face_sets) or (self.folder / FACES_FILE).is_file()))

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
                "can_resume": can_resume, "can_cancel": self.state not in FINISHED and not self.finishing,
                "kept": self.kept,
                "preview_frames": self.preview_frames, "partial_result": self.partial_result,
                "targets": [target.name for target, *_ in self.items],
                "items": [{"target_id": t.id, "name": t.name, "kind": t.kind, "start": start, "end": end}
                          for t, start, end, _ in self.items],
                "batch": self.batch, "kind": self.kind, "results": self.results, "created": self.created,
                "report": self.report or None, "stages": self.stages.info(), "stage": self.stages.current()}


def video_progress_baseline(job):
    """Cumulative progress before this attempt's video frames, excluding still pictures."""
    images = sum(end - start for target, start, end, _ in job.items if target.kind == "image")
    return job.start_done + max(0, images - min(images, job.start_images))


def attempt_video_counts(job):
    """Video frames completed and left in the current attempt, excluding still pictures."""
    images = sum(end - start for target, start, end, _ in job.items if target.kind == "image")
    videos = sum(end - start for target, start, end, _ in job.items if target.kind == "video")
    prior_video = min(videos, max(0, video_progress_baseline(job) - images))
    remaining = videos - prior_video
    done = min(remaining, max(0, job.done - video_progress_baseline(job)))
    return {"done": done, "total": remaining}


class JobQueue:
    machine = None      # what the computer does, opened by the first job that runs, see server/monitor.py

    def __init__(self, engine, work_dir: Path, store, publish, restored=()):
        self.engine, self.work_dir, self.store, self.publish = engine, work_dir, store, publish
        for job in restored:
            job.made = [(name, target_id, start, end) for name, target_id, start, end in job.made
                        if (store.output / name).is_file()]
            job.results = [name for name, *_ in job.made]
            published_ids = {target_id for _, target_id, *_ in job.made}
            job.published_reports = {target_id: report for target_id, report in job.published_reports.items()
                                     if target_id in published_ids and isinstance(report, dict)}
        self.jobs = {job.id: job for job in restored}
        self.waiting = []  # in the order they will run
        self.paused = self.closing = False
        self.on_change = None  # called after every change, from any thread: it must not wait for a lock
        self.on_terminal = None  # saves a durable audit record after a terminal state
        self.lock = threading.Condition()
        self.partial_threads = []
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
                    logging.getLogger(__name__).exception("Could not save restart data for job %s", job.id)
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
                # Keep the next queue transition behind the cancellation request.
                self.engine.cancel()
            if not paused:
                for job in self.waiting:
                    if job.message == "Paused":
                        job.message = "Waiting"
                        self._tell(job)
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
        finish_queued = False
        with self.lock:
            if job.state in FINISHED or job.resuming or job.finishing:
                return
            job.cancelled = True
            job.pausing = False     # a stop to pause becomes a plain stop
            running = job.state == "running"
            if running:
                job.message = "Stopping"
                # The engine has one process-wide cancel flag. Signal it before
                # the worker can finish this job and advance the queue.
                self.engine.cancel()
            else:
                self.waiting.remove(job)
                folder = job.folder or self.work_dir / job.id
                job.folder = folder
                self._frame_counts(job, folder, force=True)
                job.state, job.message, job.finished = "cancelled", "Stopped", time.time()
                if job.lasts and job.kept:
                    job.finishing = finish_queued = True
                    job.message = "Putting the partial video together"
                self._changed()
        if not running and not finish_queued and not job.lasts:
            shutil.rmtree(self.work_dir / job.id, ignore_errors=True)
        elif not finish_queued and job.folder:
            mark(job.folder, "Stopped")
        self._tell(job)
        if finish_queued:
            worker = threading.Thread(target=self._finish_queued_stop, args=(job, job.folder),
                                      name=f"partial-{job.id[:8]}", daemon=True)
            with self.lock:
                self.partial_threads = [t for t in self.partial_threads if t.is_alive()]
                self.partial_threads.append(worker)
            worker.start()
        elif not running:
            self._save_audit(job)

    def forget(self, job):
        """Drop a finished job from the list; its results stay."""
        with self.lock:
            if job.state not in FINISHED or job.resuming or job.finishing:
                return False
            self.jobs.pop(job.id, None)
        if job.folder:
            shutil.rmtree(job.folder, ignore_errors=True)
        self.publish({"type": "job_removed", "id": job.id})
        return True

    def uses(self, target):
        with self.lock:
            return any(job.state not in FINISHED and any(t.id == target.id for t, *_ in job.items)
                       for job in self.jobs.values())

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
        # Long enough for the engine to save its checkpoint; the desktop app waits longer than this.
        self.thread.join(75)
        with self.lock:
            partials = list(getattr(self, "partial_threads", ()))
        for worker in partials:
            worker.join(15)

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
            folder = job.folder or self.work_dir / job.id
            job.start_images = sum(bool(result_of(target, folder))
                                   for target, *_ in job.items if target.kind == "image")
            job.first_frame = 0
            self._changed()
            return job

    def _tell(self, job):
        self.publish({"type": "job", "job": job.info()})
        if self.on_change:
            self.on_change()

    @staticmethod
    def _frame_counts(job, folder, force=False):
        """Refresh checkpoint JSON at most every three seconds during a run."""
        now = time.monotonic()
        if not force and job.frame_counts_at is not None and now - job.frame_counts_at < FRAME_COUNTS_SECONDS:
            return job.kept, job.preview_frames
        job.kept, job.preview_frames = frame_counts(job, folder)
        job.frame_counts_at = now
        return job.kept, job.preview_frames

    def _save_audit(self, job):
        callback = self.on_terminal
        if callback is None:
            return
        with self.lock:
            if job.audit_saved or job.wrapping_up or job.state not in FINISHED:
                return
            job.wrapping_up = True
        success = False
        try:
            callback(job)
            success = True
        except Exception:
            logging.getLogger(__name__).exception("Could not save swap audit for job %s", job.id)
        finally:
            with self.lock:
                if success:
                    job.audit_saved = True
                job.wrapping_up = False
                resume_after_audit = job.resume_after_audit
                job.resume_after_audit = False
            if resume_after_audit:
                self.resume(job)

    def _record_job_metrics(self, job):
        """Snapshot processor telemetry before a terminal state is audited."""
        try:
            query = getattr(self.engine, "pipeline_metrics", None)
            metrics = query() if callable(query) else {}
            if not isinstance(metrics, dict) or not metrics:
                return
            job.stages.record_metrics(
                metrics.get("model_timings_ms"), metrics.get("model_calls"),
                metrics.get("active_step"), metrics.get("model_names"), metrics.get("model_stats"),
                metrics.get("pipeline"), metrics.get("failed_frames"),
            )
            if isinstance(job.report, dict):
                job.report.update(job.stages.model_metrics())
        except Exception:
            logging.getLogger(__name__).exception("Could not snapshot model telemetry for job %s", job.id)

    def preview_path(self, job, version):
        """Build (once per saved-frame version) a playable view of the latest checkpoint."""
        if job.finishing or job.state == "done":
            return None
        folder = job.folder
        if not folder or not folder.is_dir() or not job.has_video:
            return None
        with job.preview_lock:
            # Finalize may have started while this request waited for another preview.
            if job.finishing or job.state == "done":
                return None
            for target, start, end, _ in job.items:
                if target.kind != "video":
                    continue
                splice = _v2_splice(folder, target, job.options)
                if splice is None:
                    continue
                path = folder / f"preview-{version}.mp4"
                if path.is_file() and path.stat().st_size:
                    _prune_preview_files(folder, path)
                    return path
                from roop.splice_merge import merge_prefix
                try:
                    made = merge_prefix(target.path, splice["plan"],
                                        splice["parts"], path, splice["kx"], splice["encoder"],
                                        work_dir=folder)
                except (OSError, RuntimeError, ValueError):
                    made = None
                if made and Path(made).is_file() and Path(made).stat().st_size:
                    made = Path(made)
                    _prune_preview_files(folder, made)
                    return made
                path.unlink(missing_ok=True)
            # The active target has chunk files. A completed earlier target may be used
            # while the next target is still before its first checkpoint.
            active = next(((target, start) for target, start, end, _ in job.items
                           if target.kind == "video" and _parts(target, folder).get("frames", 0) > 0
                           and not is_done(target, folder)), None)
            if active:
                target, start = active
                path = folder / f"preview-{version}.mp4"
                if path.is_file() and path.stat().st_size:
                    _prune_preview_files(folder, path)
                    return path
                from roop.parts import Parts
                from roop.util_ffmpeg import run_ffmpeg
                parts = Parts(folder, target.path.stem)
                try:
                    parts.join(run_ffmpeg, str(path), target.fps or 25, start)
                except (OSError, RuntimeError):
                    path.unlink(missing_ok=True)
                    return None
                finally:
                    parts.closer.shutdown(wait=False)
                if path.is_file() and path.stat().st_size:
                    _prune_preview_files(folder, path)
                    return path
                path.unlink(missing_ok=True)
        return None

    def _save_partial(self, job, folder):
        """Put checkpointed frames into a full-length copy while retaining the resume data."""
        job.message = "Putting the partial video together"
        self._tell(job)
        from .splice import splice_result
        from roop.parts import Parts
        from roop.util_ffmpeg import run_ffmpeg

        names = []
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for target, start, end, _ in job.items:
            if target.kind != "video":
                continue
            splice = _v2_splice(folder, target, job.options)
            if splice is not None:
                output = folder / f"{job.id}-{target.id}-partial.{job.options.video_format}"
                try:
                    from roop.splice_merge import merge_partial
                    report = merge_partial(target.path, splice["plan"],
                                           {key: value for key, value in splice["parts"].items()},
                                           output, splice["kx"], splice["encoder"],
                                           keep_audio=job.options.keep_audio,
                                           quality=job.options.video_quality, work_dir=folder)
                    saved = save_result(output, self.store.output,
                                        f"{clean_name(target.name)[0]} partial recast {stamp}.{job.options.video_format}")
                    names.append(saved.name)
                    job.partial_result = saved.name
                    mark(folder, "Stopped", partial_result=job.partial_result)
                finally:
                    output.unlink(missing_ok=True)
                continue
            with job.preview_lock:
                parts = Parts(folder, target.path.stem)
                frames = min(parts.frames, end - start)
                if not frames:
                    parts.closer.shutdown(wait=False)
                    continue
                dropped = set(parts.dropped())
                positions = [start + index for index in range(frames) if index not in dropped]
                existing = result_of(target, folder) if parts.done and positions else None
                replacement = existing
                joined = None
                if positions and replacement is None:
                    joined = folder / f"{job.id}-{target.id}-swapped.mp4"
                    try:
                        parts.join(run_ffmpeg, str(joined), target.fps or 25, start)
                    finally:
                        parts.closer.shutdown(wait=False)
                    replacement = joined
                else:
                    parts.closer.shutdown(wait=False)
            if not positions:
                continue
            output = folder / f"{job.id}-{target.id}-partial.{job.options.video_format}"
            replacements = [(positions[0], positions[-1] + 1, replacement, positions)]
            try:
                try:
                    splice_result(target.path, replacements, output,
                                  codec=job.options.video_codec, quality=job.options.video_quality,
                                  keep_audio=job.options.keep_audio)
                except RuntimeError:
                    if not job.options.video_codec.endswith("_nvenc") or job.options.video_format == "webm":
                        raise
                    output.unlink(missing_ok=True)
                    # A queued stop may overlap another job's encoder session.
                    splice_result(target.path, replacements, output,
                                  codec="libx264", quality=job.options.video_quality,
                                  keep_audio=job.options.keep_audio)
                saved = save_result(output, self.store.output,
                                    f"{clean_name(target.name)[0]} partial recast {stamp}.{job.options.video_format}")
                names.append(saved.name)
                job.partial_result = saved.name
                mark(folder, "Stopped", partial_result=job.partial_result)
            finally:
                if joined:
                    joined.unlink(missing_ok=True)
                output.unlink(missing_ok=True)
        mark(folder, "Stopped", partial_result=job.partial_result)
        return "Stopped" if names else "Stopped; no completed video frames were available to save"

    def _finish_queued_stop(self, job, folder):
        message = "Stopped"
        try:
            message = self._save_partial(job, folder)
        except Exception:
            logging.getLogger(__name__).exception("Could not save partial result for job %s", job.id)
            message = "Stopped; the partial video could not be assembled."
        with self.lock:
            job.state, job.message, job.finished, job.finishing = "cancelled", message, time.time(), False
        self._save_audit(job)
        self._tell(job)

    def _work(self):
        while (job := self._next()) is not None:
            self._tell(job)
            folder = self.work_dir / job.id
            job.folder = folder
            if not job.cancelled:
                mark(folder, "Interrupted")     # unless it gets any further
            state, message = "error", "Something went wrong"
            forget = getattr(self.engine, "forget_metrics", None)
            if callable(forget):
                forget()
            try:
                state, message = self._run(job, folder)
            except Exception as exc:
                logging.getLogger(__name__).exception("Job %s failed", job.id)
                message = _failure_message(exc, can_resume=job.lasts)
            finally:
                self._record_job_metrics(job)
                if job.monitor is not None:
                    job.monitor.stop()
            if state == "error" and not job.cancelled:
                active = job.stages.current()
                if active:
                    job.stages.set(active, "failed", detail=message)
            kept, preview = self._frame_counts(job, folder, force=True) if job.has_video else (0, 0)
            with self.lock:
                if job.cancelled:
                    state, message = "cancelled", "Interrupted" if job.shutting_down else "Stopped"
                job.finishing = True
                if job.has_video:
                    job.kept, job.preview_frames = kept, preview
                    if state in {"cancelled", "error"}:
                        job.done = kept
                elif state == "done":
                    job.kept = job.done = job.total
            if job.folder:
                with job.preview_lock:
                    _cleanup_preview_artifacts(job.folder)
            if job.pausing:
                self._wait_again(job, folder)
                continue
            if job.lasts and state in {"cancelled", "error"}:
                if state == "cancelled" and not job.shutting_down and job.kept:
                    try:
                        message = self._save_partial(job, folder)
                    except Exception:
                        logging.getLogger(__name__).exception("Could not save partial result for job %s", job.id)
                        message = "Stopped; the partial video could not be assembled."
                else:
                    if state == "error" and not job.shutting_down:
                        mark(folder, message)
                    else:
                        mark(folder, "Stopped" if message == "Stopped" else "Interrupted")
            else:
                shutil.rmtree(folder, ignore_errors=True)
                job.folder = None
            with self.lock:
                job.state, job.message, job.finished, job.finishing = state, message, time.time(), False
            self._save_audit(job)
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
            if (job.state not in {"cancelled", "error"} or job.finishing or job.resume_broken
                    or not job.lasts or not job.folder or not job.folder.is_dir()):
                return False
            if job.wrapping_up:
                job.resume_after_audit = True
                return True
            if job.resuming or job in self.waiting:
                return False
            job.resuming = True
        try:
            _cleanup_preview_artifacts(job.folder)
            if repair_missing_parts(job, job.folder):
                job.kept, job.preview_frames = self._frame_counts(job, job.folder, force=True)
                job.done = job.kept
            if not job.face_sets:
                load(job)
        except Exception as exc:
            logging.getLogger(__name__).exception("Could not resume job %s", job.id)
            with self.lock:
                job.resuming = False
                job.resume_broken = not isinstance(exc, PermissionError)
            self._tell(job)
            return False
        folder_present = job.folder.is_dir()
        with self.lock:
            if self.jobs.get(job.id) is not job or self.closing or not folder_present:
                job.resuming = False
                return False
            if job.wrapping_up:
                job.resuming = False
                job.resume_after_audit = True
                return True
            job.state, job.message, job.finished = "queued", "Waiting", 0
            job.cancelled, job.shutting_down, job.resuming, job.audit_saved = False, False, False, False
            job.start_done = job.done = job.kept
            job.first_frame = 0
            self.waiting.append(job)
            self.publish({"type": "job", "job": job.info(folder_present)})
            self._changed()
        return True

    def _run(self, job, folder):
        folder.mkdir(parents=True, exist_ok=True)
        job.report, job.usual = {}, None
        job.stages = Stages(job.has_video)
        if self.machine is None:
            self.machine = Machine()
        self.machine.meters.folder = folder     # free space where this job writes
        job.monitor = Monitor(job, self.engine, self.machine)
        job.monitor.start()
        last_progress_published = [None]

        def tell_progress(force=False):
            now = time.monotonic()
            last = last_progress_published[0]
            if not force and last is not None and now - last < PROGRESS_PUBLISH_SECONDS:
                return
            last_progress_published[0] = now
            self._tell(job)

        def stage(name, state, progress=None, detail="", stats=None, done=None, total=None):
            changed = bool(job.stages.set(name, state, progress, detail, stats, done=done, total=total))
            if state == "running":
                job.stages.set_preparing("")
            tell_progress(force=changed)

        def preparing(text):
            job.message = str(text or "Preparing models")
            job.stages.set_preparing(job.message)
            last_progress_published[0] = time.monotonic()
            self._tell(job)

        def progress(done):
            job.done = min(max(done, job.start_done), job.total)
            baseline = video_progress_baseline(job) if job.has_video else job.start_done
            if job.done > baseline:
                job.first_frame = job.first_frame or time.time()
            if not job.cancelled:
                job.message = "Swapping"
            job.stages.set_preparing("")
            if job.has_video:
                job.stages.set("swap", "running", job.done / max(1, job.total),
                               f"Swapped {job.done:,} / {job.total:,} frames ({max(0, job.total - job.done):,} left)",
                               done=job.done, total=job.total, baseline=job.start_done)
                job.kept, job.preview_frames = self._frame_counts(job, folder)
            tell_progress()

        # A video that is done with no file in the job folder was handed out before shutdown,
        # unless job.json recorded a published output that is now missing from the output folder.
        recorded_published_ids = set()
        job_json = folder / JOB_FILE
        if job_json.is_file():
            try:
                saved_info = json.loads(job_json.read_text("utf-8"))
                for row in (saved_info.get("published") or []):
                    if isinstance(row, dict) and isinstance(row.get("target_id"), str):
                        recorded_published_ids.add(row["target_id"])
            except (OSError, ValueError, TypeError):
                pass
        live_published_ids = {target_id for name, target_id, *_ in job.made if (self.store.output / name).is_file()}
        missing_published_ids = recorded_published_ids - live_published_ids
        handed_out = {
            target.id for target, *_ in job.items
            if is_done(target, folder) and not result_of(target, folder) and target.id not in missing_published_ids
        }
        prior_stage = getattr(self.engine, "on_stage", None)
        prior_status = getattr(self.engine, "on_status", None)
        self.engine.on_stage = stage
        self.engine.on_status = preparing
        preparing("Preparing selected swap models")
        last_progress_published[0] = time.monotonic()
        # A cancel can land just after the engine returned and cleared its
        # process-wide flag. Drop that stale signal before a later job starts,
        # unless this job itself has already been cancelled.
        with getattr(self, "lock", nullcontext()):
            cancel_flag = getattr(self.engine, "_cancel", None)
            clear_cancel = getattr(cancel_flag, "clear", None)
            if not job.cancelled and callable(clear_cancel):
                clear_cancel()
        try:
            failed = self.engine.run([(t.path, start, end, t.fps, paints) for t, start, end, paints in job.items], folder,
                                     job.options, job.face_sets, job.target_faces, progress, draft=job.kind == "draft")
        finally:
            self._record_job_metrics(job)
            self.engine.on_stage = prior_stage
            if getattr(self.engine, "g", None) is not None:
                self.engine.g.on_stage = prior_stage
            self.engine.on_status = prior_status
            job.stages.set_preparing("")
        with self.lock:
            if job.cancelled:
                return "cancelled", "Stopped"
            job.finishing = True    # too late to stop: the results are handed out
            job.message = "Finishing the result"
        self._tell(job)
        with job.preview_lock:
            _cleanup_preview_artifacts(folder)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        missing = []
        if job.finish:
            job.message = "Putting it together"
            self._tell(job)
            job.results += job.finish(job, {target.id: result_of(target, folder) for target, *_ in job.items})
            job.done = job.total
            return "done", "Finished"
        word = "draft" if job.kind == "draft" else "recast"
        finalize_reports = []
        published = {target_id for name, target_id, *_ in job.made
                     if (self.store.output / name).is_file()}
        job.published_reports = {target_id: report for target_id, report in job.published_reports.items()
                                 if target_id in published and isinstance(report, dict)}

        def record_finalize(report):
            finalize_reports.append(report)
            if len(finalize_reports) == 1:
                job.report["finalize"] = report
                return
            keys = set.intersection(*(set(item["checks"]) for item in finalize_reports))
            job.report["finalize"] = {
                "verified": all(item["verified"] for item in finalize_reports),
                "errors": [error for item in finalize_reports for error in item["errors"]],
                "warnings": [warning for item in finalize_reports for warning in item["warnings"]],
                "checks": {key: all(item["checks"][key] for item in finalize_reports) for key in keys},
                "wall_s": round(sum(item["wall_s"] for item in finalize_reports), 3),
                "output_bytes": sum(item["output_bytes"] for item in finalize_reports),
                "sha256": [item["sha256"] for item in finalize_reports],
                "outputs": finalize_reports,
            }

        for previous in job.published_reports.values():
            if isinstance(previous, dict) and "verified" in previous:
                record_finalize(previous)

        def remember_published(target, target_path=None, target_report=None):
            if (folder / "job.json").is_file():
                rows_by_target = {}
                for name, target_id, *_ in job.made:
                    row = {"name": name, "target_id": target_id}
                    if target_id in job.published_reports:
                        row["finalize"] = job.published_reports[target_id]
                    rows_by_target[target_id] = row
                if target_path is not None:
                    row = {"name": target_path.name, "target_id": target.id}
                    if target_report is not None:
                        row["finalize"] = target_report
                    rows_by_target[target.id] = row
                record_published(folder, list(rows_by_target.values()))

        for target, start, end, _ in job.items:
            if target.id in published:
                continue
            target_report = None
            made = result_of(target, folder)
            if made is None:
                if target.id not in handed_out:
                    missing.append(target.name)
                continue
            if target.kind == "video":
                job.message = "Verifying the result"
                stage("swap", "done", 1)
                for earlier in ("scan", "prepass"):
                    steps = job.stages.info() or []
                    step = next((one for one in steps if one["id"] == earlier), None)
                    if step and step["state"] == "pending":
                        stage(earlier, "skipped", detail="Already completed")
                stage("finalize", "running")
                state = _parts(target, folder)
                dropped = 0
                if job.options.no_face in {"skip", "skip_if_other_person"}:
                    dropped = sum(len(part.get("dropped", ())) for part in state.get("parts", []))
                splice_summary = None
                sidecar = Path(str(made) + ".splice.json")
                if sidecar.is_file():
                    try:
                        splice_summary = json.loads(sidecar.read_text("utf-8"))
                    except (OSError, ValueError, TypeError):
                        pass
                else:
                    v2_splice = _v2_splice(folder, target, load_parts=False)
                    if v2_splice is not None:
                        plan = v2_splice["plan"]
                        splice_summary = {
                            "mode": plan.mode, "reason": plan.reason,
                            "copied_frames": plan.copied_frames, "encoded_frames": plan.encoded_frames,
                            "ai_frames": plan.ai_frames,
                            "seams": [left.end for left, right in zip(plan.segments, plan.segments[1:])
                                      if left.kind != right.kind],
                            "copy_ranges": [[one.first, one.end] for one in plan.copy_segments()],
                            "encode_ranges": [[one.first, one.end] for one in plan.encode_segments()],
                        }
                report = verify_output(
                    target.path, made, start, end, job.options.keep_audio, target.fps,
                    allowed_drop=dropped, draft=job.kind == "draft",
                    splice=splice_summary,
                )
                if not report["verified"]:
                    first_error = report["errors"][0] if report["errors"] else "output did not pass verification"
                    logging.getLogger(__name__).error("Result verification failed for %s: %s", target.name,
                                                      "; ".join(report["errors"]) or first_error)
                    reopen_unverified(target, made, folder)
                    report = {**report, "errors": ["The result did not pass its checks."]}
                    record_finalize(report)
                    stage("finalize", "failed", detail="The result did not pass its checks.")
                    job.report.update(job.stages.report(attempt_video_counts(job)["done"],
                                                        time.time() - job.started, job.report["finalize"]))
                    return "error", "The result did not pass its checks. Try this file again."
                target_report = report
                try:
                    result = save_result(
                        made, self.store.output, f"{clean_name(target.name)[0]} {word} {stamp}{made.suffix}", promote,
                        before_publish=lambda target_path: remember_published(target, target_path, target_report),
                    )
                except Exception:
                    try:
                        remember_published(target, None)
                    except Exception:
                        pass
                    raise
                record_finalize(report)
            else:
                try:
                    result = save_result(made, self.store.output,
                                         f"{clean_name(target.name)[0]} {word} {stamp}{made.suffix}",
                                         before_publish=lambda target_path: remember_published(target, target_path, target_report))
                except Exception:
                    try:
                        remember_published(target, None)
                    except Exception:
                        pass
                    raise
            if target_report is not None:
                job.published_reports[target.id] = target_report
            previous_names = {name for name, target_id, *_ in job.made if target_id == target.id}
            job.results = [name for name in job.results if name not in previous_names]
            job.made = [item for item in job.made if item[1] != target.id]
            job.results.append(result.name)
            job.made.append((result.name, target.id, start, end))
        if missing:
            shutil.rmtree(folder, ignore_errors=True)   # the results are out, so there is nothing to go on with
            job.folder = None
            return "error", f"No result for: {', '.join(missing)}"
        job.done = job.total
        finalize_report = job.report.get("finalize")
        if job.has_video:
            stage("swap", "done", 1)
            stage("finalize", "done", 1, "Checked" if finalize_report else "")
            job.report.update(job.stages.report(attempt_video_counts(job)["done"],
                                                time.time() - job.started, finalize_report))
        warning_suffix = ("; verification warnings: " + "; ".join(finalize_report["warnings"])
                          if finalize_report and finalize_report.get("warnings") else "")
        if failed:
            return "done", f"Finished, but {failed} frames were left unchanged after graphics card errors{warning_suffix}"
        if warning_suffix:
            return "done", "Finished" + warning_suffix
        return "done", "Finished"
