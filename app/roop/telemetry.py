"""Timing of the frame pipeline, cheap enough to leave on.

Every thread adds to its own counters, so recording takes no lock, builds nothing and never makes one worker wait
for another. Whoever wants the numbers reads them with `snapshot()`, about once a second, see server/monitor.py.

A time never includes waiting for a turn on the graphics card: that wait is counted on its own, as `wait_gpu`, or a
model would look slow whenever another one has the card."""
import threading
from time import perf_counter_ns as now

# Log scale with four steps per doubling, from 1 µs up to about 16 s: a percentile is then within 25 % of the truth.
BUCKETS = 96

# The keys that are work of a model or of the processor on one face or frame. Everything else is pipeline plumbing.
MODELS = ("scan", "analysis", "swapper", "mask", "enhancer", "composite")


def bucket(ns):
    us = ns >> 10
    if us < 4:
        return us
    shift = us.bit_length() - 3
    index = (shift + 1) * 4 + ((us >> shift) & 3)
    return index if index < BUCKETS else BUCKETS - 1


def bucket_ms(index):
    """The middle of a bucket, in milliseconds."""
    if index < 4:
        low, high = index, index + 1
    else:
        shift, part = index // 4 - 1, index % 4
        low, high = (4 + part) << shift, (5 + part) << shift
    return (low + high) * 512 / 1e6


def percentile(histogram, share):
    """The time in ms that `share` of the calls stayed under, or None without calls."""
    total = sum(histogram)
    if not total:
        return None
    wanted, seen = share * total, 0
    for index, count in enumerate(histogram):
        seen += count
        if count and seen >= wanted:
            return bucket_ms(index)
    return None


def _add_cell(into, key, cell):
    have = into.get(key)
    if have is None:
        into[key] = [cell[0], cell[1], cell[2], cell[3][:]]
        return
    have[0] += cell[0]
    have[1] += cell[1]
    if cell[2] > have[2]:
        have[2] = cell[2]
    have[3] = [a + b for a, b in zip(have[3], cell[3])]


class _Slots:
    __slots__ = ("cells", "current", "waited", "thread")

    def __init__(self):
        self.cells = {}         # key -> [calls, total ns, longest ns, histogram]
        self.current = None     # the model this thread runs now
        self.waited = 0         # ns this thread has waited for the graphics card
        self.thread = threading.current_thread()


class _Turn:
    __slots__ = ("meter", "turn")

    def __init__(self, meter, turn):
        self.meter, self.turn = meter, turn

    def __enter__(self):
        started = now()
        value = self.turn.__enter__()
        waited = now() - started
        slots = self.meter._slots()
        slots.waited += waited
        self.meter._add(slots, "wait_gpu", waited)
        return value

    def __exit__(self, *error):
        return self.turn.__exit__(*error)


class Meter:
    def __init__(self):
        self._lock = threading.Lock()   # guards the list of threads, never taken to record a time
        self.reset()

    def reset(self):
        """Starts again from nothing. Threads notice on their next record and take new counters."""
        with self._lock:
            self._local = threading.local()
            self._threads, self._retired = [], {}

    def _slots(self):
        local = self._local
        try:
            return local.slots
        except AttributeError:
            slots = local.slots = _Slots()
            with self._lock:
                if local is self._local:        # not reset in between
                    self._threads.append(slots)
            return slots

    @staticmethod
    def _add(slots, key, ns):
        cell = slots.cells.get(key)
        if cell is None:
            cell = slots.cells[key] = [0, 0, 0, [0] * BUCKETS]
        cell[0] += 1
        cell[1] += ns
        if ns > cell[2]:
            cell[2] = ns
        cell[3][bucket(ns)] += 1

    def add(self, key, ns):
        self._add(self._slots(), key, ns)

    def start(self, key):
        """Marks `key` as running on this thread. Give the answer to `finish`."""
        slots = self._slots()
        slots.current = key
        return slots.waited, now()

    def finish(self, key, waited, started):
        """Records the time since `start`, without the waits for the card, and returns it in ns."""
        slots = self._slots()
        elapsed = now() - started - (slots.waited - waited)
        if elapsed < 0:
            elapsed = 0
        self._add(slots, key, elapsed)
        slots.current = None
        return elapsed

    def turn(self, turn):
        """`with meter.turn(lock):` takes the lock and counts the wait for it."""
        return _Turn(self, turn)

    def snapshot(self):
        """(cells of all threads added up, a model that runs right now or None)."""
        with self._lock:
            threads, alive = self._threads, []
            for slots in threads:
                if slots.thread.is_alive():
                    alive.append(slots)
                else:       # a pool that is gone: keep its numbers, not the thread
                    for key, cell in list(slots.cells.items()):
                        _add_cell(self._retired, key, cell)
            self._threads = alive
            total = {key: [c[0], c[1], c[2], c[3][:]] for key, c in self._retired.items()}
        running = None
        for slots in alive:
            # list() of a dict is one step for the interpreter, so a thread adding a key meanwhile is harmless
            for key, cell in list(slots.cells.items()):
                _add_cell(total, key, cell)
            running = running or slots.current
        return total, running


def describe(cells):
    """`snapshot()` cells as plain numbers: key -> calls, total, average, median, 95th percentile and longest, in ms."""
    out = {}
    for key, (calls, total, longest, histogram) in cells.items():
        out[key] = {"calls": calls, "ms": round(total / 1e6, 2), "avg_ms": round(total / calls / 1e6, 3) if calls else None,
                    "p50_ms": percentile(histogram, 0.5), "p95_ms": percentile(histogram, 0.95),
                    "max_ms": round(longest / 1e6, 2)}
    return out
