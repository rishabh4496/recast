"""The live picture in the terminal: what Recast is doing, in words and pictures.

It only watches. It reads the state of the server a few times a second, screen.py
turns that into lines, and console.py puts them on the screen. A fault in here
never stops a swap. RECAST_TERMINAL=plain gives simple lines instead.
"""
import json
import os
import signal
import sys
import threading
import time
import webbrowser
from collections import deque
from contextlib import nullcontext
from pathlib import Path

from . import screen
from .console import Console
from .meters import Meters
from .options import ENHANCERS, MASKS, SWAPPERS
from .plain import Notes, Translator

# Pinokio keeps everything that a terminal shows in a file, so a long job is painted less often than a new one.
FAST, STEADY, SLOW, IDLE = 0.25, 1, 2, 5
OPENING = 21                # pictures of the start animation
FLASH = 4                   # seconds that the answer to a key stays
NAMES = {"hyperswap_zero": "HyperSwap Zero", "hyperswap": "HyperSwap", "inswapper": "InSwapper", "alphaface": "AlphaFace",
         "gpen_zero": "GPEN Zero", "gpen_256": "GPEN 256", "gpen": "GPEN 512", "gpen_1024": "GPEN 1024", "gfpgan": "GFPGAN",
         "codeformer": "CodeFormer", "restoreformer": "RestoreFormer", "dmdnet": "DMDNet",
         "xseg_zero": "XSeg Zero", "xseg": "XSeg", "clip": "CLIP", "none": "None"}
assert not (set(SWAPPERS) | set(ENHANCERS) | set(MASKS)) - set(NAMES), "a model without a name"
class Watch:
    """Keep short-term FPS history; render the real stages reported by the job."""
    def __init__(self, job):
        self.id, self.speeds = job.id, deque(maxlen=240)
        self.counted = (time.time(), job.done)

    def update(self, job):
        now = time.time()
        backend = getattr(job, "stages", None)
        if backend and backend.current() != "swap":
            self.counted = (now, job.done)
            return
        at, done = self.counted
        if now - at >= 1:
            self.speeds.append((job.done - done) / (now - at))
            self.counted = now, job.done

    def stages(self, job):
        """Adapt backend stage telemetry to the terminal's display fields."""
        backend = getattr(job, "stages", None)
        rows = backend.info() if backend else None
        if not rows:
            return []

        # Stage timing snapshots use the same lock as Stages.set. This also works
        # when the terminal attaches after a stage has already begun or finished.
        lock = getattr(backend, "lock", None)
        if lock:
            with lock:
                wall = dict(getattr(backend, "wall", {}))
                began = dict(getattr(backend, "began", {}))
        else:
            wall, began = {}, {}
        now = time.monotonic()
        job_total = max(0, int(getattr(job, "total", 0) or 0))
        job_done = max(0, int(getattr(job, "done", 0) or 0))
        final_state = getattr(job, "state", "running")
        lines = []
        for row in rows:
            state = row.get("state", "pending")
            key = row.get("id")
            if state == "pending":
                state = "waiting"
            if state == "running" and final_state == "done":
                state = "done"
            elif state == "running" and final_state in {"error", "cancelled"}:
                state = "failed"
            seconds = wall.get(key)
            if key in began:
                seconds = max(0.0, now - began[key])
            progress = row.get("progress", 0.0)
            if key == "swap" and job_total:
                # The job frame counter is the authoritative live swap progress.
                progress = min(1.0, job_done / job_total)
            lines.append({
                "id": key,
                "name": row.get("label") or key or "Step",
                "state": state,
                "progress": progress,
                "seconds": seconds,
                "note": row.get("detail") or "",
                **{field: row.get(field) for field in ("done", "total", "remaining", "rate", "eta_s")},
            })
        return lines


class Terminal:
    def __init__(self, data: Path, version):
        self.data, self.version, self.started = data, version, time.time()
        self.ctx = self.url = self.watch = self.last = self.flash = None
        self._pending_url = None
        self._url_lock = threading.Lock()
        self._key_lock = threading.Lock()
        self._listen_lock = threading.Lock()
        self._downloads_lock = threading.Lock()
        self.latest = None
        self.notes, self.words, self.downloads = Notes(), (Translator(), Translator()), {}
        self.console = Console(sieve=self._sieve, log_path=data / "logs" / "details.log")
        self.meters = Meters(data if data.is_dir() else data.parent)
        self.theme = self._read().get("theme")
        if self.theme not in screen.themes():
            self.theme = screen.themes()[0]
        self.detailed, self.tick, self.stop_asked = False, 0, None
        self.touched = self.busy = time.time()     # the last key, and since when it works without a break
        self.listening = self.closing = False
        self.bell = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="terminal", daemon=True)

    # ── start and stop ───────────────────────────────────────────────────────
    def start(self):
        self.console.start()
        self.console.on_key(self.press)
        self.thread.start()

    def attach(self, ctx):
        self.ctx = ctx
        self._listen()
        self._publish_url_if_ready()
        self._wake()

    def ready(self, url):
        """Remember the listening URL, but publish it only after the engine is warmed and ready."""
        with self._url_lock:
            self._pending_url = url
        self._publish_url_if_ready()
        self._wake()

    @property
    def browser_url(self):
        """The desktop can open its startup page before Pinokio's ready announcement."""
        with self._url_lock:
            return self.url or self._pending_url

    def _publish_url_if_ready(self, engine_state=None):
        if engine_state is None:
            engine = self.ctx and getattr(self.ctx, "engine", None)
            engine_state = getattr(engine, "state", None)
        if engine_state != "ready":
            return False
        with self._url_lock:
            url = self._pending_url
            if not url or self.url:
                return False
            self.url = url
            self._pending_url = None
        # start.js waits for this line, so Pinokio can expose its links only after warm-up.
        self.console.announce(f"Recast is running on {url}")
        return True

    def _stop_watching(self):
        self.closing = True
        self._wake()
        if self.thread.is_alive():
            self.thread.join(3)
        with self._listen_lock:
            listeners = getattr(sys.modules.get("roop.downloads"), "download_listeners", [])
            if self._download in listeners:
                listeners.remove(self._download)
            self.listening = False

    def close(self):
        self._stop_watching()
        self.console.stop(["Recast has stopped."])

    def fail(self, text):
        self._stop_watching()
        self.console.stop()
        self.console.fatal(text)

    def _wake(self):
        self.bell.set()

    # ── what others print ────────────────────────────────────────────────────
    def _sieve(self, line, is_error):
        found = self.words[bool(is_error)].line(line, is_error)
        if found:
            self.notes.add(*found, time.time())
            self._wake()
            if not self.console.live:
                return found[1]
        return None

    # ── the picture ──────────────────────────────────────────────────────────
    def _loop(self):
        opening = 0
        while not self.closing:
            wait = IDLE
            try:
                self._listen()
                # Only this thread advances Watch, GPU history and job receipts.
                # Web readers take the latest complete picture, at their own pace.
                self.latest = snap = self.snapshot()
                if not self.console.live:
                    wait = 1
                elif opening < OPENING and not self._running():
                    width, height = self.console.size()
                    self.console.show(screen.opening(opening, width, self.theme, self.console.colors)[:height])
                    opening, wait = opening + 1, 0.06 if opening < OPENING - 1 else 0.7
                else:
                    opening = OPENING
                    width, height = self.console.size()
                    self.console.show(screen.compose(snap, width, height, self.theme, self.console.colors, self.detailed))
                    wait = self._pace(snap)
            except Exception as exc:    # the log gets the reason, the swap goes on
                self.console.log(f"terminal: {type(exc).__name__}: {exc}")
            self.bell.wait(wait)
            self.bell.clear()

    def _pace(self, snap):
        now = time.time()
        if snap["state"] == "starting" or snap["downloads"] or now - self.touched < 8:
            return FAST
        if not snap["job"]:
            self.busy = now
        else:
            return FAST if now - self.busy < 30 else STEADY if now - self.busy < 600 else SLOW
        return IDLE if now - self.touched < 900 else 6 * IDLE

    @staticmethod
    def _locked_list(source, lock=None):
        with lock if lock is not None else nullcontext():
            return list(source)

    def _downloads_snapshot(self):
        lock = getattr(self, "_downloads_lock", None)
        with lock if lock is not None else nullcontext():
            return [{k: v for k, v in d.items() if k != "began"} for d in self.downloads.values()]

    def _running(self):
        jobs = self._jobs()
        if not jobs:
            return False
        items = self._locked_list(jobs.jobs.values(), getattr(jobs, "lock", None))
        return any(job.state == "running" for job in items)

    def _jobs(self):
        return getattr(self.ctx.app.state, "jobs", None) if self.ctx else None

    def _listen(self):
        """Downloads are watched as soon as the server has loaded that part."""
        with self._listen_lock:
            util = sys.modules.get("roop.downloads")
            if not self.closing and not self.listening and hasattr(util, "download_listeners"):
                util.download_listeners.append(self._download)
                self.listening = True

    def _download(self, path, received, total, state):
        name, now = os.path.basename(str(path)), time.time()
        lock = getattr(self, "_downloads_lock", None)
        if state == "running":
            with lock if lock is not None else nullcontext():
                previous = self.downloads.get(name)
                began = previous.get("began", (now, received)) if previous else (now, received)
                if received < began[1] or now < began[0]:
                    began = (now, received)
                speed = max(0, (received - began[1]) / (now - began[0])) if now > began[0] else 0
                new = previous is None
                self.downloads[name] = {"name": name, "done": received, "total": total, "speed": speed, "began": began}
            if new:
                self._wake()
            return
        with lock if lock is not None else nullcontext():
            removed = self.downloads.pop(name, None)
        if removed:
            self.notes.add("good" if state == "done" else "warn", f"{name} is downloaded" if state == "done" else f"The download of {name} stopped", now)
            self._wake()

    def snapshot(self):
        self.tick += 1
        now, engine, jobs = time.time(), self.ctx and self.ctx.engine, self._jobs()
        engine_state = engine.state if engine else "starting"
        if engine_state == "ready":
            self._publish_url_if_ready(engine_state)
        snap = {"now": now, "tick": self.tick, "version": self.version, "url": self.url, "started": self.started,
                "state": engine_state, "message": engine.message if engine else "Starting",
                "phone": self._phones(), "system": self.meters.read(), "gpu_history": list(self.meters.gpu_history),
                "job": None, "last": self.last, "queue": [], "queue_paused": bool(jobs and jobs.paused), "queue_left": None,
                "downloads": self._downloads_snapshot(),
                "notes": self.notes.latest(50 if self.detailed else 6)[::-1], "keys": [], "flash": None}
        if jobs:
            self._add_jobs(snap, jobs)
        if snap["state"] == "ready":
            waits = snap["queue_paused"] and any(row["state"] == "queued" for row in snap["queue"])
            snap["state"] = "working" if snap["job"] else "paused" if waits else "ready"
            snap["message"] = "Paused. Press P to go on" if waits else "Ready when you are"
        flash = self.flash
        if flash and now < flash[1]:
            snap["flash"] = flash[0]
        snap["keys"] = self._keys(snap)
        return snap

    def _add_jobs(self, snap, jobs):
        jobs_lock = getattr(jobs, "lock", None)
        with jobs_lock if jobs_lock is not None else nullcontext():
            everything = sorted(list(jobs.jobs.values()), key=lambda job: job.created)
            waiting_jobs = list(jobs.waiting)
            finished_watch = jobs.jobs.get(self.watch.id) if self.watch else None
        running = next((job for job in everything if job.state == "running"), None)
        if self.watch and (not running or running.id != self.watch.id):
            self._finished(finished_watch)
            self.watch = None
        if running:
            info = running.info(False)
            if not self.watch:
                self.watch = Watch(running)
                if not self.console.live:
                    self.console.above([f"Started: {self._title(running)}"])
            self.watch.update(running)
            snap["job"] = self._job(running, info, self.watch.stages(running))
        else:
            edits = getattr(self.ctx.app.state, "editor", None)
            edit_items = self._locked_list(edits.jobs.values(), getattr(edits, "lock", None)) if edits else []
            edit = next((e for e in edit_items if e.state == "running"), None)
            if edit:
                snap["job"] = {"name": edit.name, "kind": "edit", "message": edit.message, "done": round(edit.progress * 100), "total": 100,
                               "fps": None, "fps_history": [], "elapsed": None, "seconds_left": None, "looks": [],
                               "stages": [{"name": "Make the edited file", "state": "running", "seconds": None, "note": edit.message}]}
        order = {job.id: index for index, job in enumerate(waiting_jobs)}
        ended = [job for job in everything if job.state not in ("running", "queued") and job.finished > self.started]
        rows = sorted(ended, key=lambda job: job.finished) + [running] * bool(running) \
            + sorted((job for job in everything if job.state == "queued"), key=lambda job: order.get(job.id, 1e9))
        if len(rows) > bool(running):
            snap["queue"] = [self._row(job) for job in rows]
        if running and snap["job"]["seconds_left"] is not None and snap["job"]["fps"]:
            waiting = sum(max(0, job.total - job.done) for job in waiting_jobs)
            snap["queue_left"] = snap["job"]["seconds_left"] + waiting / snap["job"]["fps"] if waiting else None

    @staticmethod
    def _title(job):
        names = [target.name for target, *_ in job.items]
        return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "") if names else "Swap"

    def _row(self, job):
        info = job.info(False)
        return {"name": self._title(job), **{key: info[key] for key in ("state", "done", "total", "message")},
                "fps": info["fps"] or None, "elapsed": info["elapsed"] if job.state != "queued" else None}

    def _job(self, job, info, stages):
        look, target = job.options, job.items[0][0] if job.items else None
        size = f"{target.width}×{target.height}" if getattr(target, "width", None) else None
        looks = [("Face", NAMES[look.swapper]), ("Detail", NAMES["none" if job.kind == "draft" else look.enhancer]), ("Mask", NAMES[look.mask])]
        stage_messages = {
            "scan": "Scanning the video for frames that need a swap",
            "prepass": "Tracking faces and preparing the swap",
            "swap": "Swapping faces",
            "finalize": "Assembling and checking the result",
        }
        active = next((stage for stage in stages if stage["state"] == "running"), None)
        message = stage_messages.get(active.get("id"), info["message"]) if active else info["message"]
        backend = getattr(job, "stages", None)
        metrics = backend.model_metrics() if backend else {}
        model_times = metrics.get("model_timings_ms", {})
        model_calls = metrics.get("model_calls", {})
        model_names = metrics.get("model_names", {})
        pipeline_steps = []
        labels = (("analysis", "Detect"), ("swapper", "Swapper"), ("mask", "Mask"),
                  ("enhancer", "Enhancer"), ("composite", "Composite"))
        for step_id, label in labels:
            calls = max(0, int(model_calls.get(step_id, 0) or 0))
            ms = max(0.0, float(model_times.get(step_id, 0.0) or 0.0))
            pipeline_steps.append({"id": step_id, "label": label,
                                   "model": model_names.get(step_id) or label,
                                   "ms": ms, "calls": calls,
                                   "avg_ms": round(ms / calls, 2) if calls else None,
                                   "active": metrics.get("active_step") == step_id})
        active_stage = None
        if active:
            active_stage = {"id": active.get("id"), "name": active.get("name"),
                            **{key: active.get(key) for key in
                               ("progress", "done", "total", "remaining", "rate", "eta_s")},
                            "note": active.get("note", "")}
        preparing = getattr(backend, "preparing", "") if backend else ""
        preparing_since = getattr(backend, "preparing_since", None) if backend else None
        preparing_elapsed = max(0.0, time.monotonic() - preparing_since) if preparing_since is not None else None
        return {"name": self._title(job), "kind": job.kind, "kept": info["kept"], "looks": looks, "size": size, "stages": stages,
                "message": message,
                "active_stage": active_stage, "preparing": preparing, "preparing_elapsed": preparing_elapsed,
                "pipeline_steps": pipeline_steps, "remaining": max(0, info["total"] - info["done"]),
                "part": None, "fps_history": list(self.watch.speeds) if self.watch else [],
                **{key: info[key] for key in ("done", "total", "fps", "elapsed", "seconds_left")}}

    def _finished(self, job):
        """Leave a small card in the history, so that a glance back shows what the night brought."""
        if job is None or job.state == "queued":
            return      # taken off the list, or it waits again because the queue is paused
        info, ok = job.info(False), job.state == "done"
        metrics = job.stages.model_metrics()
        audit_path = self.data / "job-audits" / f"{job.id}.json"
        ended = {**self._job(job, info, self.watch.stages(job)), "results": list(job.results),
                 "stage_wall_s": job.stages.durations(),
                 "model_timings_ms": metrics.get("model_timings_ms", job.report.get("model_timings_ms", {})),
                 "model_calls": metrics.get("model_calls", job.report.get("model_calls", {})),
                 "verified": job.report.get("verified") if isinstance(job.report, dict) else None,
                 "audit_file": f"job-audits/{job.id}.json" if audit_path.is_file() else None}
        model_summaries = []
        names = metrics.get("model_names", {})
        for key in ("swapper", "enhancer"):
            calls = int(metrics.get("model_calls", {}).get(key, 0) or 0)
            total_ms = float(metrics.get("model_timings_ms", {}).get(key, 0.0) or 0.0)
            if calls:
                model_summaries.append(f"{names.get(key, key)} {total_ms / calls:.1f}ms/call")
        timing_summary = " · ".join(model_summaries) or ""
        self.last = {"name": ended["name"], "ok": ok, "message": info["message"], "elapsed": info["elapsed"],
                     "done": info["done"], "fps": info["fps"], "timing_summary": timing_summary}
        self.console.above(screen.receipt(ended, ok, self.console.size()[0], self.theme, self.console.colors))

    def _phones(self):
        phones = getattr(self.ctx.app.state, "phone_access", None) if self.ctx else None
        return len(phones._online) if phones and phones.on else None

    # ── keys ─────────────────────────────────────────────────────────────────
    def _keys(self, snap):
        keys = [("O", "Open Recast")] if self.url else []
        if snap["job"] or snap["queue"]:
            keys.append(("P", "Go on" if snap["queue_paused"] else "Pause"))
        if snap["job"] and snap["job"]["kind"] != "edit":
            keys.append(("S", "Stop this one"))
        return keys + [("R", "Results"), ("T", "Colours"), ("D", "Less" if self.detailed else "Details")]

    def press(self, key):
        if key == "\x03":       # reading single keys takes Ctrl+C away from Windows
            signal.raise_signal(signal.SIGINT)
            return
        with self._key_lock:
            return self._press(key)

    def _press(self, key):
        answer = None
        self.touched = time.time()
        action = {"o": self._open, "p": self._pause, "s": self._stop, "r": self._results, "t": self._next_theme, "d": self._details}.get(key.lower())
        if action:
            try:
                answer = action()
            except Exception as exc:
                self.console.log(f"terminal key {key}: {type(exc).__name__}: {exc}")
                answer = "That did not work"
            self.flash = (answer, time.time() + FLASH) if answer else None
        self._wake()
        return answer

    def _open(self):
        if self.url:
            webbrowser.open(self.url)
            return "Recast opens in your browser"

    def _results(self):
        os.startfile(self.ctx.saved.output)
        return "The folder with your results opens"

    def _pause(self):
        jobs = self._jobs()
        if not jobs:
            return None
        jobs.pause(not jobs.paused, now=not jobs.paused)
        return "Paused. The video goes on where it was when you press P again" if jobs.paused else "Going on"

    def _stop(self):
        jobs = self._jobs()
        items = self._locked_list(jobs.jobs.values(), getattr(jobs, "lock", None)) if jobs else []
        job = next((job for job in items if job.state == "running"), None)
        if not job:
            return None
        if not self.stop_asked or self.stop_asked[0] != job.id or time.time() - self.stop_asked[1] > FLASH:
            self.stop_asked = (job.id, time.time())
            return "Press S once more to stop this one"
        self.stop_asked = None
        jobs.cancel(job)
        return "Stopping"

    def _next_theme(self):
        names = screen.themes()
        self.theme = names[(names.index(self.theme) + 1) % len(names)]
        self._write({"theme": self.theme})
        return f"Colours: {self.theme.title()}"

    def _details(self):
        self.detailed = self.console.verbose = not self.detailed
        return "Everything is shown now" if self.detailed else "Only the important things are shown"

    def _read(self):
        try:
            found = json.loads((self.data / "terminal.json").read_text("utf-8"))
            return found if isinstance(found, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, values):
        try:
            self.data.mkdir(parents=True, exist_ok=True)
            (self.data / "terminal.json").write_text(json.dumps({**self._read(), **values}), "utf-8")
        except OSError:
            pass    # the colours are only not remembered
