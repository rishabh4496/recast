"""Read the private shutdown command sent by the Recast desktop parent."""

import os
import threading
from typing import TextIO


def take_stdin() -> TextIO:
    """The parent's pipe on a handle of its own, with nothing left as standard input.

    ffmpeg and the other programs started from here inherit standard input, and on Windows one of them
    can hang for as long as a thread here is waiting to read the same pipe.
    """
    pipe = os.fdopen(os.dup(0), "r", encoding="utf-8", errors="replace")     # a duplicate is not inherited
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    return pipe


def watch_shutdown_pipe(stream: TextIO, requested: threading.Event) -> threading.Thread:
    """Set `requested` when the parent asks to close, or closes its pipe."""
    def read_command():
        try:
            while True:
                line = stream.readline()
                if not line or line.strip() == "shutdown":
                    requested.set()
                    return
        except (OSError, ValueError):
            requested.set()

    worker = threading.Thread(target=read_command, name="desktop-shutdown-pipe", daemon=True)
    worker.start()
    return worker
