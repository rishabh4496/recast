"""Finds the frames of a finished swap that went wrong, and swaps only those again."""
import copy
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .checking import Checker
from .jobs import Job, UserFacingError
from .media import Target, save_result
from .options import SwapOptions


SKIPS = ("skip", "skip_if_other_person")      # settings that leave frames out


class RedoRequest(BaseModel):
    ranges: list[tuple[int, int]] = Field(min_length=1, max_length=200)
    options: SwapOptions


def _source_embeddings(face_sets):
    return [face.embedding for face_set in face_sets or [] for face in getattr(face_set, "faces", ())
            if getattr(face, "embedding", None) is not None]


def _queue_has_work(ctx):
    try:
        queue = ctx.jobs
        with queue.lock:
            return bool(queue.waiting and not queue.paused) or any(job.state == "running" for job in queue.jobs.values())
    except (AttributeError, RuntimeError):
        return False


def _detect(ctx, frame, stop):
    while not stop.is_set():
        if _queue_has_work(ctx):
            stop.wait(0.25)
            continue
        try:
            return [face for face, _ in ctx.engine.find_faces(frame)]
        except Exception as exc:
            from .engine import EngineBusy
            if isinstance(exc, EngineBusy):
                stop.wait(0.5)
                continue
            raise
    return []


def _original_for(ctx, result_name):
    with ctx.jobs.lock:
        jobs = list(ctx.jobs.jobs.values())
        for job in reversed(jobs):
            for name, target_id, start, end in reversed(job.made):
                if name != result_name:
                    continue
                with ctx.table_lock:
                    target = ctx.targets.get(target_id)
                if target is None or not target.path.is_file():
                    return job, None, start, end
                return job, target, start, end
    return None, None, 0, 0


def _why_not(result, job, original, start, end):
    if result.kind != "video":
        return "A photo has no stretches to swap again"
    if re.search(r" draft \d{8}-\d{6}(?: \(\d+\))?\.\w+$", result.name) or job and job.kind == "draft":
        return "Drafts are only quick previews. Swap the full video first"
    if job is None or not job.face_sets:
        return "The original swap details are no longer available. This result can still be checked"
    if original is None:
        return "The original video is no longer available"
    if job.options.no_face in SKIPS:
        return "Some frames may have been dropped when this was swapped"
    if result.frames != end - start:
        return "The result has a different number of frames because some were dropped"
    return None


def add_routes(ctx):
    scans = {}
    lock = threading.RLock()
    active = {"name": None, "stop": None, "thread": None}
    stopping = threading.Event()

    def snapshot(name):
        with lock:
            scan = scans.get(name)
            return copy.deepcopy(scan) if scan is not None else None

    def publish(name):
        scan = snapshot(name)
        if scan is not None:
            ctx.publish({"type": "problems", "scan": scan})

    def hello():
        with lock:
            return [copy.deepcopy(scan) for name, scan in scans.items()
                    if Path(ctx.saved.output, name).is_file()]

    def watch_deleted():
        while not stopping.wait(1):
            with lock:
                removed = [name for name in scans if not Path(ctx.saved.output, name).is_file()]
                for name in removed:
                    scans.pop(name, None)
                    if active["name"] == name and active["stop"]:
                        active["stop"].set()
            for name in removed:
                ctx.publish({"type": "problems_removed", "result": name})

    def start():
        stopping.clear()
        threading.Thread(target=watch_deleted, name="problem-results", daemon=True).start()

    def shutdown():
        stopping.set()
        with lock:
            if active["stop"]:
                active["stop"].set()
            thread = active["thread"]
        if thread:
            thread.join(25)

    ctx.on_start.append(start)
    ctx.on_stop.append(shutdown)
    ctx.hello["problems"] = hello

    def worker(name, stop):
        try:
            result = ctx.open_result(name)
            if result.kind != "video":
                raise HTTPException(422, "Problem finder works on videos, not photos")
            job, original, first, end = _original_for(ctx, name)
            why_not = _why_not(result, job, original, first, end)
            compared = original is not None and result.frames == end - first
            options = job.options.model_dump(mode="json") if job and job.face_sets else None

            def update(progress, done):
                if stop.is_set():
                    return
                now = time.monotonic()
                with lock:
                    scan = scans.get(name)
                    if scan is None:
                        return
                    if now - scan.get("_last_event", 0) < 0.2:
                        return
                    scan["_last_event"] = now
                    scan["progress"] = round(progress, 3)
                    scan["message"] = f"Checking frame {min(done + 1, result.frames)} of {result.frames}"
                publish(name)

            if stop.is_set():
                return
            checker = Checker(lambda frame: _detect(ctx, frame, stop), result, original if compared else None, first,
                              _source_embeddings(job.face_sets if job else []), job is not None and job.options.mode == "all", stop, update)
            findings = checker.check()
            if stop.is_set():
                state, message = "cancelled", "Scan stopped"
            else:
                state, message = "done", "Done"
            with lock:
                scan = scans.get(name)
                if scan is None:
                    return
                scan.update(state=state, message=message, progress=1 if state == "done" else scan["progress"],
                            problems=findings, compared=compared, can_redo=why_not is None, why_not=why_not,
                            frames=result.frames, fps=result.fps, options=options)
                scan.pop("_last_event", None)
            publish(name)
        except Exception as exc:
            with lock:
                scan = scans.get(name)
                if scan is None:
                    return
                scan.update(state="cancelled" if stop.is_set() else "error",
                            message="Scan stopped" if stop.is_set() else (str(exc) or "The video could not be checked"),
                            progress=scan["progress"], problems=[])
                scan.pop("_last_event", None)
            publish(name)
        finally:
            with lock:
                if active["name"] == name and active["stop"] is stop:
                    active.update(name=None, stop=None, thread=None)

    @ctx.app.post("/api/results/{name}/problems", status_code=202)
    def find_problems(name: str):
        try:
            result = ctx.open_result(name)
        except HTTPException:
            raise
        if result.kind != "video":
            raise HTTPException(422, "Problem finder works on videos, not photos")
        try:
            st = result.path.stat()
            current_stat = (st.st_size, st.st_mtime_ns)
        except OSError:
            current_stat = None
        pending_thread = None
        with lock:
            existing = scans.get(name)
            if existing and existing["state"] in {"running", "done"}:
                if existing.get("_stat") == current_stat:
                    return copy.deepcopy({key: value for key, value in existing.items() if not key.startswith("_")})
                if existing["state"] == "running" and active["name"] == name and active["stop"]:
                    active["stop"].set()
                    pending_thread = active["thread"]
            if pending_thread is None and active["name"] == name and active["stop"] and active["stop"].is_set():
                pending_thread = active["thread"]
        if pending_thread is not None:
            pending_thread.join(5)
        with lock:
            if active["name"] is not None:
                raise HTTPException(409, "Another video is being checked. Try again when it is done")
            stop = threading.Event()
            scan = {"result": name, "state": "running", "message": "Getting ready", "progress": 0,
                    "frames": result.frames, "fps": result.fps, "problems": [], "compared": False,
                    "can_redo": False, "why_not": None, "options": None, "_stat": current_stat}
            scans[name] = scan
            thread = threading.Thread(target=worker, args=(name, stop), name="problem-scan", daemon=True)
            active.update(name=name, stop=stop, thread=thread)
            thread.start()
            return copy.deepcopy({key: value for key, value in scan.items() if not key.startswith("_")})

    @ctx.app.get("/api/results/{name}/problems")
    def get_problems(name: str):
        scan = snapshot(name)
        if scan is None:
            raise HTTPException(404, "This video has not been checked yet")
        scan.pop("_last_event", None)
        return scan

    @ctx.app.delete("/api/results/{name}/problems", status_code=204)
    def stop_problems(name: str):
        with lock:
            scan = scans.get(name)
            if scan is None:
                return
            if active["name"] == name and active["stop"]:
                active["stop"].set()
                scan.update(state="cancelled", message="Scan stopped")
        publish(name)

    @ctx.app.post("/api/results/{name}/problems/redo", status_code=202)
    def redo_problems(name: str, request: RedoRequest):
        result = ctx.open_result(name)
        if result.kind != "video":
            raise HTTPException(422, "A photo has no stretches to swap again")
        job, original, offset, end = _original_for(ctx, name)
        why_not = _why_not(result, job, original, offset, end)
        if why_not:
            raise HTTPException(409, why_not)
        if request.options.no_face in SKIPS:
            raise HTTPException(422, "Choose settings that keep every frame in place")
        ranges = sorted((int(first), int(last)) for first, last in request.ranges)
        if any(first < 0 or first >= last or last > result.frames for first, last in ranges):
            raise HTTPException(422, f"Choose frames between 0 and {result.frames}")
        merged = []
        for first, last in ranges:
            if merged and first - merged[-1][1] <= 4:
                merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
            else:
                merged.append((first, last))

        with ctx.jobs.lock:
            made_target_id = next((target_id for made_name, target_id, *_ in job.made if made_name == name), None)
        if made_target_id is None:
            raise HTTPException(409, "This result changed while starting the redo. Try again")
        item_paints = next((paints for target, *_rest, paints in job.items if target.id == made_target_id), None)
        if item_paints is None and job.kind == "redo" and job.items:
            item_paints = job.items[0][3]
        item_paints = item_paints or []

        def make(current_result):
            """The job, with links to the original video and result as its own files: they stay if either is removed or evicted meanwhile."""
            job_id = uuid.uuid4().hex
            folder = ctx.jobs.work_dir / job_id
            inputs = folder / "inputs"
            inputs.mkdir(parents=True, exist_ok=True)
            items, groups = [], {}
            base_path = inputs / f"base-{uuid.uuid4().hex}{current_result.path.suffix.lower()}"
            try:
                try:
                    os.link(current_result.path, base_path)
                except FileNotFoundError:
                    raise HTTPException(409, "This result was deleted") from None
                except OSError:
                    shutil.copyfile(current_result.path, base_path)
                for first, last in merged:
                    file_id = uuid.uuid4().hex
                    path = inputs / f"{file_id}{original.path.suffix.lower()}"
                    try:
                        os.link(original.path, path)
                    except FileNotFoundError:
                        raise HTTPException(409, "The original video is no longer available") from None
                    except OSError:
                        shutil.copyfile(original.path, path)
                    target = Target(file_id, original.name, path, "video", original.width, original.height,
                                    original.frames, original.fps, original.has_audio, times=original.times)
                    items.append((target, offset + first, offset + last, item_paints))
                    groups[file_id] = (first, last)
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise HTTPException(409, "The original video is no longer available") from None
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise

            def finish(redo_job, files):
                from .splice import splice_result       # it needs the engine, which takes a while to load
                from .finalize import verify_output
                stamp = time.strftime("%Y%m%d-%H%M%S")
                stem = re.sub(r" (?:recast|draft|edited|compressed) \d{8}-\d{6}(?: \(\d+\))?$", "", Path(name).stem)
                joined = folder / f"joined{result.path.suffix}"
                replacements = []
                for target, first, last, _ in redo_job.items:
                    segment = files.get(target.id)
                    if segment is None:
                        raise RuntimeError("A replacement stretch was not finished")
                    local_first, local_end = groups[target.id]
                    replacements.append((local_first, local_end, segment))
                redo_job.stages.set("finalize", "running", 0, detail="Assembling result")
                splice_result(base_path, replacements, joined,
                              redo_job.options.video_codec, redo_job.options.video_quality,
                              keep_audio=redo_job.options.keep_audio)
                report = verify_output(
                    base_path, joined, 0, current_result.frames, redo_job.options.keep_audio,
                    current_result.fps or original.fps,
                )
                if not report["verified"]:
                    logging.getLogger(__name__).error(
                        "Redo verification failed for %s: %s", name,
                        "; ".join(report["errors"]) or "output did not pass verification",
                    )
                    public_report = {**report, "errors": ["The result did not pass its checks."]}
                    redo_job.report["finalize"] = public_report
                    redo_job.stages.set("finalize", "failed", detail="The result did not pass its checks.")
                    redo_job.report.update(redo_job.stages.report(
                        redo_job.total, time.time() - redo_job.started, public_report,
                    ))
                    raise UserFacingError("The result did not pass its checks. Try this file again.")
                redo_job.report["finalize"] = report
                try:
                    saved = save_result(joined, ctx.saved.output, f"{stem} recast {stamp}{result.path.suffix}")
                except Exception:
                    redo_job.stages.set("finalize", "failed", detail="Could not save the checked result.")
                    redo_job.report.update(redo_job.stages.report(
                        redo_job.total, time.time() - redo_job.started, report,
                    ))
                    raise
                redo_job.stages.set("finalize", "done", 1, detail="Checked")
                redo_job.report.update(redo_job.stages.report(redo_job.total, time.time() - redo_job.started, report))
                # Keep the original upload discoverable for scans of this new result.
                # JobQueue's custom finish path does not populate made itself.
                with ctx.jobs.lock:
                    redo_job.made.append((saved.name, original.id, offset, offset + current_result.frames))
                return [saved.name]

            redo = Job(items, request.options, job.face_sets, job.target_faces, kind="redo", finish=finish, id=job_id)
            redo.again = again
            return redo

        def again():
            if not original.path.is_file():
                raise HTTPException(409, "The original video is no longer available")
            try:
                current_result = ctx.open_result(name)
            except HTTPException:
                raise HTTPException(409, "This result was deleted")
            if current_result.frames != result.frames or any(
                first < 0 or first >= last or last > current_result.frames for first, last in merged
            ):
                raise HTTPException(409, "This result changed and cannot be retried with the same ranges")
            return make(current_result)

        redo = make(result)
        try:
            ctx.jobs.add(redo)
        except Exception:
            shutil.rmtree(ctx.jobs.work_dir / redo.id, ignore_errors=True)
            raise
        return redo.info()
