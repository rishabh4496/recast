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
STAGES = ("Load the models", "Swap the faces", "Put it together")


class Watch:
    """What the terminal remembers about one job, because the job itself only knows its present state."""
    def __init__(self, job):
        self.id, self.stage, self.speeds = job.id, 0, deque(maxlen=240)
        self.began, self.spent = [time.time(), None, None], [None, None, None]
        self.counted = (time.time(), job.done)

    def update(self, job, info):
        now = time.time()
        stage = 2 if job.finishing else 1 if job.first_frame else 0
        while self.stage < stage:
            self.spent[self.stage] = now - self.began[self.stage]
            self.stage += 1
            self.began[self.stage] = now
            self.counted = now, job.done     # the time before says nothing about the speed
        at, done = self.counted
        if stage == 1 and now - at >= 1:
            self.speeds.append((job.done - done) / (now - at))
            self.counted = now, job.done

    def stages(self, state="running"):
        now, lines = time.time(), []
        for index, name in enumerate(STAGES):
            if index > self.stage:
                lines.append({"name": name, "state": "waiting", "seconds": None, "note": ""})
            elif index < self.stage or state == "done":
                spent = self.spent[index]
                lines.append({"name": name, "state": "done", "seconds": now - self.began[index] if spent is None else spent, "note": ""})
            else:
                lines.append({"name": name, "state": state, "seconds": now - self.began[index], "note": ""})
        return lines


class Terminal:
    def __init__(self, data: Path, version):
        self.data, self.version, self.started = data, version, time.time()
        self.ctx = self.url = self.watch = self.last = self.flash = None
        self.notes, self.words, self.downloads = Notes(), (Translator(), Translator()), {}
        self.console = Console(sieve=self._sieve, log_path=data / "logs" / "details.log")
        self.meters = Meters(data if data.is_dir() else data.parent)
        self.theme = self._read().get("theme")
        if self.theme not in screen.themes():
            self.theme = screen.themes()[0]
        self.detailed, self.tick, self.stop_asked = False, 0, 0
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

    def ready(self, url):
        """The server listens. Pinokio opens the first address that it sees, so nothing shows one before this."""
        # A plain marker lets Pinokio capture the URL even while this terminal repaints its ANSI dashboard.
        print(f"RECAST_READY_URL={url}", flush=True)
        self.console.above([f"Recast is running on {url}"])
        self.url = url
        self._wake()

    def close(self):
        self.closing = True
        self._wake()
        if self.thread.is_alive():
            self.thread.join(3)
        self.console.stop(["Recast has stopped."])

    def fail(self, text):
        self.closing = True
        self._wake()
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
                snap = self.snapshot()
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

    def _running(self):
        return self._jobs() and any(job.state == "running" for job in list(self._jobs().jobs.values()))

    def _jobs(self):
        return getattr(self.ctx.app.state, "jobs", None) if self.ctx else None

    def _listen(self):
        """Downloads are watched as soon as the server has loaded that part."""
        util = sys.modules.get("roop.downloads")
        if not self.listening and hasattr(util, "download_listeners"):
            util.download_listeners.append(self._download)
            self.listening = True

    def _download(self, path, received, total, state):
        name, now = os.path.basename(str(path)), time.time()
        if state == "running":
            began = self.downloads.get(name, {}).get("began", (now, received))
            speed = (received - began[1]) / (now - began[0]) if now > began[0] else 0
            new = name not in self.downloads
            self.downloads[name] = {"name": name, "done": received, "total": total, "speed": speed, "began": began}
            if new:
                self._wake()
            return
        if self.downloads.pop(name, None):
            self.notes.add("good" if state == "done" else "warn", f"{name} is downloaded" if state == "done" else f"The download of {name} stopped", now)
            self._wake()

    def snapshot(self):
        self.tick += 1
        now, engine, jobs = time.time(), self.ctx and self.ctx.engine, self._jobs()
        snap = {"now": now, "tick": self.tick, "version": self.version, "url": self.url, "started": self.started,
                "state": engine.state if engine else "starting", "message": engine.message if engine else "Starting",
                "phone": self._phones(), "system": self.meters.read(), "gpu_history": list(self.meters.gpu_history),
                "job": None, "last": self.last, "queue": [], "queue_paused": bool(jobs and jobs.paused), "queue_left": None,
                "downloads": [{k: v for k, v in d.items() if k != "began"} for d in list(self.downloads.values())],
                "notes": self.notes.latest(50 if self.detailed else 6)[::-1], "keys": [], "flash": None}
        if jobs:
            self._add_jobs(snap, jobs)
        if snap["state"] == "ready":
            waits = snap["queue_paused"] and any(row["state"] == "queued" for row in snap["queue"])
            snap["state"] = "working" if snap["job"] else "paused" if waits else "ready"
            snap["message"] = "Paused. Press P to go on" if waits else "Ready when you are"
        if self.flash and now < self.flash[1]:
            snap["flash"] = self.flash[0]
        snap["keys"] = self._keys(snap)
        return snap

    def _add_jobs(self, snap, jobs):
        everything = sorted(list(jobs.jobs.values()), key=lambda job: job.created)
        running = next((job for job in everything if job.state == "running"), None)
        if self.watch and (not running or running.id != self.watch.id):
            self._finished(jobs.jobs.get(self.watch.id))
            self.watch = None
        if running:
            info = running.info(False)
            if not self.watch:
                self.watch = Watch(running)
                if not self.console.live:
                    self.console.above([f"Started: {self._title(running)}"])
            self.watch.update(running, info)
            snap["job"] = self._job(running, info, self.watch.stages())
        else:
            edits = getattr(self.ctx.app.state, "editor", None)
            edit = next((e for e in list(edits.jobs.values()) if e.state == "running"), None) if edits else None
            if edit:
                snap["job"] = {"name": edit.name, "kind": "edit", "message": edit.message, "done": round(edit.progress * 100), "total": 100,
                               "fps": None, "fps_history": [], "elapsed": None, "seconds_left": None, "looks": [],
                               "stages": [{"name": "Make the edited file", "state": "running", "seconds": None, "note": edit.message}]}
        order = {job.id: index for index, job in enumerate(list(jobs.waiting))}
        ended = [job for job in everything if job.state not in ("running", "queued") and job.finished > self.started]
        rows = sorted(ended, key=lambda job: job.finished) + [running] * bool(running) \
            + sorted((job for job in everything if job.state == "queued"), key=lambda job: order.get(job.id, 1e9))
        if len(rows) > bool(running):
            snap["queue"] = [self._row(job) for job in rows]
        if running and snap["job"]["seconds_left"] is not None and snap["job"]["fps"]:
            waiting = sum(job.total - job.done for job in jobs.waiting)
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
        return {"name": self._title(job), "kind": job.kind, "kept": info["kept"], "looks": looks, "size": size, "stages": stages,
                "part": None, "fps_history": list(self.watch.speeds) if self.watch else [],
                **{key: info[key] for key in ("message", "done", "total", "fps", "elapsed", "seconds_left")}}

    def _finished(self, job):
        """Leave a small card in the history, so that a glance back shows what the night brought."""
        if job is None or job.state == "queued":
            return      # taken off the list, or it waits again because the queue is paused
        info, ok = job.info(False), job.state == "done"
        ended = {**self._job(job, info, self.watch.stages("done" if ok else "failed")), "results": list(job.results)}
        self.last = {"name": ended["name"], "ok": ok, "message": info["message"], "elapsed": info["elapsed"], "done": info["done"], "fps": info["fps"]}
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
        job = next((job for job in list(jobs.jobs.values()) if job.state == "running"), None) if jobs else None
        if not job:
            return None
        if time.time() - self.stop_asked > FLASH:   # one key is pressed by accident too easily
            self.stop_asked = time.time()
            return "Press S once more to stop this one"
        self.stop_asked = 0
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
