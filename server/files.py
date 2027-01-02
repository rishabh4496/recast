"""Folders of this computer that a phone may look into.

Only folders that were chosen on the computer itself are visible, and only the
photos, videos and face sets in them. Nothing here writes to those folders.
"""
import mimetypes
import os
import re
import stat
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import media
from .settings import keep_copy, read_saved, write_json

PAGE = 200      # entries per answer
MAX_FOLDERS = 30
MAX_THUMB = 100 * 1024 * 1024   # larger photos get no small picture
KINDS = {**dict.fromkeys(media.IMAGES, "image"), **dict.fromkeys(media.VIDEOS, "video"), ".fsz": "faceset"}
# Opens the folder window of Windows in a process of its own; it prints the choice.
PICK = """
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk(); root.withdraw(); root.attributes("-topmost", True)
sys.stdout.reconfigure(encoding="utf-8")
print(filedialog.askdirectory(parent=root, mustexist=True, title=sys.argv[1]), end="")
"""


class NewFolder(BaseModel):
    path: Annotated[str, Field(min_length=1, max_length=1000)]


class OpenFile(BaseModel):
    path: Annotated[str, Field(max_length=2000)]
    as_: Annotated[Literal["target", "source"], Field(alias="as")]


LINKS = {getattr(stat, name, None) for name in ("IO_REPARSE_TAG_SYMLINK", "IO_REPARSE_TAG_MOUNT_POINT")}


def hidden(entry):
    """Dot files, links to other places, and what Windows marks as hidden or as part of the system."""
    if entry.name.startswith((".", "$")) or entry.is_symlink():
        return True
    info = entry.stat(follow_symlinks=False)
    # Files of OneDrive are "reparse points" as well, so look at which kind it is.
    return bool(getattr(info, "st_file_attributes", 0) & 0x6) or getattr(info, "st_reparse_tag", 0) in LINKS


def inside(root: Path, path: str):
    """The real place of `path` below `root`. Links that lead out of it do not count."""
    parts = path.replace("\\", "/").split("/") if path else []
    # "C:", "..", "file.jpg:stream" and names that Windows reads in another way
    if any(part in ("", ".", "..") or re.search(r'[<>:"|?*\x00-\x1f]', part) or part[-1] in ". " for part in parts):
        raise HTTPException(404, "This file does not exist")
    try:
        base = root.resolve(strict=True)
        found = base.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(404, "This file does not exist any more")
    if found != base and base not in found.parents:
        raise HTTPException(404, "This file does not exist")
    # A name on the way may be hidden too, and the 8.3 form of a hidden name must not help.
    at = base
    for part in found.relative_to(base).parts:
        at /= part
        try:
            flags = getattr(at.stat(), "st_file_attributes", 0)
        except OSError:
            raise HTTPException(404, "This file does not exist")
        if part.startswith((".", "$")) or flags & 0x6:
            raise HTTPException(404, "This file does not exist")
    return found


def add_routes(ctx):
    app, store = ctx.app, ctx.data / "shared.json"
    lock, picking = threading.Lock(), threading.Lock()
    saved, broken = read_saved(store, [])
    if broken or not isinstance(saved, list):
        keep_copy(store)    # the next share or unshare would replace it with an empty list
    folders = {one["id"]: one["path"] for one in saved if isinstance(one, dict) and {"id", "path"} <= one.keys()} if isinstance(saved, list) else {}

    def only_here(request: Request):
        """Second lock besides the list in remote.py: a phone cannot decide what is shared."""
        if "recast.device" in request.scope:
            raise HTTPException(403, "Only the computer itself can do this")

    def choose_folder(title: str):
        if not picking.acquire(blocking=False):
            raise HTTPException(409, "The folder window is open already. Look behind the other windows")
        try:
            answer = subprocess.run([sys.executable, "-c", PICK, title], capture_output=True, timeout=600,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return None
        finally:
            picking.release()
        if answer.returncode:
            raise HTTPException(501, "The folder window does not open here. Type the path instead")
        path = answer.stdout.decode("utf-8", "replace").strip()
        return str(Path(path)) if path else None

    def listing(request: Request):
        here = "recast.device" not in request.scope
        return [{"id": key, "name": Path(path).name or path, "missing": not os.path.isdir(path), **({"path": path} if here else {})}
                for key, path in folders.items()]

    def folder(key):
        return Path(ctx.find(folders, key, "folder"))

    def file(key, path):
        found = inside(folder(key), path)
        try:
            is_file = found.is_file()
        except OSError:
            raise HTTPException(404, "This file does not exist any more")
        if not is_file or found.suffix.lower() not in KINDS:
            raise HTTPException(404, "This file does not exist")
        return found

    def save():
        write_json(store, [{"id": key, "path": path} for key, path in folders.items()])
        ctx.publish({"type": "phone"})

    @app.get("/api/shared")
    def shared_folders(request: Request):
        return listing(request)

    @app.get("/api/shared/ideas")
    def share_ideas(request: Request):
        only_here(request)
        home = Path.home()
        places = [home / name for name in ("Pictures", "Videos", "Downloads", "Desktop")] + [ctx.saved.output]
        taken = {os.path.normcase(path) for path in folders.values()}
        ideas = []
        for place in places:
            try:
                if place.is_dir() and os.path.normcase(str(place.resolve())) not in taken:
                    ideas.append({"name": "Recast results" if place == ctx.saved.output else place.name, "path": str(place)})
            except OSError:
                continue
        return ideas

    @app.post("/api/shared/pick")
    def pick_folder(request: Request):
        only_here(request)
        return {"path": choose_folder("Choose a folder that your phone may see")}

    @app.post("/api/output/pick")
    def pick_output_folder(request: Request):
        only_here(request)
        return {"path": choose_folder("Choose where Recast saves finished swaps")}

    @app.post("/api/shared")
    def share_folder(new: NewFolder, request: Request):
        only_here(request)
        path = Path(new.path.strip().strip('"'))
        try:
            if not path.is_absolute() or not path.is_dir():
                raise HTTPException(422, "This folder does not exist. Give the whole path, for example D:\\Videos")
            path = path.resolve()
            data = ctx.data.resolve()
            output_root = ctx.saved.output.resolve()
        except (OSError, ValueError):
            raise HTTPException(422, "This folder cannot be used. Give the whole path, for example D:\\Videos")
        if path == data or path in data.parents or (data in path.parents and path != output_root):
            raise HTTPException(422, "Recast keeps its own data in there. Choose a folder with your photos or videos")
        with lock:
            if any(os.path.normcase(str(path)) == os.path.normcase(other) for other in folders.values()):
                return listing(request)
            if len(folders) >= MAX_FOLDERS:
                raise HTTPException(422, f"At most {MAX_FOLDERS} folders can be shared")
            folders[uuid.uuid4().hex] = str(path)
            save()
        return listing(request)

    @app.delete("/api/shared/{key}")
    def unshare_folder(key: str, request: Request):
        only_here(request)
        with lock:
            ctx.find(folders, key, "folder")
            del folders[key]
            save()
        return listing(request)

    @app.get("/api/shared/{key}/list")
    def shared_list(key: str, path: str = "", offset: Annotated[int, Query(ge=0)] = 0):
        """Folders first, then the newest files."""
        place = inside(folder(key), path)
        entries = []
        try:
            with os.scandir(place) as found:
                for entry in found:
                    try:
                        if hidden(entry):
                            continue
                        kind = "folder" if entry.is_dir() else KINDS.get(os.path.splitext(entry.name)[1].lower())
                        if kind:
                            info = entry.stat()
                            entries.append({"name": entry.name, "kind": kind, "size": 0 if kind == "folder" else info.st_size,
                                            "modified": info.st_mtime})
                    except OSError:     # gone in the meantime, or not ours to read
                        continue
        except OSError:
            raise HTTPException(404, "This folder cannot be opened")
        entries.sort(key=lambda one: (one["kind"] != "folder", one["name"].casefold() if one["kind"] == "folder" else -one["modified"]))
        return {"folder": key, "path": path, "entries": entries[offset:offset + PAGE], "total": len(entries), "offset": offset}

    small = {}      # (path, written) -> JPEG, the last few hundred
    small_lock = threading.Lock()
    busy = threading.Semaphore(3)   # a page of videos asks for 200 at once

    @app.get("/api/shared/{key}/thumb")
    def shared_thumb(key: str, path: str):
        found = file(key, path)
        try:
            name = str(found), found.stat().st_mtime_ns
        except OSError:
            raise HTTPException(404, "This file does not exist any more")
        with small_lock:
            cached = small.get(name)
        if cached is None:
            with busy:
                with small_lock:
                    cached = small.get(name)
                if cached is None:
                    cached = thumb(found)
                    with small_lock:
                        small[name] = cached
                        while len(small) > 600:
                            small.pop(next(iter(small)), None)
        return Response(cached, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    def thumb(path):
        import cv2
        import numpy as np
        frame = None
        try:
            if KINDS[path.suffix.lower()] == "image" and path.stat().st_size <= MAX_THUMB:
                frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_REDUCED_COLOR_2)
            elif KINDS[path.suffix.lower()] == "video":
                media.verify_video_format(path)
                from roop.colour import Video
                capture = Video(path)
                try:
                    frame = capture.read()[1]
                finally:
                    capture.release()
        except (media.MediaError, cv2.error, OSError, ValueError, MemoryError):
            raise HTTPException(404, "There is no small picture of this file") from None
        if frame is None:
            raise HTTPException(404, "There is no small picture of this file")
        return media.jpeg(frame, 360, 80)

    @app.get("/api/shared/{key}/file")
    def shared_file(key: str, path: str, download: bool = False):
        found = file(key, path)
        return FileResponse(found, media_type=mimetypes.guess_type(found.name)[0] or "application/octet-stream", filename=found.name,
                            content_disposition_type="attachment" if download else "inline")

    @app.post("/api/shared/{key}/open", status_code=201)
    def open_shared(key: str, wanted: OpenFile):
        found = file(key, wanted.path)
        ctx.engine.require_ready()
        stem, ext = media.clean_name(found.name)
        if wanted.as_ == "source":
            if KINDS[found.suffix.lower()] == "video":
                raise HTTPException(422, "A face comes from a photo or a face set, not from a video")
            try:
                size = found.stat().st_size
            except OSError:
                raise HTTPException(404, "This file does not exist any more")
            if size > MAX_THUMB and ext != ".fsz":
                raise media.MediaError(f"{stem}{ext} is too large")
            return {"sources": ctx.add_sources(found, stem + ext)}
        if KINDS[found.suffix.lower()] == "faceset":
            raise HTTPException(422, "A face set can only be used as a face")
        return {"target": ctx.add_target(found, stem + ext)}
