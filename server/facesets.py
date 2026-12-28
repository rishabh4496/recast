"""Face sets: several pictures of one person, kept in data/facesets/<id>/ as PNG files.

A set is exported as a .fsz file, a zip of those pictures that roop-unleashed can also read.
"""
import io
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

import cv2

from .engine import MAX_FACESET_IMAGES, EngineError, crop_face, read_image
from .media import clean_name
from .settings import read_json, write_json


class Facesets:
    def __init__(self, folder: Path, engine):
        self.folder, self.engine, self.lock, self.sets = folder, engine, threading.RLock(), {}
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.iterdir():
            info = read_json(path / "set.json", None)
            if isinstance(info, dict) and info.get("name"):
                info["pictures"] = [key for key in info.get("pictures", []) if self.file(path.name, key).is_file()]
                self.sets[path.name] = {"created": 0, "updated": 0, **info}

    def file(self, key, picture):
        return self.folder / key / f"{picture}.png"

    def info(self, key):
        data = self.sets[key]
        return {"id": key, "name": data["name"], "created": data["created"], "updated": data["updated"],
                "pictures": [{"id": p, "url": f"/api/facesets/{key}/pictures/{p}"} for p in data["pictures"]]}

    def list(self):
        return [self.info(key) for key in sorted(self.sets, key=lambda k: -self.sets[k]["updated"])]

    def _save(self, key):
        self.sets[key]["updated"] = time.time()
        write_json(self.folder / key / "set.json", self.sets[key])

    def create(self, name, crops=()):
        with self.lock:
            key = uuid.uuid4().hex
            (self.folder / key).mkdir(parents=True)
            self.sets[key] = {"name": name, "pictures": [], "created": time.time()}
            self.add(key, crops)
            return key

    def add(self, key, crops):
        with self.lock:
            pictures = self.sets[key]["pictures"]
            if len(pictures) + len(crops) > MAX_FACESET_IMAGES:
                raise EngineError(f"A face set can hold {MAX_FACESET_IMAGES} pictures")
            for crop in crops:
                picture = uuid.uuid4().hex
                self.file(key, picture).write_bytes(cv2.imencode(".png", crop)[1].tobytes())
                pictures.append(picture)
            self._save(key)

    def change(self, key, name=None, pictures=None):
        with self.lock:
            data = self.sets[key]
            if pictures is not None:
                if sorted(pictures) != sorted(data["pictures"]):
                    raise EngineError("The pictures of this face set have changed")
                data["pictures"] = list(pictures)
            data["name"] = name or data["name"]
            self._save(key)

    def remove_picture(self, key, picture):
        with self.lock:
            self.sets[key]["pictures"].remove(picture)
            self.file(key, picture).unlink(missing_ok=True)
            self._save(key)

    def delete(self, key):
        with self.lock:
            del self.sets[key]
            shutil.rmtree(self.folder / key, ignore_errors=True)

    def main_faces(self, name, data: bytes):
        """Crops of the largest face in a picture, or of every picture in a .fsz file."""
        if Path(name).suffix.lower() == ".fsz":
            return [crop_face(frame, face, 0.5) for face, frame in self.engine.read_faceset(io.BytesIO(data))]
        frame = read_image(data)
        found = self.engine.main_face(frame) if frame is not None else None
        return [crop_face(frame, found, 0.5)] if found is not None else []

    def source(self, key):
        """(face set, thumbnail) for swapping."""
        with self.lock:
            files = [self.file(key, picture) for picture in self.sets[key]["pictures"]]
        frames = [frame for frame in (read_image(file.read_bytes()) for file in files) if frame is not None]
        found = self.engine.source_from_pictures(frames)
        if not found:
            raise EngineError("Add at least one picture with a clear face first")
        return found[0]

    def export(self, key):
        """(file name, bytes) of a .fsz file."""
        with self.lock:
            data, out = self.sets[key], io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:  # PNGs do not get smaller
                for number, picture in enumerate(data["pictures"], 1):
                    archive.write(self.file(key, picture), f"{number:03}.png")
        name = re.sub(r"\s+", " ", clean_name(f"{data['name']}.fsz")[0])
        return f"{name}.fsz", out.getvalue()
