"""Recast's HTTP and WebSocket API. Everything lives under /api."""
import asyncio
import json
import logging
import math
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import uuid
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import ROOT, VERSION, backup, commit, converter, data_folder, files, hdr, is_standalone, media, models, night, problems, projects, quality, remote
from .audit import AuditStore
from .audit_record import build as build_audit
from .context import Context
from .captures import CaptureJobs
from .editor import MADE, Edit, Editor, FrameRequest, change_picture, probe, write_picture
from .engine import Engine, EngineBusy, EngineError, crop_face, read_image
from .facesets import MAX_FSZ_BYTES, MAX_IMPORT_BYTES, MAX_IMPORT_FILES, Facesets, clean_tags, read_about_meta
from .jobs import Job, JobQueue
from .meters import GB, Meters
from .media import MediaError
from .options import SwapOptions, catalogue, get_models_dir
from .faster import Faster
from .settings import PresetData, Store
from .terminal import Terminal
from .terminal_api import add_routes as add_terminal_routes
from .unfinished import load, restore_all
from .updates import UpdateError, UpdateManager

MAX_PICTURE = 100 * 1024 * 1024
MAX_BATCH_FILES = 50
MAX_EDITOR_SOUNDS = 20
MAX_SOUND_BYTES = 100 * 1024 * 1024
MAX_SOUNDS_BYTES = 250 * 1024 * 1024
SOUND_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"} | (media.VIDEOS - {".gif"})
# Only files with a name that Recast gave them are results; the output folder may hold other things.
RESULT_EXTENSIONS = "|".join(re.escape(ext[1:]) for ext in sorted(media.IMAGES | media.VIDEOS))
RESULT_NAME = re.compile(rf".+ (recast|draft|edited|partial recast|compressed) \d{{8}}-\d{{6}}( \(\d+\))?\.(?:{RESULT_EXTENSIONS})", re.I)
UPLOADS_OPENAPI = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["files"],
    "properties": {"files": {"type": "array", "items": {"type": "string", "format": "binary"}}},
}}}}}


class _HeldFileResponse(FileResponse):
    def __init__(self, *args, on_close, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_close = on_close
        self._released = False

    def _release(self):
        if not self._released:
            self._released = True
            self._on_close()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


def is_local(host):
    """Only pages served from this computer may use the API. Without this check
    any website open in the browser could send requests to it."""
    try:
        parsed = urlsplit(f"//{host}")
        name = parsed.hostname or ""
        parsed.port  # validate malformed and out-of-range ports
    except ValueError:
        return False
    return (parsed.netloc.lower() == host.lower() and not parsed.path and not parsed.username and not parsed.password
            and name in ("127.0.0.1", "::1", "localhost"))


def allowed(headers):
    origin = headers.get("origin")
    host = headers.get("host", "")
    if not is_local(host) or origin is None:
        return origin is None and is_local(host)
    try:
        parsed = urlsplit(origin)
        parsed.port
        return (parsed.scheme.lower() == "http" and parsed.netloc.lower() == host.lower() and
                not parsed.path and not parsed.query and not parsed.fragment and
                parsed.username is None and parsed.password is None)
    except ValueError:
        return False


class LocalOnly:
    """Everybody else comes in through remote.py, which checks who they are and puts `recast.device` in the scope."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and "recast.device" not in scope:
            if remote.has_duplicate_headers(scope):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": "Recast only accepts requests from this computer"}, 403)(scope, receive, send)
                return
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            if not allowed(headers):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": "Recast only accepts requests from this computer"}, 403)(scope, receive, send)
                return
        async def guarded_send(message):
            if scope.get("path", "").startswith("/api/") and message.get("type") == "http.response.start":
                headers = [(key, value) for key, value in message.get("headers", ())
                           if key.lower() != b"x-content-type-options"]
                headers.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": headers}
            await send(message)
        # Reserve the entire write, including upload/validation and dispatch to
        # a worker. A check just before enqueuing would race a concurrent reset.
        if (scope["type"] == "http" and scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}
                and not scope["path"].startswith(("/api/launcher/", "/api/terminal/", "/api/phone"))
                and scope["path"] != "/api/night/cancel"):
            launcher = scope["app"].state.launcher
            if not launcher.begin_write():
                await JSONResponse({"detail": "Recast is undergoing maintenance. Try again shortly."}, 409)(
                    scope, receive, guarded_send)
                return
            try:
                await self.app(scope, receive, guarded_send)
            finally:
                launcher.end_write()
        else:
            await self.app(scope, receive, guarded_send)


class Hub:
    """Passes events from the job thread to every connected browser."""
    LIMIT = 500

    def __init__(self):
        self.loop, self.clients, self.phone_clients = None, set(), set()

    @staticmethod
    def _for_phone(event):
        if not isinstance(event, dict):
            return event
        if event.get("type") == "backup":
            return None
        if event.get("type") == "models" and isinstance(event.get("models"), dict):
            return {**event, "models": {**event["models"], "models_dir": ""}}
        return event

    def publish(self, event):
        loop = self.loop
        if loop and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._send, event)
            except RuntimeError:
                pass

    @staticmethod
    def _terminal(event):
        if not isinstance(event, dict):
            return False
        if event.get("type") == "job_removed":
            return True
        job = event.get("job")
        return (event.get("type") == "job" and isinstance(job, dict) and
                job.get("state") in {"done", "cancelled", "error"})

    def _make_room(self, client):
        pending, removed = [], False
        while not client.empty():
            queued = client.get_nowait()
            client.task_done()
            if not removed and not self._terminal(queued):
                removed = True
            else:
                pending.append(queued)
        for queued in pending:
            client.put_nowait(queued)
        return removed

    def _send(self, event):
        phone_event = self._for_phone(event)
        for client in self.clients:
            payload = phone_event if client in self.phone_clients else event
            if payload is None:
                continue
            terminal = self._terminal(payload)
            queue_snapshot = isinstance(payload, dict) and payload.get("type") == "queue"
            if client.qsize() >= self.LIMIT:
                if not terminal and not queue_snapshot:
                    continue
                # Preserve final job and queue snapshots by evicting the oldest
                # queued progress/state event. If the queue contains only
                # terminal events, let it grow rather than lose a state update.
                self._make_room(client)
            client.put_nowait(payload)


class _TargetUploadStream:
    """Stream target multipart parts straight into their final upload files."""
    MAX_FILES = 1000
    MAX_FIELDS = 1000
    MAX_FIELD_BYTES = 1024 * 1024
    MAX_FILE_BYTES = 20 << 30
    MAX_TOTAL_BYTES = 40 << 30
    DISK_MARGIN = 256 << 20
    DISK_CHECK_INTERVAL = 16 << 20
    WRITE_CHUNK = 1024 * 1024

    def __init__(self, uploads: Path, *, allowed_extensions=None, max_file_bytes=MAX_FILE_BYTES,
                 max_total_bytes=MAX_TOTAL_BYTES, max_files=MAX_FILES, unsupported_status=400,
                 too_many_status=400, oversize_status=413, skip_oversize=False, disk_margin=DISK_MARGIN):
        self.uploads_dir = uploads
        self.allowed_extensions = allowed_extensions
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_files = max_files
        self.unsupported_status = unsupported_status
        self.too_many_status = too_many_status
        self.oversize_status = oversize_status
        self.skip_oversize = skip_oversize   # drop a file that is too large, and keep the others
        self.skipped = set()                 # ids of the files dropped that way
        self.disk_margin = disk_margin
        self.total_bytes = 0
        self.checked_bytes = 0
        self.headers: dict[bytes, bytes] = {}
        self.field_name = ""
        self.field_bytes = 0
        self.file_count = 0
        self.field_count = 0
        self.active = None
        self.is_file_part = False
        self.staged = []
        self.finished = []
        self.buffers = {}
        self.completed = []
        self.ended = False

    @staticmethod
    def _decode(value: bytes, charset: str) -> str:
        try:
            return value.decode(charset)
        except (UnicodeDecodeError, LookupError):
            return value.decode("latin-1")

    def _part_begin(self):
        self.headers = {}
        self._partial_name = self._partial_value = b""
        self.active = None
        self.is_file_part = False
        self.field_bytes = 0

    def _header_field(self, data, start, end):
        self._partial_name = getattr(self, "_partial_name", b"") + data[start:end]

    def _header_value(self, data, start, end):
        self._partial_value = getattr(self, "_partial_value", b"") + data[start:end]

    def _header_end(self):
        self.headers[self._partial_name.lower()] = self._partial_value
        self._partial_name = self._partial_value = b""

    def _headers_finished(self, charset):
        disposition = self.headers.get(b"content-disposition")
        if disposition is None:
            raise HTTPException(400, 'The Content-Disposition header field "name" must be provided.')
        _, options = parse_options_header(disposition)
        if b"name" not in options:
            raise HTTPException(400, 'The Content-Disposition header field "name" must be provided.')
        self.field_name = self._decode(options[b"name"], charset)
        if b"filename" in options:
            self.is_file_part = True
            self.file_count += 1
            if self.file_count > self.max_files:
                raise HTTPException(self.too_many_status,
                                    f"Too many files. Maximum number of files is {self.max_files}.")
            if self.field_name != "files":
                return
            filename = self._decode(options[b"filename"], charset)
            stem, ext = media.clean_name(filename)
            if self.allowed_extensions is not None and ext not in self.allowed_extensions:
                raise HTTPException(self.unsupported_status, f"{stem}{ext}: this file type is not supported")
            limit = (self.max_file_bytes.get(ext, self.max_file_bytes.get("*", self.MAX_FILE_BYTES))
                     if isinstance(self.max_file_bytes, dict) else self.max_file_bytes)
            file_id = uuid.uuid4().hex
            path = self.uploads_dir / file_id / f"{file_id}{ext}"
            path.parent.mkdir()
            item = {"id": file_id, "name": stem + ext, "path": path, "file": None, "bytes": 0, "limit": limit}
            self.staged.append(item)
            self.buffers[item["id"]] = bytearray()
            self.active = item
            return
        if self.field_name == "files":
            raise HTTPException(422, detail=[{"type": "value_error", "loc": ["body", "files"],
                                             "msg": "Expected file upload.", "input": None}])
        self.field_count += 1
        if self.field_count > self.MAX_FIELDS:
            raise HTTPException(400, f"Too many fields. Maximum number of fields is {self.MAX_FIELDS}.")

    def _end(self):
        self.ended = True

    def _part_data(self, data, start, end):
        if self.is_file_part:
            if self.active is not None:
                length = end - start
                self.active["bytes"] += length
                if self.skip_oversize and self.active["bytes"] > self.active["limit"]:
                    self.skipped.add(self.active["id"])
                    self.buffers[self.active["id"]].clear()
                    return
                self.total_bytes += length
                if self.active["bytes"] > self.active["limit"]:
                    raise HTTPException(self.oversize_status, f"{self.active['name']} is too large")
                if self.total_bytes > self.max_total_bytes:
                    raise HTTPException(413, "This upload is too large")
                if self.total_bytes - self.checked_bytes >= self.DISK_CHECK_INTERVAL:
                    self.checked_bytes = self.total_bytes
                    if shutil.disk_usage(self.uploads_dir).free < self.disk_margin:
                        raise HTTPException(507, "There is not enough free space to receive this upload")
                self.buffers[self.active["id"]].extend(data[start:end])
        else:
            self.field_bytes += end - start
            if self.field_bytes > self.MAX_FIELD_BYTES:
                raise HTTPException(400, "Part exceeded maximum size of 1024KB.")

    def _part_end(self):
        if self.active is not None:
            self.finished.append(self.active)
            self.completed.append((self.active["id"], self.active["name"], self.active["path"]))
        self.active = None
        self.is_file_part = False

    @staticmethod
    def _write_batch(writes, finished):
        for item, data in writes:
            if item["file"] is None:
                item["file"] = open(item["path"], "wb", buffering=1024 * 1024)
            if data:
                item["file"].write(data)
        for item in finished:
            if item["file"] is None:
                item["file"] = open(item["path"], "wb", buffering=1024 * 1024)
            item["file"].close()
            item["file"] = None

    async def _flush(self, final=False):
        writes = []
        buffers = []
        finished_ids = {item["id"] for item in self.finished}
        for item in self.staged:
            buffer = self.buffers[item["id"]]
            if item["id"] not in finished_ids and (len(buffer) >= self.WRITE_CHUNK or (final and buffer)):
                view = memoryview(buffer)
                writes.append((item, view))
                buffers.append((buffer, view))
        if self.finished:
            for item in self.finished:
                buffer = self.buffers[item["id"]]
                if buffer:
                    view = memoryview(buffer)
                    writes.append((item, view))
                    buffers.append((buffer, view))
            finished, self.finished = self.finished, []
        else:
            finished = []
        if writes or finished:
            task = asyncio.create_task(asyncio.to_thread(self._write_batch, writes, finished))
            cancellation = None
            try:
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError as exc:
                        cancellation = exc
                await task
                if cancellation is not None:
                    raise cancellation
            finally:
                for _, view in buffers:
                    view.release()
            for buffer, _ in buffers:
                buffer.clear()

    async def parse(self, request: Request):
        content_type = request.headers.get("content-type", "")
        try:
            media_type, params = parse_options_header(content_type)
        except Exception as exc:
            raise HTTPException(400, "Invalid multipart data.") from exc
        if media_type != b"multipart/form-data":
            raise HTTPException(422, detail=[{"type": "missing", "loc": ["body", "files"],
                                             "msg": "Field required", "input": None}])
        boundary = params.get(b"boundary")
        if not boundary:
            raise HTTPException(400, "Missing boundary in multipart.")
        charset = params.get(b"charset", b"utf-8")
        if isinstance(charset, bytes):
            charset = charset.decode("latin-1")
        callbacks = {
            "on_part_begin": self._part_begin,
            "on_part_data": self._part_data,
            "on_part_end": self._part_end,
            "on_header_field": self._header_field,
            "on_header_value": self._header_value,
            "on_header_end": self._header_end,
            "on_headers_finished": lambda: self._headers_finished(charset),
            "on_end": self._end,
        }
        try:
            parser = MultipartParser(boundary, callbacks)
            async for chunk in request.stream():
                if chunk:
                    parser.write(chunk)
                    await self._flush()
            parser.finalize()
            await self._flush(final=True)
            if not self.ended:
                raise HTTPException(400, "Invalid multipart data.")
            if self.active is not None:
                raise HTTPException(400, "Invalid multipart data.")
            if not self.completed:
                raise HTTPException(422, detail=[{"type": "missing", "loc": ["body", "files"],
                                                 "msg": "Field required", "input": None}])
            return self.completed
        except FormParserError as exc:
            await self.cleanup()
            raise HTTPException(400, "Invalid multipart data.") from exc
        except BaseException:
            await self.cleanup()
            raise

    async def cleanup(self):
        opened = [item for item in self.staged if item["file"] is not None]
        if opened:
            await asyncio.to_thread(self._close_batch, opened)
        for item in self.staged:
            shutil.rmtree(item["path"].parent, ignore_errors=True)

    @staticmethod
    def _close_batch(items):
        for item in items:
            closer = getattr(item["file"], "close", None)
            try:
                if callable(closer):
                    closer()
            except OSError:
                pass
            finally:
                item["file"] = None


class Source:
    def __init__(self, name, face_set, thumb, faceset_id=None):
        self.id, self.name, self.face_set, self.thumb = uuid.uuid4().hex, name, face_set, media.jpeg(thumb, 256)
        self.faceset_id = faceset_id  # the saved face set it came from

    def info(self):
        return {"id": self.id, "name": self.name, "pictures": len(self.face_set.faces), "faceset_id": self.faceset_id,
                "thumb": f"/api/sources/{self.id}/thumb"}


class Assignment(BaseModel):
    face_id: str
    source_id: str


class Selection(BaseModel):
    """Who goes where. `assignments` is for mode "selected"; the other modes use
    `source_ids`, and all of them except "in_order" only use the first one."""
    options: SwapOptions = SwapOptions()
    source_ids: list[str] = Field(default=[], max_length=50)
    assignments: list[Assignment] = Field(default=[], max_length=50)


Coordinate = Annotated[float, Field(ge=-5, le=5)]


class Stroke(BaseModel):
    """One stroke of the brush, in the square that TargetFace.to_face leads to."""
    kind: Literal["original", "swapped", "erase"]  # keep the original, show the new face, or no paint
    size: Annotated[float, Field(ge=0.001, le=2)]  # diameter of the brush, 1 is the whole square
    points: Annotated[list[tuple[Coordinate, Coordinate]], Field(min_length=1, max_length=2000)]


class PaintKey(BaseModel):
    frame: Annotated[int, Field(ge=0)] = 0  # counts from the start of the file, also when only a part gets swapped
    strokes: list[Stroke] = Field(default=[], max_length=500)  # later ones win


class Paint(BaseModel):
    """What is painted on one person. Every key holds until the next one starts."""
    person: str
    keys: Annotated[list[PaintKey], Field(min_length=1, max_length=500)]

    @model_validator(mode="after")
    def one_key_per_frame(self):
        if len({key.frame for key in self.keys}) != len(self.keys):
            raise ValueError("two painted masks start at the same frame")
        return self


class PreviewRequest(Selection):
    target_id: str
    frame: Annotated[int, Field(ge=0)] = 0
    paint: list[Paint] = Field(default=[], max_length=500)
    measure: bool = False   # swap twice, so that the time leaves out loading the models


class JobTarget(BaseModel):
    target_id: str
    start: Annotated[int, Field(ge=0)] = 0
    end: Annotated[int, Field(ge=1)] | None = None  # exclusive
    paint: list[Paint] = Field(default=[], max_length=500)


class JobRequest(Selection):
    targets: Annotated[list[JobTarget], Field(min_length=1, max_length=200)]
    batch: Annotated[str, Field(max_length=80)] | None = None
    draft: bool = False     # a quick look: half the size, no enhancer


class JobBatch(BaseModel):
    jobs: Annotated[list[JobRequest], Field(min_length=1, max_length=200)]


class Order(BaseModel):
    ids: list[str]


class Pause(BaseModel):
    paused: bool
    now: bool = False   # also stop the running job; it goes on where it was when the queue does


def _set_name(value):
    """A set with a blank name is not read back at the next start, so refuse it."""
    if not value.strip():
        raise ValueError("Give the face set a name")
    return value.strip()


class NewFaceset(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    source_id: str | None = None  # start with the pictures of this face card

    @field_validator("name")
    @classmethod
    def name_is_not_blank(cls, value):
        return _set_name(value)


class FacesetChange(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=60)] | None = None
    pictures: list[str] | None = None  # the same pictures in another order; the first one is the cover
    favourite: bool | None = None
    tags: list[str] | None = None  # up to 12 short tags, trimmed, no doubles
    note: Annotated[str, Field(max_length=500)] | None = None
    in_cast: bool | None = None     # in the studio again at every start

    @field_validator("name")
    @classmethod
    def name_is_not_blank(cls, value):
        return value if value is None else _set_name(value)

    @field_validator("tags")
    @classmethod
    def check_tags(cls, value):
        return None if value is None else clean_tags(value)


class FacesetIds(BaseModel):
    ids: Annotated[list[str], Field(min_length=1, max_length=500)]


class FacesetMany(FacesetIds):
    do: Literal["delete", "tag", "untag", "favourite", "unfavourite"]
    tag: str | None = None

    @field_validator("tag")
    @classmethod
    def check_tag(cls, value):
        return None if value is None else clean_tags([value])[0]

    @model_validator(mode="after")
    def tag_needed(self):
        if self.do in ("tag", "untag") and not self.tag:
            raise ValueError("Give the tag to add or remove")
        return self


class FacesetMerge(BaseModel):
    source: str = Field(alias="from")  # the set whose pictures are added


class FoundFace(BaseModel):
    target_id: str
    face_id: str


class CaptureAngles(FoundFace):
    """Use a selected tracked face as the identity for a quick video scan."""
    max_frames: Annotated[int, Field(ge=5, le=48)] = 24


def folder_size(folder):
    total, count = 0, 0
    root = Path(folder)
    try:
        if not root.is_dir():
            return {"count": 0, "bytes": 0}
        entries = list(root.rglob("*"))
    except OSError:
        return {"count": 0, "bytes": 0}
    for f in entries:
        try:
            if f.is_file():
                total += f.stat().st_size
                count += 1
        except OSError:
            continue
    return {"count": count, "bytes": total}


INITIAL_MODEL_PACKS = {
    "swappers/inswapper": ("swappers", "inswapper"),
    "swappers/alphaface": ("swappers", "alphaface"),
    "enhancers/gfpgan": ("enhancers", "gfpgan"),
    "enhancers/codeformer": ("enhancers", "codeformer"),
    "enhancers/restoreformer": ("enhancers", "restoreformer"),
    "enhancers/dmdnet": ("enhancers", "dmdnet"),
    "masks/clip": ("masks", "clip"),
}


def parse_initial_model_picks(value):
    """Accept only optional model packs the Windows installer exposes."""
    return [INITIAL_MODEL_PACKS[item.strip()] for item in value.split(",")
            if item.strip() in INITIAL_MODEL_PACKS]


def create_app(engine=None, data_dir=None, terminal=None):
    # App modules also call FFmpeg by its bare command name, including editor paths.
    import roop.utilities as _roop_util

    getattr(_roop_util, "ensure_bundled_ffmpeg_on_path", lambda: None)()
    engine = engine or Engine()
    data = Path(data_dir) if data_dir else data_folder()
    own_terminal = terminal is None
    terminal = terminal or Terminal(data, VERSION)
    uploads, work = data / "uploads", data / "jobs"
    saved, facesets = Store(data), Facesets(data / "facesets", engine)
    audit_store = AuditStore(data / "job-audits")
    portable_mode = os.environ.get("RECAST_PORTABLE", "").strip().lower() in {"1", "true", "yes", "on"}
    updates = UpdateManager(data, VERSION, allow_patch=not portable_mode)
    installer = Faster(data=data)
    hub, sources, targets, sounds = Hub(), {}, {}, {}
    capture_jobs = CaptureJobs()
    table_lock = threading.RLock()
    keep = threading.RLock()  # a file cannot be deleted while an edit or read is using it
    target_users = {}

    def faster_status():
        # The optional backend exposes one process-wide latest note, not per-model state.
        module = sys.modules.get("roop.faster")
        return getattr(module, "note", getattr(engine, "faster", "off"))

    def job_audit(job):
        """The audit of `job` as it stands, see server/audit_record.py."""
        return build_audit(job, engine, faster_status(), lambda: audit_store.list(100),
                           auto_convert=saved.settings.auto_convert)

    def save_job_audit(job):
        audit_store.save(job_audit(job))

    cast_lock = threading.RLock()   # one change to the kept faces at a time

    def publish_cast():
        with table_lock:
            current = [source.info() for source in sources.values()]
        hub.publish({"type": "sources", "sources": current})
        hub.publish({"type": "facesets"})

    def restore_cast():
        """Puts every face set that is kept in the cast into the studio, unless it is there already."""
        if engine.state != "ready":
            return
        added = False
        with cast_lock:
            for key in facesets.kept():
                with table_lock:
                    if any(source.faceset_id == key for source in sources.values()):
                        continue
                try:
                    source = Source(facesets.sets[key]["name"], *facesets.source(key), key)
                except Exception:   # one damaged set must not keep the others out
                    logging.getLogger(__name__).exception("Could not put the saved face %s into the cast", key)
                    continue
                with table_lock:
                    sources[source.id] = source
                added = True
        if added:
            publish_cast()

    def drop_from_cast(keys):
        """Takes the faces of these sets out of the studio, after the sets were deleted."""
        with table_lock:
            gone = [key for key, source in sources.items() if source.faceset_id in keys]
            for key in gone:
                del sources[key]
        publish_cast()

    def auto_convert(job):
        """Hands the finished videos of a swap to the converter, which replaces them. Drafts stay as they are."""
        converter_ = getattr(app.state, "converter", None)
        if converter_ is None or job.state != "done" or job.kind == "draft" or not saved.settings.auto_convert:
            return
        for name in list(job.results):
            if Path(name).suffix.lower() not in media.VIDEOS - {".gif"}:
                continue
            try:
                converter_.add_replacement(name, saved.settings.converter_profile,
                                           lambda outcome, job=job: record_conversion(job, outcome))
            except Exception:   # the swap is there either way
                logging.getLogger(__name__).exception("Could not start converting %s", name)

    def record_conversion(job, outcome):
        """Called by the converter before it deletes a swap that it has replaced."""
        old, new = outcome["source"], outcome["result"]
        if new != old:
            with app.state.jobs.lock:
                job.results = [new if name == old else name for name in job.results]
                job.made = [(new if name == old else name, *rest) for name, *rest in job.made]
        try:
            record = audit_store.get(job.id)
            if record is not None:
                record["results"] = list(job.results)
                record["conversion"] = [*record.get("conversion", []), outcome]
                audit_store.save(record)
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Could not add the conversion to the audit of %s", job.id)
        if new != old:
            hub.publish({"type": "job", "job": job.info()})
            hub.publish({"type": "result_replaced", "old": old, "new": new})

    def finish_job(job):
        try:
            save_job_audit(job)
        finally:
            auto_convert(job)

    def apply_settings():
        engine.threads, engine.keep_models = saved.settings.threads, saved.settings.keep_models
        engine.engine_choice, engine.precision = saved.settings.engine, saved.settings.precision
    apply_settings()

    async def call(functions):
        for function in functions:
            try:
                answer = function()
                if asyncio.iscoroutine(answer):
                    await answer
            except Exception:   # one feature less, but the rest works
                traceback.print_exc()

    @asynccontextmanager
    async def lifespan(app):
        hdr.start()
        shutil.rmtree(uploads, ignore_errors=True)
        for folder in (uploads, work, data / "output"):
            folder.mkdir(parents=True, exist_ok=True)
        restored = restore_all(work)
        hub.loop = asyncio.get_running_loop()
        app.state.jobs = JobQueue(engine, work, saved, hub.publish, restored)
        app.state.jobs.on_terminal = finish_job
        app.state.audit_store = audit_store
        app.state.capture_jobs = capture_jobs
        app.state.editor = Editor(work, saved, hub.publish)
        if own_terminal:
            terminal.start()
        terminal.attach(ctx)
        await call(ctx.on_start)

        def start():
            try:
                engine.start()
            except Exception:
                traceback.print_exc()
                hub.publish({"type": "engine", "engine": engine_info()})
                return
            # The installer writes only explicitly selected optional model
            # packs here. Download them after the startup model check so the
            # user-selected packs cannot race the default engine bootstrap.
            manager = getattr(app.state, "models", None)
            if manager is not None:
                for key in parse_initial_model_picks(os.environ.get("RECAST_INITIAL_MODEL_PICKS", "")):
                    try:
                        manager.enqueue(key)
                    except Exception:
                        logging.getLogger(__name__).exception("Could not queue selected model pack %s", key)
                picks_file = os.environ.get("RECAST_INITIAL_MODEL_PICKS_FILE")
                picks_file = Path(picks_file) if picks_file else data / "initial-model-picks.txt"
                try:
                    picks_file.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    logging.getLogger(__name__).exception("Could not remove the consumed initial model picks file")
            hub.publish({"type": "engine", "engine": engine_info()})
            restore_cast()
        threading.Thread(target=start, name="engine-start", daemon=True).start()
        yield
        app.state.launcher.stopping = True
        hdr.stop_all()
        close_all_opened()
        media.release_all()
        await call(ctx.on_stop)
        await asyncio.to_thread(app.state.editor.close)
        await asyncio.to_thread(app.state.jobs.close)
        capture_jobs.close()
        if own_terminal:
            await asyncio.to_thread(terminal.close)

    app = FastAPI(title="Recast", lifespan=lifespan, docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.state.meters = Meters(data / "output")
    app.add_middleware(LocalOnly)

    @app.exception_handler(MediaError)
    async def media_error(_, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(EngineError)
    async def engine_error(_, exc):
        status = 409 if isinstance(exc, EngineBusy) else 503 if engine.state != "ready" else 422
        return JSONResponse({"detail": str(exc)}, status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, exc):
        # The default handler sends the bad input back inside the answer. A name cut in the middle of an emoji holds
        # half of one, which cannot be written as UTF-8, so the answer would fail. Escaped output keeps it a 422.
        body = json.dumps({"detail": jsonable_encoder(exc.errors())}, ensure_ascii=True)
        return Response(body, status_code=422, media_type="application/json")

    def find(table, key, what):
        with table_lock:
            if key not in table:
                raise HTTPException(404, f"This {what} does not exist any more")
            return table[key]

    def hold_target(target_id):
        with keep:
            target = find(targets, target_id, "file")
            target_users[target_id] = target_users.get(target_id, 0) + 1
            return target

    def release_target(target_id):
        with keep:
            users = target_users.get(target_id, 0) - 1
            if users > 0:
                target_users[target_id] = users
            else:
                target_users.pop(target_id, None)

    @contextmanager
    def using_target(target_id):
        target = hold_target(target_id)
        try:
            yield target
        finally:
            release_target(target_id)

    def engine_info():
        from roop.downloads import is_offline_mode

        return {"state": engine.state, "message": engine.message, "provider": engine.provider,
                "standalone": is_standalone(), "offline": is_offline_mode()}

    def take(source: Path):
        """One more upload with the content of a file that Recast has already."""
        file_id = uuid.uuid4().hex
        path = uploads / file_id / f"{file_id}{source.suffix.lower()}"
        path.parent.mkdir()
        try:
            if not os.access(source, os.W_OK):
                raise OSError   # a second name for a write-protected file could not be deleted
            os.link(source, path)  # takes no extra space
        except OSError:
            shutil.copyfile(source, path)
        return file_id, path

    def choose(selection: Selection):
        """The face sets and target faces the engine should use, in matching order."""
        if selection.options.mode == "selected":
            faces, chosen = [], []
            with table_lock:
                current_targets = tuple(targets.values())
            for item in selection.assignments:
                face = next((t.faces[item.face_id] for t in current_targets if item.face_id in t.faces), None)
                if face is None:
                    raise HTTPException(404, "This face does not exist any more")
                faces.append(face[0])
                chosen.append(find(sources, item.source_id, "source face").face_set)
            if not faces:
                raise HTTPException(422, "Choose which face to replace first")
            return chosen, faces
        if not selection.source_ids:
            raise HTTPException(422, "Add a source face first")
        return [find(sources, key, "source face").face_set for key in selection.source_ids], []

    def identify(found, known):
        """Return one tracked person id for every detected face, or report a broken engine result."""
        people = engine.people([face for face, _ in found], known)
        if not isinstance(people, list) or len(people) != len(found):
            raise EngineError("Face tracking did not identify every detected face. Find faces again.")
        return people

    def paints(target, wanted: list[Paint]):
        if len({one.person for one in wanted}) != len(wanted):
            raise HTTPException(422, "The same person is painted twice")
        return [engine.paint(find(target.people, one.person, "painted face"),
                             [(key.frame, [(s.kind, s.size, s.points) for s in key.strokes]) for key in one.keys])
                for one in wanted if any(key.strokes for key in one.keys)]

    # ── state ────────────────────────────────────────────────────────────────
    @app.get("/api/status")
    def status():
        info = {"engine": engine_info(), "gpu": None}
        if engine.state == "ready" and engine.provider == "CUDA":
            meters = getattr(app.state, "meters", None)
            readings = meters.read() if meters is not None else {}
            used, total = readings.get("vram_used"), readings.get("vram_total")
            if used is not None and total is not None:
                info["gpu"] = {
                    "name": readings.get("gpu_name") or "NVIDIA GPU",
                    "memory_used": int(used * GB), "memory_total": int(total * GB),
                }
            else:
                import torch
                free, total = torch.cuda.mem_get_info()
                info["gpu"] = {"name": torch.cuda.get_device_name(), "memory_used": total - free, "memory_total": total}
        return info

    @app.get("/api/desktop/health")
    def desktop_health():
        return {"ok": True, "version": VERSION, "engine_state": engine.state,
                "standalone": is_standalone(), "pid": os.getpid()}

    @app.get("/api/options")
    def options():
        return catalogue()

    # ── source faces ─────────────────────────────────────────────────────────
    @app.get("/api/sources")
    def list_sources():
        with table_lock:
            current = tuple(sources.values())
        return [source.info() for source in current]

    @app.post("/api/sources", status_code=201, openapi_extra=UPLOADS_OPENAPI)
    async def add_sources(request: Request):
        """Every face in a picture becomes a source; a .fsz file becomes one source."""
        engine.require_ready()
        phone = bool(request.scope.get("recast.phone"))     # only a phone is limited; not the person at the PC
        staged = await _TargetUploadStream(
            uploads, max_file_bytes={"*": MAX_PICTURE, ".fsz": MAX_FSZ_BYTES},
            max_total_bytes=MAX_IMPORT_BYTES if phone else math.inf,
            max_files=MAX_BATCH_FILES if phone else _TargetUploadStream.MAX_FILES,
            too_many_status=413, oversize_status=400,
        ).parse(request)

        def process():
            added = []
            for _, name, path in staged:
                added += read_sources(path, name)
            with table_lock:
                sources.update((source.id, source) for source in added)
            return [source.info() for source in added]

        try:
            return await asyncio.to_thread(process)
        finally:
            for _, _, path in staged:
                shutil.rmtree(path.parent, ignore_errors=True)

    def read_sources(path: Path, name):
        if path.suffix.lower() == ".fsz":
            found = engine.source_from_faceset(path)
        else:
            frame = read_image(path.read_bytes())
            if frame is None:
                raise MediaError(f"{name} is not a readable picture")
            found = engine.sources_from_image(frame)
        if not found:
            raise HTTPException(422, f"No face found in {name}")
        return [Source(name if len(found) == 1 else f"{name} · face {index + 1}", face_set, thumb)
                for index, (face_set, thumb) in enumerate(found)]

    def sources_from_file(path: Path, name):
        engine.require_ready()
        added = read_sources(path, name)
        with table_lock:
            sources.update((source.id, source) for source in added)
        return [source.info() for source in added]

    @app.put("/api/sources/order")
    def order_sources(order: Order):
        with table_lock:
            if sorted(order.ids) != sorted(sources):
                raise HTTPException(409, "The list of source faces has changed")
            ordered = [(key, sources[key]) for key in order.ids]
            sources.clear()
            sources.update(ordered)
        return list_sources()

    @app.get("/api/sources/{source_id}/thumb")
    def source_thumb(source_id: str):
        return Response(find(sources, source_id, "source face").thumb, media_type="image/jpeg")

    @app.delete("/api/sources/{source_id}", status_code=204)
    def delete_source(source_id: str):
        with table_lock:
            find(sources, source_id, "source face")
            del sources[source_id]

    @app.post("/api/sources/{source_id}/keep")
    def keep_source(source_id: str):
        """Keeps a face of the cast for the next starts, as a face set in the data folder."""
        with cast_lock:
            source = find(sources, source_id, "source face")
            key = source.faceset_id if source.faceset_id in facesets.sets else None
            if key is None:
                name = re.sub(r"\.(?:jpe?g|png|webp|bmp|tiff?|fsz)(?= · face \d+$|$)", "", source.name, flags=re.IGNORECASE)
                name = name.strip()[:60] or "Saved face"
                key = facesets.create(name, source.face_set.ref_images)
                source.name, source.faceset_id = name, key
            facesets.change(key, in_cast=True)
        publish_cast()
        return facesets.info(key)

    # ── targets ──────────────────────────────────────────────────────────────
    @app.get("/api/targets")
    def list_targets():
        with table_lock:
            current = tuple(targets.values())
        return [target.info() for target in current]

    @app.post("/api/targets", status_code=201, openapi_extra={"requestBody": {
        "required": True, "content": {"multipart/form-data": {"schema": {
            "type": "object", "required": ["files"],
            "properties": {"files": {"type": "array", "items": {"type": "string", "format": "binary"}}},
        }}}
    }})
    async def add_targets(request: Request):
        limits = {} if request.scope.get("recast.phone") else {"max_file_bytes": math.inf, "max_total_bytes": math.inf}
        staged = await _TargetUploadStream(uploads, allowed_extensions=media.IMAGES | media.VIDEOS, **limits).parse(request)
        pending = {path for _, _, path in staged}
        added = []
        try:
            engine.require_ready()
            for file_id, name, path in staged:
                hdr.begin(path)
                opening = asyncio.create_task(asyncio.to_thread(media.open_target, file_id, name, path, hub.publish))
                try:
                    while not opening.done():
                        await asyncio.sleep(0.1)
                        if await request.is_disconnected():
                            hdr.cancel(path)
                            await asyncio.gather(opening, return_exceptions=True)
                            raise MediaError(f"Adding {name} was stopped")
                    target = await opening
                except asyncio.CancelledError:
                    hdr.cancel(path)
                    await asyncio.gather(opening, return_exceptions=True)
                    raise
                finally:
                    hdr.finish(path)
                with table_lock:
                    targets[target.id] = target
                added.append(target.info())
                pending.remove(path)
            return added
        finally:
            for path in pending:
                shutil.rmtree(path.parent, ignore_errors=True)

    @app.post("/api/targets/{target_id}/copy", status_code=201)
    def copy_target(target_id: str):
        """The same file once more, so that it can be swapped in another way too."""
        with keep, table_lock:
            target = find(targets, target_id, "file")
            file_id, path = take(target.path)
            stem, ext = os.path.splitext(target.name)
            stem = re.sub(r" \(\d+\)$", "", stem)
            names = {t.name for t in targets.values()}
            name = next(n for i in range(2, 100000) if (n := f"{stem} ({i}){ext}") not in names)
            copy = replace(target, id=file_id, name=name, path=path, faces={}, people=dict(target.people))
            targets[copy.id] = copy
        return copy.info()

    @app.delete("/api/targets/{target_id}", status_code=204)
    def delete_target(target_id: str):
        with keep:
            target = find(targets, target_id, "file")
            if ctx.target_in_use(target) or app.state.jobs.uses(target) or app.state.editor.uses(target):
                raise HTTPException(409, "A job is still using this file")
            with table_lock:
                targets.pop(target_id, None)
        target.close()
        shutil.rmtree(target.path.parent, ignore_errors=True)

    @app.api_route("/api/targets/{target_id}/file", methods=["GET", "HEAD"])
    def target_file(target_id: str):
        target = hold_target(target_id)
        try:
            return _HeldFileResponse(target.path, media_type=mimetypes.guess_type(target.path.name)[0],
                                     on_close=lambda: release_target(target_id))
        except Exception:
            release_target(target_id)
            raise

    @app.get("/api/targets/{target_id}/times")
    def target_times(target_id: str):
        """Seconds at which each frame is shown, for a file that is not evenly timed; null for the others."""
        with using_target(target_id) as target:
            return target.times

    @app.get("/api/targets/{target_id}/frames/{index}")
    def target_frame(target_id: str, index: int, width: Annotated[int | None, Query(ge=16, le=4096)] = None):
        with using_target(target_id) as target:
            frame = target.frame(index)
        return Response(media.jpeg(frame, width), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/targets/{target_id}/faces")
    def target_faces(target_id: str, frame: Annotated[int, Query(ge=0)] = 0):
        """Find the faces in one frame, so they can be used in `assignments` or painted on.
        `person` stays the same for the same person in every frame of the file."""
        with using_target(target_id) as target:
            found, answer = engine.find_faces(target.frame(frame)), []
            for (face, thumb), person in zip(found, identify(found, target.people)):
                face_id = uuid.uuid4().hex
                target.faces[face_id] = (face, media.jpeg(thumb, 256), frame)
                answer.append({"id": face_id, "person": person, "box": [round(float(v), 1) for v in face.bbox[:4]],
                               "to_face": engine.square(face), "score": round(float(face.det_score), 3),
                               "thumb": f"/api/targets/{target_id}/faces/{face_id}/thumb"})
        return answer

    @app.get("/api/targets/{target_id}/faces/{face_id}/thumb")
    def target_face_thumb(target_id: str, face_id: str):
        return Response(find(find(targets, target_id, "file").faces, face_id, "face")[1], media_type="image/jpeg")

    # ── swapping ─────────────────────────────────────────────────────────────
    def _preview_client_key(request: Request):
        raw = (request.headers.get("x-recast-client") or "").strip()
        if not raw or len(raw) > 128:
            return None
        device = request.scope.get("recast.device")
        scope_id = f"phone:{device['id']}" if isinstance(device, dict) and device.get("id") else "local"
        return (scope_id, raw)

    @app.post("/api/preview", response_class=Response)
    async def preview(body: PreviewRequest, request: Request):
        """The chosen frame with the swap applied, as a JPEG."""
        request_started = time.perf_counter()
        with using_target(body.target_id) as target:
            face_sets, faces = choose(body)
            painted = paints(target, body.paint)
            if not 0 <= body.frame < target.frames:
                raise MediaError(f"This file has frames 0 to {target.frames - 1}")
        engine.require_ready()
        client_key = _preview_client_key(request)

        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def notify():
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake.set)

        ticket = engine.submit_preview(client_key, on_change=notify)
        try:
            target = hold_target(body.target_id)
        except Exception:
            engine.release_ticket(ticket)
            raise

        def cancelled_response():
            return JSONResponse({"detail": "Preview cancelled"}, 499)

        try:
            if ticket.state == "queued":
                if await request.is_disconnected():
                    engine.cancel_ticket(ticket, "abandoned")
                    return cancelled_response()

                async def watch_queued():
                    while not ticket.cancelled.is_set() and ticket.state == "queued":
                        if await request.is_disconnected():
                            engine.cancel_ticket(ticket, "abandoned")
                            return
                        await asyncio.sleep(0.005)

                watcher = asyncio.create_task(watch_queued())
                wait_wake = asyncio.create_task(wake.wait())
                deadline = time.monotonic() + 20.0
                try:
                    while ticket.state == "queued" and not ticket.cancelled.is_set():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            engine.cancel_ticket(ticket, "timeout")
                            raise EngineBusy("Recast is busy swapping. Wait for the job to finish, or stop it.")
                        done, _ = await asyncio.wait({wait_wake, watcher}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                        if wait_wake in done or watcher in done:
                            break
                finally:
                    watcher.cancel()
                    wait_wake.cancel()
                    await asyncio.gather(watcher, wait_wake, return_exceptions=True)

            if ticket.cancelled.is_set() or ticket.state != "granted":
                return cancelled_response()
            if await request.is_disconnected():
                engine.cancel_ticket(ticket, "abandoned")
                return cancelled_response()

            stop_watch = asyncio.Event()

            async def watch_running():
                while not stop_watch.is_set() and not ticket.cancelled.is_set():
                    if await request.is_disconnected():
                        engine.cancel_ticket(ticket, "abandoned")
                        return
                    await asyncio.sleep(0.01)

            run_watcher = asyncio.create_task(watch_running())

            def execute():
                if ticket.cancelled.is_set():
                    return None, None
                if not engine.lock.acquire(timeout=20):
                    raise EngineBusy("Recast is busy swapping. Wait for the job to finish, or stop it.")
                try:
                    if ticket.cancelled.is_set():
                        return None, None
                    engine._turn_held.active = True
                    try:
                        frame = None
                        for _ in range(1 + body.measure):
                            if ticket.cancelled.is_set():
                                return None, None
                            started = time.perf_counter()
                            raw = target.frame(body.frame)
                            if ticket.cancelled.is_set():
                                return None, None
                            decoded = time.perf_counter()
                            stages = dict.fromkeys(("analysis", "swap", "mask", "enhance", "composite"), 0.0)
                            frame = engine.preview(raw, body.options, face_sets, faces, painted, body.frame,
                                                   stage_timings=stages, cancelled=ticket.cancelled.is_set)
                            swapped = time.perf_counter()
                        if ticket.cancelled.is_set():
                            return None, None
                        content = media.jpeg(frame, quality=95)
                        ended = time.perf_counter()
                        # A measured preview is timed from its second pass, after the warm-up one.
                        total = ended - (started if body.measure else request_started)
                        timings = {"setup": 0.0 if body.measure else started - request_started,
                                   "decode": decoded - started, "engine": swapped - decoded, "encode": ended - swapped}
                        timings["other"] = max(0.0, total - sum(timings.values()))
                        timings["total"] = total
                        timings = {name: value * 1000 for name, value in timings.items()}
                        timings["stages"] = {name: value * 1000 for name, value in stages.items()}
                        return content, timings
                    finally:
                        engine._turn_held.active = False
                finally:
                    engine.lock.release()

            try:
                data, timings = await asyncio.to_thread(execute)
            finally:
                stop_watch.set()
                run_watcher.cancel()
                await asyncio.gather(run_watcher, return_exceptions=True)

            if data is None or ticket.cancelled.is_set():
                return cancelled_response()
            return Response(data, media_type="image/jpeg", headers={
                "X-Swap-Seconds": f"{timings['total'] / 1000:.3f}",
                "X-Stage-Timings": json.dumps(timings, separators=(",", ":"))})
        finally:
            engine.release_ticket(ticket)
            release_target(body.target_id)

    def find_job(job_id: str):
        with app.state.jobs.lock:
            if job_id not in app.state.jobs.jobs:
                raise HTTPException(404, "This job does not exist any more")
            return app.state.jobs.jobs[job_id]

    @app.get("/api/audits")
    def list_swap_audits(request: Request, response: Response, limit: Annotated[int, Query(ge=0, le=500)] = 50):
        """The newest records without their timelines. The page asks again and again, so a folder that has not
        changed is answered with 304 without opening one file."""
        tag = app.state.audit_store.tag(limit)
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "no-cache"})
        response.headers["ETag"], response.headers["Cache-Control"] = tag, "no-cache"
        return app.state.audit_store.list(limit, light=True)

    @app.post("/api/audits/{job_id}/export")
    def export_swap_audit(job_id: str):
        """Saves one audit as a file in the Downloads folder and shows it there. The desktop window gives no sign of
        a download of its own."""
        record = get_swap_audit(job_id)
        folder = app.state.downloads
        path = folder / f"recast-swap-audit-{record['id']}.json"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, ensure_ascii=False, indent=2), "utf-8")
        except OSError as exc:
            raise HTTPException(500, f"Could not save the audit to {folder}") from exc
        return {"path": str(path), "shown": media.show_in_folder(path)}

    @app.get("/api/audits/{job_id}")
    def get_swap_audit(job_id: str):
        try:
            record = app.state.audit_store.get(job_id)
        except ValueError as exc:
            raise HTTPException(404, "This swap audit does not exist") from exc
        if record is None:
            raise HTTPException(404, "This swap audit does not exist")
        return record

    @app.get("/api/audits/{job_id}/file")
    def download_swap_audit(job_id: str):
        """The audit as a JSON file. A plain link to it downloads on the phone too; a blob link does not reach the phone
        app's download listener, so the file was never saved there."""
        record = get_swap_audit(job_id)
        name = f"recast-swap-audit-{record['id']}.json"
        return Response(json.dumps(record, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/jobs")
    def list_jobs():
        with app.state.jobs.lock:
            current = tuple(app.state.jobs.jobs.values())
        return [job.info() for job in current]

    def make_job(request: JobRequest):
        face_sets, faces = choose(request)
        items = []
        for item in request.targets:
            target = find(targets, item.target_id, "file")
            end = target.frames if item.end is None else item.end
            if not item.start < end <= target.frames:
                raise HTTPException(422, f"{target.name} has {target.frames} frames, so {item.start} to {end} is not possible")
            items.append((target, item.start, end, paints(target, item.paint)))
        if len({target.id for target, *_ in items}) != len(items):
            raise HTTPException(422, "The same file is in this job twice")
        if request.draft and any(target.kind == "image" for target, *_ in items):
            raise HTTPException(422, "A draft is for videos. A photo is quick anyway")
        return Job(items, request.options, face_sets, faces, request.batch, "draft" if request.draft else "swap")

    @app.post("/api/jobs", status_code=202)
    def add_job(request: JobRequest):
        engine.require_ready()
        with keep:
            job = make_job(request)
            app.state.jobs.add(job)
        return job.info()

    @app.post("/api/jobs/batch", status_code=202)
    def add_jobs(request: JobBatch):
        """Several jobs, each with its own settings. Either all of them are added or none."""
        engine.require_ready()
        with keep:
            jobs = [make_job(item) for item in request.jobs]
            app.state.jobs.add(*jobs)
        return [job.info() for job in jobs]

    @app.put("/api/jobs/order")
    def order_jobs(order: Order):
        if not app.state.jobs.reorder(order.ids):
            raise HTTPException(409, "The queue has changed")
        return app.state.jobs.state()

    @app.get("/api/queue")
    def queue_state():
        return app.state.jobs.state()

    @app.put("/api/queue")
    def pause_queue(pause: Pause):
        app.state.jobs.pause(pause.paused, pause.now)
        return app.state.jobs.state()

    @app.post("/api/jobs/{job_id}/retry", status_code=202)
    def retry_job(job_id: str):
        """The same job again, with the settings it had."""
        old = find_job(job_id)
        return start_again(old, old.kind)

    @app.post("/api/jobs/{job_id}/full", status_code=202)
    def full_job(job_id: str):
        """What was tried as a draft, now for real."""
        old = find_job(job_id)
        if old.kind != "draft":
            raise HTTPException(409, "This job is not a draft")
        return start_again(old, "swap")

    def start_again(old, kind):
        engine.require_ready()
        if old.again:
            job = old.again()
            app.state.jobs.add(job)
            return job.info()
        if old.folder and not old.face_sets:
            try:
                load(old)
            except Exception:
                raise HTTPException(409, "This job's saved data cannot be loaded")
        with keep:
            items = []
            for target, start, end, item_paints in old.items:
                with table_lock:
                    current = targets.get(target.id)
                if current is None:
                    if not target.path.is_file():
                        raise HTTPException(409, "A file of this job has been removed")
                    current = target
                items.append((current, start, end, item_paints))
            job = Job(items, old.options, old.face_sets, old.target_faces, old.batch, kind, old.finish)
            app.state.jobs.add(job)
        return job.info()

    @app.post("/api/jobs/{job_id}/resume", status_code=202)
    def resume_job(job_id: str):
        engine.require_ready()
        job = find_job(job_id)
        if not app.state.jobs.resume(job) and not (job.resuming or job.state in ("queued", "running")):  # a second click is fine
            raise HTTPException(409, "This job cannot go on, because its saved files are missing")
        return job.info()

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def forget_job(job_id: str):
        if not app.state.jobs.forget(find_job(job_id)):
            raise HTTPException(409, "Stop this job first")

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        return find_job(job_id).info()

    @app.get("/api/jobs/{job_id}/audit")
    def live_job_audit(job_id: str):
        """The audit of a job while it runs: its stages, speeds, what holds it back and how long it still needs."""
        return job_audit(find_job(job_id))

    @app.get("/api/jobs/{job_id}/preview")
    def job_preview(job_id: str, v: Annotated[int, Query(ge=0)] = 0):
        job = find_job(job_id)
        path = app.state.jobs.preview_path(job, v)
        if not path or not path.is_file():
            raise HTTPException(404, "A completed video segment is not available yet")
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "video/mp4", filename=path.name,
                            content_disposition_type="inline", headers={"Cache-Control": "no-store"})

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = find_job(job_id)
        app.state.jobs.cancel(job)
        return job.info()

    # ── results ──────────────────────────────────────────────────────────────
    def result_path(name):
        path = saved.output / name
        try:
            root = saved.output.resolve(strict=True)
            resolved = path.resolve(strict=True)
            valid = (path.name == name and bool(RESULT_NAME.fullmatch(name)) and path.is_file()
                     and resolved.is_relative_to(root))
        except (OSError, RuntimeError, ValueError):
            valid = False
        if not valid:
            raise HTTPException(404, "This result does not exist any more")
        return path

    def result_files():
        folder = saved.output
        try:
            root = folder.resolve(strict=True)
            entries = list(folder.iterdir()) if folder.is_dir() else []
        except (OSError, RuntimeError):     # the page must still load, or the folder setting could not be changed
            logging.getLogger(__name__).warning("Could not list the results folder %s", folder, exc_info=True)
            return []
        files = []
        for path in entries:
            try:
                if (RESULT_NAME.fullmatch(path.name) and path.is_file()
                        and path.resolve(strict=True).is_relative_to(root)):
                    files.append(path)
            except (OSError, RuntimeError):     # one unreadable entry or link loop must not hide the rest
                continue
        return files

    @app.get("/api/results")
    def list_results():
        files = []
        for path in result_files():
            try:
                stat = path.stat()
                files.append((path, stat))
            except OSError:     # deleted, or not readable, since the list was read
                pass
        return [{"name": path.name, "size": stat.st_size, "created": stat.st_mtime,
                 "kind": "image" if path.suffix.lower() in media.IMAGES else "video",
                 "draft": RESULT_NAME.fullmatch(path.name)[1] == "draft"}
                for path, stat in sorted(files, key=lambda item: -item[1].st_mtime)]

    @app.delete("/api/results", status_code=204)
    def delete_results():
        with keep:
            if app.state.converter.uses_result():
                raise HTTPException(409, "A conversion is still using a result")
            close_all_opened()
            for path in result_files():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue

    @app.get("/api/results/{name}")
    def get_result(name: str, download: bool = False):
        path = result_path(name)
        return FileResponse(path, media_type=mimetypes.guess_type(name)[0], filename=name,
                            content_disposition_type="attachment" if download else "inline")

    opened = {}     # result name -> (when it was written, Target), the last few
    opened_lock = threading.RLock()

    def _close_opened_target(previous):
        try:
            previous.close()
        except Exception:
            pass
        try:
            uploads_root = uploads.resolve()
            if uploads_root in previous.path.resolve().parents:
                shutil.rmtree(previous.path.parent, ignore_errors=True)
        except OSError:
            pass

    def close_all_opened():
        with opened_lock:
            stale = list(opened.values())
            opened.clear()
        for _, previous in stale:
            _close_opened_target(previous)

    def _drop_opened(name):
        with opened_lock:
            entry = opened.pop(name, None)
        if entry is not None:
            _close_opened_target(entry[1])

    def open_result(name):
        path = result_path(name)
        try:
            written = path.stat().st_mtime_ns
        except OSError:
            raise HTTPException(404, "This result does not exist any more")
        stale = []
        with opened_lock:
            current = opened.get(name)
            if current is None or current[0] != written or current[1].path != path:
                if current is not None:
                    stale.append(current[1])
                opened[name] = written, media.open_target(name, name, path, hub.publish, uploads)
                while len(opened) > 20:
                    _, (_, previous) = opened.pop(next(iter(opened)))
                    stale.append(previous)
            target = opened[name][1]
        for previous in stale:
            _close_opened_target(previous)
        return target

    @app.get("/api/results/{name}/frames/{index}")
    def result_frame(name: str, index: int, width: Annotated[int | None, Query(ge=16, le=4096)] = None):
        return Response(media.jpeg(open_result(name).frame(index), width), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})

    @app.delete("/api/results/{name}", status_code=204)
    def delete_result(name: str):
        with keep:
            path = result_path(name)
            if app.state.converter.uses_result(path):
                raise HTTPException(409, "A conversion is still using this result")
            _drop_opened(name)
            try:
                path.unlink()
            except FileNotFoundError:
                raise HTTPException(404, "This result does not exist any more") from None
            except OSError:
                raise HTTPException(409, "This result is in use and cannot be deleted right now") from None

    @app.post("/api/results/{name}/use", status_code=201)
    def use_result(name: str):
        """Puts a result among the photos and videos, to swap or edit it further."""
        return open_copy(result_path(name), name)

    def open_copy(source: Path, name):
        file_id, path = take(source)
        try:
            target = media.open_target(file_id, name, path, hub.publish)
            with table_lock:
                targets[file_id] = target
        except Exception:
            shutil.rmtree(path.parent, ignore_errors=True)
            raise
        return target.info()

    # ── editor ───────────────────────────────────────────────────────────────
    @app.post("/api/editor/sounds", status_code=201, openapi_extra=UPLOADS_OPENAPI)
    async def add_sounds(request: Request):
        """Music or speech to put under a video. A video file gives its sound."""
        uploads_in = await _TargetUploadStream(
            uploads, allowed_extensions=SOUND_EXTENSIONS, max_file_bytes=MAX_SOUND_BYTES,
            max_total_bytes=MAX_SOUNDS_BYTES, max_files=MAX_EDITOR_SOUNDS,
            unsupported_status=415, too_many_status=413,
        ).parse(request)
        try:
            staged = []
            for file_id, name, path in uploads_in:
                info = await asyncio.to_thread(probe, str(path))
                if not info["audio"] or info["duration"] <= 0:
                    raise MediaError(f"{name} has no sound that can be read")
                staged.append((file_id, name, path, round(info["duration"], 2)))
            with table_lock:
                for file_id, name, path, _ in staged:
                    sounds[file_id] = (name, path)
            return [{"id": file_id, "name": name, "duration": duration}
                    for file_id, name, _, duration in staged]
        except BaseException:
            for _, _, path in uploads_in:
                shutil.rmtree(path.parent, ignore_errors=True)
            raise

    @app.get("/api/editor/sounds/{sound_id}/file")
    def sound_file(sound_id: str):
        path = find(sounds, sound_id, "sound")[1]
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0], filename=path.name,
                            content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    def check_part(part, target):
        end = target.frames if part.end is None else part.end
        if not part.start < end <= target.frames:
            raise HTTPException(422, f"{target.name} has {target.frames} frames, so {part.start} to {end} is not possible")
        return part.model_copy(update={"end": end})

    @app.post("/api/edits", status_code=202)
    def add_edit(edit: Edit):
        """Makes a new file from parts of others. The files themselves stay as they are."""
        with keep:
            used = {part.target_id: find(targets, part.target_id, "file") for part in edit.parts}
        photo = any(target.kind == "image" for target in used.values())
        if photo and len(edit.parts) > 1:
            raise HTTPException(422, "A photo can only be edited on its own")
        if photo != (edit.format in ("png", "jpg", "webp")):
            raise HTTPException(422, f"A {'photo' if photo else 'video'} cannot be saved as {edit.format}")
        edit = edit.model_copy(update={"parts": [check_part(part, used[part.target_id]) for part in edit.parts]})
        music = edit.music and find(sounds, edit.music.sound_id, "sound")[1]
        with keep:
            for target_id in used:
                find(targets, target_id, "file")
            return app.state.editor.add(edit, used, music).info()

    @app.get("/api/edits")
    def list_edits():
        with app.state.editor.lock:
            current = tuple(app.state.editor.jobs.values())
        return [job.info() for job in current]

    @app.post("/api/edits/{edit_id}/cancel")
    def cancel_edit(edit_id: str):
        with app.state.editor.lock:
            if edit_id not in app.state.editor.jobs:
                raise HTTPException(404, "This edit does not exist any more")
            job = app.state.editor.jobs[edit_id]
        app.state.editor.cancel(job)
        return job.info()

    @app.post("/api/editor/frame", status_code=201)
    def save_frame(request: FrameRequest):
        """One frame with the turn and crop of its part: as a photo in the results, as a new file to swap, or as source faces."""
        with using_target(request.part.target_id) as target:
            picture = change_picture(target.frame(request.frame), request.part)
        if request.to == "face":
            engine.require_ready()
            found = [Source(target.name, face_set, thumb) for face_set, thumb in engine.sources_from_image(picture)]
            if not found:
                raise HTTPException(422, "No face found in this frame")
            with table_lock:
                sources.update((source.id, source) for source in found)
            return {"sources": [source.info() for source in found]}
        stem = MADE.sub("", os.path.splitext(target.name)[0])
        with tempfile.TemporaryDirectory(dir=work) as folder:
            path = Path(folder) / "frame.png"
            write_picture(path, picture)
            if request.to == "target":
                return {"target": open_copy(path, f"{stem} frame {request.frame}.png")}
            return {"result": media.save_result(path, saved.output, f"{stem} edited {time.strftime('%Y%m%d-%H%M%S')}.png").name}

    # ── face sets ────────────────────────────────────────────────────────────
    def faceset(key):
        find(facesets.sets, key, "face set")
        return key

    def faceset_view(request: Request, info: dict):
        if request.scope.get("recast.phone"):
            return {key: value for key, value in info.items() if key != "folder"}
        return info

    @app.get("/api/facesets")
    def list_facesets(request: Request):
        return [faceset_view(request, item) for item in facesets.list()]

    @app.post("/api/facesets", status_code=201)
    def add_faceset(new: NewFaceset, request: Request):
        crops = find(sources, new.source_id, "source face").face_set.ref_images if new.source_id else []
        return faceset_view(request, facesets.info(facesets.create(new.name, crops)))

    @app.post("/api/facesets/import", status_code=201, openapi_extra=UPLOADS_OPENAPI)
    async def import_facesets(request: Request):
        """One new face set per .fsz file."""
        engine.require_ready()
        staged = await _TargetUploadStream(
            uploads, allowed_extensions={".fsz"}, max_file_bytes=MAX_FSZ_BYTES,
            max_total_bytes=MAX_IMPORT_BYTES, max_files=MAX_IMPORT_FILES,
            unsupported_status=422, too_many_status=413, oversize_status=400,
        ).parse(request)

        def process():
            found = []
            for _, filename, path in staged:
                stem, ext = media.clean_name(filename)
                content = path.read_bytes()
                crops = facesets.main_faces(stem + ext, content)
                if not crops:
                    raise HTTPException(422, f"No face found in {stem}{ext}")
                name, tags, favourite, note = read_about_meta(content, stem)
                found.append((name, crops, tags, favourite, note))
            return [faceset_view(request, facesets.info(facesets.create(*one))) for one in found]

        try:
            return await asyncio.to_thread(process)
        finally:
            for _, _, path in staged:
                shutil.rmtree(path.parent, ignore_errors=True)

    @app.patch("/api/facesets/{key}")
    def change_faceset(key: str, change: FacesetChange, request: Request):
        try:
            with facesets.lock:
                facesets.change(faceset(key), change.name, change.pictures, change.favourite, change.tags, change.note,
                                change.in_cast)
                new_name = facesets.sets[key]["name"] if change.name else None
                info = facesets.info(key)
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None
        if new_name is not None:
            with table_lock:
                for source in sources.values():
                    if source.faceset_id == key:
                        source.name = new_name
            publish_cast()
        if change.in_cast is not None:
            restore_cast()
            publish_cast()
        return faceset_view(request, info)

    @app.delete("/api/facesets/{key}", status_code=204)
    def delete_faceset(key: str):
        with facesets.lock:
            kept = facesets.sets[faceset(key)]["in_cast"]
            facesets.delete(key)
        if kept:    # a saved face that is deleted leaves the cast too
            drop_from_cast({key})

    @app.post("/api/facesets/{key}/open", status_code=204)
    def open_faceset_folder(key: str):
        folder = data / "facesets" / faceset(key)
        if not hasattr(os, "startfile"):
            raise HTTPException(501, f"Open this folder yourself: {folder}")
        try:
            os.startfile(folder)
        except FileNotFoundError:
            raise HTTPException(404, "This folder does not exist any more") from None
        except OSError:
            raise HTTPException(422, "This folder could not be opened") from None

    @app.post("/api/facesets/{key}/pictures", openapi_extra=UPLOADS_OPENAPI)
    async def add_faceset_pictures(key: str, request: Request):
        """Adds the largest face of each picture. `skipped` names the files without a face."""
        engine.require_ready()
        phone = bool(request.scope.get("recast.phone"))
        faceset(key)    # do not receive pictures for a set that is gone
        stream = _TargetUploadStream(
            uploads, max_file_bytes=MAX_PICTURE,
            max_total_bytes=MAX_IMPORT_BYTES if phone else math.inf,
            max_files=MAX_BATCH_FILES if phone else _TargetUploadStream.MAX_FILES,
            too_many_status=413, skip_oversize=True,
        )
        staged = await stream.parse(request)
        try:
            def process():
                crops, skipped = [], []
                for file_id, name, path in staged:
                    found = [] if file_id in stream.skipped else facesets.main_faces(name, path.read_bytes())
                    crops += found
                    if not found:
                        skipped.append(name or "file")
                with facesets.lock:
                    if crops:
                        facesets.add(faceset(key), crops)
                    info = facesets.info(faceset(key))
                return info, crops, skipped

            info, crops, skipped = await asyncio.to_thread(process)
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None
        finally:
            for _, _, path in staged:
                shutil.rmtree(path.parent, ignore_errors=True)
        return {"faceset": faceset_view(request, info), "added": len(crops), "skipped": skipped}

    @app.post("/api/facesets/{key}/faces")
    def add_faceset_face(key: str, found: FoundFace, request: Request):
        """Adds a face that /api/targets/{id}/faces has found in a photo or video."""
        with using_target(found.target_id) as target:
            face, _, frame = find(target.faces, found.face_id, "face")
            crop = crop_face(target.frame(frame), face, 0.5)
        facesets.add(faceset(key), [crop])
        return faceset_view(request, facesets.info(key))

    def _capture_faceset_angles(key: str, request: CaptureAngles, capture_job=None):
        """Sample spaced video frames and keep the clearest face crop per view."""
        import inspect
        import cv2
        import numpy as np
        from .engine import MAX_FACESET_IMAGES

        engine.require_ready()
        set_key = faceset(key)
        with facesets.lock:
            record = facesets.sets.get(set_key)
            if record is None:
                raise HTTPException(404, "This face set does not exist any more")
            remaining_slots = MAX_FACESET_IMAGES - len(record["pictures"])
        if remaining_slots <= 0:
            raise HTTPException(422, "This face set is full (200 pictures). Remove some pictures or create a new face set.")
        from .quality import measure, view_of
        best = {}
        views = ("front", "left", "right", "up", "down")
        scanned = 0
        timed_out, broken = False, None
        deadline = time.monotonic() + 35

        def normalized_embedding(face):
            for name in ("normed_embedding", "embedding"):
                raw = getattr(face, name, None)
                if raw is None:
                    continue
                try:
                    vector = np.asarray(raw, dtype=np.float64)
                    if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
                        continue
                    norm = float(np.linalg.norm(vector))
                    if norm > 1e-12:
                        return vector / norm
                except (TypeError, ValueError):
                    pass
            return None

        def cancelled():
            return capture_job is not None and capture_job.cancelled.is_set()

        seed_candidate = None
        with using_target(request.target_id) as target:
            if capture_job:
                capture_job.update("prepare", "Checking the selected face and video")
            if target.kind != "video" or target.frames < 2:
                raise HTTPException(422, "Choose a video with more than one frame")
            seed, _, seed_frame = find(target.faces, request.face_id, "face")
            seed_vector = normalized_embedding(seed)
            person = None
            if seed_vector is None:
                try:
                    identified = identify([(seed, None)], target.people)
                    if identified:
                        person = identified[0]
                except EngineBusy as exc:
                    raise HTTPException(409, "A swap is currently using the engine. Wait for it to finish or pause it, then try auto-capture again.") from exc
                except EngineError as exc:
                    broken = exc

            try:
                seed_picture = target.frame(seed_frame)
                seed_quality = measure(seed_picture, seed, identity=False)
                seed_crop = crop_face(seed_picture, seed, 0.5) if seed_quality is not None else None
                if seed_quality is not None and seed_crop is not None and seed_crop.size:
                    seed_view = view_of(seed_quality["yaw"], seed_quality["pitch"])
                    seed_score = seed_quality["sharp"] * seed_quality["light"] * seed_quality["size"]
                    seed_candidate = (seed_view, seed_score, seed_crop)
            except (cv2.error, IndexError, TypeError, ValueError, MediaError):
                pass

            sample_count = min(request.max_frames, target.frames)
            frames = set(int(value) for value in np.linspace(0, target.frames - 1, sample_count))
            if seed_frame not in frames:
                nearest = min(frames, key=lambda value: abs(value - seed_frame))
                frames.remove(nearest)
                frames.add(seed_frame)
            frames = sorted(frames)
            if capture_job:
                capture_job.update("scan", f"Sampling up to {len(frames)} spaced frames", scanned=0, total=len(frames))

            def on_skip(number):
                nonlocal scanned
                scanned += 1
                if capture_job:
                    capture_job.update("detect", f"Skipping unreadable video frame {number + 1}",
                                       scanned=scanned, total=len(frames))

            method = target.frames_at
            try:
                params = inspect.signature(method).parameters
                accepts = (any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()) or
                           {"deadline", "cancelled", "on_skip"}.issubset(params))
            except (TypeError, ValueError):
                accepts = False
            options = {"deadline": deadline, "cancelled": capture_job.cancelled.is_set if capture_job else None,
                       "on_skip": on_skip}
            frame_iter = method(frames, **options) if accepts else method(frames)

            for number, picture in frame_iter:
                if cancelled():
                    return {}
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                if capture_job:
                    capture_job.update("detect",
                        f"Detecting sampled frame {scanned + 1} of {len(frames)} (video frame {number + 1})",
                        total=len(frames))
                found = []
                try:
                    if cancelled():
                        return {}
                    found = engine.find_faces(picture)
                    if cancelled():
                        return {}
                except EngineBusy as exc:
                    raise HTTPException(409, "A swap is currently using the engine. Wait for it to finish or pause it, then try auto-capture again.") from exc
                except EngineError as exc:
                    broken = exc
                if cancelled():
                    return {}
                if time.monotonic() >= deadline:
                    scanned += 1
                    if capture_job:
                        capture_job.update("detect", f"Processed {scanned} of {len(frames)} sampled frames",
                                           scanned=scanned, total=len(frames))
                    timed_out = True
                    break
                if not found:
                    scanned += 1
                    if capture_job:
                        capture_job.update("detect", f"Processed {scanned} of {len(frames)} sampled frames",
                                           scanned=scanned, total=len(frames))
                    continue

                selected, comparable = [], []
                if seed_vector is not None:
                    for item in found:
                        vector = normalized_embedding(item[0])
                        if vector is not None and vector.shape == seed_vector.shape:
                            comparable.append((float(seed_vector @ vector), item))
                if comparable:
                    comparable.sort(key=lambda pair: pair[0], reverse=True)
                    if comparable[0][0] >= 0.35 and (len(comparable) == 1 or
                            comparable[0][0] - comparable[1][0] >= 0.05):
                        selected = [comparable[0][1]]
                else:
                    try:
                        if person is None:
                            identified = identify([(seed, None)], target.people)
                            if identified:
                                person = identified[0]
                        if person is not None:
                            if capture_job:
                                capture_job.update("identify",
                                    f"Matching detected faces to the selected person - sample {scanned + 1} of {len(frames)}")
                            people = identify(found, target.people)
                            selected = [item for item, who in zip(found, people) if who == person]
                    except EngineBusy as exc:
                        raise HTTPException(409, "A swap is currently using the engine. Wait for it to finish or pause it, then try auto-capture again.") from exc
                    except EngineError as exc:
                        broken = exc

                for face, _ in selected:
                    try:
                        quality = measure(picture, face, identity=False)
                        crop = crop_face(picture, face, 0.5) if quality is not None else None
                    except (cv2.error, IndexError, TypeError, ValueError):
                        continue
                    if quality is None or crop is None or not crop.size:
                        continue
                    if capture_job:
                        capture_job.update("rank", f"Ranking the clearest face angle - sample {scanned + 1} of {len(frames)}")
                    view = view_of(quality["yaw"], quality["pitch"])
                    score = quality["sharp"] * quality["light"] * quality["size"]
                    if view not in best or score > best[view][0]:
                        best[view] = (score, crop)
                scanned += 1
                if capture_job:
                    capture_job.update("detect", f"Processed {scanned} of {len(frames)} sampled frames",
                                       scanned=scanned, total=len(frames))
                if len(best) == len(views) and all(best[v][0] >= 0.58 for v in views):
                    if time.monotonic() >= deadline:
                        timed_out = True
                    break

            if time.monotonic() >= deadline:
                timed_out = True
            if cancelled():
                return {}
            if seed_candidate is not None:
                seed_view, seed_score, seed_crop = seed_candidate
                if seed_view not in best or seed_score > best[seed_view][0]:
                    best[seed_view] = (seed_score, seed_crop)

        if not best:
            if broken:
                raise broken
            raise HTTPException(422, "Recast could not find the selected person in the sampled frames. Try another clear part of the video.")

        with facesets.lock:
            record = facesets.sets.get(set_key)
            if record is None:
                raise HTTPException(404, "This face set does not exist any more")
            remaining_slots = MAX_FACESET_IMAGES - len(record["pictures"])
            if remaining_slots <= 0:
                raise HTTPException(422, "This face set is full (200 pictures). Remove some pictures or create a new face set.")
            available_views = [view for view in views if view in best]
            if len(available_views) > remaining_slots:
                keep = set(sorted(available_views, key=lambda view: best[view][0], reverse=True)[:remaining_slots])
                available_views = [view for view in available_views if view in keep]
            chosen = [best[view][1] for view in available_views]
            if capture_job:
                capture_job.update("save", f"Saving {len(chosen)} selected face angle(s)", scanned=scanned, total=len(frames))
            try:
                facesets.add(set_key, chosen)
            except EngineError as exc:
                raise HTTPException(422, str(exc)) from exc
            except (cv2.error, OSError, ValueError) as exc:
                traceback.print_exc()
                raise HTTPException(422, "Recast found the face angles but could not save them. Check the Recast details log.") from exc

        return {"faceset": facesets.info(set_key), "scanned": scanned, "added": len(chosen),
                "views": available_views, "missing": [view for view in views if view not in available_views],
                "timed_out": timed_out}

    @app.post("/api/facesets/{key}/capture-angles", status_code=202)
    def capture_faceset_angles(key: str, request: CaptureAngles):
        engine.require_ready()
        faceset(key)

        def work(job):
            try:
                return _capture_faceset_angles(key, request, job)
            except HTTPException:
                raise
            except EngineBusy as exc:
                raise HTTPException(409, "A swap is currently using the engine. Wait for it to finish or pause it, then try auto-capture again.") from exc
            except EngineError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:
                traceback.print_exc()
                raise HTTPException(500, "Face-angle capture hit an unexpected error. Check Recast's details log for the cause.") from exc

        try:
            job = app.state.capture_jobs.start(key, work)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        return job.info()

    @app.get("/api/facesets/{key}/capture-angles/{job_id}")
    def capture_faceset_angles_status(key: str, job_id: str, request: Request):
        faceset(key)
        job = app.state.capture_jobs.get(key, job_id)
        if job is None:
            raise HTTPException(404, "This face-angle capture no longer exists")
        info = job.info()
        result = info.get("result")
        if (request.scope.get("recast.phone") and isinstance(result, dict)
                and isinstance(result.get("faceset"), dict)):
            info["result"] = {**result, "faceset": faceset_view(request, result["faceset"])}
        return info

    @app.post("/api/facesets/{key}/capture-angles/{job_id}/cancel")
    def cancel_faceset_angles(key: str, job_id: str):
        faceset(key)
        job = app.state.capture_jobs.cancel(key, job_id)
        if job is None:
            raise HTTPException(404, "This face-angle capture no longer exists")
        return job.info()

    @app.get("/api/facesets/{key}/pictures/{picture}")
    def faceset_picture(key: str, picture: str, width: Annotated[int | None, Query(ge=16, le=4096)] = None):
        with facesets.lock:
            if picture not in find(facesets.sets, key, "face set")["pictures"]:
                raise HTTPException(404, "This picture does not exist any more")
            try:
                raw = facesets.file(key, picture).read_bytes()
            except OSError:
                raise HTTPException(404, "This picture does not exist any more") from None
        frame = read_image(raw)
        if frame is None:
            raise HTTPException(404, "This picture does not exist any more")
        return Response(media.jpeg(frame, width), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.delete("/api/facesets/{key}/pictures/{picture}")
    def delete_faceset_picture(key: str, picture: str, request: Request):
        try:
            with facesets.lock:
                if picture not in find(facesets.sets, key, "face set")["pictures"]:
                    raise HTTPException(404, "This picture does not exist any more")
                facesets.remove_picture(key, picture)
                info = facesets.info(key)
        except (KeyError, ValueError):
            raise HTTPException(404, "This picture does not exist any more") from None
        return faceset_view(request, info)

    @app.get("/api/facesets/{key}/file")
    def export_faceset(key: str):
        try:
            name, content = facesets.export(faceset(key))
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None
        return Response(content, media_type="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}"})

    @app.post("/api/facesets/{key}/use", status_code=201)
    def use_faceset(key: str):
        """Puts the face set among the source faces."""
        engine.require_ready()
        try:
            with facesets.lock:
                set_name = facesets.sets[faceset(key)]["name"]
            source = Source(set_name, *facesets.source(key), key)
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None
        with table_lock:
            sources[source.id] = source
        try:
            facesets.mark_used(key)
        except KeyError:
            pass
        return source.info()

    @app.post("/api/facesets/many")
    def change_many_facesets(change: FacesetMany):
        """One change to several sets: delete, tag, untag, favourite or unfavourite. Answers with the new list."""
        with facesets.lock:
            keys = [faceset(key) for key in dict.fromkeys(change.ids)]
            kept = {key for key in keys if facesets.sets.get(key, {}).get("in_cast")}
            facesets.many(keys, change.do, change.tag)
        if change.do == "delete" and kept:
            drop_from_cast(kept)
        return facesets.list()

    @app.post("/api/facesets/export")
    def export_facesets(chosen: FacesetIds):
        """One .zip with a .fsz file per set, written to a temp file and streamed."""
        try:
            path, name = facesets.export_many([faceset(key) for key in dict.fromkeys(chosen.ids)])
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None
        try:
            return FileResponse(path, media_type="application/zip", filename=name,
                                background=BackgroundTask(Path(path).unlink, missing_ok=True))
        except BaseException:
            Path(path).unlink(missing_ok=True)
            raise

    @app.post("/api/facesets/import/many", status_code=201, openapi_extra=UPLOADS_OPENAPI)
    async def import_many_facesets(request: Request):
        """.fsz files and .zip files of .fsz files. A file that cannot be read is named in `failed`; the rest still count."""
        engine.require_ready()
        staged = await _TargetUploadStream(uploads, max_file_bytes=math.inf, max_total_bytes=math.inf).parse(request)
        opened = []
        try:
            files = []
            for _, name, path in staged:
                file = path.open("rb")
                opened.append(file)
                files.append(SimpleNamespace(filename=name, file=file))
            made, failed = await asyncio.to_thread(facesets.import_many, files)
            return {"facesets": made, "failed": failed}
        finally:
            for file in opened:
                file.close()
            for _, _, path in staged:
                shutil.rmtree(path.parent, ignore_errors=True)

    @app.post("/api/facesets/{key}/copy", status_code=201)
    def copy_faceset(key: str):
        try:
            with facesets.lock:
                return facesets.info(facesets.copy(faceset(key)))
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None

    @app.post("/api/facesets/{key}/merge")
    def merge_faceset(key: str, merge: FacesetMerge):
        """Adds the pictures of another set; that set stays."""
        try:
            with facesets.lock:
                facesets.merge(faceset(key), faceset(merge.source))
                return facesets.info(key)
        except KeyError:
            raise HTTPException(404, "This face set does not exist any more") from None

    # ── presets, settings and housekeeping ───────────────────────────────────
    @app.get("/api/presets")
    def list_presets():
        return saved.presets

    @app.post("/api/presets", status_code=201)
    def add_preset(preset: PresetData):
        return saved.put_preset(preset)

    @app.put("/api/presets/{key}")
    def change_preset(key: str, preset: PresetData):
        try:
            return saved.put_preset(preset, key)
        except KeyError:
            raise HTTPException(404, "This preset does not exist any more") from None

    @app.delete("/api/presets/{key}", status_code=204)
    def delete_preset(key: str):
        saved.delete_preset(key)

    def settings_info():
        faster_wanted = bool(getattr(getattr(engine, "g", None), "tensorrt_wanted", False))
        note = faster_status()
        faster_can_remove = engine.state != "starting" and note != "on" and not faster_wanted
        return {**saved.settings.model_dump(), "output_folder": str(saved.output), "faster_installed": installer.installed(),
                "faster_busy": installer.busy(), "faster_note": note,
                "faster_can_remove": faster_can_remove}

    @app.get("/api/settings")
    def get_settings(request: Request):
        info = settings_info()
        if request.scope.get("recast.device"):
            info.update(output_dir="", output_folder="")
        return info

    @app.patch("/api/settings")
    def change_settings(patch: dict):
        try:
            saved.change(patch)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()[0]["msg"].removeprefix("Value error, "))
        except OSError:
            raise HTTPException(422, "This folder cannot be used")
        apply_settings()
        return settings_info()

    @app.post("/api/faster/install")
    def install_faster():
        if engine.state == "starting":
            raise HTTPException(409, "Wait for the engine to finish starting before installing the faster engine")
        if faster_status() == "on" or getattr(getattr(engine, "g", None), "tensorrt_wanted", False):
            raise HTTPException(409, "Restart Recast before changing the faster engine")
        try:
            installer.install()
        except OSError as exc:
            raise HTTPException(503, f"Could not start the faster engine installation: {exc}") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return settings_info()

    @app.post("/api/faster/remove")
    def remove_faster():
        if engine.state == "starting":
            raise HTTPException(409, "Wait for the engine to finish starting before removing the faster engine")
        if faster_status() == "on" or getattr(getattr(engine, "g", None), "tensorrt_wanted", False):
            raise HTTPException(409, "Choose CUDA and restart Recast before removing the faster engine")
        try:
            installer.remove()
        except OSError as exc:
            raise HTTPException(503, f"Could not start the faster engine removal: {exc}") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return settings_info()

    @app.get("/api/storage")
    def storage():
        results = result_files()
        result_bytes, result_count = 0, 0
        for path in results:
            try:
                result_bytes += path.stat().st_size
                result_count += 1
            except OSError:
                continue
        models_dir = Path(get_models_dir())
        try:
            free = shutil.disk_usage(data).free
        except OSError:
            free = 0
        return {"results": {"count": result_count, "bytes": result_bytes},
                "uploads": folder_size(uploads), "facesets": {**folder_size(data / "facesets"), "count": len(facesets.sets)},
                "models": folder_size(models_dir), "models_dir": str(models_dir),
                "models_free_bytes": models.models_free_bytes(models_dir), "free": free}

    @app.post("/api/open/{what}", status_code=204)
    def open_folder(what: Literal["results", "facesets", "models"]):
        folder = {"results": saved.output, "facesets": data / "facesets", "models": Path(get_models_dir())}[what]
        if not hasattr(os, "startfile"):
            raise HTTPException(501, f"Open this folder yourself: {folder}")
        try:
            os.startfile(folder)
        except FileNotFoundError:
            raise HTTPException(404, "This folder does not exist any more") from None
        except OSError:
            raise HTTPException(422, "This folder could not be opened") from None

    running_commit = commit()   # read at the start: an update changes the folder, not the server that already runs

    @app.get("/api/about")
    def about():
        def version(name):
            try:
                return metadata.version(name)
            except metadata.PackageNotFoundError:
                return None
        return {"version": VERSION, "commit": running_commit, "python": sys.version.split()[0], "torch": version("torch"),
                "onnxruntime": version("onnxruntime-gpu") or version("onnxruntime"), "provider": engine.provider}

    @app.get("/api/updates")
    def update_status():
        try:
            return updates.status()
        except UpdateError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/updates/history")
    def update_history():
        return updates.history()

    @app.post("/api/updates/check")
    def check_updates():
        try:
            return updates.check()
        except UpdateError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/updates/download")
    def download_update():
        try:
            return updates.start_download()
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/updates/install")
    def install_update():
        @contextmanager
        def install_guard():
            if not engine.lock.acquire(blocking=False):
                raise HTTPException(409, "Finish the current swap before installing a Recast update.")
            try:
                editor = app.state.editor
                converter_ = getattr(app.state, "converter", None)
                model_manager = getattr(app.state, "models", None)
                backups = getattr(app.state, "backups", None)
                jobs = app.state.jobs
                with ExitStack() as stack:
                    # In the order the rest of the app takes them (models → queue, queue → converter), or two could wait
                    # for each other for ever.
                    stack.enter_context(editor.lock)
                    if model_manager is not None:
                        stack.enter_context(model_manager.lock)
                    stack.enter_context(jobs.lock)
                    if converter_ is not None:
                        stack.enter_context(converter_.lock)
                    if backups is not None:
                        stack.enter_context(backups.lock)
                    if any(job.state in {"queued", "running"} for job in jobs.jobs.values()):
                        raise HTTPException(409, "Finish or cancel the current swap before installing a Recast update.")
                    if any(job.state in {"queued", "running"} for job in editor.jobs.values()):
                        raise HTTPException(409, "Finish or cancel the current edit before installing a Recast update.")
                    if converter_ is not None and any(job.state in {"queued", "running"}
                                                      for job in converter_.jobs.values()):
                        raise HTTPException(409, "Finish or cancel the current conversion before installing a Recast update.")
                    if model_manager is not None and any(
                            status.get("state") in {"waiting", "downloading", "building"}
                            for status in model_manager.downloads.values()):
                        raise HTTPException(409, "Finish or cancel model downloads before installing a Recast update.")
                    # Closing Recast would end the backup part-way; the next start empties its folder.
                    if backups is not None and any(item.state == "making" or item.busy for item in backups.items.values()):
                        raise HTTPException(409, "Wait for the backup to finish before installing a Recast update.")
                    yield
            finally:
                engine.lock.release()
        try:
            return updates.launch_installer(guard=install_guard)
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc

    # ── live events ──────────────────────────────────────────────────────────
    @app.websocket("/api/events")
    async def events(socket: WebSocket):
        await socket.accept()
        is_phone = bool(socket.scope.get("recast.phone") or socket.scope.get("recast.device"))
        client = asyncio.Queue()
        hub.clients.add(client)
        if is_phone:
            hub.phone_clients.add(client)

        async def send():
            hello_extras = {name: answer() for name, answer in ctx.hello.items()
                            if not (is_phone and name == "backup")}
            await socket.send_json({"type": "hello", "engine": engine_info(), "jobs": list_jobs(), "queue": queue_state(), "edits": list_edits(),
                                    **hello_extras})
            while True:
                await socket.send_json(await client.get())
        sender = asyncio.create_task(send())
        try:
            while True:
                await socket.receive_text()  # only to notice when the browser leaves
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(client)
            hub.phone_clients.discard(client)
            sender.cancel()

    ctx = Context(app, engine, data, saved, facesets, sources, targets, hub.publish, find, lambda path, name: open_copy(path, name),
                  sources_from_file, result_path, open_result)
    ctx.keep = keep
    ctx.table_lock = table_lock
    ctx.target_in_use = lambda target: bool(target_users.get(target.id, 0) or
                                            (getattr(app.state, "converter", None) and app.state.converter.uses(target)))
    ctx.restore_cast = restore_cast
    app.state.downloads = Path.home() / "Downloads"
    app.state.context = ctx     # for terminal.py
    for module in (quality, problems, night, files, remote, models, projects, backup, converter):
        module.add_routes(ctx)
    add_terminal_routes(ctx, terminal, engine_info)

    dist = ROOT / "web" / "dist"
    if dist.is_dir():
        @app.get("/pair", include_in_schema=False)
        def pair_page():
            """Where the QR code leads. The page finds the code behind the # of its address."""
            return FileResponse(dist / "index.html")

        from fastapi.staticfiles import StaticFiles
        mimetypes.add_type("application/vnd.android.package-archive", ".apk")   # else a phone may save it as a zip
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
