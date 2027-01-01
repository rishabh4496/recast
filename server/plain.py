"""Turns what the engine and its libraries print into plain words for the panel, or hides the line.

The full text always stays in the server log; this decides only what the panel shows. A level is "info", "good",
"warn" or "bad". A traceback is many lines, and only its last line is shown, in plain words where possible.
A line that looks like a problem but has no plain wording is shown as "warn" with its own text, so a new kind of
failure is never hidden; a harmless line that is not known is hidden. In Pinokio the text "Error:" is never returned: it
stops the program when it sees it, so it is written as "Problem:" instead."""
import re
import threading
import time
from collections import OrderedDict

from . import is_standalone

LEVELS = ("info", "good", "warn", "bad")
MAX_TEXT = 300
GPU_FRAME_OOM = "The graphics card ran out of memory. One frame was left unchanged"
GPU_FRAME = "The graphics card reported a problem. One frame was left unchanged"

PROBLEM = re.compile(r"error|failed|failure|exception|out of memory|cannot|can't|could not|couldn't|denied|not found|"
                     r"no such|invalid|unable|timed out|timeout|corrupt|missing|not installed|crash|killed|refused|"
                     r"does not exist|not available", re.I)
NOT_A_PROBLEM = re.compile(r"\b(no|0|zero) (\w+ )?(errors?|failures?|failed)\b", re.I)
EXCEPTION = re.compile(r"^(?P<kind>[A-Za-z_][\w.]*)(?::\s*(?P<msg>.*))?$")
EXCEPTION_NAME = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt|Failure)(:\s*.*)?$")
CHAIN = re.compile(r"^(During handling of the above exception|The above exception was the direct cause)")
NUMBER = re.compile(r"\d+(\.\d+)?")
COLON_ERROR = re.compile(r"error:", re.I)
UNKNOWN = object()      # no rule knows this line


def HIDE(m, s):
    return None


def _fixed(level, text):
    return lambda m, s: (level, text)


def _model(raw):
    """'models\\xseg.onnx' -> 'XSeg'. Other names keep their own words without the '.onnx'."""
    name = re.split(r"[\\/]", raw.strip())[-1]
    if name.lower().endswith(".onnx"):
        name = name[:-5]
    return "XSeg" if name.lower() == "xseg" else name


def _exception(kind, msg):
    """What a Python exception means in plain words; None for the ones that are a normal stop."""
    kind = kind.rsplit(".", 1)[-1]
    low = msg.lower()
    if "out of memory" in low:
        return ("warn", "The graphics card ran out of memory" if re.search(r"cuda|gpu|vram", low) else
                "The computer ran out of memory")
    if kind == "MemoryError":
        return ("warn", "The computer ran out of memory")
    if kind in ("KeyboardInterrupt", "SystemExit", "CancelledError", "GeneratorExit"):
        return None
    if kind == "ConnectionResetError" and re.search(
            r"\[WinError 10054\].*existing connection was forcibly closed by the remote host", msg, re.I):
        return None
    missing = re.search(r"No module named '?([\w.]+)", msg)
    if kind in ("ModuleNotFoundError", "ImportError") and missing:
        if is_standalone():
            return ("bad", f"A part of Recast is missing ({missing.group(1)}). Run Recast Setup again to restore it.")
        return ("bad", f"A part of Recast is missing ({missing.group(1)}). In Pinokio, click Install or Install again to repair the app environment")
    if kind == "FileNotFoundError" or "no such file" in low or "cannot find the file" in low:
        return ("bad", "A file could not be found")
    if kind == "PermissionError" or "permission denied" in low:
        return ("bad", "Windows would not let Recast use a file. It may be open in another program")
    return ("bad", f"Something went wrong: {msg}" if msg else f"Something went wrong ({kind})")


def _error_line(m, s):
    """'Error: ...' is printed by the server's own start-up and by the video tool; `Error:` itself is never shown."""
    text = m[1]
    if "cannot find" in text or "No such file" in text:
        return ("bad", "The video tool (ffmpeg) could not be started. Is it installed?")
    return ("bad", f"Something went wrong: {text}")


def _gpu_frame(m, s):
    return ("warn", GPU_FRAME_OOM if "out of memory" in s.lower() else GPU_FRAME)


def _providers(m, s):
    """insightface names the providers it runs on. Only the processor is worth a line."""
    if "CUDAExecutionProvider" in m[1] or "TensorrtExecutionProvider" in m[1]:
        return None
    return ("info", "Finding faces is using the processor")


def _ready(m, s):
    if m[1] in ("CUDA", "TensorRT"):
        return ("good", "Recast is ready and uses the graphics card")
    if m[1] == "CPU":
        return ("warn", "Recast is ready, but it uses the processor, which is much slower")
    return ("good", "Recast is ready to use")


def _out_of_memory(m, s):
    return ("warn", "The graphics card ran out of memory" if re.search(r"cuda|gpu|vram|tensorrt", s, re.I) else
            "The computer ran out of memory")


# Checked in order; the first rule that matches decides. A handler returns (level, text), or None to hide the line.
RULES = [
    # progress bars, command lines and the video tool's banner: the panel has its own progress
    (r"%\||\[\d{1,2}:\d{2}(?::\d{2})?[<,\]]", HIDE),
    (r"^(frame=|size=\s*\d)", HIDE),
    (r"^\[['\"]", HIDE),
    (r"^ffmpeg (version |-)", HIDE),
    (r"^(built with |configuration:|lib\w+\s+\d+\.)", HIDE),
    (r"^(Input #|Output #|Stream #|Duration:|Metadata:|Press \[q\])", HIDE),
    (r"error while decoding", _fixed("warn", "Part of a video could not be read cleanly. The rest of it is used")),
    (r"^\[\w+ @ 0x", HIDE),
    (r"Conversion failed!", _fixed("bad", "Putting the video together failed. The details are in the log")),
    (r"Invalid data found when processing input", _fixed("warn", "A video or picture could not be read. It may be damaged")),
    (r"No such file or directory", _fixed("warn", "A file could not be found")),
    (r"Permission denied", _fixed("warn", "Windows would not let Recast use a file. It may be open in another program")),
    # Python's own warnings and the library's bookkeeping: harmless, and their details are in the log
    (r"^\S.*:\d+: \w*Warning: ", HIDE),
    (r"^warnings\.warn\(", HIDE),
    (r"^find model:|^set det-size:", HIDE),
    (r"Applied providers: \[([^\]]*)\]", _providers),
    (r"Albumentations", HIDE),
    (r"^\[W:onnxruntime", HIDE),
    # the Recast engine's own lines
    (r"^\[fast_models\] Preparing a faster (.+?), this happens once", lambda m, s: ("info", f"Making {_model(m[1])} faster for your graphics card, only this once")),
    (r"^\[fast_models\] Using the original (.+?):", lambda m, s: ("warn", f"A faster version of {_model(m[1])} could not be used, so the normal one is used. It is slower")),
    (r"^\[blend\] Making (.+?), this happens once", lambda m, s: ("info", f"Making {_model(m[1])} for your graphics card, only this once")),
    (r"^\[TensorRT\] Preparing '(.+?)'", lambda m, s: ("info", f"Preparing {_model(m[1])} for the graphics card. The first time this can take several minutes")),
    (r"^\[TensorRT\] '(.+?)' engine compiled in ([\d.]+)s", lambda m, s: ("good", f"{_model(m[1])} is ready for the graphics card (took {m[2]} s). Next time it starts quicker")),
    (r"^\[TensorRT\] '(.+?)' loaded from cached engine", HIDE),
    (r"^\[ProcessMgr\] GPU error", _gpu_frame),
    (r"^\[ProcessMgr\] Pose-aware source cache failed", _fixed("warn", "Preparing the face angles failed, so the swap goes on without them")),
    (r"^\[ProcessMgr\] Expression preset '(.+?)' not found", lambda m, s: ("warn", f"The expression preset '{m[1]}' was not found, so expression changes are off")),
    (r"^\[ProcessMgr\] Expression driving prep failed", _fixed("warn", "Preparing the expression changes failed, so they are off")),
    (r"^\[SourceBank\]", HIDE),
    (r"^\[ProcessMgr\] Source bank pose precomputation failed", _fixed("warn", "Checking the face angles of the source faces failed, so they are used as they are")),
    (r"^Processed resolution", HIDE),
    (r"^\[3DRecon\]", HIDE),
    (r"^\[ProcessMgr\] Pose-aware embedding failed", _fixed("warn", "The face-angle step failed for a face, so the swap goes on without it")),
    (r"^\[Frontalize\]", HIDE),
    (r"^\[ProcessMgr\] Frontalization failed", _fixed("warn", "Turning the face to the front failed, so the swap goes on without it")),
    (r"^\[ProcessMgr\] Defrontalization failed", _fixed("warn", "Turning the face back failed, so the swap goes on without it")),
    (r"^\[ProcessMgr\] Expression warp failed", _fixed("warn", "The expression change failed on a picture, so it was left as it is")),
    (r"^Error in apply_mouth_area", _fixed("warn", "Fixing the mouth failed on a picture, so it was left as it is")),
    (r"^Not using (\S+)$", lambda m, s: ("warn", f"The {m[1].rsplit('.', 1)[-1]} step is not used, so the swap goes on without it")),
    (r"^\[ExpressionReenactor\] Unknown preset '(.+?)'", lambda m, s: ("warn", f"The expression preset '{m[1]}' does not exist")),
    (r"^\[ExpressionReenactor\] apply failed", _fixed("warn", "The expression change failed, so the expression was left as it is")),
    (r"^Forcing CPU for Face Analysis", _fixed("warn", "Finding faces runs on the processor, not the graphics card. It is slower")),
    (r"^\[face_util\] Face detection failed", _fixed("warn", "Finding the face failed on a picture, so that picture was skipped")),
    (r"^Available ONNX providers", HIDE),
    (r"^Forcing CUDAExecutionProvider", HIDE),
    (r"^Using GPU \(", HIDE),
    (r"^No GPU providers available", _fixed("warn", "No graphics card support was found, so the work runs on the processor. It is much slower")),
    (r"^Falling back to CPU", _fixed("warn", "Falling back to the processor, which is much slower")),
    (r"^Number of CUDA devices:", HIDE),
    (r"^No CUDA device found", _fixed("warn", "No NVIDIA graphics card was found, so the work runs on the processor. It is much slower")),
    (r"^Class (.+?) does not exist", lambda m, s: ("warn", f"A part of Recast called {m[1]} is missing")),
    (r"^Module (.+?) does not exist", lambda m, s: ("warn", f"A step called {m[1]} is missing, so it is not used")),
    (r"^\[detect_fps\] (WebP '|avg_ms=)", HIDE),
    (r"^\[detect_fps\] WebP duration read failed", _fixed("warn", "The speed of this animated picture could not be read, so 10 frames a second is used")),
    (r"^Running ffmpeg failed", _fixed("bad", "Putting a video together failed. The details are in the log")),
    (r"^Running ffmpeg$|^FFmpeg output:", HIDE),
    (r"^ffmpeg failed:", _fixed("bad", "The video tool could not make this file. The details are in the log")),
    (r"^ffmpeg is not installed", _fixed("bad", "The video tool (ffmpeg) is not installed. Videos cannot be read or saved until it is")),
    (r"^Python version is not supported", lambda m, s: ("bad", "Recast needs Python 3.12. " + (
        "Run Recast Setup again to restore it." if is_standalone() else
        "In Pinokio, click Install to rebuild the app environment"))),
    (r"^Processing .* took [\d.]+ secs", HIDE),
    (r"^Sorting videos/images|^Processing image\(s\)|^Creating .* FPS|^Creating final GIF", HIDE),
    (r"The sound could not be restored", _fixed("warn", "The sound could not be put back, so the video was saved without it")),
    # the server: ports, requests and start-up
    (r"address already in use|\[Errno (?:98|10048)\]", _fixed("bad", "The port is already in use. Close the other program that uses it, or pick another port")),
    (r"^Error: port (\d+) is in use", lambda m, s: ("bad", f"Port {m[1]} is already in use. Close the other program that uses it, or pick another port")),
    (r"^Error: no free port", _fixed("bad", "No free port was found for Recast")),
    (r"^Error: (.*)", _error_line),
    (r"^Recast is running on", _fixed("good", "Recast is running on this computer")),
    (r"^Recast is ready to use, running on (\w+)", _ready),
    (r"^(?:ERROR:\s+)?Exception in callback _ProactorBasePipeTransport\._call_connection_lost\(None\)$", HIDE),
    (r"^(?:ERROR:\s+)?ConnectionResetError: \[WinError 10054\] An existing connection was forcibly closed by the remote host$", HIDE),
    (r"^ERROR:\s+Exception in ASGI application", _fixed("bad", "Something went wrong while handling a request. The details are in the log")),
    (r"^ERROR:\s+(.*)", lambda m, s: ("bad", m[1])),
    (r"^INFO:\s+", lambda m, s: ("warn", "A request failed because of a problem on the server. The details are in the log") if re.search(r'" 5\d\d\b', s) else None),
    (r"^WARNING:\s+\[Errno", _fixed("warn", "The server ran into a system problem. The details are in the log")),
    (r"^WARNING:\s+", HIDE),
    # memory, and the library's own error lines
    (r"out of memory", _out_of_memory),
    (r"^\[E:onnxruntime", _fixed("warn", "A model reported a problem. The details are in the log")),
]
RULES = [(re.compile(pattern), handler) for pattern, handler in RULES]


def _match(s):
    for pattern, handler in RULES:
        found = pattern.search(s)
        if found:
            return handler(found, s)
    return UNKNOWN


def _out(res):
    """Keep lines short and avoid Pinokio's stop trigger."""
    if res is None:
        return None
    level, text = res
    return level, (text if is_standalone() else COLON_ERROR.sub("Problem:", text))[:MAX_TEXT]


class Translator:
    """Reads one stream's lines in order. A traceback is many lines, so this remembers that one has started;
    keep one Translator per stream (stdout, stderr, the server's own output), since the streams interleave."""

    def __init__(self):
        self._open = False      # inside a traceback, before its last line
        self._chain = False     # just after a traceback's last line: a chained error may follow

    def line(self, text, is_error=False):
        """(level, text) for the panel, or None to hide the line. `is_error` marks a line from stderr: a bare
        exception such as 'KeyError: ...' there is a crash ("bad"), and on stdout it is only a remark ("warn")."""
        raw = text.rstrip("\r\n")
        s = raw.strip()
        if not s:
            return None
        if s.startswith("Traceback (most recent call last)"):
            self._open, self._chain = True, False
            return None
        if self._open:
            if raw[:1] in (" ", "\t") or CHAIN.match(s):
                return None     # a file or code line of the traceback, or the joint of a chained error
            self._open = False
            found = EXCEPTION.match(s)
            if found:
                self._chain = True
                return _out(_exception(found["kind"], found["msg"] or ""))
        elif self._chain:
            if CHAIN.match(s):
                return None     # 'During handling of the above exception...': the next traceback follows
            self._chain = False
        res = _match(s)
        if res is UNKNOWN and EXCEPTION_NAME.match(s):
            found = EXCEPTION.match(s)
            res = _exception(found["kind"], found["msg"] or "")
            if res and not is_error:
                res = ("warn", res[1])
            return _out(res)
        if res is UNKNOWN:
            res = ("warn", s) if PROBLEM.search(s) and not NOT_A_PROBLEM.search(s) else None
        return _out(res)


def translate(line, is_error=False):
    """One line on its own, with no traceback memory. Use a Translator for a running stream."""
    return Translator().line(line, is_error)


class Notes:
    """The last 50 things for the panel to say. A message that comes again is merged into the first one with a
    count; numbers are ignored when comparing, so 'Processed 12 of 100' and 'Processed 13 of 100' are one line."""

    KEEP = 50

    def __init__(self):
        self._lock = threading.Lock()
        self._items = OrderedDict()     # (level, text without numbers) -> item, oldest first

    def add(self, level, text, when=None):
        if level not in LEVELS:
            raise ValueError(f"unknown level {level!r}")
        when = time.time() if when is None else when
        key = (level, NUMBER.sub("#", text))
        with self._lock:
            item = self._items.pop(key, {"level": level, "count": 0})
            item.update(time=when, text=text, count=item["count"] + 1)
            self._items[key] = item
            while len(self._items) > self.KEEP:
                self._items.popitem(last=False)

    def latest(self, n=10):
        """The newest `n` entries, newest first, each a copy with time, level, text and count."""
        with self._lock:
            items = list(self._items.values())[::-1][:n]
            return [dict(item) for item in items]
