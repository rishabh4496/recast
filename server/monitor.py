"""Watches one swap job from the side. Once a second it notes how far the job is, what the graphics card and the
computer are doing, and reads the engine's timings. Nothing here runs on the frame workers, see roop/telemetry.py."""
import ctypes
import logging
import os
import threading
import time
from pathlib import Path

from . import meters as meters_module
from .gpumem import ProcessMemory, adapter_of

try:
    import psutil
except ImportError:
    psutil = None

GB = 1024 ** 3
SAMPLE_S = 1.0
HEAVY_EVERY_S = 3.0     # other programs and our own processes change slowly
MAX_POINTS = 720        # no chart is wider; older points are then merged in pairs
COLUMNS = ("t", "done", "fps", "gpu", "vram_gb", "watts", "temp", "clock_mhz", "cpu", "ram_gb")
SAME = ("t", "done")    # merging keeps the later value of these and the average of the others
# Windows counts shared window pictures into these two, so their numbers say nothing
NOT_COUNTED = {"dwm.exe", "explorer.exe"}
# NVML's reasons for a lower clock that mean something is wrong. The power limit (0x4) is how a busy card runs.
THERMAL = 0x20 | 0x40
HARDWARE = 0x8 | 0x80


class Card:
    """The readings server/meters.py does not have: the clock and why it is lowered."""

    def __init__(self, load=meters_module._load_nvml):
        try:
            self._lib, self._handle, self.name = meters_module._open(load)
        except Exception:
            self._lib = self._handle = self.name = None

    def read(self):
        out = {}
        if self._lib is None:
            return out
        try:
            clock = ctypes.c_uint()
            if self._lib.nvmlDeviceGetClockInfo(self._handle, 0, ctypes.pointer(clock)) == 0:
                out["clock_mhz"] = float(clock.value)
        except (AttributeError, OSError):
            pass
        try:
            reasons = ctypes.c_ulonglong()
            if self._lib.nvmlDeviceGetCurrentClocksThrottleReasons(self._handle, ctypes.pointer(reasons)) == 0:
                out["throttle"] = reasons.value
        except (AttributeError, OSError):
            pass
        return out


def program_name(process):
    """`python.exe (myapp)`: the program and the folder it runs from, never its arguments."""
    name = process.name()
    if name.lower().startswith("python"):
        try:
            folder = Path(process.exe()).parent
            if folder.name.lower() == "scripts":
                folder = folder.parent.parent
            return f"{name} ({folder.name})"
        except (psutil.Error, OSError):
            pass
    return name


class Machine:
    """What the computer does besides this job. One is shared by all jobs; opening the counters is not free."""

    def __init__(self):
        self.meters = meters_module.Meters(None)
        self.card = Card()
        self.memory = ProcessMemory(adapter_of(self.meters.card_place()))
        self.own = os.getpid()
        self._known = {}     # pid -> (ours, name): asking Windows takes tens of ms per process, so it is done once

    def fast(self):
        readings = self.meters.read()
        readings.update(self.card.read())
        return readings

    def _ours(self, pid):
        """Whether the process is this server or was started by it."""
        seen = 0
        while pid and seen < 5:
            if pid == self.own:
                return True
            try:
                pid = psutil.Process(pid).ppid()
            except psutil.Error:
                return False
            seen += 1
        return False

    def _identify(self, pid):
        known = self._known.get(pid)
        if known is None:
            ours, name = self._ours(pid), None
            if not ours:
                try:
                    name = program_name(psutil.Process(pid))
                except psutil.Error:
                    pass
            known = self._known[pid] = (ours, name)
        return known

    def programs(self):
        """Graphics memory of this job and of the other programs, in GB."""
        if psutil is None:
            return {}
        usage = self.memory.read()
        if not usage:
            return {}
        own_dedicated = own_shared = 0
        others = []
        for pid, (dedicated, shared) in usage.items():
            if dedicated < GB // 4 and shared < GB // 4 and pid != self.own:
                continue
            ours, name = self._identify(pid)
            if ours:
                own_dedicated += dedicated
                own_shared += shared
            elif dedicated >= GB // 2 and name and name.lower() not in NOT_COUNTED:
                others.append((name, round(dedicated / GB, 2)))
        for pid in self._known.keys() - usage.keys():   # ended; its number may be given to another program
            del self._known[pid]
        others.sort(key=lambda one: -one[1])
        return {"own_gb": round(own_dedicated / GB, 2), "own_shared_gb": round(own_shared / GB, 2), "others": others[:4]}


class Timeline:
    """The samples of a job, never more than MAX_POINTS: merged in pairs, each pass twice as far apart."""

    def __init__(self, most=MAX_POINTS):
        self.most, self.every, self.rows, self._held = most, 1, [], []

    @staticmethod
    def _merge(rows):
        out = []
        for index, column in enumerate(COLUMNS):
            values = [row[index] for row in rows if row[index] is not None]
            if not values:
                out.append(None)
            elif column in SAME:
                out.append(values[-1])
            else:
                out.append(round(sum(values) / len(values), 2))
        return out

    def add(self, row):
        self._held.append(row)
        if len(self._held) < self.every:
            return
        self.rows.append(self._merge(self._held))
        self._held = []
        if len(self.rows) >= self.most:
            self.rows = [self._merge(self.rows[i:i + 2]) for i in range(0, len(self.rows), 2)]
            self.every *= 2

    def dump(self):
        rows = self.rows + ([self._merge(self._held)] if self._held else [])
        return {"interval_s": self.every * SAMPLE_S, "columns": list(COLUMNS), "rows": rows}


class Monitor:
    def __init__(self, job, engine, machine, clock=time.monotonic):
        self.job, self.engine, self.machine, self.clock = job, engine, machine, clock
        self.timeline = Timeline()
        self.facts = {"samples": 0, "thermal_s": 0.0, "hardware_throttle_s": 0.0, "gpu_name": None,
                      "vram_total_gb": None, "vram_peak_gb": 0.0, "vram_start_gb": None, "outside_peak_gb": 0.0,
                      "shared_peak_gb": 0.0, "others": [], "cpu_sum": 0.0, "ram_free_min_gb": None,
                      "disk_free_gb": None, "longest_stall_s": 0.0, "temp_peak": None}
        self.metrics = {}
        self.live = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._began = clock()
        self._last_done, self._last_move, self._last_time = job.done, self._began, self._began
        self._next_heavy = 0.0
        self._broken = False

    def start(self):
        self.sample()
        self._thread = threading.Thread(target=self._run, name=f"watch-{self.job.id[:8]}", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        self.sample()

    def _run(self):
        while not self._stop.wait(SAMPLE_S):
            self.sample()

    def sample(self):
        """One reading. It must never cost the job anything, so a failure is logged once and forgotten."""
        try:
            with self._lock:
                self._sample()
        except Exception:
            if not self._broken:
                self._broken = True
                logging.getLogger(__name__).warning("Could not watch job %s", self.job.id, exc_info=True)

    def _sample(self):
        now = self.clock()
        step, self._last_time = max(0.0, now - self._last_time), now
        done = self.job.done
        query = getattr(self.engine, "pipeline_metrics", None)
        metrics = query() if callable(query) else {}
        if isinstance(metrics, dict) and metrics:
            self.metrics = metrics
            self.job.stages.record_metrics(
                metrics.get("model_timings_ms"), metrics.get("model_calls"), metrics.get("active_step"),
                metrics.get("model_names"), metrics.get("model_stats"), metrics.get("pipeline"),
                metrics.get("failed_frames"))

        readings = self.machine.fast()
        facts = self.facts
        facts["samples"] += 1
        facts["gpu_name"] = readings.get("gpu_name") or self.machine.card.name
        if readings.get("vram_total") is not None:
            facts["vram_total_gb"] = readings["vram_total"]
        if readings.get("disk_free") is not None:     # the working folder is gone once the job has ended
            facts["disk_free_gb"] = readings["disk_free"]
        used, temp = readings.get("vram_used"), readings.get("gpu_temp")
        if used is not None:
            facts["vram_peak_gb"] = max(facts["vram_peak_gb"], used)
            if facts["vram_start_gb"] is None:
                facts["vram_start_gb"] = used
        if temp is not None:
            facts["temp_peak"] = max(facts["temp_peak"] or 0, temp)
        throttle = int(readings.get("throttle") or 0)
        if throttle & THERMAL:
            facts["thermal_s"] += step
        if throttle & HARDWARE:
            facts["hardware_throttle_s"] += step
        facts["cpu_sum"] += readings.get("cpu") or 0.0
        if readings.get("ram_total") is not None:
            free = readings["ram_total"] - readings["ram_used"]
            low = facts["ram_free_min_gb"]
            facts["ram_free_min_gb"] = round(free if low is None else min(low, free), 2)

        if now >= self._next_heavy:
            self._next_heavy = now + HEAVY_EVERY_S
            programs = self.machine.programs()
            if programs:
                facts["shared_peak_gb"] = max(facts["shared_peak_gb"], programs["own_shared_gb"])
                if used is not None:
                    outside = round(max(0.0, used - programs["own_gb"]), 2)
                    if outside >= facts["outside_peak_gb"]:
                        facts["outside_peak_gb"] = outside
                        facts["others"] = programs["others"]

        if done != self._last_done:
            self._last_done, self._last_move = done, now
        swapping = self._swapping()
        if not swapping:
            self._last_move = now
        stalled = now - self._last_move
        facts["longest_stall_s"] = round(max(facts["longest_stall_s"], stalled), 1)

        t = round(now - self._began, 1)
        fps = self._rate(t, done)
        self.live = {"t": t, "done": done, "fps": fps, "stalled_s": round(stalled, 1), "gpu": readings.get("gpu"),
                     "vram_gb": used, "temp": temp, "watts": readings.get("gpu_watts"), "cpu": readings.get("cpu")}
        self.timeline.add([t, done, fps, readings.get("gpu"), used, readings.get("gpu_watts"), temp,
                           readings.get("clock_mhz"), readings.get("cpu"), readings.get("ram_used")])

    def _swapping(self):
        return any(step["id"] == "swap" and step["state"] == "running" for step in self.job.stages.info() or ())

    def _rate(self, t, done, window=15.0):
        """Frames a second over the last `window` seconds of swapping, None before that can be told. Time before
        the first frame (loading, scanning) is left out, or a young swap would look slow."""
        start = self.job.start_done
        older = None
        for row in reversed(self.timeline.rows):
            if row[1] <= start:
                break
            older = row
            if t - row[0] >= window:
                break
        if older is None or t <= older[0] or done <= start:
            return None
        return round(max(0, done - older[1]) / (t - older[0]), 2)

    def recent_rate(self):
        with self._lock:
            return self.live.get("fps")

    def snapshot(self):
        """(facts, timeline, live readings) as they stand."""
        with self._lock:
            facts = dict(self.facts)
            facts["cpu_avg"] = round(facts.pop("cpu_sum") / max(1, facts["samples"]), 1)
            return facts, self.timeline.dump(), dict(self.live)
