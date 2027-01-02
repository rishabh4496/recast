"""Video jobs on disk, so that they can go on after a stop, a crash or a restart.

A job folder holds everything the job needs: `inputs/` with the files, `job.json`
with what the list of jobs shows, and `faces.pkl` with the faces and the paint,
which is opened only when the job goes on. The finished parts of the videos lie
in `parts/`, see app/roop/parts.py. `job.json` is written last, so a folder
without a good one is an unfinished copy and gets removed.
"""
import json
import os
import pickle
import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path, PureWindowsPath

from .media import IMAGES, VIDEOS, Target
from .options import SwapOptions

JOB_FILE, FACES_FILE = "job.json", "faces.pkl"
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
DAMAGED_DAYS = 14
TARGET = ("id", "name", "kind", "width", "height", "frames", "fps", "has_audio", "hdr")


class _Pickler(pickle.Pickler):
    def reducer_override(self, value):
        # insightface answers None to every unknown name, which confuses pickle.
        if isinstance(value, dict) and type(value) is not dict:
            return type(value), (dict(value),)
        return NotImplemented


def _write(path, save, mode="wb"):
    """A file that is either complete or not there."""
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    new = Path(temp_name)
    try:
        with os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8") as file:
            save(file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)


def _target_values(item):
    return {name: item.get(name, False) if name == "hdr" else item[name] for name in TARGET}


def prepare(job, folder):
    """Make the job independent of the uploads and of this run of the server."""
    inputs = folder / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    items = []
    used_names = set()
    for target, start, end, paints in job.items:
        original_name = target.path.name
        name = original_name
        if name.casefold() in used_names:
            name = f"{target.id}-{original_name}"
            suffix = 2
            while name.casefold() in used_names:
                name = f"{target.id}-{suffix}-{original_name}"
                suffix += 1
        used_names.add(name.casefold())
        path = inputs / name
        try:
            os.link(target.path, path)      # takes no space
        except OSError:
            if path.exists():
                path.unlink()
            shutil.copyfile(target.path, path)
        items.append((Target(path=path, **{name: getattr(target, name) for name in TARGET}), start, end, paints))
    faces = job.face_sets, job.target_faces, [paints for *_, paints in items]
    _write(folder / FACES_FILE, lambda file: _Pickler(file, pickle.HIGHEST_PROTOCOL).dump(faces))
    info = {"id": job.id, "created": job.created, "batch": job.batch, "kind": job.kind, "message": "Did not start yet",
            "options": job.options.model_dump(mode="json"),
            "published": [],
            "items": [{"file": target.path.name, "start": start, "end": end, **{name: getattr(target, name) for name in TARGET}}
                      for target, start, end, _ in items]}
    _write(folder / JOB_FILE, lambda file: json.dump(info, file), "w")
    job.items, job.folder = items, folder


def mark(folder, message, **changes):
    """What the job says if the server finds it at its next start."""
    path = folder / JOB_FILE
    try:
        if path.is_file():
            info = json.loads(path.read_text("utf-8"))
            _write(path, lambda file: json.dump({**info, "message": message, **changes}, file), "w")
    except (OSError, ValueError):
        traceback.print_exc()


def record_published(folder, rows):
    """Durably record intended names before publishing output files.

    On restart, only rows whose output file exists are considered complete. This
    ordering closes the crash window between publishing a file and recording it.
    """
    path = folder / JOB_FILE
    info = json.loads(path.read_text("utf-8"))
    if not isinstance(info, dict):
        raise ValueError("Saved job metadata is not an object")
    _write(path, lambda file: json.dump({**info, "published": rows}, file), "w")


def load(job):
    """The faces and the paint of a job from an earlier run of the server."""
    with (job.folder / FACES_FILE).open("rb") as file:
        saved = pickle.load(file)
    if not isinstance(saved, (tuple, list)) or len(saved) != 3:
        raise ValueError("Saved face assignments do not match this job's files")
    face_sets, target_faces, paints = saved
    if not isinstance(paints, (tuple, list)) or len(paints) != len(job.items):
        raise ValueError("Saved face assignments do not match this job's files")
    items = []
    for item, paint in zip(job.items, paints):
        if not isinstance(item, (tuple, list)) or len(item) != 4:
            raise ValueError("Saved face assignments do not match this job's files")
        target, start, end, _ = item
        items.append((target, start, end, paint))
    job.face_sets, job.target_faces, job.items = face_sets, target_faces, items


def result_of(target, folder):
    """The finished media file, or None. Ignore splice reports and temporary files."""
    extensions = VIDEOS if target.kind == "video" else IMAGES if target.kind == "image" else ()
    prefix = (target.path.stem + ".").casefold()
    try:
        paths = tuple(Path(folder).iterdir())
    except OSError:
        return None
    for path in paths:
        if not path.name.casefold().startswith(prefix):
            continue
        if path.suffix.lower() not in extensions or not path.is_file():
            continue
        try:
            if path.stat().st_size:
                return path
        except OSError:
            continue
    return None


def reopen_unverified(target, made, folder):
    """Make a rejected video safe to assemble again from its retained checkpoints."""
    state_path = Path(folder) / "parts" / target.path.stem / "state.json"
    try:
        state = json.loads(state_path.read_text("utf-8"))
        if (not isinstance(state, dict) or not isinstance(state.get("frames"), int) or
                not isinstance(state.get("parts"), list)):
            raise ValueError("Checkpoint state is incomplete")
        if state.get("version") != 2:
            root = state_path.parent.resolve()
            for part in state["parts"]:
                if not isinstance(part, dict):
                    raise ValueError("Checkpoint part is incomplete")
                filename = part.get("file")
                if filename is None:
                    continue
                if not isinstance(filename, str) or not filename:
                    raise ValueError("Checkpoint part filename is invalid")
                checkpoint = (state_path.parent / filename).resolve()
                if checkpoint.parent != root or not checkpoint.is_file():
                    raise ValueError("Checkpoint media is missing")
        state["done"] = False
        _write(state_path, lambda file: json.dump(state, file), "w")
    except (OSError, ValueError, TypeError):
        # If the checkpoint index itself is damaged, retry from the source rather
        # than trusting an output that failed verification.
        shutil.rmtree(state_path.parent, ignore_errors=True)
    if made is not None:
        made = Path(made)
        made.unlink(missing_ok=True)
        Path(str(made) + ".splice.json").unlink(missing_ok=True)


def _parts(target, folder):
    try:
        state = json.loads((folder / "parts" / target.path.stem / "state.json").read_text("utf-8"))
        if type(state["frames"]) is int and state["frames"] >= 0:
            return state
        return {"frames": 0}
    except (OSError, ValueError, KeyError, TypeError):
        return {"frames": 0}


def repair_missing_parts(job, folder):
    """Rewind legacy checkpoints to the last complete part before a missing file."""
    changed = False
    for target, *_ in job.items:
        if target.kind != "video":
            continue
        state_path = Path(folder) / "parts" / target.path.stem / "state.json"
        try:
            state = json.loads(state_path.read_text("utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if (not isinstance(state, dict) or state.get("version") == 2
                or not isinstance(state.get("parts"), list)):
            continue
        root = state_path.parent.resolve()
        kept = []
        for part in state["parts"]:
            if not isinstance(part, dict) or type(part.get("frames")) is not int or part["frames"] < 0:
                break
            filename = part.get("file")
            if filename is None:
                kept.append(part)  # an all-dropped part has no media file
                continue
            if not isinstance(filename, str) or not filename:
                break
            checkpoint = (state_path.parent / filename).resolve()
            try:
                valid = (checkpoint.parent == root and checkpoint.is_file() and checkpoint.stat().st_size > 0)
            except OSError:
                valid = False
            if not valid:
                break
            kept.append(part)
        if len(kept) != len(state["parts"]):
            frames = sum(part["frames"] for part in kept)
            repaired = {**state, "parts": kept, "frames": frames, "done": False}
            _write(state_path, lambda file: json.dump(repaired, file), "w")
            changed = True
    return changed


def is_done(target, folder):
    return _parts(target, folder).get("done", False)


def frame_counts(job, folder):
    """How many input frames are checkpointed, and how many kept video frames can be previewed."""
    kept, preview = 0, 0
    for target, start, end, _ in job.items:
        if target.kind == "image":
            kept += bool(result_of(target, folder))
            continue
        state = _parts(target, folder)
        count = min(state["frames"], end - start)
        kept += count
        try:
            plan = json.loads((folder / "parts" / target.path.stem / "plan.json").read_text("utf-8"))
            if not isinstance(plan, dict):
                plan = {}
        except (OSError, ValueError, TypeError):
            plan = {}
        if state.get("version") == 2 or plan.get("version") == 2:
            # v2's top-level frame count is a contiguous prefix across copy and
            # encoded segments. Every frame in that prefix is previewable.
            preview += count
        else:
            retained = sum(max(0, part.get("frames", 0) - len(part.get("dropped", ())))
                           for part in (state.get("parts") or []) if isinstance(part, dict))
            preview += min(count, retained)
    return kept, preview


def kept_frames(job, folder):
    """How many input frames of the job are safely on disk."""
    return frame_counts(job, folder)[0]


def _restore(folder):
    from .jobs import Job
    info = json.loads((folder / JOB_FILE).read_text("utf-8"))
    job_id = info["id"]
    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id) or job_id != folder.name:
        raise ValueError("Saved job id is not valid")
    items = []
    for item in info["items"]:
        name = item["file"]
        inputs = folder / "inputs"
        if (not isinstance(name, str) or not name or name in (".", "..") or "\x00" in name or
                Path(name).name != name or PureWindowsPath(name).name != name):
            raise ValueError("Saved job input filename is not safe")
        start, end = item["start"], item["end"]
        if type(start) is not int or type(end) is not int or not (0 <= start < end):
            raise ValueError("Saved job frame range is not valid")
        path = inputs / name
        if path.resolve().parent != inputs.resolve():
            raise ValueError("Saved job input is outside its folder")
        if not path.is_file():
            raise FileNotFoundError(path)
        items.append((Target(path=path, **_target_values(item)), start, end, []))
    if not (folder / FACES_FILE).is_file():
        raise FileNotFoundError(folder / FACES_FILE)
    partial_result = info.get("partial_result")
    if (not isinstance(partial_result, str) or not partial_result or partial_result in (".", "..") or
            "\x00" in partial_result or Path(partial_result).name != partial_result or
            PureWindowsPath(partial_result).name != partial_result):
        partial_result = None
    job = Job(items, SwapOptions.model_validate(info["options"]), [], [], info["batch"], info.get("kind", "swap"), id=info["id"], state="cancelled",
              message=info["message"], created=info["created"], folder=folder,
              partial_result=partial_result)
    item_by_id = {target.id: (target, start, end) for target, start, end, _ in items}
    published = info.get("published", [])
    if isinstance(published, list):
        latest = {}
        for row in published:
            if not isinstance(row, dict):
                continue
            name, target_id = row.get("name"), row.get("target_id")
            if (not isinstance(name, str) or not name or name in (".", "..") or "\x00" in name or
                    Path(name).name != name or PureWindowsPath(name).name != name or
                    not isinstance(target_id, str) or target_id not in item_by_id):
                continue
            latest[target_id] = row
        for target_id, row in latest.items():
            name = row["name"]
            target, start, end = item_by_id[target_id]
            job.made.append((name, target_id, start, end))
            if isinstance(row.get("finalize"), dict) and "verified" in row["finalize"]:
                job.published_reports[target_id] = row["finalize"]
        job.results = [name for name, *_ in job.made]
    job.kept, job.preview_frames = frame_counts(job, folder)
    job.done = job.kept
    return job


def restore_all(work_dir):
    """The unfinished jobs of the last run, oldest first. Everything else in `work_dir` goes."""
    jobs = []
    for folder in work_dir.iterdir():
        if folder.name.startswith(".damaged-"):
            # Kept for a while so that its parts can be got back by hand, then cleared.
            try:
                if time.time() - folder.stat().st_mtime > DAMAGED_DAYS * 86400:
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass
            continue
        try:
            jobs.append(_restore(folder))
        except PermissionError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            if folder.is_dir() and (folder / "parts").is_dir():
                try:
                    kept = work_dir / f".damaged-{folder.name}"
                    os.replace(folder, kept)
                    os.utime(kept)      # the days count from now
                except OSError:
                    pass
            elif folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
            else:
                folder.unlink(missing_ok=True)
    return sorted(jobs, key=lambda job: job.created)
