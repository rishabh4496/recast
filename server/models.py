"""The installed model files, their downloads, and safe cleanup."""
import os
import re
import shutil
import sys
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import HTTPException, Request

# The engine adds app/ to the import path for its processor modules.
from . import engine as engine_module
from . import options as options_module
from .options import ENHANCERS, MASKS, MODELS_DIR, SWAPPERS

import roop.blend as blend
import roop.downloads as downloads
import roop.model_files as model_files

TABLES = {"swappers": SWAPPERS, "enhancers": ENHANCERS, "masks": MASKS}
STANDARD = {("swappers", "hyperswap_zero"), ("enhancers", "gpen_zero"), ("masks", "xseg_zero")}
MODEL_BYTES = 1024 ** 2
FAST_STEMS = {"inswapper_128", "hyperswap_zero_256", "xseg", "xseg_2",
              "GPEN-BFR-256", "GPEN-BFR-512", "GPEN-BFR-1024"}
FAST_FILE = re.compile(r"^(.+)\.v(\d+)-([0-9a-f]+)-([0-9a-f]+)\.onnx$")
BUFFALO_FILES = ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx", "1k3d68.onnx")


def _key(kind, model_id):
    table = TABLES.get(kind)
    if table is None or model_id == "none" or model_id not in table:
        raise HTTPException(404, "That model does not exist")
    return kind, model_id


def _relative(file):
    return file.replace("/", os.sep)


def models_free_bytes(path) -> int:
    """Return free space for the nearest existing ancestor of a models path."""
    current = Path(path)
    while True:
        try:
            if current.exists():
                probe = current if current.is_dir() else current.parent
                return shutil.disk_usage(probe).free
        except OSError:
            return 0
        parent = current.parent
        if parent == current:
            return 0
        current = parent


class Models:
    def __init__(self, ctx, models_dir=None):
        self.ctx = ctx
        self._models_dir_override = Path(models_dir) if models_dir is not None else None
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.waiting = deque()
        self.downloads = {}
        self.errors = {}
        self.active_key = None
        self.stop_event = None
        self.thread = None
        self.closed = False
        self.repairing = False
        self.last_publish = 0
        self.snapshot_time = 0
        self.snapshot = None
        self.download_listener = self._download_event
        self.build_listener = self._build_event

    @property
    def models_dir(self):
        if self._models_dir_override is not None:
            return self._models_dir_override
        return Path(options_module.get_models_dir())

    @models_dir.setter
    def models_dir(self, value):
        self._models_dir_override = Path(value)

    def _fast_models_dir(self):
        """Use the app's selected fast cache, including a writable relocated fallback."""
        if self._models_dir_override is not None:
            return self.models_dir / "fast"
        try:
            from roop.fast_models import _fast_models_dir

            return Path(_fast_models_dir(self.models_dir))
        except OSError:
            return self.models_dir / "fast"

    def start(self):
        with self.condition:
            if self.thread is not None:
                return
            self.closed = False
            self.thread = threading.Thread(target=self._work, name="model-downloads", daemon=True)
            downloads.download_listeners.append(self.download_listener)
            blend.build_listeners.append(self.build_listener)
            self.thread.start()

    def close(self):
        with self.condition:
            self.closed = True
            if self.stop_event:
                self.stop_event.set()
            self.condition.notify_all()
        if self.thread:
            self.thread.join(10)
        if not self.thread or not self.thread.is_alive():
            self._unlisten()

    def _unlisten(self):
        with self.lock:
            if self.download_listener in downloads.download_listeners:
                downloads.download_listeners.remove(self.download_listener)
            if self.build_listener in blend.build_listeners:
                blend.build_listeners.remove(self.build_listener)

    def _files(self, key):
        kind, model_id = key
        if key == ("swappers", "hyperswap_zero"):
            return list(blend.PARTS)
        return list(TABLES[kind][model_id][1])

    def _event_files(self, key):
        """The names a download reports, which for the CLIP mask include the weights in the CLIP cache."""
        return [*self._files(key), "CLIP/ViT-B-16.pt"] if key == ("masks", "clip") else self._files(key)

    def _paths(self, key):
        paths = [self.models_dir / _relative(file) for file in self._files(key)]
        if key == ("masks", "clip"):
            paths.append(self._clip_base_path() / "ViT-B-16.pt")
        return paths

    def _clip_base_path(self):
        return Path(options_module.get_clip_cache_dir(self.models_dir))

    def _installed(self, key):
        kind, model_id = key
        if key == ("swappers", "hyperswap_zero"):
            return (self.models_dir / blend.FILE).is_file()
        return all(path.is_file() for path in self._paths(key))

    def _estimate(self, key):
        if self._installed(key):
            return 0
        files = self._files(key)
        if key == ("masks", "clip"):
            files = [*files, "ViT-B-16.pt"]
        missing = [file for file, path in zip(files, self._paths(key)) if not path.is_file()]
        return sum(model_files.SIZES_MB.get(file, TABLES[key[0]][key[1]][2]) for file in missing)

    def _disk(self, force=False, held_locks=()):
        now = time.monotonic()
        if self.snapshot is not None and not force and now - self.snapshot_time < 1:
            return self.snapshot

        entries = {}
        all_files = []
        root = self.models_dir
        if root.is_dir():
            for folder, _, files in os.walk(root):
                for name in files:
                    path = Path(folder, name)
                    try:
                        stat = path.stat()
                        rel = path.relative_to(root).as_posix()
                        entries[rel] = (stat.st_size, stat.st_mtime)
                        all_files.append((rel, stat.st_size, stat.st_mtime, path))
                    except OSError:
                        pass

        def exists(file):
            return _relative(file).replace(os.sep, "/") in entries

        fast_dir = self._fast_models_dir()
        local_fast = root / "fast"
        if fast_dir != local_fast and fast_dir.is_dir():
            try:
                for folder, _, files in os.walk(fast_dir):
                    for filename in files:
                        path = Path(folder, filename)
                        try:
                            stat = path.stat()
                            name = (Path("fast") / path.relative_to(fast_dir)).as_posix()
                            entries[name] = (stat.st_size, stat.st_mtime)
                            all_files.append((name, stat.st_size, stat.st_mtime, path))
                        except OSError:
                            pass
            except OSError:
                pass
        fast = [(name, size, mtime) for name, size, mtime, _ in all_files if name.startswith("fast/")]
        fast_module = sys.modules.get("roop.fast_models")
        fast_version = None
        if fast:
            if fast_module is None:
                from roop import fast_models as fast_module
            fast_version = fast_module._VERSION
        known_parts = set(model_files.URLS)
        known_parts.update(file for table in TABLES.values() for _, files, _ in table.values() for file in files)
        known_parts.add(blend.FILE)
        known_parts.update(blend.PARTS)
        known_normalized = {_relative(file).replace(os.sep, "/") for file in known_parts}
        active = {os.path.normcase(os.path.abspath(path)) for path in downloads.active_downloads()}
        held_locks = set(held_locks)
        blend_building = blend._LOCK.locked() and blend._LOCK not in held_locks
        fast_lock = fast_module._BUILD_LOCK if fast_module else None
        fast_building = bool(fast_lock and fast_lock.locked() and fast_lock not in held_locks)
        leftovers = []
        leftover_paths = []
        buffalo_ok = all(exists(f"buffalo_l/{file}") for file in BUFFALO_FILES)
        zero_exists = exists(blend.FILE)
        for name, size, mtime, actual_path in all_files:
            if name.endswith(".part"):
                target = name[:-5]
                fast_target = target.removeprefix("fast/")
                match = FAST_FILE.fullmatch(fast_target)
                known = target in known_normalized
                known = known or bool(match and match.group(1) in FAST_STEMS)
                building = (target == blend.FILE and blend_building) or (target.startswith("fast/") and fast_building)
                target_path = actual_path.with_name(actual_path.name[:-5])
                if known and not building and os.path.normcase(os.path.abspath(target_path)) not in active:
                    leftovers.append((name, size))
                    leftover_paths.append(actual_path)
            elif name == "buffalo_l.zip" and buffalo_ok:
                leftovers.append((name, size))
                leftover_paths.append(actual_path)
            elif zero_exists and name in ("hyperswap_1b_256.onnx", "hyperswap_1c_256.onnx"):
                leftovers.append((name, size))
                leftover_paths.append(actual_path)
            elif name.startswith("fast/"):
                filename = Path(name).name
                match = FAST_FILE.fullmatch(filename)
                if not match or match.group(1) not in FAST_STEMS:
                    continue
                stem, version, length, changed = match.groups()
                original = entries.get(f"{stem}.onnx")
                if (original is None or int(version) != fast_version or int(length, 16) != original[0]
                        or int(changed, 16) != int(original[1])):
                    leftovers.append((name, size))
                    leftover_paths.append(actual_path)

        self.snapshot = {"entries": entries, "fast": fast, "leftovers": leftovers,
                         "leftover_paths": leftover_paths, "models": sum(size for _, size, _, _ in all_files)}
        self.snapshot_time = now
        return self.snapshot

    def _fast_bytes(self, file, snapshot):
        stem = Path(_relative(file)).stem
        prefix = f"fast/{stem}.v"
        return sum(size for name, size, _ in snapshot["fast"] if name.startswith(prefix))

    def _row_bytes(self, key, snapshot):
        kind, model_id = key
        files = list(TABLES[kind][model_id][1])
        if model_id == "inswapper":
            files.append("inswapper_128_emap.npy")
        total = sum(snapshot["entries"].get(_relative(file).replace(os.sep, "/"), (0, 0))[0] + self._fast_bytes(file, snapshot)
                    for file in files)
        if key == ("masks", "clip"):
            path = self._clip_base_path() / "ViT-B-16.pt"
            try:
                resolved = path.resolve()
                root = self.models_dir.resolve()
                if resolved.is_relative_to(root):
                    total += snapshot["entries"].get(resolved.relative_to(root).as_posix(), (0, 0))[0]
                else:
                    total += path.stat().st_size
            except OSError:
                pass
        return total

    def _face_finder_bytes(self, snapshot):
        total = sum(snapshot["entries"].get(file, (0, 0))[0] for file in ("hrffa.onnx", "scrfd_34g_gnkps.onnx"))
        total += sum(size for name, (size, _) in snapshot["entries"].items() if name.startswith("buffalo_l/"))
        return total

    def _takes_along(self, key):
        own = set(TABLES[key[0]][key[1]][1])
        if key[1] == "inswapper":
            own.add("inswapper_128_emap.npy")
        result = []
        if not own:
            return result
        for kind, table in TABLES.items():
            for model_id, (_, files, _) in table.items():
                other = (kind, model_id)
                if other != key and own.intersection(files):
                    result.append({"kind": kind, "id": model_id})
        return result

    def _job_uses(self, choices):
        jobs = getattr(getattr(self.ctx.app, "state", None), "jobs", None)
        if jobs is None:
            return False
        with jobs.lock:
            for job in jobs.jobs.values():
                if job.state not in ("queued", "running"):
                    continue
                options = job.options
                if any(getattr(options, {"swappers": "swapper", "enhancers": "enhancer", "masks": "mask"}[kind]) == model_id
                       for kind, model_id in choices):
                    return True
        return False

    def _busy(self, key, installed=None):
        if key in STANDARD:
            return "This model is part of Recast's standard setup and is downloaded at startup."
        if installed is False:
            return "This model is not installed."
        affected = [(key[0], key[1])] + [(item["kind"], item["id"]) for item in self._takes_along(key)]
        standard_names = {("masks", "xseg_zero"): "XSeg Zero", ("enhancers", "gpen_zero"): "GPEN Zero"}
        for kind, model_id in affected[1:]:
            if (kind, model_id) in STANDARD:
                return f"{standard_names[(kind, model_id)]} needs these files."
        own_files = set(TABLES[key[0]][key[1]][1])
        if key[1] == "inswapper":
            own_files.add("inswapper_128_emap.npy")
        if any(choice == key or own_files.intersection(self._files(choice)) for choice in self.downloads):
            return "A download is waiting or in progress that uses this model or a choice that shares its files."
        active_paths = {os.path.normcase(os.path.abspath(path)) for path in downloads.active_downloads()}
        own_paths = {os.path.normcase(os.path.abspath(self.models_dir / _relative(file))) for file in own_files}
        if key == ("masks", "clip"):
            own_paths.add(os.path.normcase(os.path.abspath(self._clip_base_path() / "ViT-B-16.pt")))
        if active_paths.intersection(own_paths):
            return "A download is already using one of this model's files."
        if self._job_uses(affected):
            return "A queued or running swap uses this model or a choice that shares its files."
        return None

    def info(self, force=False):
        rows = []
        with self.lock:
            snapshot = self._disk(force)
            for kind, table in TABLES.items():
                for model_id in table:
                    if model_id == "none":
                        continue
                    key = kind, model_id
                    installed = self._installed(key)
                    download = self.downloads.get(key)
                    shown_download = ({field: download[field] for field in ("state", "done", "total", "speed")}
                                      if download else None)
                    rows.append({"kind": kind, "id": model_id, "installed": installed,
                                 "bytes": self._row_bytes(key, snapshot), "download_mb": self._estimate(key),
                                 "standard": key in STANDARD, "takes_along": self._takes_along(key),
                                 "busy": self._busy(key, installed), "download": shown_download,
                                 "error": self.errors.get(key)})
            free = models_free_bytes(self.models_dir)
        return {"models": rows, "face_finder": {"bytes": self._face_finder_bytes(snapshot)},
                "leftovers": {"bytes": sum(size for _, size in snapshot["leftovers"]), "count": len(snapshot["leftovers"])},
                "disk": {"models": snapshot["models"], "free": free}, "models_dir": str(self.models_dir)}

    def _affected_for_file(self, file):
        matched = []
        for kind, table in TABLES.items():
            for model_id in table:
                if model_id != "none" and file in self._event_files((kind, model_id)):
                    matched.append((kind, model_id))
        return matched

    def _progress(self, key, path, received, total):
        status = self.downloads.get(key)
        if status is None:
            estimate = self._estimate(key) * MODEL_BYTES
            status = {"state": "downloading", "done": 0, "total": estimate, "speed": 0,
                      "paths": {}, "sample": time.monotonic(), "sample_bytes": 0, "automatic": True,
                      "stop": threading.Event()}
            self.downloads[key] = status
        status.setdefault("sample", time.monotonic())
        status.setdefault("sample_bytes", status.get("done", 0))
        status.setdefault("paths", {})
        path_state = status["paths"].setdefault(path, {"done": 0, "total": total})
        path_state.update(done=received, total=total or path_state["total"])
        status["done"] = sum(value["done"] for value in status["paths"].values())
        known_total = sum(value["total"] for value in status["paths"].values() if value["total"])
        if known_total:
            status["total"] = max(status["total"], known_total)
        now = time.monotonic()
        elapsed = now - status["sample"]
        if elapsed > 0:
            status["speed"] = max(0, (status["done"] - status["sample_bytes"]) / elapsed)
            status["sample"], status["sample_bytes"] = now, status["done"]

    def _download_event(self, file_path, received, total, state):
        path = os.path.abspath(file_path)
        try:
            resolved = Path(path).resolve()
            clip_base = self._clip_base_path().resolve()
            resolved_clean = Path(str(resolved).removesuffix(".part"))
            if resolved_clean == clip_base / "ViT-B-16.pt":
                relative = "CLIP/ViT-B-16.pt"
            else:
                relative = resolved.relative_to(self.models_dir.resolve()).as_posix()
        except (OSError, ValueError):
            return
        relative = relative.removesuffix(".part")
        with self.lock:
            active = self.active_key
            active_files = set(self._event_files(active)) if active else set()
            keys = [active] if active and relative in active_files else self._affected_for_file(relative)
            for key in keys:
                if state == "running":
                    self._progress(key, relative, received, total)
                elif state == "failed":
                    status = self.downloads.get(key, {})
                    if status.get("automatic"):
                        if not (status.get("stop") and status["stop"].is_set()):
                            self.errors[key] = "The model download failed. Try again."
                        else:
                            self.errors.pop(key, None)
                        self.downloads.pop(key, None)
                elif state == "done":
                    status = self.downloads.get(key)
                    if status:
                        self._progress(key, relative, received, total)
                        if status.get("automatic") and all(path.is_file() for path in self._paths(key)) and key != ("swappers", "hyperswap_zero"):
                            self.downloads.pop(key, None)
                            self.errors.pop(key, None)
            self._publish_locked()
            if state == "running" and any(self.downloads.get(key, {}).get("stop") and self.downloads[key]["stop"].is_set()
                                           for key in keys):
                raise downloads.DownloadStopped("The model download was stopped.")
            if state == "running" and active and relative in active_files and self.stop_event and self.stop_event.is_set():
                raise downloads.DownloadStopped("The model download was stopped.")

    def _build_event(self, file_path, state):
        try:
            relative = Path(file_path).resolve().relative_to(self.models_dir.resolve()).as_posix()
        except (OSError, ValueError):
            return
        key = ("swappers", "hyperswap_zero")
        with self.lock:
            if state == "building":
                status = self.downloads.get(key)
                if status is None:
                    status = {"state": "building", "done": 0, "total": 0, "speed": 0,
                              "paths": {}, "automatic": self.active_key != key, "stop": threading.Event()}
                    self.downloads[key] = status
                status["state"] = "building"
            else:
                self.downloads.pop(key, None)
                self.errors.pop(key, None)
            self._publish_locked()
            status = self.downloads.get(key)
            if state == "building" and status and status.get("stop") and status["stop"].is_set():
                raise downloads.DownloadStopped("The model build was stopped.")
            if state == "building" and self.active_key == key and self.stop_event and self.stop_event.is_set():
                raise downloads.DownloadStopped("The model build was stopped.")

    def _publish_locked(self, force=False):
        now = time.monotonic()
        if force or now - self.last_publish >= 0.25:
            self.last_publish = now
            self.ctx.publish({"type": "models", "models": self.info()})

    def _publish(self):
        with self.lock:
            self._publish_locked(force=True)

    def enqueue(self, key):
        with self.condition:
            if self.repairing:
                raise HTTPException(409, "Wait for the installation check to finish")
            if not self._installed(key) and key not in self.downloads:
                estimate = self._estimate(key) * MODEL_BYTES
                self.downloads[key] = {"state": "waiting", "done": 0, "total": estimate, "speed": 0,
                                       "paths": {}, "automatic": False, "sample": time.monotonic(),
                                       "sample_bytes": 0, "stop": threading.Event()}
                self.errors.pop(key, None)
                self.waiting.append(key)
                self.condition.notify()
            self._publish_locked(force=True)
            return self.info()

    def cancel(self, key):
        with self.condition:
            status = self.downloads.get(key)
            if status and status["state"] == "waiting":
                self.waiting = deque(item for item in self.waiting if item != key)
                self.downloads.pop(key, None)
            elif status and self.active_key == key and self.stop_event:
                self.stop_event.set()
                status["stop"].set()
            elif status and status.get("stop"):
                status["stop"].set()
            self._publish_locked(force=True)
            return self.info()

    def _work(self):
        while True:
            with self.condition:
                while not self.waiting and not self.closed:
                    self.condition.wait()
                if self.closed:
                    self._unlisten()
                    return
                key = self.waiting.popleft()
                if key not in self.downloads:
                    continue
                self.active_key, self.stop_event = key, threading.Event()
                self.downloads[key]["stop"] = self.stop_event
                self.downloads[key]["state"] = "downloading"
                self._publish_locked(force=True)
                stopped = self.stop_event
            try:
                if key == ("swappers", "hyperswap_zero"):
                    blend.make_hyperswap_zero(str(self.models_dir))
                else:
                    model_files.fetch(*self._files(key), folder=str(self.models_dir))
                    if key == ("masks", "clip"):
                        if stopped.is_set():
                            raise downloads.DownloadStopped()
                        model_files.fetch("ViT-B-16.pt", folder=str(self._clip_base_path()))
                if stopped.is_set():
                    raise downloads.DownloadStopped()
            except downloads.DownloadStopped:
                with self.lock:
                    self.downloads.pop(key, None)
                    self.errors.pop(key, None)
            except Exception as exc:
                with self.lock:
                    self.downloads.pop(key, None)
                    lines = str(exc).splitlines()
                    reason = (lines[0].strip() if lines else "").replace(str(self.models_dir), "models")
                    self.errors[key] = f"The download failed: {reason or 'Try again'}".rstrip(".") + "."
            else:
                with self.lock:
                    self.downloads.pop(key, None)
                    self.errors.pop(key, None)
            finally:
                with self.lock:
                    self.active_key, self.stop_event = None, None
                    self.snapshot_time = 0
                    self._publish_locked(force=True)

    def delete(self, key):
        with self.lock:
            installed = self._installed(key)
            reason = self._busy(key, installed)
            if reason:
                raise HTTPException(409, reason)
        if not self.ctx.engine.lock.acquire(timeout=0.15):
            raise HTTPException(409, "Recast is busy swapping. Try again when the current job has finished.")
        try:
            with self.lock:
                installed = self._installed(key)
                reason = self._busy(key, installed)
                if reason:
                    raise HTTPException(409, reason)
                core = getattr(self.ctx.engine, "core", None)
                if core is not None:
                    core.release_resources()
                targets = self._paths(key)
                if key == ("swappers", "hyperswap_zero"):
                    targets = [self.models_dir / blend.FILE]
                if key == ("swappers", "inswapper"):
                    targets.append(self.models_dir / "inswapper_128_emap.npy")
                # the CLIP weights are in the user's cache when the models folder has no copy: they are ours to delete
                allowed_roots = [self.models_dir.resolve(), self._clip_base_path().resolve()]
                clip_env = os.environ.get("RECAST_CLIP_CACHE_DIR", "").strip()
                if clip_env:
                    allowed_roots.append(Path(clip_env).resolve())
                for target in targets:
                    resolved_target = target.resolve()
                    if not any(resolved_target.is_relative_to(root) for root in allowed_roots):
                        continue
                    try:
                        self._remove(target)
                        stem = target.stem
                        fast = self._fast_models_dir()
                        if fast.is_dir():
                            for copy in fast.glob(f"{stem}.v*.onnx"):
                                if FAST_FILE.fullmatch(copy.name):
                                    self._remove(copy)
                    except OSError as exc:
                        self.snapshot_time = 0
                        self._publish()
                        raise HTTPException(
                            409,
                            "Could not delete this model because one of its files is in use or protected. "
                            "Close other programs using it and try again.",
                        ) from exc
                self.snapshot_time = 0
                self._publish()
                return self.info(force=True)
        finally:
            self.ctx.engine.lock.release()

    @staticmethod
    def _remove(path, ignore_errors=False):
        errors = (FileNotFoundError, PermissionError, OSError) if ignore_errors else (FileNotFoundError,)
        try:
            path.unlink()
        except errors:
            pass

    def clean(self):
        if not self.ctx.engine.lock.acquire(timeout=0.15):
            raise HTTPException(409, "Recast is busy swapping. Try again when the current job has finished.")
        locks = []
        held = []
        try:
            fast_module = sys.modules.get("roop.fast_models")
            if fast_module:
                locks.append(fast_module._BUILD_LOCK)
            locks.append(blend._LOCK)
            for lock in locks:
                if lock.acquire(blocking=False):
                    held.append(lock)
            with self.lock:
                snapshot = self._disk(force=True, held_locks=held)
                allowed_roots = (self.models_dir.resolve(), self._fast_models_dir().resolve())
                for target in snapshot.get("leftover_paths", ()):
                    try:
                        resolved_target = target.resolve()
                        if not any(resolved_target.is_relative_to(root) for root in allowed_roots):
                            continue
                    except OSError:
                        continue
                    self._remove(target, ignore_errors=True)
                self.snapshot_time = 0
                self._publish_locked(force=True)
                return self.info(force=True)
        finally:
            for lock in reversed(held):
                lock.release()
            self.ctx.engine.lock.release()


def add_routes(ctx):
    models = Models(ctx)
    ctx.app.state.models = models
    ctx.on_start.append(models.start)
    ctx.on_stop.append(models.close)

    @ctx.app.get("/api/models")
    def get_models(request: Request):
        info = models.info()
        if request.scope.get("recast.phone"):
            return {**info, "models_dir": ""}
        return info

    @ctx.app.post("/api/models/{kind}/{model_id}/download", status_code=202)
    def download_model(kind: str, model_id: str, request: Request):
        if request.scope.get("recast.phone"):
            raise HTTPException(403, "This action is not available to phones")
        return models.enqueue(_key(kind, model_id))

    @ctx.app.delete("/api/models/{kind}/{model_id}/download")
    def stop_download(kind: str, model_id: str, request: Request):
        if request.scope.get("recast.phone"):
            raise HTTPException(403, "This action is not available to phones")
        return models.cancel(_key(kind, model_id))

    @ctx.app.delete("/api/models/{kind}/{model_id}")
    def delete_model(kind: str, model_id: str, request: Request):
        if request.scope.get("recast.phone"):
            raise HTTPException(403, "This action is not available to phones")
        return models.delete(_key(kind, model_id))

    @ctx.app.post("/api/models/clean")
    def clean_models(request: Request):
        if request.scope.get("recast.phone"):
            raise HTTPException(403, "This action is not available to phones")
        return models.clean()
