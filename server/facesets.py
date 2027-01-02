"""Face sets: several pictures of one person, kept in data/facesets/<id>/ as PNG files.

A set is exported as a .fsz file, a zip of those pictures that roop-unleashed can also read. Next to them lies
recast.json with the name and tags, which other programs leave alone. Files without it are read just as well:
who the person is always comes from the pictures, with the method of today (roop/identity.py).
Its set.json also keeps what the user added: favourite, tags, note, when it was last used, the last picture check, and whether it is kept in the cast: such a set
is in the studio again at every start.
"""
import hashlib
import io
import json
import lzma
import math
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
import zlib
from pathlib import Path

import cv2

from .engine import MAX_FACESET_IMAGES, EngineError, crop_face, read_image
from .media import clean_name
from .settings import read_json, write_json

MAX_TAGS, MAX_TAG, MAX_NOTE = 12, 24, 500
GOOD, OK = 70, 40          # a picture check score from which a set counts as good, and as ok; below OK it needs work
MAX_FSZ_BYTES = 300 * 1024 * 1024        # one .fsz file, as uploaded
MAX_IMPORT_FILES = 300                   # .fsz files in one upload, also inside .zip files
MAX_IMPORT_BYTES = 2 * 1024 ** 3         # all .fsz files of one upload, unpacked
PICTURE_ID = re.compile(r"[0-9a-f]{32}")
ABOUT, FSZ_FORMAT, MAX_ABOUT = "recast.json", 2, 64 * 1024   # format 1 is the plain zip of pictures


def clean_tags(values):
    """Tags trimmed and without doubles (ignoring case). Raises ValueError for bad input."""
    if not isinstance(values, list) or len(values) > MAX_TAGS:
        raise ValueError(f"A face set can have up to {MAX_TAGS} tags")
    tags = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("A tag must be text")
        text = " ".join(value.split())
        if not 0 < len(text) <= MAX_TAG:
            raise ValueError(f"A tag can be 1 to {MAX_TAG} characters")
        if text.lower() not in (tag.lower() for tag in tags):
            tags.append(text)
    return tags


def number(value):
    """A time or a size from a set file: a finite number, or 0 for anything else."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0.0


def fingerprint(pictures):
    """Tells whether the pictures of a set are still the same, in the same order."""
    return hashlib.sha256("\n".join(pictures).encode()).hexdigest()[:16]


def grade_of(score):
    return "good" if score >= GOOD else "ok" if score >= OK else "poor"


def meta(info):
    """The fields a set carries besides its pictures and name. Old set files and damaged ones get plain defaults."""
    try:
        tags = clean_tags(info.get("tags", []))
    except ValueError:
        tags = []
    note = info.get("note")
    quality = info.get("quality")
    valid = (isinstance(quality, dict) and isinstance(quality.get("score"), (int, float))
             and not isinstance(quality.get("score"), bool) and math.isfinite(quality.get("score"))
             and 0 <= quality["score"] <= 100 and quality.get("grade") in ("good", "ok", "poor")
             and isinstance(quality.get("fingerprint"), str)
             and isinstance(quality.get("checked"), (int, float))
             and not isinstance(quality.get("checked"), bool) and math.isfinite(quality.get("checked")))
    return {
        "created": number(info.get("created")), "updated": number(info.get("updated")),
        "favourite": info.get("favourite") is True, "in_cast": info.get("in_cast") is True, "tags": tags,
        "note": note[:MAX_NOTE] if isinstance(note, str) else "", "used": number(info.get("used")),
        "quality": {"score": number(quality["score"]), "grade": quality["grade"], "checked": number(quality["checked"]),
                    "fingerprint": quality["fingerprint"]} if valid else None,
    }


def export_name(name, taken):
    """A file name for a set that is not in `taken` yet (ignoring case). Adds ` (2)` and so on when it is."""
    base = re.sub(r"\s+", " ", clean_name(f"{name}.fsz")[0])
    candidate, number_ = base, 2
    while candidate.lower() in taken:
        candidate, number_ = f"{base} ({number_})", number_ + 1
    taken.add(candidate.lower())
    return f"{candidate}.fsz"


def write_fsz(file, data, pictures):
    """`pictures` are the files of the set `data`, in order."""
    note = data.get("note")
    about = {
        "format": "recast-faceset",
        "version": FSZ_FORMAT,
        "name": data["name"],
        "tags": data["tags"],
        "favourite": data.get("favourite") is True,
        "note": note.strip()[:MAX_NOTE] if isinstance(note, str) else "",
    }
    with zipfile.ZipFile(file, "w", zipfile.ZIP_STORED) as archive:  # PNGs do not get smaller
        archive.writestr(ABOUT, json.dumps(about, ensure_ascii=False))
        for number, picture in enumerate(pictures, 1):
            archive.write(picture, f"{number:03}.png")


def read_about_meta(data: bytes, stem):
    """(name, tags, favourite, note) for the set in a .fsz file called `stem`. The name inside the file only gives back
    what a file name cannot hold: a file that was renamed keeps its new name. Older files have no recast.json."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.getinfo(ABOUT).file_size > MAX_ABOUT:
                return stem[:60], [], False, ""
            about = json.loads(archive.read(ABOUT))
        name, tags = about.get("name"), clean_tags(about.get("tags", []))
        favourite = about.get("favourite") is True
        raw_note = about.get("note")
        note = raw_note.strip()[:MAX_NOTE] if isinstance(raw_note, str) else ""
        same = isinstance(name, str) and name.strip() and export_name(name, set()) == f"{stem}.fsz"
        return (" ".join(name.split()) if same else stem)[:60], tags, favourite, note
    except (KeyError, ValueError, AttributeError, zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        return stem[:60], [], False, ""


def read_about(data: bytes, stem):
    """(name, tags) for the set in a .fsz file called `stem`."""
    name, tags, _, _ = read_about_meta(data, stem)
    return name, tags


def fsz_files(filename, file, max_files=None, max_bytes=None):
    """(name, bytes) of each face set in an upload: the .fsz file itself, or every .fsz inside a .zip.
    Sizes and counts are checked from the zip headers before anything is read. Yields one file at a time."""
    file_limit = MAX_IMPORT_FILES if max_files is None else max_files
    byte_limit = MAX_IMPORT_BYTES if max_bytes is None else max_bytes
    stem, ext = clean_name(filename)
    if ext == ".fsz":
        if file_limit < 1:
            raise EngineError(f"An upload can hold up to {MAX_IMPORT_FILES} face sets, {MAX_IMPORT_BYTES // 1024 ** 3} GB unpacked")
        data = file.read(min(MAX_FSZ_BYTES, max(0, byte_limit)) + 1)
        if len(data) > MAX_FSZ_BYTES:
            raise EngineError("This faceset is too large")
        if len(data) > byte_limit:
            raise EngineError(f"An upload can hold up to {MAX_IMPORT_FILES} face sets, {MAX_IMPORT_BYTES // 1024 ** 3} GB unpacked")
        yield f"{stem}{ext}", data
        return
    if ext != ".zip":
        raise EngineError(f"{stem}{ext} is not a .fsz or .zip file")
    spool = tempfile.TemporaryFile()   # an upload is a SpooledTemporaryFile, which zipfile cannot read entries from
    copied = 0
    try:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            copied += len(chunk)
            if copied > MAX_IMPORT_BYTES or copied > byte_limit:
                raise EngineError("This zip file is too large")
            spool.write(chunk)
        spool.seek(0)
        try:
            archive = zipfile.ZipFile(spool)
        except zipfile.BadZipFile:
            raise EngineError("This is not a valid zip file")
    except BaseException:
        spool.close()
        raise
    with archive, spool:
        entries = []
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir() or not name.lower().endswith(".fsz"):
                continue
            if name.startswith("/") or ".." in name.split("/") or ":" in name:
                raise EngineError("The zip file has a name that is not safe")
            if info.file_size > MAX_FSZ_BYTES:
                raise EngineError("A faceset in this zip is too large")
            entries.append(info)
        if len(entries) > file_limit or sum(info.file_size for info in entries) > byte_limit:
            raise EngineError(f"A zip can hold up to {file_limit} face sets, {MAX_IMPORT_BYTES // 1024 ** 3} GB unpacked")
        if not entries:
            raise EngineError("No .fsz face set in this zip file")
        for info in entries:
            member = None
            try:
                member = archive.open(info)
                data = member.read(min(MAX_FSZ_BYTES, max(0, byte_limit)) + 1)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError,
                    EOFError, ValueError, lzma.LZMAError, zlib.error) as error:
                raise EngineError("A faceset in this zip cannot be read") from error
            finally:
                close = getattr(member, "close", None)
                if close is not None:
                    close()
            if len(data) > MAX_FSZ_BYTES:
                raise EngineError("A faceset in this zip is too large")
            if len(data) > byte_limit:
                raise EngineError(f"An upload can hold up to {MAX_IMPORT_FILES} face sets, {MAX_IMPORT_BYTES // 1024 ** 3} GB unpacked")
            yield clean_name(info.filename.split("/")[-1])[0] + ".fsz", data


class Facesets:
    def __init__(self, folder: Path, engine):
        self.folder, self.engine, self.lock, self.sets = folder, engine, threading.RLock(), {}
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.iterdir():
            self.load(path.name)

    def file(self, key, picture):
        return self.folder / key / f"{picture}.png"

    def load(self, key) -> bool:
        """Reads folder/<key>/set.json again into self.sets. False when the folder or set.json is gone; the key is then dropped."""
        with self.lock:
            info = read_json(self.folder / key / "set.json", None)
            if not (isinstance(info, dict) and isinstance(info.get("name"), str) and info["name"].strip()):
                self.sets.pop(key, None)
                return False
            pictures = info.get("pictures") if isinstance(info.get("pictures"), list) else []
            pictures = [p for p in pictures if isinstance(p, str) and PICTURE_ID.fullmatch(p) and self.file(key, p).is_file()]
            self.sets[key] = {**info, **meta(info), "name": info["name"], "pictures": pictures}
            return True

    def info(self, key):
        with self.lock:
            data = self.sets[key]
            return {"id": key, "name": data["name"], "created": data["created"], "updated": data["updated"],
                    "favourite": data["favourite"], "tags": list(data["tags"]), "note": data["note"], "used": data["used"],
                    "quality": self._quality(data), "in_cast": data["in_cast"], "folder": str(self.folder / key),
                    "pictures": [{"id": p, "url": f"/api/facesets/{key}/pictures/{p}"} for p in data["pictures"]]}

    def _quality(self, data):
        """The last picture check, only while the pictures are still the same."""
        quality = data["quality"]
        if quality is None or quality["fingerprint"] != fingerprint(data["pictures"]):
            return None
        return {"score": quality["score"], "grade": quality["grade"], "checked": quality["checked"]}

    def list(self):
        with self.lock:
            return [self.info(key) for key in sorted(self.sets, key=lambda k: -self.sets[k]["updated"])]

    def _save(self, key, touch=True):
        """`touch` says that the pictures or the name changed: only then does `updated` move."""
        if touch:
            self.sets[key]["updated"] = time.time()
        write_json(self.folder / key / "set.json", self.sets[key])

    def create(self, name, crops=(), tags=(), favourite=False, note=""):
        with self.lock:
            key = uuid.uuid4().hex
            (self.folder / key).mkdir(parents=True)
            self.sets[key] = {"name": name, "pictures": [],
                              **meta({"created": time.time(), "tags": list(tags), "favourite": favourite is True,
                                      "note": note.strip() if isinstance(note, str) else ""})}
            try:
                self.add(key, crops)
            except BaseException:
                self.sets.pop(key, None)
                shutil.rmtree(self.folder / key, ignore_errors=True)
                raise
            return key

    def add(self, key, crops):
        with self.lock:
            pictures = self.sets[key]["pictures"]
            if len(pictures) + len(crops) > MAX_FACESET_IMAGES:
                raise EngineError(f"A face set can hold {MAX_FACESET_IMAGES} pictures")
            original = list(pictures)
            made = []
            try:
                for crop in crops:
                    ok, encoded = cv2.imencode(".png", crop)
                    if not ok:
                        raise EngineError("A captured face picture could not be encoded")
                    picture = uuid.uuid4().hex
                    made.append(picture)
                    self.file(key, picture).write_bytes(encoded.tobytes())
                pictures.extend(made)
                self._save(key)
            except BaseException:
                self.sets[key]["pictures"] = original
                for picture in made:
                    self.file(key, picture).unlink(missing_ok=True)
                raise

    def change(self, key, name=None, pictures=None, favourite=None, tags=None, note=None, in_cast=None):
        with self.lock:
            data = self.sets[key]
            touch = False
            if pictures is not None:
                if sorted(pictures) != sorted(data["pictures"]):
                    raise EngineError("The pictures of this face set have changed")
                touch = list(pictures) != data["pictures"]
                data["pictures"] = list(pictures)
            if name and name != data["name"]:
                data["name"], touch = name, True
            if favourite is not None:
                data["favourite"] = favourite
            if tags is not None:
                data["tags"] = list(tags)
            if note is not None:
                data["note"] = note.strip()
            if in_cast is not None:
                data["in_cast"] = in_cast
            self._save(key, touch)

    def kept(self):
        """The ids of the sets that belong to the cast, oldest first."""
        with self.lock:
            return sorted((key for key, data in self.sets.items() if data["in_cast"] and data["pictures"]),
                          key=lambda key: (self.sets[key]["created"], key))

    def mark_used(self, key):
        with self.lock:
            self.sets[key]["used"] = time.time()
            self._save(key, touch=False)

    def remember_quality(self, key, summary):
        """Keeps a finished picture check while the pictures stay the same. Gives the summary back unchanged."""
        with self.lock:
            data = self.sets.get(key)
            if data is not None and [p["id"] for p in summary.get("pictures", [])] == data["pictures"]:
                data["quality"] = {"score": summary["score"], "grade": grade_of(summary["score"]), "checked": time.time(),
                                   "fingerprint": fingerprint(data["pictures"])}
                self._save(key, touch=False)
        return summary

    def many(self, keys, do, tag=None):
        """One change to several sets. Nothing changes unless every set can take it."""
        with self.lock:
            if any(key not in self.sets for key in keys):
                raise EngineError("A face set was removed meanwhile. Nothing was changed")
            if do in ("tag", "untag"):
                for key in keys:
                    if do == "tag" and tag.lower() not in (t.lower() for t in self.sets[key]["tags"]) and len(self.sets[key]["tags"]) >= MAX_TAGS:
                        raise EngineError(f"A face set can have up to {MAX_TAGS} tags")
            if do == "delete":
                for key in keys:
                    self.delete(key)
                return
            for key in keys:
                data = self.sets[key]
                if do == "tag":
                    data["tags"] = clean_tags([*data["tags"], tag])
                elif do == "untag":
                    data["tags"] = [t for t in data["tags"] if t.lower() != tag.lower()]
                else:
                    data["favourite"] = do == "favourite"
                self._save(key, touch=False)

    def remove_picture(self, key, picture):
        with self.lock:
            pictures = self.sets[key]["pictures"]
            original = list(pictures)
            pictures.remove(picture)
            try:
                self._save(key)
            except BaseException:
                self.sets[key]["pictures"] = original
                raise
            self.file(key, picture).unlink(missing_ok=True)

    def delete(self, key):
        with self.lock:
            # set.json goes first: if the folder cannot be fully removed, the set still does not come back at the next start
            (self.folder / key / "set.json").unlink(missing_ok=True)
            del self.sets[key]
            shutil.rmtree(self.folder / key, ignore_errors=True)

    def copy(self, key):
        """A new set with the same pictures, tags and note. Returns its id. On an error nothing is left behind."""
        with self.lock:
            data, new = self.sets[key], uuid.uuid4().hex
            (self.folder / new).mkdir(parents=True)
            self.sets[new] = {"name": f"{data['name'][:50]} (copy)", "pictures": [],
                              **meta({"created": time.time(), "tags": data["tags"], "note": data["note"]})}
            try:
                self._copy_pictures(new, key, data["pictures"])
                self._save(new)
            except BaseException:
                self.delete(new)
                raise
            return new

    def merge(self, key, other):
        """Adds the pictures of the set `other` to this one. `other` stays as it is."""
        with self.lock:
            if key == other:
                raise EngineError("Choose another face set to merge in")
            mine, theirs = self.sets[key]["pictures"], self.sets[other]["pictures"]
            if len(mine) + len(theirs) > MAX_FACESET_IMAGES:
                raise EngineError(f"A face set can hold {MAX_FACESET_IMAGES} pictures")
            before = len(mine)
            self._copy_pictures(key, other, theirs)
            try:
                self._save(key)
            except BaseException:
                added = self.sets[key]["pictures"][before:]
                del self.sets[key]["pictures"][before:]
                for picture in added:
                    self.file(key, picture).unlink(missing_ok=True)
                raise

    def _copy_pictures(self, key, source, pictures):
        """Copies the picture files of `source` into `key`. A picture whose file is gone is skipped. If a copy fails,
        the files made so far are removed and the list of `key` is not changed."""
        made = []
        try:
            for picture in pictures:
                if not self.file(source, picture).is_file():
                    continue
                new = uuid.uuid4().hex
                made.append(new)
                shutil.copyfile(self.file(source, picture), self.file(key, new))
        except BaseException:
            for new in made:
                self.file(key, new).unlink(missing_ok=True)
            raise
        self.sets[key]["pictures"].extend(made)

    def main_faces(self, name, data: bytes):
        """Crops of the largest face in a picture, or of every picture in a .fsz file."""
        if Path(name).suffix.lower() == ".fsz":
            return [crop_face(frame, face, 0.5) for face, frame in self.engine.read_faceset(io.BytesIO(data))]
        frame = read_image(data)
        found = self.engine.main_face(frame) if frame is not None else None
        return [crop_face(frame, found, 0.5)] if found is not None else []

    def import_many(self, uploads):
        """One new set per .fsz file, also those inside .zip files. A file that cannot be read is named in `failed`."""
        made, failed = [], []
        files_left, bytes_left = MAX_IMPORT_FILES, MAX_IMPORT_BYTES
        for upload in uploads:
            label = "".join(clean_name(upload.filename or "file"))
            if files_left <= 0 or bytes_left <= 0:
                failed.append({"name": label, "why": f"An upload can hold up to {MAX_IMPORT_FILES} face sets, {MAX_IMPORT_BYTES // 1024 ** 3} GB unpacked"})
                continue
            try:
                for name, data in fsz_files(upload.filename or "", upload.file, max_files=files_left, max_bytes=bytes_left):
                    files_left -= 1
                    bytes_left -= len(data)
                    try:
                        crops = self.main_faces(name, data)
                    except (EngineError, OSError, ValueError, cv2.error) as error:
                        failed.append({"name": name, "why": str(error) or "This faceset cannot be read"})
                        continue
                    if not crops:
                        failed.append({"name": name, "why": "No face found"})
                    elif len(crops) > MAX_FACESET_IMAGES:
                        failed.append({"name": name, "why": f"More than {MAX_FACESET_IMAGES} pictures"})
                    else:
                        title, tags, favourite, note = read_about_meta(data, clean_name(name)[0])
                        made.append(self.create(title, crops, tags, favourite=favourite, note=note))
            except EngineError as error:
                failed.append({"name": label, "why": str(error)})
        with self.lock:
            return [self.info(key) for key in made if key in self.sets], failed

    def source(self, key):
        """(face set, thumbnail) for swapping."""
        with self.lock:
            files = [self.file(key, picture) for picture in self.sets[key]["pictures"]]
        frames = []
        for file in files:
            try:
                frame = read_image(file.read_bytes())
            except OSError:
                continue
            if frame is not None:
                frames.append(frame)
        found = self.engine.source_from_pictures(frames)
        if not found:
            raise EngineError("Add at least one picture with a clear face first")
        return found[0]

    def export(self, key):
        """(file name, bytes) of a .fsz file."""
        with self.lock:
            data, out = self.sets[key], io.BytesIO()
            try:
                write_fsz(out, data, [self.file(key, picture) for picture in data["pictures"]])
            except FileNotFoundError:
                raise EngineError("A face set changed while it was exported. Try again") from None
        return export_name(data["name"], set()), out.getvalue()

    def export_many(self, keys):
        """A temp .zip with one .fsz per set, written and not held in memory. Returns (path, file name). The caller deletes the path.
        The lock is held only to read the list of pictures, not while the zip is written."""
        with self.lock:
            plan = [({"name": self.sets[key]["name"], "tags": list(self.sets[key]["tags"]),
                      "favourite": self.sets[key]["favourite"], "note": self.sets[key]["note"]},
                     [self.file(key, picture) for picture in self.sets[key]["pictures"]]) for key in keys]
        fd, path = tempfile.mkstemp(suffix=".zip")
        taken = set()
        try:
            with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_STORED) as archive:
                for about, pictures in plan:
                    with tempfile.TemporaryFile() as inner:
                        write_fsz(inner, about, pictures)
                        inner.seek(0)
                        with archive.open(export_name(about["name"], taken), "w", force_zip64=True) as entry:
                            shutil.copyfileobj(inner, entry)
        except FileNotFoundError:
            Path(path).unlink(missing_ok=True)
            raise EngineError("A face set changed while it was exported. Try again")
        except BaseException:
            Path(path).unlink(missing_ok=True)
            raise
        return path, "Face sets.zip"
