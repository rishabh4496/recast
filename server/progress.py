"""The moving panel that a first install and an update show. Only Python's own library:
on a new computer this runs before any package is there."""
import json
import threading
import time
from pathlib import Path

from . import screen
from .console import Console
from .plain import Translator

FAST, STEADY = 0.25, 1      # seconds between two pictures: Pinokio keeps all that a terminal shows in a file
KEPT_NEWS = 12
NOTES = {"PyTorch": "about 3 GB, this can take a while"}


class Panel:
    """Shows the steps of server/setup.py. The caller falls back to plain lines when `live` is False."""

    def __init__(self, root, title):
        self.title, self.console = title, Console()
        self.live = self.console.live
        self.theme = self._theme(Path(root))
        self.names, self.steps, self.news, self.tail = [], {}, [], []
        self.words, self.line, self.ok, self.tick = Translator(), "", None, 0
        self.began, self.closing, self.painter = time.monotonic(), threading.Event(), None

    @staticmethod
    def _theme(root):
        """The theme chosen in the terminal of the app itself."""
        try:
            chosen = json.loads((root / "data" / "terminal.json").read_text(encoding="utf-8")).get("theme")
        except (OSError, ValueError, AttributeError):
            chosen = None
        return chosen if chosen in screen.themes() else screen.themes()[0]

    # ── called by the setup ──────────────────────────────────────────────────
    def begin(self, steps):
        self.names = list(steps)
        self.steps = {name: {"name": name, "state": "waiting", "seconds": None, "note": ""} for name in steps}
        self.console.start()
        self.painter = threading.Thread(target=self._loop, name="setup-panel", daemon=True)
        self.painter.start()

    def start(self, step):
        self.steps[step].update(state="running", since=time.monotonic(), note=NOTES.get(step, ""))
        self.words, self.line = Translator(), ""

    def running(self, step, line):
        """A line from the command that runs now. Those of the engine are put into simple words."""
        if step == "Models and engine":
            found = self.words.line(line)
            line = found[1] if found else ""
        self.line = line.strip() or self.line

    def output(self, step, line):
        (self.news if step == "New commits" else self.tail).append(line)

    def finish(self, step, state, seconds, note=""):
        state, note = ("skipped", note or "nothing changed") if state == "unchanged" else (state, note)
        self.steps[step].update(state=state, seconds=seconds, note=note)
        self.line = ""

    def end(self, ok, seconds):
        """Leaves the last picture on the screen, then what the failed command said last."""
        for step in self.steps.values():
            if step["state"] == "running" and not ok:
                step.update(state="failed", seconds=time.monotonic() - step["since"])
        self.ok, self.line = ok, ""
        self.closing.set()
        if self.painter:
            self.painter.join(2)
        self.console.stop(self._picture())
        for line in self.tail:
            print("  " + line.replace("Error:", "error:").strip(), flush=True)

    # ── the picture ──────────────────────────────────────────────────────────
    def _picture(self):
        now, rows = time.monotonic(), []
        for name in self.names:
            step = dict(self.steps[name])
            if step["state"] == "running":
                step["seconds"] = now - step["since"]
            rows.append(step)
        width, height = self.console.size()
        return screen.steps({"title": self.title, "steps": rows, "line": self.line, "news": self.news[:KEPT_NEWS],
                             "elapsed": now - self.began, "ok": self.ok},
                            width, height, self.theme, self.console.colors, self.tick)

    def _loop(self):
        while not self.closing.is_set():
            try:
                self.console.show(self._picture())
            except Exception as exc:    # a fault in the picture must not stop the setup
                self.console.log(f"panel: {type(exc).__name__}: {exc}")
            self.tick += 1
            self.closing.wait(FAST if time.monotonic() - self.began < 60 else STEADY)
