"""A bounded history of console lines and read-only access to Recast's own logs."""
import os
import re
import threading
import time
from collections import deque

LOG_FILES = ("details.log", "setup.log", "desktop-backend.log", "desktop-backend.previous.log")
TAIL_BYTES = 2 * 1024 * 1024
MAX_LINE = 8192

# CSI, OSC, DCS and other control strings can be written with either ESC
# prefixes or their C1 equivalents. Strip them before looking for split keys.
_ESCAPES = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b[PX\]^_]|\x90|\x98|[\x9d-\x9f]).*?(?:\x07|\x1b\\|\x9c|$)"
    r"|\x1b[ -/]*[0-~]|[\x1b\x80-\x9f]"
)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1a\x1c-\x1f\x7f]")


def strip_esc(text):
    return _CTRL.sub("", _ESCAPES.sub("", text))


# Also handle repr(headers), JSON, the phone QR fragment, and old logs written
# before redaction. Hide the whole remainder for headers with arbitrary schemes.
_CREDENTIAL = re.compile(
    r"""(?ix)
    (?: (?:proxy-)?authorization | (?:set-)?cookie | __Host-recast | (?:x-)?api[_-]key
        | client[_-]secret | \bsig | x-amz-(?:signature|credential)
        | (?:github[_ -]?|gh_|access[_ -]?|refresh[_ -]?)?token
        | (?:phone[_ -]?)?(?:pair(?:ing)?[_ -]?|access[_ -]?)code | phone[_ -]?code
        | \bcode(?= [\\"'] | \s*(?: = | %3d | :\s*(?:["']|[a-z0-9-]{6,}) ))
    ) \\* ["']? \s* (?: : | = | ,\s*b?\\*["'] | %3[ad] ) .*
    | (?: github[_ -]?token | (?:phone|pairing|access)[_ -]code )\s+.*
    | (?<=://)[^/?\#\s]+(?=@)
    | \b(?:bearer|basic)\s+[^\s,;'"]+
    | (?:github_pat_|gh[pousr]_)[a-z0-9_-]+
    | (?<![a-z0-9_-]) (?: [a-z0-9_-]{43} | [a-f0-9]{40} ) (?![a-z0-9_-])
    | (?-i:\b[A-HJKMNP-Z2-9]{4}[ ]?[A-HJKMNP-Z2-9]{4}\b)
    | -----BEGIN\s+[A-Z0-9 ]*PRIVATE\s+KEY-----[\s\S]*?(?:-----END\s+[A-Z0-9 ]*PRIVATE\s+KEY-----|$)
    """
)


def redact(text):
    return _CREDENTIAL.sub("[redacted]", strip_esc(text))


class History:
    """Each reader advances its own cursor. No publisher ever waits for a client."""
    MAX_LINES = 2000
    MAX_CHARS = 512 * 1024

    def __init__(self):
        self._lock = threading.Lock()
        self._lines = deque()
        self._chars = self._cursor = 0

    def append(self, text, error=False):
        text = redact(text).replace("\r", " ")[:MAX_LINE]
        with self._lock:
            self._cursor += 1
            self._lines.append({"t": time.time(), "stream": "err" if error else "out", "text": text})
            self._chars += len(text)
            while len(self._lines) > self.MAX_LINES or self._chars > self.MAX_CHARS:
                self._chars -= len(self._lines.popleft()["text"])
        return text

    def since(self, cursor):
        with self._lock:
            count = self._cursor - cursor
            return self._cursor, list(self._lines)[-count:] if count > 0 else []


def log_file(data, name):
    if name not in LOG_FILES:
        raise FileNotFoundError
    root = data.resolve() / "logs"
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise FileNotFoundError
    return path


def file_list(data):
    files = []
    for name in LOG_FILES:
        try:
            info = log_file(data, name).stat()
        except (OSError, RuntimeError):
            continue
        files.append({"name": name, "size": info.st_size, "modified": info.st_mtime})
    return files


def tail_lines(data, name, count):
    if count <= 0:
        return []
    with log_file(data, name).open("rb") as file:
        offset = max(0, file.seek(0, os.SEEK_END) - TAIL_BYTES)
        file.seek(offset)
        raw = file.read(TAIL_BYTES)
    if offset:  # never return the unlabelled suffix of a cut-off credential
        raw = raw.partition(b"\n")[2]
    # A CR inside a header is part of that line. Splitting before redaction
    # would expose its unlabelled continuation, particularly with tail=1.
    lines = raw.removesuffix(b"\n").split(b"\n") if raw else []
    return [redact(line.rstrip(b"\r").decode("utf-8-sig", "replace")).replace("\r", " ")[:MAX_LINE]
            for line in lines[-count:]]
