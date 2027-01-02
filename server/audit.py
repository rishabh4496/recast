"""Small, durable records for finished swap jobs.

Audit files are separate from resumable work folders: cleaning a checkpoint can
never remove the record of a completed or failed run.
"""
import hashlib
import json
import math
import os
import re
import threading
import uuid
from pathlib import Path

FORMAT = "recast-swap-audit"
VERSION = 1
JOB_ID = re.compile(r"^[0-9a-f]{32}$")


class AuditStore:
    """Store one versioned JSON snapshot per terminal swap job."""

    MAX_RECORD_BYTES = 4 << 20
    MAX_LIST_LIMIT = 500

    def __init__(self, root):
        self.root = Path(root)
        self._lock = threading.RLock()

    @staticmethod
    def _job_id(value):
        if not isinstance(value, str) or not JOB_ID.fullmatch(value):
            raise ValueError("Swap audit id is invalid")
        return value

    @staticmethod
    def _timestamp(value, name, optional=False):
        if value is None and optional:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"Swap audit {name} is invalid")
        return value

    @classmethod
    def _record(cls, record):
        if not isinstance(record, dict):
            raise ValueError("Swap audit record must be an object")
        result = dict(record)
        result["id"] = cls._job_id(result.get("id"))
        result["created"] = cls._timestamp(result.get("created"), "created")
        result["started"] = cls._timestamp(result.get("started"), "started", optional=True)
        result["finished"] = cls._timestamp(result.get("finished"), "finished")
        if result.get("outcome") not in {"done", "cancelled", "error"}:
            raise ValueError("Swap audit outcome is invalid")
        result["format"] = FORMAT
        result["version"] = VERSION
        return result

    def save(self, record):
        """Atomically write a terminal job snapshot and return its normalized data."""
        normalized = self._record(record)
        encoded = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        if len(encoded) > self.MAX_RECORD_BYTES:
            raise ValueError("Swap audit record is too large")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{normalized['id']}.json"
        temporary = self.root / f".{normalized['id']}.{uuid.uuid4().hex}.new"
        with self._lock:
            try:
                with temporary.open("xb") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return json.loads(encoded)

    def _read(self, job_id):
        path = self.root / f"{job_id}.json"
        try:
            if path.is_symlink() or path.stat().st_size > self.MAX_RECORD_BYTES:
                return None
            record = json.loads(path.read_text("utf-8"))
            if not isinstance(record, dict) or record.get("format") != FORMAT or record.get("version") != VERSION:
                return None
            # Validate the envelope and identity without rewriting valid extra report fields.
            if self._job_id(record.get("id")) != job_id:
                return None
            self._timestamp(record.get("created"), "created")
            self._timestamp(record.get("started"), "started", optional=True)
            self._timestamp(record.get("finished"), "finished")
            if record.get("outcome") not in {"done", "cancelled", "error"}:
                return None
            return record
        except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
            return None

    def get(self, job_id):
        """Return a valid record, or None for an absent, malformed, or unsupported file."""
        job_id = self._job_id(job_id)
        with self._lock:
            return self._read(job_id)

    def tag(self, limit=50):
        """Changes whenever a record is added, rewritten or removed. Costs one look at the folder."""
        seen = []
        try:
            with os.scandir(self.root) as entries:
                for entry in entries:
                    if entry.name.endswith(".json") and not entry.name.startswith("."):
                        info = entry.stat()
                        seen.append((entry.name, info.st_mtime_ns, info.st_size))
        except OSError:
            pass
        return '"' + hashlib.sha256(repr((limit, sorted(seen))).encode("utf-8")).hexdigest()[:24] + '"'

    def list(self, limit=50, light=False):
        """Return newest valid records first, omitting damaged files. `light` leaves out the timelines, which
        are most of a long run's record and are only drawn for one opened record."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("Swap audit limit must be a non-negative integer")
        limit = min(limit, self.MAX_LIST_LIMIT)
        if limit == 0 or not self.root.is_dir():
            return []
        records = []
        with self._lock:
            for path in self.root.iterdir():
                match = re.fullmatch(r"([0-9a-f]{32})\.json", path.name)
                if not match:
                    continue
                record = self._read(match.group(1))
                if record is not None:
                    records.append(record)
        records.sort(key=lambda item: (item["finished"], item["id"]), reverse=True)
        records = records[:limit]
        if light:
            for record in records:
                record.pop("telemetry", None)
        return records
