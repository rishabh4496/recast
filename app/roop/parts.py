"""A video that is written in finished parts, so that a stopped swap can go on.

Each part is a small video of its own in `parts/<name of the input>/`, next to
the result. `state.json` lists the parts that are safely on disk and what the
next frames need to know. Going on starts a little before the first missing
frame: those frames are swapped once more, but not written, until the tracker
and the average of `steady` are where they had been.
"""
import json
import os
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LENGTH = 300        # frames in a part
WARM_UP = 32        # frames that are swapped again when going on


def _folder(output_dir, stem):
    return Path(output_dir) / "parts" / stem


def _state(folder):
    try:
        state = json.loads((folder / "state.json").read_text("utf-8"))
        return state if isinstance(state["frames"], int) and isinstance(state["parts"], list) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def fingerprint(picture):
    return zlib.crc32(picture.tobytes())


def kept_frames(output_dir, stem):
    """How many frames of this input are safely done."""
    state = _state(_folder(output_dir, stem))
    return state["frames"] if state else 0


class Parts:
    """The parts of one video. `open_part(path)` makes a writer with
    `write_frame` and `close`, which returns 0 when the file is good."""

    def __init__(self, output_dir, stem, open_part=None):
        self.folder, self.open_part = _folder(output_dir, stem), open_part
        self.state = _state(self.folder) or {"frames": 0, "parts": [], "done": False}
        self.writer, self.number = None, len(self.state["parts"])
        self.count, self.dropped_now = 0, []
        self.closer = ThreadPoolExecutor(1, thread_name_prefix="part")   # the next part need not wait
        self.closing, self.broken = [], False

    @property
    def frames(self):
        return self.state["frames"]

    @property
    def done(self):
        return self.state["done"]

    def dropped(self):
        """Numbers of the frames that were left out, from 0."""
        before, numbers = 0, []
        for part in self.state["parts"]:
            numbers += [before + number for number in part["dropped"]]
            before += part["frames"]
        return numbers

    def failed(self):
        """Frames that the graphics card failed on."""
        return self.state["parts"][-1]["failed"] if self.state["parts"] else 0

    def last(self):
        """The latest part, with what the next frames need to know: check and people."""
        return self.state["parts"][-1] if self.state["parts"] else None

    # ── writing ──────────────────────────────────────────────────────────────
    def add(self, source, frame, people, failed=0):
        """The next frame, None if it is left out. `source` is the picture it was made from,
        `people` who was followed there: [(identity, face set, whether it is the first person)],
        `failed` how many frames of the video the graphics card has failed on so far."""
        if frame is None:
            self.dropped_now.append(self.count)
        else:
            if self.writer is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                self.writer = self.open_part(str(self.folder / f"{self.number}.mp4"))
            self.writer.write_frame(frame)
        self.count += 1
        self.ending = source, people, failed
        if self.count >= LENGTH:
            self.cut()

    def cut(self):
        """Finish the part that is being written, however short it is."""
        writer, self.writer = self.writer, None
        if not self.count:
            if writer:
                writer.close()
            return
        source, people, failed = self.ending
        part = {"file": f"{self.number}.mp4" if writer else None, "frames": self.count, "dropped": self.dropped_now, "failed": failed}
        self.number += 1
        self.count, self.dropped_now = 0, []

        def finish():
            code = writer.close() if writer else 0
            if self.broken:
                return      # there would be a hole before this one
            self.broken = True
            if code:
                raise RuntimeError(f"ffmpeg could not write a part of the video (exit code {code})")
            known = [{"identity": identity.tolist(), "choice": choice, "first": first} for identity, choice, first in people if identity is not None]
            for part_before in self.state["parts"][-1:]:     # only the end matters, and the file stays small
                part_before.pop("check"), part_before.pop("people")
            self.state["parts"].append({**part, "check": fingerprint(source), "people": known})
            self.state["frames"] += part["frames"]
            self._save()
            self.broken = False
        for earlier in [one for one in self.closing if one.done()]:
            earlier.result()    # a full disk must not go unnoticed until the end
            self.closing.remove(earlier)
        self.closing.append(self.closer.submit(finish))

    def close(self):
        """Wait until everything is on disk."""
        try:
            self.cut()
            for one in self.closing:
                one.result()
        finally:
            self.closing = []
            self.closer.shutdown()

    def _save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        new, path = self.folder / "state.new", self.folder / "state.json"
        new.write_text(json.dumps(self.state), "utf-8")
        for attempt in range(20):
            try:
                return os.replace(new, path)
            except PermissionError:     # Windows, while somebody is reading it
                if attempt == 19:
                    raise
                time.sleep(0.05)

    # ── the end ──────────────────────────────────────────────────────────────
    def join(self, run_ffmpeg, target, fps):
        """All parts as one video, without encoding them again. False if there is nothing to join."""
        # with the exact lengths: files round them, and hundreds of parts would put the sound out of step
        names = [f"file '{part['file']}'\nduration {(part['frames'] - len(part['dropped'])) / fps:.6f}\n"
                 for part in self.state["parts"] if part["file"]]
        if not names:
            return False
        listing = self.folder / "parts.txt"
        listing.write_text("".join(names), "utf-8")
        if not run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(target)]):
            raise RuntimeError(f"ffmpeg could not join the parts of {os.path.basename(target)}")
        return True

    def finish(self):
        """The result is complete: only the numbers stay."""
        self.state["done"] = True
        self._save()
        for path in self.folder.iterdir():
            if path.name != "state.json":
                path.unlink(missing_ok=True)
