"""A video that is written in finished parts, so that a stopped swap can go on.

Each part is a small video of its own in `parts/<name of the input>/`, next to
the result. `state.json` lists the parts that are safely on disk and what the
next frames need to know. Going on starts a little before the first missing
frame: those frames are swapped once more, but not written, until the tracker
and the average of `steady` are where they had been.

Many cameras do not take pictures at an even pace. The parts are written as if
they did, with the real times in `state.json`, and `join` puts those back.
"""
import json
import os
import shutil
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

LENGTH = 300        # frames in a part
WARM_UP = 32        # frames that are swapped again when going on
UNIT = 1e-4         # of the times in the notes, in seconds
EVEN = 0.002        # seconds that a frame may be off in a part with an even pace, files round their times
DRIFT = 0.02        # and how far off a part may begin
TICKS = 90000       # per second, in files with an uneven pace


def _folder(output_dir, stem):
    return Path(output_dir) / "parts" / stem


def _sync_file(path):
    """Flush a completed checkpoint file to stable storage before indexing it."""
    try:
        with Path(path).open("r+b") as file:
            os.fsync(file.fileno())
    except (FileNotFoundError, PermissionError):
        pass    # a safeguard against a power cut, not a reason to stop: a scanner may be holding it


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


def _choose(values, first=0):
    """An ffmpeg expression that gives `values[n]` for the number n in variable 0."""
    if len(values) == 1:
        return str(values[0])
    half = len(values) // 2     # a tree, because ffmpeg cannot read hundreds of terms in a row
    return f"if(lt(ld(0),{first + half}),{_choose(values[:half], first)},{_choose(values[half:], first + half)})"


class Parts:
    """The parts of one video. `open_part(path)` makes a writer with
    `write_frame` and `close`, which returns 0 when the file is good."""

    def __init__(self, output_dir, stem, open_part=None):
        self.folder, self.open_part = _folder(output_dir, stem), open_part
        self.state = _state(self.folder) or {"frames": 0, "parts": [], "done": False}
        self.writer, self.number = None, len(self.state["parts"])
        self.count, self.dropped_now, self.times_now = 0, [], []
        self.closer = ThreadPoolExecutor(1, thread_name_prefix="part")   # the next part need not wait
        self.closing, self.broken = [], False

    @property
    def frames(self):
        return self.state["frames"]

    @property
    def done(self):
        return bool(self.state.get("done", False))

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
    def add(self, source, frame, people, failed=0, time=None):
        """The next frame, None if it is left out. `source` is the picture it was made from,
        `people` who was followed there: [(identity, face set, whether it is the first person)],
        `failed` how many frames of the video the graphics card has failed on so far,
        `time` when it is shown in the input, in seconds, None if the pace is even."""
        if frame is None:
            self.dropped_now.append(self.count)
        else:
            if self.writer is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                self.writer = self.open_part(str(self.folder / f"{self.number}.mp4"))
            self.writer.write_frame(frame)
        self.count += 1
        self.times_now.append(time)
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
        part = {"file": f"{self.number}.mp4" if writer else None, "frames": self.count, "dropped": self.dropped_now, "failed": failed, **self._pace()}
        self.number += 1
        self.count, self.dropped_now, self.times_now = 0, [], []

        def finish():
            try:
                code = writer.close() if writer else 0
            except Exception:
                self.broken = True
                raise
            if self.broken:
                return      # there would be a hole before this one
            self.broken = True
            if code:
                raise RuntimeError(f"ffmpeg could not write a part of the video (exit code {code})")
            if writer is not None:
                _sync_file(self.folder / part["file"])
            known = [{"identity": identity.tolist(), "choice": choice, "first": first} for identity, choice, first in people if identity is not None]
            for part_before in self.state["parts"][-1:]:     # only the end matters, and the file stays small
                part_before.pop("check"), part_before.pop("people")
            self.state["parts"].append({**part, "check": fingerprint(source), "people": known})
            self.state["frames"] += part["frames"]
            self._save()
            self.broken = False
        try:
            for earlier in [one for one in self.closing if one.done()]:
                earlier.result()    # a full disk must not go unnoticed until the end
                self.closing.remove(earlier)
            self.closing.append(self.closer.submit(finish))
        except BaseException:
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
            raise

    def _pace(self):
        """What to note about the times of the frames of this part."""
        if None in self.times_now:
            return {}
        times = np.float64(self.times_now)
        pace = {"start": round(times[0], 6), "last": round(times[-1], 6)}
        if np.abs(times - np.linspace(times[0], times[-1], len(times))).max() > EVEN:
            pace["steps"] = np.maximum(np.diff(np.rint((times - times[0]) / UNIT).astype(int)), 1).tolist()
        return pace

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
        with new.open("w", encoding="utf-8") as file:
            file.write(json.dumps(self.state))
            file.flush()
            os.fsync(file.fileno())
        for attempt in range(20):
            try:
                return os.replace(new, path)
            except PermissionError:     # Windows, while somebody is reading it
                if attempt == 19:
                    raise
                time.sleep(0.05)

    # ── the end ──────────────────────────────────────────────────────────────
    def _edges(self, fps, frame_start, last_duration=None):
        """When each frame is shown in the input, and the end of the last one, in seconds.
        Also whether the pace is uneven."""
        fps = float(fps or 0.0)
        if not np.isfinite(fps) or fps <= 0:
            fps = 25.0
        nominal = 1 / fps
        try:
            last_duration = float(last_duration)
            if not np.isfinite(last_duration) or last_duration <= 0:
                last_duration = None
        except (TypeError, ValueError):
            last_duration = None
        even, times, before, uneven = np.arange(self.frames + 1) / fps, [], 0, False
        for part in self.state["parts"]:
            if "start" not in part:
                edges = even + frame_start / fps
                if self.frames and last_duration is not None and abs(last_duration - nominal) > EVEN:
                    edges[-1] = edges[-2] + last_duration
                    return edges, True
                return edges, False
            if "steps" in part:
                times.append(part["start"] + np.cumsum([0, *part["steps"]]) * UNIT)
            else:
                times.append(np.linspace(part["start"], part["last"], part["frames"]))
            ideal = even[before:before + part["frames"]]
            uneven |= bool(np.abs(times[-1] - times[-1][0] - ideal + ideal[0]).max() > EVEN
                           or abs(times[-1][0] - times[0][0] - ideal[0]) > DRIFT)
            before += part["frames"]
        final_step = last_duration or nominal
        uneven |= bool(last_duration is not None and abs(final_step - nominal) > EVEN)
        if not uneven:
            return even + times[0][0], False
        room = np.arange(self.frames) * UNIT        # a frame cannot be shown for no time at all
        times = np.maximum.accumulate(np.concatenate(times) - room) + room
        return np.append(times, times[-1] + final_step), True

    def join(self, run_ffmpeg, target, fps, frame_start=0, last_duration=None):
        """All parts as one video, without encoding them again. Returns the seconds of the input
        that it shows, [(from, to)], without the frames that were left out."""
        if not self.frames or not self.state["parts"]:     # a joined video notes its frames without parts
            return []
        edges, uneven = self._edges(fps, frame_start, last_duration)
        kept = np.ones(self.frames, bool)
        kept[self.dropped()] = False
        lengths, pieces, before = np.diff(edges), [], 0
        for part in self.state["parts"]:
            here = slice(before, before + part["frames"])
            before += part["frames"]
            if part["file"]:
                pieces.append((part["file"], lengths[here][kept[here]]))
        if not pieces:
            return []
        root = self.folder.resolve()
        for file, _ in pieces:
            listed = (self.folder / file).resolve()
            if listed != root and root not in listed.parents:
                raise RuntimeError("a joined part is outside its job folder")
        if uneven:
            pieces = [(self._retime(run_ffmpeg, file, shown, fps), shown) for file, shown in pieces]
        # with the exact lengths: files round them, and hundreds of parts would put the sound out of step
        names = []
        for file, shown in pieces:
            listed = (self.folder / file).resolve()
            if listed != root and root not in listed.parents:
                raise RuntimeError("a joined part is outside its job folder")
            escaped = str(listed).replace("'", "'\\''")
            names.append(f"file '{escaped}'\nduration {shown.sum():.6f}\n")
        listing = self.folder / "parts.txt"
        listing.write_text("".join(names), "utf-8")
        if not run_ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "concat,nut,mov,matroska",
                           "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(target)], copy=True):
            raise RuntimeError(f"ffmpeg could not join the parts of {os.path.basename(target)}")
        # where a run of kept frames begins and where it ends
        turns = np.flatnonzero(np.diff(np.concatenate([[False], kept, [False]])))
        return [(float(edges[first]), float(edges[end])) for first, end in turns.reshape(-1, 2)]

    def _retime(self, run_ffmpeg, file, lengths, fps):
        """A copy of a part in which each frame is shown for its own time."""
        copy = f"timed-{file}"
        shown = np.rint(np.cumsum([0, *lengths[:-1]]) * TICKS).astype(int).tolist()
        durations = np.rint(np.asarray(lengths, dtype=np.float64) * TICKS).astype(int).tolist()
        # Frames are stored in another order than shown, so the time to decode the first ones is before 0.
        when = "'st(0,round({0}*TB*%s));if(lt(ld(0),0),ld(0)*%s,%s)/%s/TB'" % (fps, TICKS / fps, _choose(shown), TICKS)
        duration = f"'st(0,round(PTS*TB*{fps}));{_choose(durations)}'"
        if not run_ffmpeg(["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,nut",
                           "-i", str(self.folder / file), "-c", "copy", "-video_track_timescale", str(TICKS), "-bsf:v",
                           f"setts=pts={when.format('PTS')}:dts={when.format('DTS')}:duration={duration}:time_base=1/{TICKS}:prescale=1",
                           str(self.folder / copy)], copy=True):
            raise RuntimeError(f"ffmpeg could not set the times in {file}")
        return copy

    def finish(self, cleanup=True):
        """Mark the result complete and optionally discard checkpoint media."""
        self.state["done"] = True
        self._save()
        if not cleanup:
            return
        for path in self.folder.iterdir():
            if path.name != "state.json":
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
