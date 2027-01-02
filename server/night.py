"""Overnight work: when the queue stops and starts, and what the computer does once it is empty.

One thread watches the queue, the editor and the clock. It keeps Windows awake while something
runs or a start time is waiting, and it sleeps or shuts down after a countdown the page can call off.
"""
import ctypes
import math
import subprocess
import sys
import threading
import time
import traceback
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from .settings import keep_copy, read_saved, write_json

WINDOWS = sys.platform == "win32"
COUNTDOWN = 60           # seconds between the message and the sleep or shut down
LONGEST = 7 * 24 * 3600  # a stop or a start can be at most this far ahead
CHECK = 30               # the longest wait: after the computer slept, the wall clock is read again
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def now():
    return time.time()


def set_execution_state(flags):
    """What Windows must keep awake. Only the night thread calls it. Tests replace it."""
    if WINDOWS and not ctypes.windll.kernel32.SetThreadExecutionState(flags):
        raise OSError("Windows could not update its sleep-prevention setting")


def act(action):
    """Shuts down or sleeps the computer. Tests replace it."""
    if action == "shutdown":
        subprocess.run(["shutdown", "/s", "/t", "0"], check=True)  # no /f: programs with unsaved work can still stop it
    else:
        if not ctypes.windll.powrprof.SetSuspendState(False, False, False):  # sleep, not hibernate
            raise OSError("Windows could not put the computer to sleep")


class Plan(BaseModel):
    """What is kept over a restart."""
    stop_at: float | None = None
    stop_how: Literal["finish", "now"] = "finish"
    start_at: float | None = None
    keep_awake: bool = True
    stop_fired: bool = False  # the stop time paused the queue, and the start time has not come yet


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after: Literal["nothing", "sleep", "shutdown"] | None = None
    stop_at: float | None = None
    stop_how: Literal["finish", "now"] | None = None
    start_at: float | None = None
    keep_awake: bool | None = None

    @field_validator("stop_at", "start_at")
    @classmethod
    def ahead(cls, value):
        if value is None:
            return value
        if not math.isfinite(value):
            raise ValueError("Pick a valid time.")
        current = now()
        if value <= current:
            raise ValueError("That time has already passed. Pick a time later on.")
        if value > current + LONGEST:
            raise ValueError("Pick a time within the next 7 days.")
        return value


class Night:
    def __init__(self, ctx):
        self.ctx, self.file = ctx, ctx.data / "night.json"
        # `lock` guards the plan and the countdown. Its order is: queue lock, then this one.
        # `bell` only wakes the thread and is never held while another lock is taken.
        self.lock, self.bell = threading.Condition(), threading.Condition()
        self.plan = self._load()
        self.after, self.countdown, self.base = "nothing", None, set()  # `after` is not kept over a restart
        self.dirty = self.closing = self.arm = self.worked = self.was_running = False
        self.pending_action = None
        self.last_error = None
        self.last_active = set()    # ids seen waiting or running during the current stretch of work
        self.keeping = self.keep_wanted = False
        self.shown, self.thread = None, None

    def _load(self):
        saved, broken = read_saved(self.file, {})
        try:
            plan = Plan.model_validate(saved)
        except ValidationError:
            plan, broken = Plan(), True
        if broken:
            keep_copy(self.file)    # the next change would write the defaults over it
        current = now()
        if plan.stop_at is not None and not current < plan.stop_at <= current + LONGEST:
            plan.stop_at = None  # its time passed while Recast was off
        if plan.start_at is not None and not current < plan.start_at <= current + LONGEST:
            plan.start_at, plan.stop_fired = None, False  # the queue goes on
        return plan

    # ── what the page sees ───────────────────────────────────────────────────
    def info(self):
        with self.lock:
            plan = self.plan
            info = {"after": self.after, "stop_at": plan.stop_at, "stop_how": plan.stop_how, "start_at": plan.start_at,
                    "countdown": dict(self.countdown) if self.countdown else None, "keep_awake": plan.keep_awake,
                    "can": {"sleep": WINDOWS, "shutdown": WINDOWS}}
            if self.last_error:
                info["last_error"] = self.last_error
            return info

    def _publish(self):
        shown = self.info()
        if shown != self.shown:
            self.shown = shown
            self.ctx.publish({"type": "night", "night": shown})

    def _save(self):
        write_json(self.file, self.plan.model_dump())

    def _wake(self):
        with self.bell:
            self.dirty = True
            self.bell.notify_all()

    # ── requests from the page ───────────────────────────────────────────────
    def change(self, change: Change):
        sent = change.model_fields_set
        with self.lock:
            plan = self.plan
            if "after" in sent:
                value = change.after or "nothing"
                if value != "nothing" and not WINDOWS:
                    raise HTTPException(422, "Recast can only sleep or shut down a Windows computer")
                if value != self.after:
                    fresh = self.after == "nothing"
                    self.countdown = None  # a change calls the countdown off
                    self.pending_action = None
                    self.last_error = None
                    self.after = value
                    self.arm = self.arm or (fresh and plan.stop_fired)
            if "stop_at" in sent:
                plan.stop_at = change.stop_at
            if "stop_how" in sent:
                plan.stop_how = change.stop_how or "finish"
            if "start_at" in sent:
                plan.start_at = change.start_at
            if "keep_awake" in sent:
                plan.keep_awake = True if change.keep_awake is None else change.keep_awake
            self._save()
            self._publish()
        self._wake()
        return self.info()

    def stay_awake(self):
        with self.lock:
            self.countdown, self.after, self.arm, self.pending_action, self.last_error = None, "nothing", False, None, None
            self._publish()
        self._wake()
        return self.info()

    # ── the thread ───────────────────────────────────────────────────────────
    def start(self):
        jobs, editor = self.ctx.jobs, self.ctx.app.state.editor
        jobs.on_change = self._wake
        publish = editor.publish

        def tell(event):
            publish(event)
            self._wake()
        editor.publish = tell  # the editor has no other hook
        if self.plan.stop_fired:
            jobs.pause(True)
        self.thread = threading.Thread(target=self._loop, name="night", daemon=True)
        self.thread.start()

    def close(self):
        """Nothing fires after this: the thread checks `closing` under the lock before it acts."""
        with self.lock:
            self.closing = True
            self.pending_action = None
        self._wake()
        if self.thread:
            self.thread.join(10)

    def _loop(self):
        while True:
            with self.bell:
                self.dirty = False
            wait, action = CHECK, None
            try:
                with self.ctx.jobs.lock, self.lock:
                    if self.closing:
                        break
                    action = self._review()
                    if action:
                        self.pending_action = action
                    self._publish()
                    wait = self._wait()
                if action:
                    with self.lock:
                        if self.closing or self.pending_action != action:
                            action = None
                        else:
                            self.pending_action = None
                if action:
                    try:
                        act(action)     # without the locks: it may only come back when the computer wakes up
                    except Exception as exc:
                        traceback.print_exc()
                        with self.lock:
                            self.last_error = f"Could not {action}: {exc}"
                            self._publish()
            except Exception:
                traceback.print_exc()
            self._keep(self.keep_wanted)
            with self.bell:
                if not (self.dirty or self.closing):
                    self.bell.wait(wait)
        self._keep(False)

    def _keep(self, keep):
        if keep != self.keeping:
            try:
                set_execution_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED if keep else ES_CONTINUOUS)
            except Exception as exc:
                with self.lock:
                    self.last_error = f"Could not update keep-awake: {exc}"
                    self._publish()
                return
            self.keeping = keep

    def _activity(self):
        """The ids of the swaps and edits that wait or run, and whether one runs now. Caller holds the queue lock."""
        jobs = list(self.ctx.jobs.jobs.values()) + list(self.ctx.app.state.editor.jobs.values())
        active = {job.id for job in jobs
                  if job.state in ("queued", "running") or getattr(job, "wrapping_up", False)
                  or getattr(job, "finishing", False) or getattr(job, "resuming", False)}    # about to be queued again
        converter = getattr(self.ctx.app.state, "converter", None)
        converting = set(converter.busy()) if converter else set()
        return active | converting, bool(converting) or any(
            job.state == "running" or getattr(job, "finishing", False) for job in jobs
        )

    def _review(self):
        """Carries out what is due. Returns the action to take now, or None. Caller holds both locks."""
        jobs, plan, current = self.ctx.jobs, self.plan, now()
        active, running = self._activity()
        for _, kind in sorted(((at, kind) for at, kind in ((plan.stop_at, "stop"), (plan.start_at, "start"))
                                 if at is not None and at <= current),
                                key=lambda due: (due[0], 0 if due[1] == "stop" else 1)):
            if kind == "stop":
                jobs.pause(True, now=plan.stop_how == "now")
                plan.stop_at, plan.stop_fired, self.arm = None, True, True
            else:
                jobs.pause(False)
                plan.start_at, plan.stop_fired = None, False
                self.arm = False
            self._save()
        if plan.stop_fired and not jobs.paused:  # someone let the queue go on
            plan.stop_fired = False
            self._save()
        if self.countdown:
            if running or active - self.base:
                self.countdown, self.after = None, "nothing"  # something new to do
            elif current >= self.countdown["at"]:
                action = self.countdown["action"]
                self.countdown, self.after = None, "nothing"
                return action
        if active or running:
            self.worked = True
        if active:
            self.last_active.update(active)
        cancelled_by_user = False
        if self.worked and not active:  # the queue is empty now, after work was done
            converter = getattr(self.ctx.app.state, "converter", None)
            all_jobs = (list(self.ctx.jobs.jobs.values()) + list(self.ctx.app.state.editor.jobs.values())
                        + list(getattr(converter, "jobs", {}).values()))
            cancelled_by_user = not plan.stop_fired and any(
                job.id in self.last_active and job.state == "cancelled" for job in all_jobs
            )
            self.worked = False
            self.last_active = set()
            self.arm = False if cancelled_by_user else True
        if self.was_running and not running and not cancelled_by_user:  # nothing runs any more
            self.arm = True
        self.was_running = running
        if self.arm:
            self.arm = False
            if not self.countdown and self.after != "nothing" and not running and (not active or plan.stop_fired):
                self.countdown = {"action": self.after, "at": current + COUNTDOWN}
                self.base = active
        self.keep_wanted = plan.keep_awake and (running or plan.start_at is not None)
        return None

    def _wait(self):
        """Seconds until the next thing is due, at most CHECK. Caller holds the lock."""
        current = now()
        times = [self.plan.stop_at, self.plan.start_at, self.countdown["at"] if self.countdown else None]
        return min([CHECK] + [at - current for at in times if at is not None and at > current])


def add_routes(ctx):
    night = Night(ctx)
    ctx.hello["night"] = night.info
    ctx.on_start.append(night.start)
    ctx.on_stop.append(night.close)

    @ctx.app.get("/api/night")
    def get_night():
        return night.info()

    @ctx.app.put("/api/night")
    def change_night(patch: dict):
        try:
            change = Change.model_validate(patch)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()[0]["msg"].removeprefix("Value error, "))
        return night.change(change)

    @ctx.app.post("/api/night/cancel")
    def stay_awake():
        """Calls off the countdown, and whatever is set to happen when the queue is empty."""
        return night.stay_awake()
