"""Recast's HTTP and WebSocket API. Everything lives under /api."""
import asyncio
import mimetypes
import os
import shutil
import threading
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import media
from .engine import Engine, EngineBusy, EngineError, read_image
from .jobs import Job, JobQueue
from .media import MediaError
from .options import SwapOptions, catalogue

ROOT = Path(__file__).resolve().parent.parent
MAX_PICTURE = 100 * 1024 * 1024


def is_local(host):
    """Only pages served from this computer may use the API. Without this check
    any website open in the browser could send requests to it."""
    try:
        name = urlsplit(f"//{host}").hostname or ""
    except ValueError:
        return False
    return name in ("127.0.0.1", "::1", "localhost") or name.endswith(".localhost")


def allowed(headers):
    origin = headers.get("origin")
    return is_local(headers.get("host", "")) and (origin is None or is_local(urlsplit(origin).netloc))


class LocalOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            if not allowed(headers):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": "Recast only accepts requests from this computer"}, 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class Hub:
    """Passes events from the job thread to every connected browser."""
    def __init__(self):
        self.loop, self.clients = None, set()

    def publish(self, event):
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._send, event)

    def _send(self, event):
        for client in self.clients:
            if client.qsize() < 500:
                client.put_nowait(event)


class Source:
    def __init__(self, name, face_set, thumb):
        self.id, self.name, self.face_set, self.thumb = uuid.uuid4().hex, name, face_set, media.jpeg(thumb, 256)

    def info(self):
        return {"id": self.id, "name": self.name, "pictures": len(self.face_set.faces),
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


class PreviewRequest(Selection):
    target_id: str
    frame: Annotated[int, Field(ge=0)] = 0


class JobTarget(BaseModel):
    target_id: str
    start: Annotated[int, Field(ge=0)] = 0
    end: Annotated[int, Field(ge=1)] | None = None  # exclusive


class JobRequest(Selection):
    targets: Annotated[list[JobTarget], Field(min_length=1, max_length=200)]


class Order(BaseModel):
    ids: list[str]


def create_app(engine=None, data_dir=None):
    engine = engine or Engine()
    data = Path(data_dir or os.environ.get("RECAST_DATA") or ROOT / "data")
    uploads, work, output = data / "uploads", data / "jobs", data / "output"
    hub, sources, targets = Hub(), {}, {}

    @asynccontextmanager
    async def lifespan(app):
        for folder in (uploads, work):  # left over from the last run, nothing refers to them any more
            shutil.rmtree(folder, ignore_errors=True)
        for folder in (uploads, work, output):
            folder.mkdir(parents=True, exist_ok=True)
        hub.loop = asyncio.get_running_loop()
        app.state.jobs = JobQueue(engine, work, output, hub.publish)

        def start():
            try:
                engine.start()
            except Exception:
                traceback.print_exc()
            hub.publish({"type": "engine", "engine": engine_info()})
        threading.Thread(target=start, name="engine-start", daemon=True).start()
        yield
        await asyncio.to_thread(app.state.jobs.close)

    app = FastAPI(title="Recast", lifespan=lifespan, docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(LocalOnly)

    @app.exception_handler(MediaError)
    async def media_error(_, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(EngineError)
    async def engine_error(_, exc):
        status = 409 if isinstance(exc, EngineBusy) else 503 if engine.state != "ready" else 422
        return JSONResponse({"detail": str(exc)}, status)

    def find(table, key, what):
        if key not in table:
            raise HTTPException(404, f"This {what} does not exist any more")
        return table[key]

    def engine_info():
        return {"state": engine.state, "message": engine.message, "provider": engine.provider}

    def store(upload: UploadFile, max_bytes=None):
        """Save an upload under a name of our own; its real name is only a label."""
        stem, ext = media.clean_name(upload.filename)
        file_id = uuid.uuid4().hex
        path = uploads / file_id / f"{file_id}{ext}"
        path.parent.mkdir()
        size = 0
        with open(path, "wb") as out:
            while chunk := upload.file.read(1024 * 1024):
                size += len(chunk)
                if max_bytes and size > max_bytes:
                    break
                out.write(chunk)
        if max_bytes and size > max_bytes:
            shutil.rmtree(path.parent, ignore_errors=True)
            raise MediaError(f"{stem}{ext} is too large")
        return file_id, stem + ext, path

    def choose(selection: Selection):
        """The face sets and target faces the engine should use, in matching order."""
        if selection.options.mode == "selected":
            faces, chosen = [], []
            for item in selection.assignments:
                face = next((t.faces[item.face_id] for t in targets.values() if item.face_id in t.faces), None)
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

    # ── state ────────────────────────────────────────────────────────────────
    @app.get("/api/status")
    def status():
        info = {"engine": engine_info(), "gpu": None}
        if engine.state == "ready" and engine.provider == "CUDA":
            import torch
            free, total = torch.cuda.mem_get_info()
            info["gpu"] = {"name": torch.cuda.get_device_name(), "memory_used": total - free, "memory_total": total}
        return info

    @app.get("/api/options")
    def options():
        return catalogue()

    # ── source faces ─────────────────────────────────────────────────────────
    @app.get("/api/sources")
    def list_sources():
        return [source.info() for source in sources.values()]

    @app.post("/api/sources", status_code=201)
    def add_sources(files: list[UploadFile]):
        """Every face in a picture becomes a source; a .fsz file becomes one source."""
        engine.require_ready()
        added = []
        for upload in files:
            _, name, path = store(upload, None if (upload.filename or "").lower().endswith(".fsz") else MAX_PICTURE)
            try:
                if path.suffix == ".fsz":
                    found = engine.source_from_faceset(path)
                else:
                    frame = read_image(path.read_bytes())
                    if frame is None:
                        raise MediaError(f"{name} is not a readable picture")
                    found = engine.sources_from_image(frame)
            finally:
                shutil.rmtree(path.parent, ignore_errors=True)
            if not found:
                raise HTTPException(422, f"No face found in {name}")
            added += [Source(name, face_set, thumb) for face_set, thumb in found]
        sources.update((source.id, source) for source in added)
        return [source.info() for source in added]

    @app.put("/api/sources/order")
    def order_sources(order: Order):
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
        find(sources, source_id, "source face")
        del sources[source_id]

    # ── targets ──────────────────────────────────────────────────────────────
    @app.get("/api/targets")
    def list_targets():
        return [target.info() for target in targets.values()]

    @app.post("/api/targets", status_code=201)
    def add_targets(files: list[UploadFile]):
        engine.require_ready()
        added = []
        for upload in files:
            file_id, name, path = store(upload)
            try:
                target = media.open_target(file_id, name, path)
            except Exception:
                shutil.rmtree(path.parent, ignore_errors=True)
                raise
            targets[target.id] = target
            added.append(target.info())
        return added

    @app.delete("/api/targets/{target_id}", status_code=204)
    def delete_target(target_id: str):
        target = find(targets, target_id, "file")
        if app.state.jobs.uses(target):
            raise HTTPException(409, "A job is still using this file")
        del targets[target_id]
        shutil.rmtree(target.path.parent, ignore_errors=True)

    @app.get("/api/targets/{target_id}/file")
    def target_file(target_id: str):
        target = find(targets, target_id, "file")
        return FileResponse(target.path, media_type=mimetypes.guess_type(target.path.name)[0])

    @app.get("/api/targets/{target_id}/frames/{index}")
    def target_frame(target_id: str, index: int, width: Annotated[int | None, Query(ge=16, le=4096)] = None):
        frame = find(targets, target_id, "file").frame(index)
        return Response(media.jpeg(frame, width), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/targets/{target_id}/faces")
    def target_faces(target_id: str, frame: Annotated[int, Query(ge=0)] = 0):
        """Find the faces in one frame, so they can be used in `assignments`."""
        target = find(targets, target_id, "file")
        found = []
        for face, thumb in engine.find_faces(target.frame(frame)):
            face_id = uuid.uuid4().hex
            target.faces[face_id] = (face, media.jpeg(thumb, 256))
            found.append({"id": face_id, "box": [round(float(v), 1) for v in face.bbox[:4]],
                          "score": round(float(face.det_score), 3), "thumb": f"/api/targets/{target_id}/faces/{face_id}/thumb"})
        return found

    @app.get("/api/targets/{target_id}/faces/{face_id}/thumb")
    def target_face_thumb(target_id: str, face_id: str):
        return Response(find(find(targets, target_id, "file").faces, face_id, "face")[1], media_type="image/jpeg")

    # ── swapping ─────────────────────────────────────────────────────────────
    @app.post("/api/preview", response_class=Response)
    def preview(request: PreviewRequest):
        """The chosen frame with the swap applied, as a JPEG."""
        target = find(targets, request.target_id, "file")
        face_sets, faces = choose(request)
        started = time.perf_counter()
        frame = engine.preview(target.frame(request.frame), request.options, face_sets, faces)
        return Response(media.jpeg(frame, quality=95), media_type="image/jpeg",
                        headers={"X-Swap-Seconds": f"{time.perf_counter() - started:.3f}"})

    @app.get("/api/jobs")
    def list_jobs():
        return [job.info() for job in app.state.jobs.jobs.values()]

    @app.post("/api/jobs", status_code=202)
    def add_job(request: JobRequest):
        engine.require_ready()
        face_sets, faces = choose(request)
        items = []
        for item in request.targets:
            target = find(targets, item.target_id, "file")
            end = target.frames if item.end is None else item.end
            if not item.start < end <= target.frames:
                raise HTTPException(422, f"{target.name} has {target.frames} frames, so {item.start} to {end} is not possible")
            items.append((target, item.start, end))
        if len({target.id for target, _, _ in items}) != len(items):
            raise HTTPException(422, "The same file is in this job twice")
        return app.state.jobs.add(Job(items, request.options, face_sets, faces)).info()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        return find(app.state.jobs.jobs, job_id, "job").info()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = find(app.state.jobs.jobs, job_id, "job")
        app.state.jobs.cancel(job)
        return job.info()

    # ── results ──────────────────────────────────────────────────────────────
    def result_path(name):
        path = output / name
        if path.name != name or path.parent != output or not path.is_file():
            raise HTTPException(404, "This result does not exist any more")
        return path

    @app.get("/api/results")
    def list_results():
        files = [(path, path.stat()) for path in output.iterdir() if path.is_file()]
        return [{"name": path.name, "size": stat.st_size, "created": stat.st_mtime,
                 "kind": "image" if path.suffix in media.IMAGES else "video"}
                for path, stat in sorted(files, key=lambda item: -item[1].st_mtime)]

    @app.get("/api/results/{name}")
    def get_result(name: str, download: bool = False):
        path = result_path(name)
        return FileResponse(path, media_type=mimetypes.guess_type(name)[0], filename=name,
                            content_disposition_type="attachment" if download else "inline")

    @app.delete("/api/results/{name}", status_code=204)
    def delete_result(name: str):
        result_path(name).unlink()

    # ── live events ──────────────────────────────────────────────────────────
    @app.websocket("/api/events")
    async def events(socket: WebSocket):
        await socket.accept()
        client = asyncio.Queue()
        hub.clients.add(client)

        async def send():
            await socket.send_json({"type": "hello", "engine": engine_info(), "jobs": list_jobs()})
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
            sender.cancel()

    dist = ROOT / "web" / "dist"
    if dist.is_dir():
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
