"""Projects: files, faces and Studio state, saved together."""
import errno
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from fastapi import HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import media

ID = re.compile(r"^[0-9a-f]{32}$")
MAX_STATE = 30 * 1024 * 1024
MAX_ARRAY_BYTES = 1024 * 1024 * 1024
MAX_PIXELS = 100_000_000       # of one picture of a face
MAX_ARRAY_COUNT = 100_000
lock = threading.RLock()
saving = threading.Lock()       # one save at a time, so that the later one wins
REFERENCES = ("$array", "$bytes", "$picture")   # a value that is kept in the file of arrays
_DROP = object()


class ProjectBody(BaseModel):
    name: str | None = None
    state: dict


class ProjectName(BaseModel):
    name: str


class SessionBody(BaseModel):
    state: dict


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise HTTPException(422, "Give this project a name up to 120 characters long")
    return value.strip()


def _valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def _safe_state(value):
    if not isinstance(value, dict):
        raise HTTPException(422, "Project state must be an object")
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise HTTPException(422, "Project state must contain plain JSON values") from error
    if len(data) > MAX_STATE:
        raise HTTPException(413, "This project state is too large to save")
    return value


def _plain_file(value):
    return (isinstance(value, str) and bool(value) and value not in (".", "..") and
            Path(value).name == value and "/" not in value and "\\" not in value and "\x00" not in value)


def _inside(folder, name):
    if not _plain_file(name):
        return None
    root = Path(folder).resolve()
    path = (root / name).resolve()
    return path if path != root and path.is_relative_to(root) else None


class _Arrays:
    def __init__(self):
        self.values = {}

    def pack(self, value):
        if value is None or isinstance(value, (str, bool, int)):
            return value
        if isinstance(value, np.generic):
            return self.pack(value.item())
        if isinstance(value, float):
            return value if math.isfinite(value) else _DROP
        if isinstance(value, np.ndarray):
            if value.dtype.hasobject:
                return _DROP
            key = f"a{len(self.values)}"
            if value.dtype == np.uint8 and value.ndim == 3 and value.shape[2] == 3 and value.size > 65536:
                # The picture of a face: as PNG it stays exactly the same and takes much less space.
                ok, data = cv2.imencode(".png", value, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                if ok:
                    self.values[key] = data.ravel()
                    return {"$picture": key}
            self.values[key] = value
            return {"$array": key}
        if isinstance(value, (bytes, bytearray, memoryview)):
            key = f"a{len(self.values)}"
            self.values[key] = np.frombuffer(bytes(value), dtype=np.uint8).copy()
            return {"$bytes": key}
        if isinstance(value, (list, tuple)):
            values = [packed for item in value if (packed := self.pack(item)) is not _DROP]
            return {"$tuple": values} if isinstance(value, tuple) else values
        if type(value).__name__ == "Face" and type(value).__module__ == "insightface.app.common":
            packed = self.pack(dict(value))
            return {"$type": "face", "attrs": packed} if packed is not _DROP else _DROP
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if isinstance(key, str) and (packed := self.pack(item)) is not _DROP:
                    result[key] = packed
            return result
        attrs = _attributes(value)
        if attrs is not None:
            kind = "face" if type(value).__name__ == "Face" and type(value).__module__ == "insightface.app.common" else "object"
            packed = self.pack(attrs)
            return {"$type": kind, "attrs": packed} if packed is not _DROP else _DROP
        return _DROP


def _attributes(value):
    if isinstance(value, dict):
        return dict(value)
    try:
        result = dict(vars(value))
    except (TypeError, AttributeError):
        result = {}
    for cls in type(value).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for key in slots:
            if key not in ("__dict__", "__weakref__") and key not in result:
                try:
                    result[key] = getattr(value, key)
                except (AttributeError, TypeError):
                    pass
    return result if result else None


def _picture(data):
    """A picture packed as PNG. Its size is read from the first bytes, before anything is unpacked."""
    head = data[:24].tobytes()
    if head[:8] != b"\x89PNG\r\n\x1a\n" or int.from_bytes(head[16:20], "big") * int.from_bytes(head[20:24], "big") > MAX_PIXELS:
        raise ValueError("A picture of a face is damaged")
    picture = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if picture is None:
        raise ValueError("A picture of a face is damaged")
    return picture


def _unpack(value, arrays):
    if isinstance(value, list):
        return [_unpack(item, arrays) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1 and next(iter(value)) in REFERENCES:
        key = next(iter(value.values()))
        if key not in arrays:
            raise ValueError("A face array is missing")
        if "$picture" in value:
            return _picture(arrays[key])
        result = arrays[key].copy()
        return result.tobytes() if "$bytes" in value else result
    if set(value) == {"$tuple"}:
        return tuple(_unpack(item, arrays) for item in value["$tuple"])
    if value.get("$type") in ("face", "object") and isinstance(value.get("attrs"), dict):
        attrs = _unpack(value["attrs"], arrays)
        if value["$type"] == "face":
            from insightface.app.common import Face
            return Face(attrs)
        return SimpleNamespace(**attrs)
    return {key: _unpack(item, arrays) for key, item in value.items()}


def _pack_refs(value, keys):
    if isinstance(value, list):
        return all(_pack_refs(item, keys) for item in value)
    if not isinstance(value, dict):
        return True
    if len(value) == 1 and next(iter(value)) in REFERENCES:
        key = next(iter(value.values()))
        return isinstance(key, str) and key in keys
    if set(value) == {"$tuple"}:
        return isinstance(value["$tuple"], list) and _pack_refs(value["$tuple"], keys)
    if "$type" in value:
        return value.get("$type") in ("face", "object") and isinstance(value.get("attrs"), dict) and _pack_refs(value["attrs"], keys)
    return all(_pack_refs(item, keys) for item in value.values())


def _read(folder, allow_dot=False, verify_arrays=True):
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir() or (folder.name.startswith(".") and not allow_dot):
        return None
    try:
        root = folder.resolve()
        for item in root.rglob("*"):
            if item.is_symlink() and not item.resolve().is_relative_to(root):
                return None
        manifest_path = _inside(root, "project.json")
        if manifest_path is None or not manifest_path.is_file() or manifest_path.stat().st_size > MAX_STATE:
            return None
        info = json.loads(manifest_path.read_text("utf-8"))
        if (not isinstance(info, dict) or info.get("version") != 1 or not _valid_id(info.get("id")) or
                not isinstance(info.get("name"), str) or not info["name"].strip() or len(info["name"]) > 120 or
                not isinstance(info.get("created"), (int, float)) or not math.isfinite(info["created"]) or
                not isinstance(info.get("updated"), (int, float)) or not math.isfinite(info["updated"])):
            return None
        if not isinstance(info.get("sources"), list) or not isinstance(info.get("targets"), list):
            return None
        try:
            if not isinstance(info.get("state"), dict) or len(json.dumps(info["state"], ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_STATE:
                return None
        except (TypeError, ValueError, UnicodeError):
            return None
        if not _plain_file(info.get("arrays")) or not _plain_file(info.get("thumb")):
            return None
        if _inside(root, info["thumb"]) is None or not _inside(root, info["thumb"]).is_file():
            return None
        arrays_path = _inside(root, info["arrays"])
        if arrays_path is None or not arrays_path.is_file():
            return None
        files_folder = (root / "files").resolve()
        # A zip keeps no empty folders, so a project without pictures comes out of a backup without this one.
        if not files_folder.is_relative_to(root) or (info.get("targets") and not files_folder.is_dir()):
            return None
        names, total = set(), 0
        with zipfile.ZipFile(arrays_path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARRAY_COUNT:
                return None
            for entry in entries:
                if not _plain_file(entry.filename) or not entry.filename.endswith(".npy") or entry.filename[:-4] in names:
                    return None
                names.add(entry.filename[:-4])
                total += entry.file_size
                if total > MAX_ARRAY_BYTES or entry.file_size > MAX_ARRAY_BYTES:
                    return None
        arrays = names
        if verify_arrays:
            with np.load(arrays_path, allow_pickle=False) as archive:
                loaded = {}
                for key in archive.files:
                    value = archive[key]
                    if value.dtype.hasobject:
                        return None
                    loaded[key] = value
                arrays = loaded
        source_ids, target_ids = set(), set()
        file_names = set()
        for source in info["sources"]:
            if (not isinstance(source, dict) or not _valid_id(source.get("id")) or source["id"] in source_ids or
                    not isinstance(source.get("name"), str) or not _plain_file(source.get("thumb")) or
                    not isinstance(source.get("faces"), int) or source["faces"] < 0 or
                    not _pack_refs(source.get("face_set"), arrays) or _inside(root, source["thumb"]) is None or
                    not _inside(root, source["thumb"]).is_file()):
                return None
            if source.get("faceset_id") is not None and not _valid_id(source.get("faceset_id")):
                return None
            if verify_arrays:
                face_set = _unpack(source["face_set"], arrays)
                if (not hasattr(face_set, "faces") or not isinstance(face_set.faces, list) or
                        not hasattr(face_set, "ref_images") or not isinstance(face_set.ref_images, list) or
                        len(face_set.faces) != source["faces"] or len(face_set.ref_images) != source["faces"]):
                    return None
            else:
                packed_set = source["face_set"]
                packed_attrs = packed_set.get("attrs") if isinstance(packed_set, dict) and packed_set.get("$type") == "object" else packed_set
                if not isinstance(packed_attrs, dict) or not isinstance(packed_attrs.get("faces"), list) or not isinstance(packed_attrs.get("ref_images"), list):
                    return None
                if len(packed_attrs["faces"]) != source["faces"] or len(packed_attrs["ref_images"]) != source["faces"]:
                    return None
            source_ids.add(source["id"])
        for target in info["targets"]:
            if (not isinstance(target, dict) or not _valid_id(target.get("id")) or target["id"] in target_ids or
                    not isinstance(target.get("name"), str) or not _plain_file(target.get("file")) or
                    target["file"] in file_names or not isinstance(target.get("attrs"), dict) or
                    not isinstance(target.get("faces"), dict) or not isinstance(target.get("people"), dict) or
                    not _pack_refs(target["attrs"], arrays) or not _pack_refs(target["faces"], arrays) or
                    not _pack_refs(target["people"], arrays)):
                return None
            file_path = _inside(files_folder, target["file"])
            if file_path is None or not file_path.is_file():
                return None
            attrs = target["attrs"]
            if (attrs.get("id") != target["id"] or attrs.get("name") != target["name"] or
                    attrs.get("kind") not in ("image", "video") or not isinstance(attrs.get("frames"), int) or attrs["frames"] < 1 or
                    not isinstance(attrs.get("fps"), (int, float)) or not math.isfinite(attrs["fps"])):
                return None
            if any(not _valid_id(key) for key in target["faces"]) or any(not _valid_id(key) for key in target["people"]):
                return None
            target_ids.add(target["id"])
            file_names.add(target["file"])
        return info
    except (OSError, ValueError, TypeError, KeyError, OverflowError, zipfile.BadZipFile, json.JSONDecodeError):
        return None


def check(folder) -> dict | None:
    """Return a complete project manifest, or None for a damaged folder."""
    return _read(folder)


def rename(folder, new_id, new_name):
    """Atomically change only the id and name in a complete project manifest."""
    if not _valid_id(new_id):
        raise ValueError("Project id must be 32 lowercase hex characters")
    if not isinstance(new_name, str) or not new_name.strip() or len(new_name.strip()) > 120:
        raise ValueError("Project name must be 1 to 120 characters")
    folder = Path(folder)
    with lock:
        info = check(folder)
        if info is None:
            raise ValueError("This project is damaged")
        info["id"], info["name"] = new_id, new_name.strip()
        temp = folder / f".project-{uuid.uuid4().hex}.tmp"
        try:
            temp.write_text(json.dumps(info, ensure_ascii=False, allow_nan=False, separators=(",", ":")), "utf-8")
            os.replace(temp, folder / "project.json")
        finally:
            temp.unlink(missing_ok=True)
        return info


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), "utf-8")


def _link_or_copy(source, destination):
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        size = source.stat().st_size
        if shutil.disk_usage(destination.parent).free < size:
            raise HTTPException(507, f"There is not enough free space to save {source.name}")
        try:
            shutil.copyfile(source, destination)
        except OSError as error:
            raise HTTPException(507, f"There is not enough free space to copy {source.name}") from error


def _make_project(folder, project_id, name, state, sources, targets, created):
    state = _safe_state(state)
    folder.mkdir(parents=True)
    files_folder = folder / "files"
    files_folder.mkdir()
    arrays = _Arrays()
    source_rows = []
    for source in sources:
        thumb_name = f"source-{source.id}.jpg"
        (folder / thumb_name).write_bytes(source.thumb)
        face_set = arrays.pack(source.face_set)
        if face_set is _DROP:
            raise HTTPException(422, f"The face data for {source.name} cannot be saved")
        source_rows.append({"id": source.id, "name": source.name, "faceset_id": source.faceset_id,
                            "thumb": thumb_name, "faces": len(source.face_set.faces), "face_set": face_set})
    target_rows = []
    for target in targets:
        suffix = target.path.suffix.lower()
        if not suffix or any(char in suffix for char in "/\\\x00"):
            raise HTTPException(422, f"The file name for {target.name} cannot be saved")
        file_name = f"{target.id}{suffix}"
        _link_or_copy(target.path, files_folder / file_name)
        attrs = arrays.pack({field.name: getattr(target, field.name) for field in _target_fields() if field.name != "path"})
        faces = arrays.pack(target.faces)
        people = arrays.pack(target.people)
        if attrs is _DROP or faces is _DROP or people is _DROP:
            raise HTTPException(422, f"The face data for {target.name} cannot be saved")
        target_rows.append({"id": target.id, "name": target.name, "file": file_name,
                            "attrs": attrs, "faces": faces, "people": people})
    cover = None
    wanted = state.get("targetId")
    for target in targets:
        if target.id == wanted or (cover is None and wanted not in {item.id for item in targets}):
            try:
                cover = media.jpeg(target.frame(0), 256)
            except Exception:
                pass
            if cover is not None:
                break
    if cover is None and sources:
        cover = sources[0].thumb
    if cover is None and targets:
        try:
            cover = media.jpeg(targets[0].frame(0), 256)
        except Exception:
            pass
    if cover is not None:
        (folder / "thumb.jpg").write_bytes(cover)
    else:
        # Projects with no media still have a valid, empty cover image.
        ok, image = cv2.imencode(".jpg", np.zeros((1, 1, 3), dtype=np.uint8))
        if not ok:
            raise HTTPException(500, "A project thumbnail could not be made")
        (folder / "thumb.jpg").write_bytes(image.tobytes())
    with (folder / "faces.npz").open("wb") as output:
        np.savez(output, **arrays.values)
    now = time.time()
    info = {"version": 1, "id": project_id, "name": name, "created": created or now, "updated": now,
            "sources": source_rows, "targets": target_rows, "state": state, "arrays": "faces.npz", "thumb": "thumb.jpg"}
    _write_json(folder / "project.json", info)


def _save(ctx, temp, project_id, name, state, created):
    """Writes the project to a folder of its own and reads it back, before it takes the place of the old one."""
    try:
        with ctx.keep, ctx.table_lock:
            _make_project(temp, project_id, name, state, list(ctx.sources.values()), list(ctx.targets.values()), created)
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise HTTPException(507, "The project could not be written. Is there enough free space on the disk?") from error
        if isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise HTTPException(403, "The project folder is read-only or access was denied.") from error
        raise HTTPException(500, "The project could not be written.") from error
    info = _read(temp, allow_dot=True)
    if info is None:
        raise HTTPException(500, "The project could not be saved. The one from before is still there.")
    return info


def _move_away(folder, name):
    """Windows does not move a folder while somebody reads a file in it, a backup for example."""
    for wait in (0.1, 0.2, 0.4, 0.8, 1.5, None):
        try:
            return os.replace(folder, name)
        except PermissionError as error:
            if wait is None:
                raise HTTPException(409, "This project is being read right now, by a backup for example. Try again in a moment.") from error
            time.sleep(wait)


def _replace_folder(temp, destination, new=False):
    destination.parent.mkdir(parents=True, exist_ok=True)
    old = destination.parent / f".old-{destination.name}-{uuid.uuid4().hex}"
    with lock:
        if destination.exists():
            if new:
                raise HTTPException(409, "A project with this id already exists")
            _move_away(destination, old)
        elif not new:
            raise HTTPException(404, "This project was deleted meanwhile. Save it as a new one.")
        try:
            os.replace(temp, destination)
        except Exception:
            if old.exists() and not destination.exists():
                os.replace(old, destination)
            raise
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)


def _cleanup(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with lock:
        for old in list(folder.glob(".old-*")):
            match = re.fullmatch(r"\.old-([0-9a-f]{32})-[0-9a-f]{32}", old.name)
            if match:
                destination = folder / match.group(1)
                if not destination.exists() and _read(old, allow_dot=True) is not None:
                    try:
                        os.replace(old, destination)
                    except OSError:
                        shutil.rmtree(old, ignore_errors=True)
                else:
                    shutil.rmtree(old, ignore_errors=True)
        for temp in folder.glob(".tmp-*"):
            shutil.rmtree(temp, ignore_errors=True)
        for deleted in folder.glob(".deleted-*"):
            shutil.rmtree(deleted, ignore_errors=True)


def _restore_arrays(folder, info):
    path = _inside(folder, info["arrays"])
    with np.load(path, allow_pickle=False) as archive:
        return {key: archive[key].copy() for key in archive.files}


def _read_source(folder, record, arrays, ctx):
    from .app import Source
    from roop.FaceSet import FaceSet
    source = object.__new__(Source)
    source.id, source.name = record["id"], record["name"]
    unpacked = _unpack(record["face_set"], arrays)
    source.face_set = FaceSet()
    for key, value in vars(unpacked).items():
        setattr(source.face_set, key, value)
    source.thumb = _inside(folder, record["thumb"]).read_bytes()
    key = record.get("faceset_id")
    source.faceset_id = key if key in ctx.facesets.sets else None
    return source


def _target_fields():
    """The Target fields that are saved and restored; private runtime state (init=False) is not."""
    return [field for field in fields(media.Target) if field.init]


def _read_target(folder, record, arrays, path):
    values = _unpack(record["attrs"], arrays)
    values["id"], values["name"], values["path"] = record["id"], record["name"], path
    values["faces"] = _unpack(record["faces"], arrays)
    values["people"] = _unpack(record["people"], arrays)
    allowed = {field.name for field in _target_fields()}
    return media.Target(**{key: value for key, value in values.items() if key in allowed})


def _copy_project_files(folder, info, staging, ctx):
    streams, linked = [], {}
    with lock:
        current = _read(folder)
        if current is None:
            raise HTTPException(400, "This project is damaged and cannot be opened")
        if current != info:
            raise HTTPException(409, "This project changed while it was opening. Try again.")
        for record in info["targets"]:
            source = _inside(Path(folder) / "files", record["file"])
            target_dir = staging / record["id"]
            target_dir.mkdir(parents=True, exist_ok=True)
            destination = target_dir / f"{record['id']}{Path(record['file']).suffix}"
            try:
                os.link(source, destination)
                linked[record["id"]] = destination
            except OSError:
                try:
                    streams.append((record["id"], source.open("rb"), destination))
                except OSError as error:
                    raise HTTPException(400, "A project file could not be read") from error
        arrays = _restore_arrays(folder, info)
        sources = [_read_source(folder, row, arrays, ctx) for row in info["sources"]]
    try:
        for _, stream, destination in streams:
            if shutil.disk_usage(destination.parent).free < os.fstat(stream.fileno()).st_size:
                raise HTTPException(507, f"There is not enough free space to open {destination.name}")
            try:
                with destination.open("wb") as output:
                    shutil.copyfileobj(stream, output, 1024 * 1024)
            except OSError as error:
                raise HTTPException(507, f"There is not enough free space to copy {destination.name}") from error
    finally:
        for _, stream, _ in streams:
            stream.close()
    files = {record["id"]: staging / record["id"] / f"{record['id']}{Path(record['file']).suffix}"
             for record in info["targets"]}
    return files, arrays, sources


def _used(ctx, target):
    try:
        return (getattr(ctx, "target_in_use", lambda _: False)(target) or
                ctx.jobs.uses(target) or ctx.app.state.editor.uses(target))
    except (AttributeError, RuntimeError):
        return False


def _open(ctx, folder, info):
    staging = Path(ctx.data) / "uploads" / f".project-open-{uuid.uuid4().hex}"
    staging.mkdir(parents=True, exist_ok=True)
    moved = []
    try:
        files, arrays, source_rows = _copy_project_files(folder, info, staging, ctx)
        rows = []
        for record in info["targets"]:
            rows.append((record, _read_target(folder, record, arrays, files[record["id"]])))
        upload_root = Path(ctx.data) / "uploads"
        with ctx.keep:
            with lock, ctx.table_lock:
                current = dict(ctx.targets)
                wanted = set(files)
                restored = []
                for record, target in rows:
                    existing = current.get(target.id)
                    if existing is not None and existing.path.is_file():
                        values = {field.name: getattr(target, field.name) for field in _target_fields()
                                  if field.name != "path"}
                        values["path"] = existing.path
                        values["faces"] = dict(target.faces)
                        values["people"] = dict(target.people)
                        target.close()
                        target = media.Target(**values)
                        shutil.rmtree(staging / record["id"], ignore_errors=True)
                    else:
                        final = upload_root / f"project-{target.id}-{uuid.uuid4().hex}"
                        os.replace(staging / record["id"], final)
                        moved.append(final)
                        values = {field.name: getattr(target, field.name) for field in _target_fields()
                                  if field.name != "path"}
                        values["path"] = final / files[target.id].name
                        target.close()
                        target = media.Target(**values)
                    restored.append(target)
                ctx.sources.clear()
                ctx.sources.update((source.id, source) for source in source_rows)
                ctx.targets.clear()
                ctx.targets.update((target.id, target) for target in restored)
                stale_candidates = [target for target_id, target in current.items() if target_id not in wanted]
            # `problems._original_for` locks the queue before the target table.
            # Check use after releasing table_lock, while `keep` still blocks new jobs.
            stale = [target for target in stale_candidates if not _used(ctx, target)]
            for target in stale:
                target.close()
                shutil.rmtree(target.path.parent, ignore_errors=True)
        ctx.restore_cast()  # the saved faces stay, whatever the project brings
        with ctx.table_lock:
            shown = [source.info() for source in ctx.sources.values()]
        return {"sources": shown, "targets": [target.info() for target in restored],
                "state": info["state"], "name": info["name"], "id": info["id"]}
    except Exception:
        for path in moved:
            shutil.rmtree(path, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def add_routes(ctx):
    project_root = Path(ctx.data) / "projects"
    ctx.app.state.project_session = None
    ctx.on_start.append(lambda: _cleanup(project_root))

    @ctx.app.get("/api/projects")
    def list_projects():
        try:
            project_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HTTPException(503, "The projects folder is not available.") from error
        result = []
        for folder in project_root.iterdir():
            info = _read(folder, verify_arrays=False)
            if info is None:
                continue
            try:
                size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
                result.append({"id": info["id"], "name": info["name"], "created": info["created"], "updated": info["updated"],
                               "bytes": size, "files": [target["name"] for target in info["targets"]],
                               "faces": sum(source["faces"] for source in info["sources"]),
                               "thumb": f"/api/projects/{info['id']}/thumb"})
            except OSError:
                continue
        return sorted(result, key=lambda project: project["updated"], reverse=True)

    @ctx.app.get("/api/projects/{project_id}/thumb")
    def project_thumb(project_id: str):
        if not _valid_id(project_id):
            raise HTTPException(404, "This project does not exist")
        info = _read(project_root / project_id, verify_arrays=False)
        if info is None:
            raise HTTPException(404, "This project has no readable thumbnail")
        return FileResponse(_inside(project_root / project_id, info["thumb"]), media_type="image/jpeg")

    @ctx.app.post("/api/projects", status_code=201)
    def create_project(body: ProjectBody):
        project_id, name = uuid.uuid4().hex, _name(body.name or "Untitled project")
        temp = project_root / f".tmp-{project_id}-{uuid.uuid4().hex}"
        try:
            info = _save(ctx, temp, project_id, name, body.state, None)
            _replace_folder(temp, project_root / project_id, new=True)
            return {"id": info["id"], "name": info["name"], "created": info["created"], "updated": info["updated"]}
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    @ctx.app.put("/api/projects/{project_id}")
    def save_project(project_id: str, body: ProjectBody):
        if not _valid_id(project_id):
            raise HTTPException(404, "This project does not exist")
        destination = project_root / project_id
        temp = project_root / f".tmp-{project_id}-{uuid.uuid4().hex}"
        try:
            with saving:
                with lock:
                    old = check(destination)
                if old is None:
                    raise HTTPException(404, "This project does not exist or is damaged")
                name = _name(body.name) if body.name is not None else old["name"]
                info = _save(ctx, temp, project_id, name, body.state, old["created"])
                _replace_folder(temp, destination)
            return {"id": info["id"], "name": info["name"], "created": info["created"], "updated": info["updated"]}
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    @ctx.app.patch("/api/projects/{project_id}")
    def rename_project(project_id: str, body: ProjectName):
        if not _valid_id(project_id):
            raise HTTPException(404, "This project does not exist")
        folder = project_root / project_id
        with saving:
            if not folder.is_dir():
                raise HTTPException(404, "This project does not exist")
            try:
                info = rename(folder, project_id, _name(body.name))
            except ValueError as error:
                if not folder.is_dir():
                    raise HTTPException(404, "This project does not exist") from error
                raise HTTPException(400, str(error)) from error
        return {"id": info["id"], "name": info["name"], "created": info["created"], "updated": info["updated"]}

    @ctx.app.delete("/api/projects/{project_id}", status_code=204)
    def delete_project(project_id: str):
        if not _valid_id(project_id):
            raise HTTPException(404, "This project does not exist")
        with lock:
            folder = project_root / project_id
            if folder.is_symlink() or not folder.is_dir():
                raise HTTPException(404, "This project does not exist")
            deleted = project_root / f".deleted-{project_id}-{uuid.uuid4().hex}"
            _move_away(folder, deleted)
        shutil.rmtree(deleted, ignore_errors=True)

    @ctx.app.post("/api/projects/{project_id}/open")
    def open_project(project_id: str):
        if not _valid_id(project_id):
            raise HTTPException(404, "This project does not exist")
        folder = project_root / project_id
        with lock:
            info = check(folder)
        if info is None or info["id"] != project_id:
            raise HTTPException(400, "This project is damaged and cannot be opened")
        return _open(ctx, folder, info)

    @ctx.app.put("/api/session")
    def put_session(body: SessionBody):
        ctx.app.state.project_session = _safe_state(body.state)
        return {"ok": True}

    @ctx.app.get("/api/session")
    def get_session():
        return {"state": ctx.app.state.project_session}

    @ctx.app.post("/api/projects/new")
    def new_studio():
        with ctx.keep:
            with lock, ctx.table_lock:
                current = list(ctx.targets.values())
                ctx.sources.clear()
                ctx.targets.clear()
            # Check queue/editor use after releasing table_lock; _original_for
            # takes those locks in the opposite order while `keep` blocks new jobs.
            stale = [target for target in current if not _used(ctx, target)]
        for target in stale:
            target.close()
            shutil.rmtree(target.path.parent, ignore_errors=True)
        ctx.restore_cast()
        with ctx.table_lock:
            return {"sources": [source.info() for source in ctx.sources.values()], "targets": []}
