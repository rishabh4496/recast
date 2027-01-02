"""One file with everything that is worth keeping, and back again.

A backup is a plain zip, "Recast backup <date>.recast". It holds the face sets (facesets/<id>/),
the presets (presets.json), the settings (settings.json), the projects (projects/<id>/) and a manifest.
Nothing else goes in: no phones, keys, certificates, shared folders or logs.
A file from outside is never trusted: every name, size and JSON is checked before it is used.
"""
import asyncio
import contextlib
import errno
import json
import os
import re
import shutil
import stat
import threading
import time
import traceback
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from . import VERSION, projects
from .engine import MAX_FACESET_IMAGES, read_image
from .settings import AppSettings, Preset, write_json

FORMAT, FORMAT_VERSION = "recast-backup", 1
PARTS = ("facesets", "presets", "settings", "projects")
KEEP_FOR = 3600                  # seconds a made backup or a checked file stays here
MAX_ENTRIES = 200_000
MAX_ENTRY = 64 << 30             # one file in the backup
MAX_TOTAL = 1 << 40              # all files together
MAX_JSON = 16 << 20              # settings, presets, set.json and manifest
MAX_PICTURE = 100 << 20
MARGIN = 256 << 20              # free space kept back on the disk
MAX_RATIO = 100                  # a file that shrinks more than this (and is over 1 MB) is refused
CHUNK = 1 << 20
HEX = re.compile(r"[0-9a-f]{32}")
PICTURE = re.compile(r"[0-9a-f]{32}\.png")
SEGMENT = re.compile(r"[^\x00-\x1f\\/:*?\"<>|]{1,200}")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PRESET = TypeAdapter(Preset)


class BackupError(Exception):
    """A problem to show the person in plain words."""


class Stopped(Exception):
    """The person pressed stop."""


class Changed(Exception):
    """A project was saved or deleted while it was being packed."""


class Broken(Exception):
    """One item of the file is damaged. The other items can still be used."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class Making(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parts: list[Literal["facesets", "presets", "settings", "projects"]] = Field(min_length=1, max_length=4)


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parts: list[Literal["facesets", "presets", "settings", "projects"]] = Field(min_length=1, max_length=4)
    existing: Literal["keep", "replace", "both"] = "keep"   # what to do with things that are already here
    only: list[Annotated[str, Field(max_length=40)]] | None = Field(default=None, max_length=5000)  # ids; None: all


def free_space(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _size_text(count):
    if count >= 1 << 30:
        return f"{count / (1 << 30):.1f} GB"
    if count >= 1 << 20:
        return f"{count / (1 << 20):.0f} MB"
    return f"{count / (1 << 10):.0f} KB"


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _time(value):
    return value if _number(value) else 0


def _dump(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")


def _copy_name(name, limit):
    suffix = " (backup)"
    return name[: limit - len(suffix)] + suffix


def _lock(owner):
    return getattr(owner, "lock", None) or contextlib.nullcontext()


def _load(path: Path):
    """JSON of a file in the backup, or Broken."""
    try:
        if path.stat().st_size > MAX_JSON:
            raise Broken(f"{path.name} is too big")
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise Broken(f"{path.name} cannot be read") from exc


# ── names and layout: what a file may contain ───────────────────────────────

def _segment_ok(part: str) -> bool:
    return (SEGMENT.fullmatch(part) is not None and part not in (".", "..") and not part.startswith(".")
            and not part.endswith((".", " ")) and part.split(".")[0].lower() not in RESERVED)


def _layout(name: str) -> str:
    """What an entry of the file is: manifest, presets, settings, faceset, project or folder. Anything else is refused."""
    folder = name.endswith("/")
    parts = name[:-1].split("/") if folder else name.split("/")
    if not all(_segment_ok(part) for part in parts):
        raise BackupError(f"The file has a name that is not allowed: {name[:80]!r}")
    head = parts[0]
    if folder:
        if head in ("facesets", "projects") and (len(parts) == 1 or HEX.fullmatch(parts[1])):
            return "folder"
    elif len(parts) == 1 and head in ("manifest.json", "presets.json", "settings.json"):
        return head
    elif head == "facesets" and len(parts) == 3 and HEX.fullmatch(parts[1]) and (parts[2] == "set.json" or PICTURE.fullmatch(parts[2])):
        return "faceset"
    elif head == "projects" and len(parts) >= 3 and HEX.fullmatch(parts[1]):
        return "project"
    raise BackupError(f"The file has something Recast does not expect: {name[:80]!r}")


def _scan(archive) -> list:
    """Checks every entry before anything is written. Returns the file entries."""
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise BackupError("The file holds too many files.")
    seen, total, files = set(), 0, []
    for info in infos:
        name = info.filename
        if info.flag_bits & 0x1:
            raise BackupError("The file has a password. Recast cannot read it.")
        kind_bits = stat.S_IFMT(info.external_attr >> 16)   # 0 when the zip has no unix mode, as from Windows
        if kind_bits not in (0, stat.S_IFREG) and not (kind_bits == stat.S_IFDIR and name.endswith("/")):
            raise BackupError(f"The file has a link or a special file, which is not allowed: {name[:80]!r}")
        kind = _layout(name)
        if name.casefold() in seen:
            raise BackupError(f"A name is in the file twice: {name[:80]!r}")
        seen.add(name.casefold())
        if kind == "folder":
            continue
        if info.file_size > MAX_ENTRY:
            raise BackupError(f"A file in the backup is too big: {name[:80]!r}")
        if info.file_size > (1 << 20) and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise BackupError(f"A file in the backup is squeezed too much to be real: {name[:80]!r}")
        total += info.file_size
        if total > MAX_TOTAL:
            raise BackupError("The backup is too big.")
        files.append(info)
    return files


def _manifest(archive) -> dict:
    try:
        info = archive.getinfo("manifest.json")
    except KeyError as exc:
        raise BackupError("This is not a Recast backup: there is no manifest.") from exc
    if info.file_size > MAX_JSON:
        raise BackupError("This is not a Recast backup: the manifest is too big.")
    try:
        data = json.loads(archive.read(info))
    except ValueError as exc:
        raise BackupError("This is not a Recast backup: the manifest is damaged.") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError("This is not a Recast backup.")
    if data.get("version") != FORMAT_VERSION:
        raise BackupError("This backup was made by another version of Recast, and cannot be read here.")
    return data


def _unpack(archive, files, folder: Path):
    """Writes the checked files into `folder`. A file that is not the size it says stops everything."""
    for info in files:
        target = folder / info.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        try:
            with archive.open(info) as source, target.open("xb") as out:
                while chunk := source.read(CHUNK):
                    written += len(chunk)
                    if written > info.file_size:
                        raise BackupError("A file in the backup is not the size it says.")
                    out.write(chunk)
        except FileExistsError as exc:
            raise BackupError("Two files in the backup have the same name.") from exc
        if written != info.file_size:
            raise BackupError("A file in the backup is not the size it says.")


# ── what is inside, read from a folder of checked files ──────────────────────

def _read_set(folder: Path) -> dict:
    data = _load(folder / "set.json")
    if not isinstance(data, dict):
        raise Broken("set.json is not a face set")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise Broken("the name is missing or too long")
    for key in ("created", "updated"):
        if key in data and not _number(data[key]):
            raise Broken(f"{key} is not a time")
    pictures = data.get("pictures", [])
    if (not isinstance(pictures, list) or len(pictures) > MAX_FACESET_IMAGES or len(set(map(str, pictures))) != len(pictures)
            or not all(isinstance(picture, str) and HEX.fullmatch(picture) for picture in pictures)):
        raise Broken("the list of pictures is wrong")
    for picture in pictures:
        path = folder / f"{picture}.png"
        if not path.is_file():
            raise Broken(f"picture {picture[:8]} is missing")
        if path.stat().st_size > MAX_PICTURE:
            raise Broken(f"picture {picture[:8]} is too big")
        raw = path.read_bytes()
        if not raw.startswith(PNG_MAGIC) or read_image(raw) is None:
            raise Broken(f"picture {picture[:8]} is not a readable PNG")
    return data


def _read_presets(path: Path):
    items = _load(path)
    if not isinstance(items, list) or len(items) > 1000:
        raise Broken("presets.json is not a list of presets")
    presets, damaged, ids = [], [], set()
    for item in items:
        name = item.get("name") if isinstance(item, dict) and isinstance(item.get("name"), str) else "a preset"
        try:
            preset = PRESET.validate_python(item)
        except ValidationError:
            damaged.append({"name": name, "why": "its settings are not valid"})
            continue
        if not HEX.fullmatch(preset.id) or preset.id in ids:
            damaged.append({"name": name, "why": "its id is wrong or used twice"})
            continue
        ids.add(preset.id)
        presets.append(preset)
    return presets, damaged


def _read_settings(path: Path, data: Path | None = None) -> dict:
    values_on_disk = _load(path)
    if not isinstance(values_on_disk, dict):
        raise Broken("settings.json is not a settings object")
    values = {key: value for key, value in values_on_disk.items() if key in AppSettings.model_fields}
    try:
        AppSettings.model_validate(values, context={"data": data})
    except ValidationError as exc:
        raise Broken("the settings are not valid") from exc
    return values


def _project_info(folder: Path):
    """What projects.check says about a project folder, or None when it is damaged or cannot be checked."""
    check = getattr(projects, "check", None)
    if check is None:
        return None
    try:
        info = check(folder)
    except Exception:
        return None
    return info if isinstance(info, dict) else None


def _set_state(ctx, key, data):
    with ctx.facesets.lock:
        local = ctx.facesets.sets.get(key)
    if local is None:
        return "new"
    newer, older = _time(data.get("updated")), _time(local.get("updated"))
    if newer != older:
        return "newer" if newer > older else "older"
    # A new star, tag or note does not change the time of a set, so these are compared one by one.
    def about(info):
        return (info.get("name"), list(info.get("pictures") or []), bool(info.get("favourite")),
                sorted(info.get("tags") or []), info.get("note") or "")
    return "same" if about(data) == about(local) else "different"


def _faceset_list(ctx, root: Path):
    items, damaged = [], []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            data = _read_set(folder)
        except Broken as exc:
            damaged.append({"name": folder.name, "why": exc.why})
            continue
        size = sum(path.stat().st_size for path in folder.iterdir() if path.is_file())
        items.append({"id": folder.name, "name": data["name"], "pictures": len(data["pictures"]), "bytes": size,
                      "state": _set_state(ctx, folder.name, data)})
    return {"items": items, "damaged": damaged}


def _preset_list(ctx, root: Path):
    path = root / "presets.json"
    if not path.is_file():
        return {"items": [], "damaged": []}
    try:
        presets, damaged = _read_presets(path)
    except Broken as exc:
        return {"items": [], "damaged": [{"name": "presets.json", "why": exc.why}]}
    with ctx.saved.lock:
        local = {preset.id: preset for preset in ctx.saved.presets}
    items = []
    for preset in presets:
        here = local.get(preset.id)
        state = "new" if here is None else ("same" if here.model_dump() == preset.model_dump() else "different")
        items.append({"id": preset.id, "name": preset.name, "emoji": preset.emoji, "state": state})
    return {"items": items, "damaged": damaged}


def _settings_info(ctx, root: Path):
    path = root / "settings.json"
    if not path.is_file():
        return {"found": False, "state": None, "output_dir": "", "output_here": True, "damaged": []}
    try:
        values = _read_settings(path, ctx.data)
    except Broken as exc:
        return {"found": True, "state": None, "output_dir": "", "output_here": False, "damaged": [{"name": "settings.json", "why": exc.why}]}
    current = ctx.saved.settings.model_dump()
    output = values.get("output_dir", "")
    return {"found": True, "state": "same" if all(current.get(key) == value for key, value in values.items()) else "different",
            "output_dir": output, "output_here": not output or Path(output).is_dir(), "damaged": []}


def _project_state(ctx, key, info):
    local = ctx.data / "projects" / key
    if not local.exists():
        return "new"
    with _lock(projects):
        here = _project_info(local)
    if here is None:
        return "different"
    newer, older = _time(info.get("updated")), _time(here.get("updated"))
    if newer != older:
        return "newer" if newer > older else "older"
    return "same" if info.get("name") == here.get("name") else "different"


def _project_list(ctx, root: Path):
    items, damaged = [], []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        info = _project_info(folder)
        if info is None or info.get("id") != folder.name:
            damaged.append({"name": folder.name, "why": "the project cannot be read"})
            continue
        name = info["name"] if isinstance(info.get("name"), str) else folder.name
        size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
        items.append({"id": folder.name, "name": name, "bytes": size, "state": _project_state(ctx, folder.name, info)})
    return {"items": items, "damaged": damaged}


def inspect(ctx, root: Path, item) -> dict:
    """What a checked folder holds, for the page. Changes nothing."""
    manifest = _load(root / "manifest.json")
    created = manifest.get("created")
    return {
        "id": item.id, "file": item.name, "app": str(manifest.get("app", ""))[:20],
        "created": created if _number(created) else None,
        "parts": {
            "facesets": _faceset_list(ctx, root / "facesets"),
            "presets": _preset_list(ctx, root),
            "settings": _settings_info(ctx, root),
            "projects": _project_list(ctx, root / "projects"),
        },
    }


# ── making a backup ──────────────────────────────────────────────────────────

def _project_files(root: Path):
    """(project id, [(name in the file, path, size)]) for every project folder that Recast can read back."""
    found = []
    if not root.is_dir():
        return found
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not HEX.fullmatch(folder.name):
            continue
        files = []
        for directory, _, names in os.walk(folder):
            for name in names:
                path = Path(directory, name)
                rel = path.relative_to(folder).as_posix()
                if path.is_symlink() or not path.is_file() or not all(_segment_ok(part) for part in rel.split("/")):
                    continue
                files.append((rel, path, path.stat().st_size))
        found.append((folder.name, files))
    return found


def _plan(ctx, parts) -> dict:
    """What a backup would hold. Face sets are listed under their lock, so a set changed meanwhile is seen whole."""
    plan = {"facesets": [], "presets": None, "settings": None, "projects": [], "counts": {}, "sizes": {}}
    facesets = ctx.facesets
    if "facesets" in parts:
        sets, size = [], 0
        base = str(facesets.folder)   # plain strings: this loop runs under the face set lock
        with facesets.lock:
            for key in list(facesets.sets):
                if not HEX.fullmatch(key):
                    continue
                try:
                    raw = Path(base, key, "set.json").read_bytes()
                    data = json.loads(raw)
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                try:   # one listing per set; on Windows the sizes come with it, so no stat per picture
                    sizes = {entry.name: entry.stat().st_size for entry in os.scandir(os.path.join(base, key))}
                except OSError:
                    sizes = {}
                pictures = []
                for picture in data.get("pictures") if isinstance(data.get("pictures"), list) else []:
                    if not (isinstance(picture, str) and HEX.fullmatch(picture)):
                        continue
                    if f"{picture}.png" in sizes:   # a picture removed meanwhile is left out
                        pictures.append((picture, Path(base, key, f"{picture}.png"), sizes[f"{picture}.png"]))
                sets.append((key, data, pictures))
                size += len(raw) + sum(item[2] for item in pictures)
        plan["facesets"], plan["counts"]["facesets"], plan["sizes"]["facesets"] = sets, len(sets), size
    if "presets" in parts:
        with ctx.saved.lock:
            presets = [preset.model_dump() for preset in ctx.saved.presets]
        plan["presets"] = _dump(presets)
        plan["counts"]["presets"], plan["sizes"]["presets"] = len(presets), len(plan["presets"])
    if "settings" in parts:
        plan["settings"] = _dump(ctx.saved.settings.model_dump())
        plan["counts"]["settings"], plan["sizes"]["settings"] = 1, len(plan["settings"])
    if "projects" in parts:
        with _lock(projects):
            found = _project_files(ctx.data / "projects")
        plan["projects"] = found
        plan["counts"]["projects"] = len(found)
        plan["sizes"]["projects"] = sum(size for _, files in found for _, _, size in files)
    plan["total"] = sum(plan["sizes"].values())
    return plan


_SUMMARY = {}   # data folder -> (signature, {part: (count, bytes)}) for face sets and projects


def _facesets_signature(facesets) -> tuple:
    """One stat per face set: its set.json. Pictures never change in place, and a change to a set rewrites set.json."""
    with facesets.lock:
        keys = sorted(facesets.sets)
    found = []
    for key in keys:
        try:
            info = os.stat(facesets.folder / key / "set.json")
            found.append((key, info.st_mtime_ns, info.st_size))
        except OSError:
            found.append((key, None, None))
    return tuple(found)


def _projects_signature(root: Path) -> tuple:
    """The modification time of every folder of the projects. Adding or removing a file changes its folder's time."""
    found = []
    for directory, _, _ in os.walk(root):
        try:
            found.append((directory, os.stat(directory).st_mtime_ns))
        except OSError:
            found.append((directory, None))
    return tuple(found)


def summary(ctx, temp: Path) -> dict:
    """What a backup would hold, for the page. Polled often, so face sets and projects are counted again only when
    their signature changed. Presets and settings are small and read fresh every time. A project file that is
    rewritten in place keeps its old size here until something else in its folder changes; the backup itself is
    always counted fresh."""
    signature = (_facesets_signature(ctx.facesets), _projects_signature(ctx.data / "projects"))
    cached = _SUMMARY.get(str(ctx.data))
    if cached is None or cached[0] != signature:
        plan = _plan(ctx, ("facesets", "projects"))
        cached = (signature, {part: (plan["counts"].get(part, 0), plan["sizes"].get(part, 0))
                              for part in ("facesets", "projects")})
        _SUMMARY[str(ctx.data)] = cached
    now = _plan(ctx, ("presets", "settings"))
    parts = {}
    for part in PARTS:
        if part in cached[1]:
            count, size = cached[1][part]
        else:
            count, size = now["counts"].get(part, 0), now["sizes"].get(part, 0)
        parts[part] = {"count": count, "bytes": size}
    return {"parts": parts, "free": free_space(temp)}


def _store(archive, name, source: Path, step) -> bool:
    """A picture or video, stored without compression. False when the file was removed meanwhile."""
    try:
        reader = source.open("rb")
    except FileNotFoundError:
        return False
    info = zipfile.ZipInfo(name, time.localtime()[:6])
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    with reader, archive.open(info, "w", force_zip64=True) as out:
        while chunk := reader.read(CHUNK):
            out.write(chunk)
            step(len(chunk))
    return True


def _write_bytes(archive, name, payload: bytes, step):
    archive.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)
    step(len(payload))


def write_archive(path: Path, plan: dict, step):
    """Writes the zip to `path`. `step(n)` is told about every n bytes and may raise Stopped."""
    with zipfile.ZipFile(path, "w", allowZip64=True) as archive:
        for key, data, pictures in plan["facesets"]:
            kept = [picture for picture, source, _ in pictures if _store(archive, f"facesets/{key}/{picture}.png", source, step)]
            _write_bytes(archive, f"facesets/{key}/set.json", _dump({**data, "pictures": kept}), step)
        if plan["presets"] is not None:
            _write_bytes(archive, "presets.json", plan["presets"], step)
        if plan["settings"] is not None:
            _write_bytes(archive, "settings.json", plan["settings"], step)
        for key, files in plan["projects"]:
            for rel, source, _ in files:
                if not _store(archive, f"projects/{key}/{rel}", source, step):
                    raise Changed()
        manifest = {"format": FORMAT, "version": FORMAT_VERSION, "app": VERSION, "created": time.time(),
                    "parts": {part: {"count": count} for part, count in plan["counts"].items()}}
        _write_bytes(archive, "manifest.json", _dump(manifest), step)


# ── jobs: a backup being made, or a file being checked ────────────────────────

class Backup:
    """Lives in data/backups-temp until it expires. kind: "make" (a .recast file) or "check" (unpacked files)."""

    def __init__(self, kind, name):
        self.id, self.kind, self.name = uuid.uuid4().hex, kind, name
        self.state = "making" if kind == "make" else "checking"
        self.created, self.done, self.total, self.bytes, self.message = time.time(), 0, 0, 0, ""
        self.path = None
        self.cancel, self.busy = threading.Event(), kind != "make"

    def info(self):
        return {"id": self.id, "kind": self.kind, "state": self.state, "name": self.name, "message": self.message,
                "progress": round(self.done / self.total, 3) if self.total else 0.0, "bytes": self.bytes, "created": self.created}


def _remove(item: Backup):
    if item.path is None:
        return
    if item.kind == "check":
        shutil.rmtree(item.path, ignore_errors=True)
        (item.path.parent / f"{item.id}.recast").unlink(missing_ok=True)
    else:
        item.path.unlink(missing_ok=True)
        item.path.with_suffix(".part").unlink(missing_ok=True)


def _swap(target: Path, new: Path, trash: Path):
    """Puts `new` in place of `target`. An old folder there is removed only after the new one is in place."""
    old = None
    if target.exists():
        old = trash / uuid.uuid4().hex
        target.rename(old)
    try:
        new.rename(target)
    except OSError:
        if old is not None:
            old.rename(target)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


def _decide(existing, present):
    if not present:
        return "add"
    return {"keep": "skip", "replace": "replace", "both": "copy"}[existing]


def _display_name(name):
    clean = re.sub(r"[\x00-\x1f\\/:*?\"<>|]", "_", Path(name.replace("\\", "/")).name).strip()
    return clean[:120] or "backup.recast"


class Desk:
    def __init__(self, ctx):
        self.ctx, self.temp = ctx, ctx.data / "backups-temp"
        self.trash = ctx.data / "backups-recovery"
        self.items, self.lock, self.restoring = {}, threading.Lock(), threading.Lock()

    def start(self):
        """At start the temp folder is emptied: nothing in it is kept across a restart."""
        shutil.rmtree(self.temp, ignore_errors=True)
        self.temp.mkdir(parents=True, exist_ok=True)

    def publish(self, item):
        self.ctx.publish({"type": "backup", "backup": item.info()})

    def find(self, key, kind=None):
        with self.lock:
            item = self.items.get(key)
        if item is None or (kind and item.kind != kind):
            raise HTTPException(404, "This backup does not exist any more")
        return item

    def discard(self, item):
        with self.lock:
            self.items.pop(item.id, None)
        _remove(item)

    def sweep(self):
        now = time.time()
        with self.lock:
            old = [item for item in self.items.values() if item.state != "making" and not item.busy and now - item.created > KEEP_FOR]
            for item in old:
                del self.items[item.id]
        for item in old:
            _remove(item)

    def current(self):
        with self.lock:
            made = [item for item in self.items.values() if item.kind == "make" and item.state in ("making", "ready")]
        return max(made, key=lambda item: item.created).info() if made else None

    # making

    def make(self, parts):
        self.sweep()
        plan = _plan(self.ctx, parts)
        free = free_space(self.temp)
        if free < plan["total"] + MARGIN:
            raise HTTPException(507, f"There is not enough free space for this backup. It needs about "
                                     f"{_size_text(plan['total'] + MARGIN)}, and {_size_text(free)} are free.")
        item = Backup("make", time.strftime("Recast backup %Y-%m-%d.recast", time.localtime()))
        item.total, item.path = plan["total"], self.temp / f"{item.id}.recast"
        with self.lock:
            if any(other.kind == "make" and other.state == "making" for other in self.items.values()):
                raise HTTPException(409, "A backup is being made already. Wait for it, or stop it first.")
            self.items[item.id] = item
        threading.Thread(target=self._make, args=(item, plan), name="backup", daemon=True).start()
        return item.info()

    def _make(self, item: Backup, plan: dict):
        partial = item.path.with_suffix(".part")
        last = [0.0]

        def step(count):
            item.done += count
            if item.cancel.is_set():
                raise Stopped()
            if time.monotonic() - last[0] >= 0.25:
                last[0] = time.monotonic()
                self.publish(item)
        try:
            write_archive(partial, plan, step)
            if item.cancel.is_set():
                raise Stopped()
            os.replace(partial, item.path)
            item.bytes, item.done, item.state = item.path.stat().st_size, item.total, "ready"
            item.message = "Your backup is ready. It downloads now 🎉"
        except Stopped:
            partial.unlink(missing_ok=True)
            item.state, item.message = "stopped", "Stopped. Nothing was kept."
        except Changed:
            partial.unlink(missing_ok=True)
            item.state, item.message = "failed", "A project was saved or deleted during the backup. Please start it again."
        except OSError as exc:
            partial.unlink(missing_ok=True)
            item.state = "failed"
            item.message = ("The disk is full. Free some space and try again." if exc.errno == errno.ENOSPC
                            else "The backup could not be written.")
        except Exception:
            traceback.print_exc()
            partial.unlink(missing_ok=True)
            item.state, item.message = "failed", "Something went wrong while making the backup."
        self.publish(item)

    def stop(self, key):
        with self.lock:
            item = self.items.get(key)
            if item is None:
                raise HTTPException(404, "This backup does not exist any more")
            if item.busy:
                raise HTTPException(409, "This backup is being restored. Wait for it to finish.")
            if item.kind == "make" and item.state == "making":
                item.cancel.set()
                return
            del self.items[item.id]
        _remove(item)

    # checking and restoring

    async def receive(self, request: Request, upload: Path):
        completed = False
        try:
            need = request.headers.get("content-length", "")
            if need.isdigit() and int(need) > free_space(self.temp) - MARGIN:
                raise HTTPException(507, "There is not enough free space to receive this file.")
            size = 0
            checked = 0
            with upload.open("wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_TOTAL:
                        raise HTTPException(413, "The file is too big.")
                    if size - checked >= (16 << 20):
                        checked = size
                        if free_space(self.temp) < MARGIN:
                            raise HTTPException(507, "There is not enough free space to receive this file.")
                    await asyncio.to_thread(out.write, chunk)
            completed = True
        except OSError as exc:
            raise HTTPException(507, "The disk is full. Free some space and try again.") from exc
        finally:
            if not completed:
                upload.unlink(missing_ok=True)

    def stage(self, item: Backup, upload: Path) -> dict:
        """Checks the upload and unpacks it into a folder of its own. The data folders are not touched."""
        folder = item.path = self.temp / item.id
        completed = False
        try:
            try:
                with zipfile.ZipFile(upload) as archive:
                    files = _scan(archive)
                    _manifest(archive)
                    need = sum(info.file_size for info in files) + MARGIN
                    if free_space(self.temp) < need:
                        raise BackupError(f"There is not enough free space to open this file. It needs about {_size_text(need)}.")
                    folder.mkdir()
                    _unpack(archive, files, folder)
            except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
                raise BackupError("This file is not a Recast backup, or it is damaged.") from exc
            result = inspect(self.ctx, folder, item)
            with self.lock:
                item.state = "checked"
                item.busy = False
                completed = True
            return result
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            if not completed:
                with self.lock:
                    item.busy = False
            upload.unlink(missing_ok=True)

    def restore(self, item: Backup, body: Restore) -> dict:
        with self.restoring:
            with self.lock:
                if self.items.get(item.id) is not item:
                    raise HTTPException(409, "This file is not ready to be restored. Choose it again.")
                if item.kind != "check" or item.state != "checked" or item.busy:
                    raise HTTPException(409, "This file is not ready to be restored. Choose it again.")
                item.busy = True
            try:
                return self._restore(item, body)
            finally:
                with self.lock:
                    item.busy = False
                self.discard(item)   # a checked file is used once

    def _restore(self, item: Backup, body: Restore) -> dict:
        root, parts = item.path, set(body.parts)
        only = None if body.only is None else set(body.only)
        result = {part: {"added": [], "replaced": [], "skipped": [], "damaged": []} for part in PARTS if part in parts}
        notes = []
        if "facesets" in parts:
            self._restore_facesets(root, body, only, result["facesets"])
        if "presets" in parts:
            self._restore_presets(root, body, only, result["presets"])
        if "settings" in parts:
            self._restore_settings(root, body, result["settings"], notes)
        if "projects" in parts:
            self._restore_projects(root, body, only, result["projects"])
        return {"parts": result, "notes": notes}

    def _restore_facesets(self, root: Path, body: Restore, only, out):
        facesets = self.ctx.facesets
        base = root / "facesets"
        for folder in sorted(base.iterdir()) if base.is_dir() else []:
            if only is not None and folder.name not in only:
                continue
            try:
                data = _read_set(folder)
            except Broken as exc:
                out["damaged"].append({"name": folder.name, "why": exc.why})
                continue
            with facesets.lock:
                present = folder.name in facesets.sets or (facesets.folder / folder.name).exists()
                action = _decide(body.existing, present)
                if action == "skip":
                    out["skipped"].append(data["name"])
                    continue
                key = uuid.uuid4().hex if action == "copy" else folder.name
                if action == "copy":
                    data = {**data, "name": _copy_name(data["name"], 200)}
                    write_json(folder / "set.json", data)
                self.trash.mkdir(parents=True, exist_ok=True)
                _swap(facesets.folder / key, folder, self.trash)
                facesets.load(key)
            out["replaced" if action == "replace" else "added"].append(data["name"])

    def _restore_presets(self, root: Path, body: Restore, only, out):
        path = root / "presets.json"
        if not path.is_file():
            return
        try:
            presets, damaged = _read_presets(path)
        except Broken as exc:
            out["damaged"].append({"name": "presets.json", "why": exc.why})
            return
        out["damaged"].extend(damaged)
        done = []

        def merge(current):
            changed = False
            for preset in presets:
                if only is not None and preset.id not in only:
                    continue
                index = next((at for at, here in enumerate(current) if here.id == preset.id), None)
                action = _decide(body.existing, index is not None)
                if action == "skip":
                    done.append(("skipped", preset.name))
                    continue
                if action == "replace":
                    current[index] = preset
                elif action == "copy":
                    preset = preset.model_copy(update={"id": uuid.uuid4().hex, "name": _copy_name(preset.name, 60)})
                    current.append(preset)
                else:
                    current.append(preset)
                done.append(("replaced" if action == "replace" else "added", preset.name))
                changed = True
            return current if changed else None

        self.ctx.saved.update_presets(merge)   # one step under the store's lock; the list is written only when it changed
        for kind, name in done:
            out[kind].append(name)

    def _restore_settings(self, root: Path, body: Restore, out, notes):
        path = root / "settings.json"
        if not path.is_file():
            return
        if body.existing == "keep":
            out["skipped"].append("Settings")
            return
        try:
            values = _read_settings(path, self.ctx.data)
        except Broken as exc:
            out["damaged"].append({"name": "settings.json", "why": exc.why})
            return
        output = values.get("output_dir", "")
        if output and not Path(output).is_dir():
            values.pop("output_dir")
            notes.append(f"The output folder {output} is not on this computer, so the one here is kept.")
        saved = self.ctx.saved
        try:
            saved.change(values)
        except (ValidationError, OSError):
            out["damaged"].append({"name": "settings.json", "why": "the settings could not be used here"})
            return
        self.ctx.engine.threads, self.ctx.engine.keep_models = saved.settings.threads, saved.settings.keep_models
        out["replaced"].append("Settings")

    def _restore_projects(self, root: Path, body: Restore, only, out):
        base = root / "projects"
        if not base.is_dir():
            return
        target_root = self.ctx.data / "projects"
        target_root.mkdir(parents=True, exist_ok=True)
        for folder in sorted(base.iterdir()):
            if only is not None and folder.name not in only:
                continue
            info = _project_info(folder)
            if info is None or info.get("id") != folder.name:
                out["damaged"].append({"name": folder.name, "why": "the project cannot be read"})
                continue
            name = info["name"] if isinstance(info.get("name"), str) else folder.name
            # Project saves hold `saving` through their atomic folder swap. Use
            # the same lock order so a backup cannot be overwritten by a save
            # that was already in flight.
            with projects.saving, _lock(projects):
                action = _decide(body.existing, (target_root / folder.name).exists())
                if action == "skip":
                    out["skipped"].append(name)
                    continue
                key = folder.name
                if action == "copy":
                    rename = getattr(projects, "rename", None)
                    if rename is None:
                        out["damaged"].append({"name": name, "why": "this version cannot make a copy of a project"})
                        continue
                    key, name = uuid.uuid4().hex, _copy_name(name, 120)
                    try:
                        rename(folder, key, name)
                    except Exception:
                        traceback.print_exc()
                        out["damaged"].append({"name": name, "why": "the copy could not be made"})
                        continue
                self.trash.mkdir(parents=True, exist_ok=True)
                _swap(target_root / key, folder, self.trash)
            out["replaced" if action == "replace" else "added"].append(name)
        reload = getattr(projects, "reload", None)
        if reload is not None:
            reload()


def add_routes(ctx):
    desk = Desk(ctx)
    ctx.on_start.append(desk.start)
    ctx.app.state.backups = desk
    ctx.hello["backup"] = desk.current

    @ctx.app.get("/api/backup")
    def backup_summary():
        return summary(ctx, desk.temp)

    @ctx.app.post("/api/backup", status_code=201)
    def make_backup(body: Making):
        return desk.make(body.parts)

    @ctx.app.get("/api/backup/current")
    def current_backup():
        desk.sweep()
        return desk.current()

    @ctx.app.delete("/api/backup/{key}", status_code=204)
    def drop_backup(key: str):
        desk.stop(key)

    @ctx.app.get("/api/backup/{key}/file")
    def backup_file(key: str):
        desk.sweep()
        item = desk.find(key, "make")
        if item.state != "ready":
            raise HTTPException(409, "This backup is not ready yet.")
        if not item.path.is_file():
            raise HTTPException(404, "This backup was removed. Make a new one.")
        return FileResponse(item.path, filename=item.name, media_type="application/octet-stream")

    @ctx.app.post("/api/backup/check")
    async def check_backup(request: Request, name: str = Query("", max_length=200)):
        """The file goes in the body as it is, so that a big one is never held in memory."""
        desk.sweep()
        item = Backup("check", _display_name(name))
        with desk.lock:
            desk.items[item.id] = item
        upload = desk.temp / f"{item.id}.recast"
        try:
            await desk.receive(request, upload)
            return await asyncio.to_thread(desk.stage, item, upload)
        except BackupError as exc:
            desk.discard(item)
            raise HTTPException(422, str(exc)) from exc
        except BaseException:
            desk.discard(item)
            raise

    @ctx.app.post("/api/backup/{key}/restore")
    def restore_backup(key: str, body: Restore):
        desk.sweep()
        return desk.restore(desk.find(key, "check"), body)
