"""Install and remove the optional faster engine (TensorRT RTX) from the Engine settings.

The work is done by `python -m server.setup --tensorrt` in its own process, so the
server keeps running. The log is data/logs/faster-engine.log.
"""
import subprocess
import sys
import threading
import os
from pathlib import Path

from .setup import TENSORRT_DIR, tensorrt_satisfied

ROOT = Path(__file__).resolve().parent.parent
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


class Faster:
    def __init__(self, root: Path = ROOT, data=None):
        self.root = Path(root)
        self.data = Path(data or os.environ.get("RECAST_DATA") or self.root / "data")
        self.lock = threading.Lock()
        self.process = None

    def busy(self):
        return self.process is not None and self.process.poll() is None

    def installed(self):
        return tensorrt_satisfied(self.root / TENSORRT_DIR)

    def install(self):
        self._start("--tensorrt")

    def remove(self):
        self._start("--remove-tensorrt")

    def _start(self, flag):
        with self.lock:
            if self.busy():
                raise RuntimeError("The faster engine is being changed already. Wait for it to finish.")
            log = self.data / "logs/faster-engine.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "w", encoding="utf-8") as out:
                self.process = subprocess.Popen([sys.executable, "-m", "server.setup", flag], cwd=self.root,
                                                env={**os.environ, "RECAST_DATA": str(self.data.resolve())},
                                                stdout=out, stderr=subprocess.STDOUT, **NO_WINDOW)
