"""Pure terminal dashboard renderer for Recast (xterm.js friendly, dark and light)."""
from __future__ import annotations

import math
import re
import time
import unicodedata
from typing import Any

_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_ANSI_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_ERROR_RE = re.compile(r"error:", re.I)

_BLOCKS = " ▏▎▍▌▋▊▉█"
_SPARK = "▁▂▃▄▅▆▇█"
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_PULSE = "·∘○◎●◎○∘"

# Mid-tone body/frame/muted colours keep every theme readable on black AND white terminals.
_THEMES: dict[str, dict[str, tuple[int, int, int]]] = {
    "nebula": {
        "accent": (142, 166, 255), "hot": (255, 139, 107),
        "frame": (110, 120, 158), "text": (158, 166, 194), "muted": (126, 134, 158),
        "track": (98, 106, 130), "ok": (78, 184, 132), "warn": (214, 154, 52), "bad": (224, 98, 106),
    },
    "synthwave": {
        "accent": (255, 95, 210), "hot": (63, 232, 255),
        "frame": (150, 110, 174), "text": (176, 158, 198), "muted": (138, 124, 158),
        "track": (108, 94, 130), "ok": (78, 190, 146), "warn": (220, 160, 56), "bad": (226, 98, 122),
    },
    "terminal": {
        "accent": (61, 224, 106), "hot": (232, 192, 56),
        "frame": (78, 136, 96), "text": (122, 176, 134), "muted": (100, 136, 110),
        "track": (76, 108, 86), "ok": (61, 212, 102), "warn": (218, 174, 48), "bad": (224, 96, 96),
    },
    "ember": {
        "accent": (255, 106, 31), "hot": (238, 190, 64),
        "frame": (158, 108, 86), "text": (184, 156, 138), "muted": (146, 122, 110),
        "track": (118, 96, 86), "ok": (94, 178, 118), "warn": (224, 158, 44), "bad": (224, 92, 88),
    },
    "ocean": {
        "accent": (79, 168, 255), "hot": (255, 122, 107),
        "frame": (84, 128, 166), "text": (144, 172, 196), "muted": (114, 138, 158),
        "track": (88, 110, 130), "ok": (72, 184, 144), "warn": (214, 156, 52), "bad": (224, 102, 108),
    },
    "paper": {
        "accent": (31, 95, 208), "hot": (78, 92, 115),
        "frame": (112, 122, 138), "text": (82, 90, 106), "muted": (110, 118, 132),
        "track": (148, 156, 168), "ok": (42, 132, 84), "warn": (176, 112, 24), "bad": (178, 52, 60),
    },
}

_KIND_LABEL = {"swap": "Face swap", "draft": "Quick draft", "redo": "Fix section", "edit": "Video edit"}
_STATE_META = {
    "starting": ("Starting", "warn"),
    "ready": ("Ready", "ok"),
    "working": ("Working", "accent"),
    "paused": ("Paused", "warn"),
    "error": ("Problem", "bad"),
}
_STAGE_MARK = {
    "done": ("✓", "ok"),
    "failed": ("✗", "bad"),
    "skipped": ("–", "muted"),
    "waiting": ("○", "muted"),
    "queued": ("○", "muted"),
    "cancelled": ("■", "warn"),
    "error": ("✗", "bad"),
}
_NOTE_MARK = {"info": ("·", "muted"), "good": ("✓", "ok"), "warn": ("!", "warn"), "bad": ("✗", "bad")}

# 5-row x 5-col rounded block digits for hero percentage.
_BIG5 = {
    "0": ("▄███▄", "█   █", "█   █", "█   █", "▀███▀"),
    "1": (" ▄█  ", "  █  ", "  █  ", "  █  ", " ███ "),
    "2": ("████▄", "    █", "▄███▀", "█    ", "█████"),
    "3": ("████▄", "    █", " ███▀", "    █", "████▀"),
    "4": ("█  █ ", "█  █ ", "█████", "   █ ", "   █ "),
    "5": ("█████", "█    ", "████▄", "    █", "████▀"),
    "6": ("▄███▄", "█    ", "████▄", "█   █", "▀███▀"),
    "7": ("█████", "   ▄▀", "  ▄▀ ", "  █  ", "  █  "),
    "8": ("▄███▄", "█   █", "▄███▄", "█   █", "▀███▀"),
    "9": ("▄███▄", "█   █", "▀████", "    █", "▀███▀"),
    "%": ("██  █", "██ █ ", "  █  ", " █ ██", "█  ██"),
}

# 3-row x 3-col half-block digits for compact screens.
_DIG3 = {
    "0": "xxxx.xx.xx.xxxx", "1": ".x.xx..x..x.xxx", "2": "xxx..xxxxx..xxx",
    "3": "xxx..xxxx..xxxx", "4": "x.xx.xxxx..x..x", "5": "xxxx..xxx..xxxx",
    "6": "xxxx..xxxx.xxxx", "7": "xxx..x..x..x..x", "8": "xxxx.xxxxx.xxxx",
    "9": "xxxx.xxxx..xxxx", "%": "x.x..x.x.x..x.x",
}

# 6-row block wordmark for opening() and tall idle screen.
_WORD_LARGE = {
    "R": ("█████▄ ", "█    █ ", "█████▀ ", "█  ▀▄  ", "█   ▀▄ ", "▀    ▀ "),
    "E": ("██████ ", "█      ", "█████  ", "█      ", "█      ", "▀▀▀▀▀▀ "),
    "C": (" ▄████ ", "█▀     ", "█      ", "█      ", "█▄     ", " ▀▀▀▀▀ "),
    "A": (" ▄██▄  ", "█▀  ▀█ ", "█    █ ", "██████ ", "█    █ ", "▀    ▀ "),
    "S": (" ▄████ ", "█▀     ", "▀████▄ ", "     █ ", "▄   ▄█ ", "▀▀▀▀▀  "),
    "T": ("██████ ", "  ██   ", "  ██   ", "  ██   ", "  ██   ", "  ▀▀   "),
}

_WORD_SMALL = {
    "R": ("█▀▄", "█▀▄", "▀ ▀"),
    "E": ("█▀▀", "█▀ ", "▀▀▀"),
    "C": ("▄▀▀", "█  ", "▀▄▄"),
    "A": ("▄▀▄", "█▀█", "▀ ▀"),
    "S": ("▄▀▀", "▀▀▄", "▄▄▀"),
    "T": ("▀█▀", " █ ", " ▀ "),
}

_BMP_WIDE = (
    (0x231A, 0x231B), (0x23E9, 0x23F3), (0x23F8, 0x23FA), (0x25FD, 0x25FE),
    (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F), (0x2693, 0x2693),
    (0x26A1, 0x26A1), (0x26AA, 0x26AB), (0x26BD, 0x26BE), (0x26C4, 0x26C5),
    (0x26CE, 0x26CE), (0x26D4, 0x26D4), (0x26EA, 0x26EA), (0x26F2, 0x26F3),
    (0x26F5, 0x26F5), (0x26FA, 0x26FA), (0x26FD, 0x26FD), (0x2705, 0x2705),
    (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C), (0x274E, 0x274E),
    (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797), (0x27B0, 0x27B0),
    (0x27BF, 0x27BF), (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55),
)


def themes() -> list[str]:
    """Names of the available colour themes."""
    return list(_THEMES)


# ── colour & theme helpers ────────────────────────────────────────────────────────────────────────────────────────

def _theme(name: Any) -> dict[str, tuple[int, int, int]]:
    return _THEMES.get(str(name or "nebula").lower(), _THEMES["nebula"])


def _mode(color: Any) -> str:
    m = str(color or "none").lower()
    return m if m in ("true", "256", "none") else "none"


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (int(round(a[0] + (b[0] - a[0]) * t)),
            int(round(a[1] + (b[1] - a[1]) * t)),
            int(round(a[2] + (b[2] - a[2]) * t)))


def _rgb_to_256(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    if r == g == b:
        if r < 8:
            return 16
        if r > 248:
            return 231
        return int(round((r - 8) / 247 * 24)) + 232
    levels = (0, 95, 135, 175, 215, 255)
    ri = min(range(6), key=lambda i: abs(levels[i] - r))
    gi = min(range(6), key=lambda i: abs(levels[i] - g))
    bi = min(range(6), key=lambda i: abs(levels[i] - b))
    return 16 + 36 * ri + 6 * gi + bi


def _fg(rgb: tuple[int, int, int], color: str, bold: bool = False) -> str:
    if color == "none":
        return ""
    pre = "1;" if bold else ""
    if color == "true":
        return f"\x1b[{pre}38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"
    return f"\x1b[{pre}38;5;{_rgb_to_256(rgb)}m"


def _paint(text: str, rgb: tuple[int, int, int], color: str, bold: bool = False) -> str:
    if not text or color == "none":
        return text
    return f"{_fg(rgb, color, bold)}{text}{_RESET}"


def _grad_text(text: str, c1: tuple[int, int, int], c2: tuple[int, int, int], color: str,
               bold: bool = False, phase: float = 0.0) -> str:
    if not text or color == "none":
        return text
    n = max(1, len(text) - 1)
    out = []
    for i, ch in enumerate(text):
        if ch == " ":
            out.append(ch)
        else:
            t = max(0.0, min(1.0, (i / n) + phase))
            out.append(f"{_fg(_lerp(c1, c2, t), color, bold)}{ch}")
    out.append(_RESET)
    return "".join(out)


def _heat_rgb(value: float, warn: float, hot: float, pal: dict[str, tuple[int, int, int]],
              low: bool = False) -> tuple[int, int, int]:
    """Accent normally; amber/red only when hot, full, or (when low=True) running out."""
    if low:
        return pal["bad"] if value <= hot else pal["warn"] if value <= warn else pal["accent"]
    return pal["bad"] if value >= hot else pal["warn"] if value >= warn else pal["accent"]


# ── text safety & visible width helpers ───────────────────────────────────────────────────────────────────────────

def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _no_error_word(text: str) -> str:
    return _ERROR_RE.sub("Problem:", text)


def clean_text(value: Any, limit: int | None = None) -> str:
    """Remove escape codes, controls, tabs and line breaks; replace 'Error:' with 'Problem:'."""
    if value is None:
        return ""
    s = _ANSI_RE.sub("", str(value))
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = _CTRL_RE.sub("", s)
    s = " ".join(s.split())
    s = _no_error_word(s)
    return truncate_visible(s, limit) if limit is not None else s


def _clean_url(value: Any) -> str:
    if value is None:
        return ""
    s = _ANSI_RE.sub("", str(value))
    s = _CTRL_RE.sub("", s).strip()
    s = "".join(s.split())
    return _no_error_word(s)


def _is_wide_emoji(cp: int) -> bool:
    if 0x1F000 <= cp <= 0x1FAFF or 0x1FC00 <= cp <= 0x1FFFD or 0x20000 <= cp <= 0x3FFFD:
        return True
    return any(lo <= cp <= hi for lo, hi in _BMP_WIDE)


def _base_cells(ch: str) -> int:
    cp = ord(ch)
    if cp < 0x300:
        return 1 if cp >= 0x20 else 0
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F") or _is_wide_emoji(cp):
        return 2
    return 1


def _clusters(text: str) -> list[tuple[str, int]]:
    """Split plain (ANSI-free) text into printable clusters with conservative terminal cell widths."""
    out: list[tuple[str, int]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        w = _base_cells(ch)
        if w == 0 and out:
            prev, pw = out[-1]
            if ch == "\ufe0f" and pw == 1 and ord(prev[0]) >= 0x00A9:
                pw = 2
            out[-1] = (prev + ch, pw)
            i += 1
            continue
        j = i + 1
        while j < n:
            nxt = text[j]
            if nxt == "\u200d" and j + 1 < n:
                j += 2
                continue
            if _base_cells(nxt) == 0:
                if nxt == "\ufe0f" and w == 1 and ord(ch) >= 0x00A9:
                    w = 2
                j += 1
                continue
            break
        # Regional indicator pairs form one 2-column flag.
        if 0x1F1E6 <= ord(ch) <= 0x1F1FF and j < n and 0x1F1E6 <= ord(text[j]) <= 0x1F1FF:
            j += 1
            w = 2
        out.append((text[i:j], w))
        i = j
    return out


def visible_len(text: str) -> int:
    return sum(w for _, w in _clusters(strip_ansi(text)))


def truncate_visible(text: str, width: int) -> str:
    """Cut text to at most `width` visible columns, keeping ANSI sequences whole and closed."""
    if width <= 0:
        return ""
    out: list[str] = []
    seen = 0
    i, n = 0, len(text)
    opened = False
    while i < n:
        m = _ANSI_RE.match(text, i)
        if m:
            tok = m.group(0)
            out.append(tok)
            opened = tok != _RESET
            i = m.end()
            continue
        end = n
        m2 = _ANSI_RE.search(text, i)
        if m2:
            end = m2.start()
        for cl, w in _clusters(text[i:end]):
            if seen + w > width:
                if opened:
                    out.append(_RESET)
                return "".join(out)
            out.append(cl)
            seen += w
        i = end
    return "".join(out)


def pad_visible(text: str, width: int, align: str = "<") -> str:
    if width <= 0:
        return ""
    text = truncate_visible(text, width)
    gap = max(0, width - visible_len(text))
    if align == ">":
        return " " * gap + text
    if align == "^":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def _ellipsize(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if visible_len(text) <= width:
        return text
    if width == 1:
        return "…"
    return truncate_visible(text, width - 1) + "…"


def _finalize(lines: list[str], width: int, height: int | None, color: str) -> list[str]:
    if height is not None and height <= 0 or width <= 0:
        return []
    clipped = lines if height is None else lines[:height]
    out: list[str] = []
    for ln in clipped:
        if color == "none":
            ln = strip_ansi(ln)
        if _ERROR_RE.search(ln):
            ln = _no_error_word(ln)
        out.append(truncate_visible(ln, width))
    return out


# ── value & duration helpers ──────────────────────────────────────────────────────────────────────────────────────

def _as_dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _as_list(v: Any) -> list[Any]:
    return v if isinstance(v, (list, tuple)) else []


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    n = _num(v)
    return None if n is None else int(n)


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _frac(done: Any, total: Any) -> float:
    d, t = _num(done), _num(total)
    if d is None or t is None or t <= 0:
        return 0.0
    return _clamp(d / t)


def _fmt_count(v: Any) -> str:
    n = _int(v)
    return f"{n:,}" if n is not None else "--"


def _fmt_short(seconds: Any) -> str:
    s = _num(seconds)
    if s is None or s < 0:
        return "--"
    total = int(round(s))
    if total < 60:
        return f"{total}s"
    m, sec = divmod(total, 60)
    if m < 60:
        return f"{m}m {sec:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def _fmt_dur(seconds: Any) -> str:
    s = _num(seconds)
    if s is None or s < 0:
        return "--"
    total = int(round(s))
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def _fmt_bytes(value: Any) -> str:
    n = _num(value)
    if n is None or n < 0:
        return "--"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return "--"


def _fmt_clock(epoch: Any) -> str:
    n = _num(epoch)
    if n is None or n < 0:
        return ""
    try:
        return time.strftime("%H:%M", time.localtime(n))
    except (OSError, OverflowError, ValueError):
        return ""


def _ready_at(now: Any, seconds_left: Any) -> str:
    n, left = _num(now), _num(seconds_left)
    if n is None or left is None or left < 0 or left > 86400 * 14:
        return ""
    return _fmt_clock(n + left)


def _spin(tick: int, paused: bool = False) -> str:
    return "‖" if paused else _SPINNER[tick % len(_SPINNER)]


def _short_gpu(name: Any) -> str:
    s = clean_text(name)
    for drop in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon "):
        s = s.replace(drop, "")
    return s


# ── drawing primitives ────────────────────────────────────────────────────────────────────────────────────────────

class _Box:
    """Rounded box frame sized to the terminal viewport."""

    def __init__(self, width: int, pal: dict[str, tuple[int, int, int]], color: str) -> None:
        self.width = max(1, int(width))
        self.pal = pal
        self.color = color
        self.pad = 2 if self.width >= 30 else (1 if self.width >= 10 else 0)
        self.inner = max(0, self.width - 2 - 2 * self.pad) if self.width >= 4 else max(0, self.width)

    def _f(self, text: str) -> str:
        return _paint(text, self.pal["frame"], self.color)

    def top(self, left: str = "", right: str = "") -> str:
        if self.width < 4:
            return truncate_visible("─" * self.width, self.width)
        avail = self.width - 2
        if left and right:
            r_seg = f" {right} ─"
            r_len = visible_len(r_seg)
            if r_len + 4 >= avail:
                right, r_seg, r_len = "", "", 0
            l_max = max(0, avail - r_len - 3)
            l_txt = truncate_visible(left, l_max)
            l_seg = f"─ {l_txt} " if l_txt else ""
            fill = max(0, avail - visible_len(l_seg) - r_len)
            return self._f("╭") + self._f("─") + (" " if l_txt else "") + l_txt + (" " if l_txt else "") \
                + self._f("─" * fill) + (f" {right} " + self._f("─") if right else "") + self._f("╮")
        if left:
            l_txt = truncate_visible(left, max(0, avail - 4))
            l_seg = f" {l_txt} " if l_txt else ""
            fill = max(0, avail - 1 - visible_len(l_seg))
            return self._f("╭─") + l_seg + self._f("─" * fill + "╮")
        return self._f("╭" + "─" * avail + "╮")

    def row(self, text: str = "") -> str:
        if self.width < 4:
            return truncate_visible(text, self.width)
        sp = " " * self.pad
        return self._f("│") + sp + pad_visible(text, self.inner) + sp + self._f("│")

    def rule(self, label: str = "") -> str:
        if self.width < 4:
            return truncate_visible("─" * self.width, self.width)
        avail = self.width - 2
        if not label:
            return self._f("├" + "─" * avail + "┤")
        l_txt = truncate_visible(label, max(0, avail - 4))
        seg = f" {l_txt} "
        fill = max(0, avail - 2 - visible_len(seg))
        return self._f("├─") + seg + self._f("─" * fill + "┤")

    def bottom(self, right: str = "") -> str:
        if self.width < 4:
            return truncate_visible("─" * self.width, self.width)
        avail = self.width - 2
        if right:
            r_txt = truncate_visible(right, max(0, avail - 4))
            seg = f" {r_txt} "
            fill = max(0, avail - 1 - visible_len(seg))
            if fill >= 1:
                return self._f("╰" + "─" * fill) + seg + self._f("─╯")
        return self._f("╰" + "─" * avail + "╯")


def _inline_rule(label: str, width: int, pal: dict[str, tuple[int, int, int]], color: str) -> str:
    if width <= 0:
        return ""
    if not label:
        return _paint("─" * width, pal["track"], color)
    txt = truncate_visible(label, max(0, width - 5))
    body = f" {txt} "
    fill = max(0, width - 2 - visible_len(body))
    return _paint("──", pal["track"], color) + body + _paint("─" * fill, pal["track"], color)


def _bar(frac: float, width: int, pal: dict[str, tuple[int, int, int]], color: str,
         tick: int = 0, glint: bool = False, c1: tuple[int, int, int] | None = None,
         c2: tuple[int, int, int] | None = None) -> str:
    """Eighth-block precision gradient bar with an optional moving glint across the filled part."""
    width = max(1, int(width))
    f = _clamp(frac)
    eighths = int(round(f * width * 8))
    full, rem = divmod(eighths, 8)
    if full >= width:
        full, rem = width, 0
    if color == "none":
        head = _BLOCKS[rem] if rem else ""
        empty = width - full - (1 if rem else 0)
        return "█" * full + head + "·" * max(0, empty)
    a = c1 or pal["accent"]
    b = c2 or pal["hot"]
    g_pos = (tick % (max(6, full) + 6)) - 3 if (glint and full >= 4) else -99
    parts: list[str] = []
    denom = max(1, width - 1)
    for i in range(full):
        rgb = _lerp(a, b, i / denom)
        if glint:
            dist = abs(i - g_pos)
            if dist <= 2:
                boost = (3 - dist) / 3 * 0.58
                rgb = _lerp(rgb, (238, 240, 246), boost)
        parts.append(f"{_fg(rgb, color)}█")
    if rem:
        rgb = _lerp(a, b, full / denom)
        parts.append(f"{_fg(rgb, color)}{_BLOCKS[rem]}")
    empty = width - full - (1 if rem else 0)
    if empty > 0:
        parts.append(f"{_fg(pal['track'], color)}{'░' * empty}")
    parts.append(_RESET)
    return "".join(parts)


def _mini_bar(frac: float, width: int, rgb: tuple[int, int, int], pal: dict[str, tuple[int, int, int]],
              color: str) -> str:
    return _bar(frac, width, pal, color, glint=False, c1=rgb, c2=rgb)


def _sparkline(values: Any, width: int, rgb: tuple[int, int, int], pal: dict[str, tuple[int, int, int]],
               color: str, lo: float | None = None, hi: float | None = None) -> str:
    """Eighth-block sparkline of the latest `width` numeric samples."""
    width = max(1, int(width))
    clean = [n for n in (_num(x) for x in _as_list(values)) if n is not None]
    if not clean:
        return _paint("·" * width, pal["track"], color)
    sample = clean[-width:]
    pad = width - len(sample)
    v_lo = min(sample) if lo is None else lo
    v_hi = max(sample) if hi is None else hi
    if v_hi <= v_lo:
        v_hi = v_lo + 1.0
    out: list[str] = []
    if pad > 0:
        out.append(_paint("·" * pad, pal["track"], color))
    top_rgb = _lerp(rgb, pal["hot"], 0.65)
    for v in sample:
        t = _clamp((v - v_lo) / (v_hi - v_lo))
        ch = _SPARK[min(7, int(round(t * 7)))]
        if color == "none":
            out.append(ch)
        else:
            out.append(f"{_fg(_lerp(rgb, top_rgb, t * 0.8), color)}{ch}")
    if color != "none":
        out.append(_RESET)
    return "".join(out)


def _sparkline_2row(values: Any, width: int, rgb: tuple[int, int, int], pal: dict[str, tuple[int, int, int]],
                    color: str, lo: float | None = None, hi: float | None = None) -> tuple[str, str]:
    """Two-row tall eighth-block sparkline for generous displays."""
    width = max(1, int(width))
    clean = [n for n in (_num(x) for x in _as_list(values)) if n is not None]
    if not clean:
        empty = _paint("·" * width, pal["track"], color)
        return (empty, empty)
    sample = clean[-width:]
    pad = width - len(sample)
    v_lo = min(sample) if lo is None else lo
    v_hi = max(sample) if hi is None else hi
    if v_hi <= v_lo:
        v_hi = v_lo + 1.0
    hi_rgb = _lerp(rgb, pal["hot"], 0.72)
    top_row: list[str] = [_paint(" " * pad, pal["track"], color)] if pad > 0 else []
    bot_row: list[str] = [_paint("·" * pad, pal["track"], color)] if pad > 0 else []
    for v in sample:
        t = _clamp((v - v_lo) / (v_hi - v_lo))
        level = max(1, int(round(t * 16)))
        if level <= 8:
            tc, bc = " ", _SPARK[level - 1]
        else:
            tc, bc = _SPARK[level - 9], "█"
        if color == "none":
            top_row.append(tc)
            bot_row.append(bc)
        else:
            top_row.append(f"{_fg(_lerp(rgb, hi_rgb, t), color)}{tc}" if tc != " " else " ")
            bot_row.append(f"{_fg(_lerp(rgb, hi_rgb, t * 0.6), color)}{bc}")
    if color != "none":
        top_row.append(_RESET)
        bot_row.append(_RESET)
    return ("".join(top_row), "".join(bot_row))


def _filmstrip(done: int, total: int, kept: int | None, width: int, pal: dict[str, tuple[int, int, int]],
               color: str, tick: int) -> str:
    """Visual timeline of the video: saved frames, active progress, playhead, and remaining strip."""
    label = f" frame {_fmt_count(done)} / {_fmt_count(total)}" if total > 0 else ""
    if kept is not None and kept > 0 and width >= 54:
        label += f" · {_fmt_count(kept)} saved"
    strip_w = width - visible_len(label) - 4
    if strip_w < 10:
        label = ""
        strip_w = width - 4
    if strip_w < 6:
        return ""
    frac = _frac(done, total)
    kept_frac = _frac(kept, total) if kept else 0.0
    head = min(strip_w - 1, int(frac * strip_w)) if total > 0 else 0
    saved_end = min(head, int(kept_frac * strip_w)) if kept_frac > 0 else 0
    # Static playhead keeps Pinokio logs calm between frame updates.
    cells: list[str] = []
    for i in range(strip_w):
        is_mark = strip_w >= 20 and i > 0 and i % max(4, strip_w // 10) == 0
        if i == head and 0 < frac < 1.0:
            cells.append(_paint("◆", pal["hot"], color, bold=True))
        elif i < saved_end:
            cells.append(_paint("━" if not is_mark else "┿", pal["ok"], color))
        elif i < head or (frac >= 1.0):
            rgb = _lerp(pal["accent"], pal["hot"], i / max(1, strip_w - 1))
            cells.append(_paint("━" if not is_mark else "╋", rgb, color))
        else:
            cells.append(_paint("┼" if is_mark else "─", pal["track"], color))
    edge_l = _paint("▐", pal["frame"], color)
    edge_r = _paint("▌", pal["frame"], color)
    return f"{edge_l}{''.join(cells)}{edge_r}{_paint(label, pal['muted'], color)}"


def _big_digits(text: str, height: int = 5) -> list[str]:
    if height == 5:
        rows = [""] * 5
        for idx, ch in enumerate(text):
            glyph = _BIG5.get(ch)
            if not glyph:
                continue
            gap = " " if idx else ""
            for r in range(5):
                rows[r] += gap + glyph[r]
        return rows
    out = []
    for top in (0, 2, 4):
        cells = []
        for ch in text:
            px = _DIG3.get(ch, "." * 15) + "..."
            cells.append("".join(" ▀▄█"[(px[top * 3 + x] == "x") + 2 * (px[top * 3 + 3 + x] == "x")] for x in range(3)))
        out.append(" ".join(cells))
    return out


def _wordmark(text: str, large: bool = True) -> list[str]:
    font = _WORD_LARGE if large else _WORD_SMALL
    rows = 6 if large else 3
    out = []
    for r in range(rows):
        out.append((" " if not large else "").join(font[ch][r] for ch in text if ch in font).rstrip())
    return out


def _theatre_mask(cols: int = 16, rows: int = 7, tick: int = 20) -> list[str]:
    """Braille theatre mask generated from a smooth face silhouette (2x4 subpixels per cell)."""
    w, h = cols * 2, rows * 4
    progress = _clamp(tick / 16.0)
    dots = [[0] * cols for _ in range(rows)]
    bit_map = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))
    for py in range(h):
        ny = (py / (h - 1)) * 2.0 - 1.0  # -1 top .. 1 chin
        for px in range(w):
            nx = (px / (w - 1)) * 2.0 - 1.0
            # Tapered mask outline: wider at cheeks/temples, narrower at chin.
            rx = 0.86 - 0.19 * max(0.0, ny) - 0.08 * ny * ny
            ry = 0.94
            d = (nx / rx) ** 2 + (ny / ry) ** 2
            on = False
            if 0.78 <= d <= 1.04:
                on = True
            elif d < 0.78:
                # Expressive arched brows.
                brow_l = abs(ny + 0.43 + 0.24 * (nx + 0.34) ** 2) < 0.068 and -0.58 < nx < -0.10
                brow_r = abs(ny + 0.43 + 0.24 * (nx - 0.34) ** 2) < 0.068 and 0.10 < nx < 0.58
                # Clean hollow almond eyes (outer ring only, slight duality).
                el_d = ((nx + 0.33) / 0.20) ** 2 + ((ny + 0.14) / 0.13) ** 2
                er_d = ((nx - 0.33) / 0.20) ** 2 + ((ny + 0.14) / 0.13) ** 2
                eye_l = 0.50 <= el_d <= 1.05
                eye_r = 0.46 <= er_d <= 1.05 and (ny < -0.04 or abs(nx - 0.33) < 0.17)
                # Subtle centre crease suggesting two identities meeting.
                nose = abs(nx - 0.025 * math.sin(ny * 2.8)) < 0.036 and -0.22 < ny < 0.24
                # Graceful curved smile.
                smile = abs(ny - (0.49 - 0.24 * (nx / 0.52) ** 2)) < 0.060 and abs(nx) < 0.42
                on = brow_l or brow_r or eye_l or eye_r or nose or smile
            if not on:
                continue
            # Reveal animation: deterministic shimmer wave from outer halo inward.
            if progress < 1.0:
                hval = ((px * 37 + py * 17) % 19) / 19.0
                reveal = (px / max(1, w - 1)) * 0.65 + hval * 0.35
                if reveal > progress:
                    continue
            dots[py // 4][px // 2] |= bit_map[py % 4][px % 2]
    return ["".join(chr(0x2800 + b) for b in row) for row in dots]


# ── section renderers ─────────────────────────────────────────────────────────────────────────────────────────────

def _state_pill(state: str, pal: dict[str, tuple[int, int, int]], color: str) -> str:
    label, key = _STATE_META.get(state, ("Ready", "ok"))
    rgb = pal[key]
    dot = "‖" if state == "paused" else "●"
    return f"{_paint(dot, rgb, color)} {_paint(label, rgb, color, bold=True)}"


def _render_hero_working(snap: dict[str, Any], job: dict[str, Any], width: int, height: int,
                         pal: dict[str, tuple[int, int, int]], color: str, tick: int, paused: bool,
                         want_film: bool, want_looks: bool) -> list[str]:
    done = _int(job.get("done")) or 0
    total = _int(job.get("total")) or 0
    kept = _int(job.get("kept"))
    fps = _num(job.get("fps"))
    left = _num(job.get("seconds_left"))
    frac = _frac(done, total)
    pct_int = int(round(frac * 100)) if total > 0 else 0
    pct_text = f"{pct_int}%"
    name = clean_text(job.get("name")) or "Untitled job"
    kind = _KIND_LABEL.get(str(job.get("kind") or "swap").lower(), "Face swap")
    size = clean_text(job.get("size"))
    part = clean_text(job.get("part"))
    msg = clean_text(job.get("message")) or ("Paused — press P to carry on" if paused else "Working on your video")
    ready = _ready_at(snap.get("now"), left)
    active = _as_dict(job.get("active_stage"))
    preparing = clean_text(job.get("preparing"))

    if preparing:
        elapsed = _num(job.get("preparing_elapsed"))
        headline = f"{_paint(_spin(tick), pal['accent'], color, bold=True)}  {_paint('Preparing models', pal['accent'], color, bold=True)}"
        detail = truncate_visible(_paint(preparing, pal["text"], color), width)
        clock = f"Preparing for {_fmt_short(elapsed)}" if elapsed is not None else "Preparing selected models"
        out = [truncate_visible(headline, width), detail, _paint(clock, pal["muted"], color)]
        if width >= 48:
            out.append(_bar(((tick % 12) + 1) / 12.0, width, pal, color, tick=tick, glint=True))
        return out

    stage_id = str(active.get("id") or "").lower()
    if active and stage_id in {"scan", "prepass", "finalize"}:
        stage_name = clean_text(active.get("name")) or stage_id.title()
        stage_done = _int(active.get("done"))
        stage_total = _int(active.get("total"))
        stage_left = _int(active.get("remaining"))
        stage_progress = _num(active.get("progress"))
        if stage_done is not None:
            done = stage_done
        if stage_total is not None:
            total = stage_total
        if stage_left is None and stage_total is not None:
            stage_left = max(0, stage_total - done)
        frac = _clamp(stage_progress) if stage_progress is not None else _frac(done, total)
        pct_int = int(round(frac * 100))
        stage_rate = _num(active.get("rate"))
        stage_eta = _num(active.get("eta_s"))
        note = clean_text(active.get("note"))
        frame_text = f"{_fmt_count(done)} / {_fmt_count(total)} frames" if stage_total is not None else f"{_fmt_count(done)} frames"
        if stage_left is not None:
            frame_text += f" · {_fmt_count(stage_left)} left"
        rate_text = f"{stage_rate:.1f} fps" if stage_rate is not None and stage_rate > 0 else ""
        eta_text = f"{_fmt_short(stage_eta)} left" if stage_eta is not None and stage_eta >= 0 else ""
        stage_ready = _ready_at(snap.get("now"), stage_eta) if eta_text else None
        ready_text = f"ready at about {stage_ready}" if stage_ready else ""
        timing = " · ".join(bit for bit in (rate_text, eta_text, ready_text) if bit)
        title = f"{_paint(_ellipsize(name, max(8, width - len(stage_name) - 12)), pal['text'], color, bold=True)}  "
        title += _paint(f"{stage_name} {pct_int}%", pal["accent"], color, bold=True)
        detail = _paint(frame_text, pal["text"], color)
        if timing:
            detail += f"  {_paint(timing, pal['hot'] if eta_text else pal['muted'], color)}"
        out = [truncate_visible(title, width),
               _bar(frac, width, pal, color, tick=tick, glint=not paused, c1=pal["accent"], c2=pal["hot"]),
               truncate_visible(detail, width)]
        if note and width >= 54:
            out.append(truncate_visible(_paint(f"{stage_name}: {note}", pal["muted"], color), width))
        return out

    if active and stage_id == "swap":
        stage_rate = _num(active.get("rate"))
        stage_eta = _num(active.get("eta_s"))
        if stage_rate is not None and stage_rate > 0:
            fps = stage_rate
        if stage_eta is not None:
            left = stage_eta
            ready = _ready_at(snap.get("now"), left)

    meta_bits = [kind]
    if size:
        meta_bits.append(size)
    if part:
        meta_bits.append(part)
    meta_str = " · ".join(meta_bits)

    remaining = max(0, total - done)
    count_str = (f"{_fmt_count(done)} / {_fmt_count(total)} frames · {_fmt_count(remaining)} left"
                 if total > 0 else f"{_fmt_count(done)} frames")
    if kept is not None and kept > 0 and kept != done:
        count_str += f" · {_fmt_count(kept)} saved"

    eta_base: list[str] = []
    if fps is not None and fps > 0:
        eta_base.append(f"{fps:.1f} fps")
    ready_tag = ""
    if paused:
        eta_base.append("paused")
    elif left is not None and left >= 0:
        eta_base.append(f"{_fmt_short(left)} left")
        if ready:
            ready_tag = f"ready at about {ready}"
    elif total > 0 and done >= total:
        eta_base.append("finishing up")
    elif total > 0 and str(job.get("kind") or "").lower() != "edit":
        eta_base.append("estimating time left")
    eta_str = " · ".join(eta_base + ([ready_tag] if ready_tag else []))

    def _fit_eta(max_w: int) -> str:
        if ready_tag and visible_len(eta_str) <= max_w:
            return eta_str
        short_eta = " · ".join(eta_base)
        if visible_len(short_eta) <= max_w:
            return short_eta
        if ready_tag:
            compact_ready = f"at {ready}"
            cand = " · ".join(eta_base + [compact_ready])
            if visible_len(cand) <= max_w:
                return cand
        return truncate_visible(short_eta, max_w)

    looks_raw = _as_list(job.get("looks"))
    looks_bits = []
    for item in looks_raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            k, v = clean_text(item[0]), clean_text(item[1])
            if k and v:
                looks_bits.append(f"{_paint(k, pal['muted'], color)} {_paint(v, pal['text'], color)}")
    looks_line = "   ".join(looks_bits)

    # Pick hero height: 5-row digits, 3-row digits, or 1-row inline.
    c_main = pal["warn"] if paused else pal["accent"]
    c_end = pal["accent"] if paused else pal["hot"]
    big_mode = 5 if (height >= 26 and width >= 72) else (3 if (height >= 11 and width >= 54) else 1)

    out: list[str] = []
    if big_mode == 5:
        digits = _big_digits(pct_text, 5)
        dw = max(len(r) for r in digits)
        gap = 3
        tx_w = max(12, width - dw - gap)
        title_line = f"{_paint(_ellipsize(name, max(8, tx_w - visible_len(meta_str) - 3)), c_main, color, bold=True)}"
        if meta_str and visible_len(title_line) + 3 + visible_len(meta_str) <= tx_w:
            title_line += _paint(f" · {meta_str}", pal["muted"], color)
        bar_w = max(10, tx_w - 2)
        bar_line = _bar(frac, bar_w, pal, color, tick=tick, glint=not paused, c1=c_main, c2=c_end)
        row2 = _paint(msg, pal["text"], color)
        if width >= 96 and count_str:
            row2 += _paint(f" · {count_str}", pal["muted"], color)
        info_rows = [
            title_line,
            row2,
            _paint(_fit_eta(tx_w), pal["hot"] if (not paused and left is not None) else pal["muted"], color, bold=bool(left and not paused)),
            bar_line,
            looks_line if (want_looks and looks_line) else _paint(count_str, pal["muted"], color),
        ]
        for i, drow in enumerate(digits):
            t_col = i / 4.0
            d_paint = _paint(drow.ljust(dw), _lerp(c_main, c_end, t_col), color, bold=True)
            out.append(truncate_visible(f"{d_paint}{' ' * gap}{info_rows[i]}", width))
        if want_film and total > 1:
            film = _filmstrip(done, total, kept, width, pal, color, tick)
            if film:
                out.append(film)
    elif big_mode == 3:
        digits = _big_digits(pct_text, 3)
        dw = max(len(r) for r in digits)
        gap = 2
        tx_w = max(10, width - dw - gap)
        name_cap = max(8, tx_w - (len(meta_str) + 3 if tx_w >= 48 else 0))
        t1 = _paint(_ellipsize(name, name_cap), c_main, color, bold=True)
        if meta_str and tx_w >= 48 and visible_len(t1) + 3 + visible_len(meta_str) <= tx_w:
            t1 += _paint(f" · {meta_str}", pal["muted"], color)
        t2 = _paint(f"{msg} · {count_str}" if tx_w >= 48 else msg, pal["text"], color)
        t3 = _paint(_fit_eta(tx_w) or count_str, pal["hot"] if not paused else pal["warn"], color)
        for i, drow in enumerate(digits):
            d_paint = _paint(drow.ljust(dw), _lerp(c_main, c_end, i / 2.0), color, bold=True)
            out.append(truncate_visible(f"{d_paint}{' ' * gap}{(t1, t2, t3)[i]}", width))
        out.append(_bar(frac, width, pal, color, tick=tick, glint=not paused, c1=c_main, c2=c_end))
        if want_film and total > 1:
            film = _filmstrip(done, total, kept, width, pal, color, tick)
            if film:
                out.append(film)
        if want_looks and looks_line:
            out.append(truncate_visible(looks_line, width))
    else:
        pct_tag = _paint(f"{pct_int:>3}%", c_main, color, bold=True)
        head = f"{pct_tag}  {_paint(name, pal['text'], color, bold=True)}"
        if meta_str and width >= 48:
            head += _paint(f" · {meta_str}", pal["muted"], color)
        out.append(truncate_visible(head, width))
        right_tag = f"  {_paint(eta_str or count_str, pal['muted'], color)}"
        bar_w = max(8, width - visible_len(right_tag))
        out.append(truncate_visible(_bar(frac, bar_w, pal, color, tick=tick, glint=not paused, c1=c_main, c2=c_end) + right_tag, width))
    return out


def _render_stages(stages_raw: Any, width: int, pal: dict[str, tuple[int, int, int]],
                   color: str, tick: int, compact: bool = False) -> list[str]:
    stages = [_as_dict(s) for s in _as_list(stages_raw)]
    if not stages:
        return []
    if compact:
        parts = []
        shorten = width < 76
        for s in stages:
            st = str(s.get("state") or "waiting").lower()
            nm = clean_text(s.get("name")) or "Step"
            progress = _num(s.get("progress"))
            pct = f" {int(round(_clamp(progress) * 100))}%" if st == "running" and progress is not None else ""
            if shorten and len(nm.split()) > 1:
                nm = nm.split()[0]
            if st == "running":
                mark = _paint(_spin(tick), pal["accent"], color, bold=True)
                done, total = _int(s.get("done")), _int(s.get("total"))
                remaining = _int(s.get("remaining"))
                meta = ""
                if done is not None and total is not None and total > 0 and width >= 54:
                    meta = f" {done:,}/{total:,}"
                    if remaining is not None and width >= 68:
                        meta += f" {remaining:,} left"
                eta = _num(s.get("eta_s"))
                if eta is not None and eta >= 0 and width >= 82:
                    meta += f" {_fmt_short(eta)} left"
                note = clean_text(s.get("note"))
                if note and width >= 104:
                    meta += f" {note}"
                parts.append(f"{mark} {_paint(nm + pct + meta, pal['accent'], color, bold=True)}")
            else:
                ch, key = _STAGE_MARK.get(st, ("○", "muted"))
                parts.append(f"{_paint(ch, pal[key], color)} {_paint(nm, pal['text'] if st == 'done' else pal['muted'], color)}")
        sep = _paint(" ── ", pal["track"], color)
        return [truncate_visible(sep.join(parts), width)]

    names = [clean_text(s.get("name")) or "Step" for s in stages]
    w_name = min(22, max(10, max(visible_len(n) for n in names)))
    w_sec = 7
    out: list[str] = []
    for i, (s, nm) in enumerate(zip(stages, names)):
        st = str(s.get("state") or "waiting").lower()
        secs = _num(s.get("seconds"))
        note = clean_text(s.get("note"))
        progress = _num(s.get("progress"))
        done, total = _int(s.get("done")), _int(s.get("total"))
        remaining = _int(s.get("remaining"))
        rate, eta = _num(s.get("rate")), _num(s.get("eta_s"))
        if st == "running":
            mark = _paint(_spin(tick), pal["accent"], color, bold=True)
            nm_p = _paint(pad_visible(nm, w_name), pal["accent"], color, bold=True)
            sec_p = _paint(pad_visible(_fmt_short(secs) if secs is not None else "", w_sec, ">"), pal["text"], color)
            progress_p = ""
            if progress is not None:
                pct = f"{int(round(_clamp(progress) * 100))}%"
                if width >= 76:
                    progress_p = _bar(progress, 10, pal, color, tick=tick, glint=True)
                note = f"{pct} {note}" if note else f"{pct} complete"
            stats = []
            if done is not None and total is not None and total > 0:
                stats.append(f"{done:,}/{total:,}")
                if remaining is not None:
                    stats.append(f"{remaining:,} left")
            if rate is not None and rate > 0:
                stats.append(f"{rate:.1f} fps")
            if eta is not None and eta >= 0:
                stats.append(f"{_fmt_short(eta)} left")
            if stats:
                note = " · ".join(stats + ([note] if note else []))
            if not note:
                note = "working now"
            prefix = f"{mark}  {nm_p}  {sec_p}  {progress_p} "
            note_cap = max(0, width - visible_len(prefix))
            note_p = _paint(truncate_visible(note, note_cap), pal["text"], color)
        else:
            ch, key = _STAGE_MARK.get(st, ("○", "muted"))
            mark = _paint(ch, pal[key], color, bold=(st == "failed"))
            nm_col = pal["text"] if st == "done" else pal[key]
            nm_p = _paint(pad_visible(nm, w_name), nm_col, color)
            sec_p = _paint(pad_visible(_fmt_short(secs) if (secs is not None and st in ("done", "failed")) else "", w_sec, ">"), pal["muted"], color)
            if not note:
                note = {"done": "done", "waiting": "waiting", "skipped": "not needed", "failed": "stopped"}.get(st, "")
            note_p = _paint(note, pal["bad"] if st == "failed" else pal["muted"], color)
            progress_p = ""
        line = f"{mark}  {nm_p}  {sec_p}  {progress_p} {note_p}"
        out.append(truncate_visible(line, width))
    return out


def _render_pipeline_steps(raw: Any, width: int, pal: dict[str, tuple[int, int, int]],
                           color: str, tick: int) -> list[str]:
    """Show the measured operations that make up a swap, in one or two rows."""
    steps = [_as_dict(item) for item in _as_list(raw)]
    if not steps or width <= 0:
        return []
    items = []
    for step in steps:
        label = clean_text(step.get("label")) or clean_text(step.get("id")) or "Step"
        model = clean_text(step.get("model"))
        step_id = str(step.get("id") or "").lower()
        name = model if step_id not in {"analysis", "composite"} and model and model.lower() not in {label.lower(), "none"} else label
        avg = _num(step.get("avg_ms"))
        calls = _int(step.get("calls")) or 0
        timing = f" {avg:.1f}ms/f" if avg is not None else ""
        name = _ellipsize(name, max(8, min(24, width // 3)))
        active = bool(step.get("active"))
        glyph = "▸" if active else "●" if calls else "○"
        rgb = pal["hot"] if active else pal["accent"] if calls else pal["muted"]
        items.append(_paint(glyph, rgb, color, bold=active) + " " +
                     _paint(name + timing, rgb if active else pal["text"] if calls else pal["muted"], color,
                            bold=active))

    prefix = _paint("Swap steps", pal["accent"], color, bold=True) + "  "
    rows = [prefix]
    current = prefix
    for item in items:
        candidate = current + ("  " if current != prefix else "") + item
        if visible_len(candidate) > width and current != prefix and len(rows) < 2:
            rows.append("  " + item)
            current = rows[-1]
        else:
            if visible_len(candidate) > width:
                item = truncate_visible(item, max(0, width - visible_len(current)))
            current = candidate
            rows[-1] = current
    return [truncate_visible(row, width) for row in rows]


def _render_meters(system: dict[str, Any], width: int, pal: dict[str, tuple[int, int, int]],
                   color: str) -> str:
    items: list[tuple[str, float | None, str, tuple[int, int, int]]] = []
    gpu = _num(system.get("gpu"))
    temp = _num(system.get("gpu_temp"))
    watts = _num(system.get("gpu_watts"))
    if gpu is not None:
        g_rgb = _heat_rgb(temp, 78, 85, pal) if temp is not None else pal["accent"]
        txt = f"{gpu:.0f}%"
        if temp is not None and width >= 70:
            txt += f" {temp:.0f}°C"
        if watts is not None and width >= 110:
            txt += f" {watts:.0f}W"
        items.append(("GPU", gpu / 100.0, txt, g_rgb))
    vu, vt = _num(system.get("vram_used")), _num(system.get("vram_total"))
    if vu is not None and vt is not None and vt > 0:
        pct = 100.0 * vu / vt
        items.append(("VRAM", pct / 100.0, f"{vu:.1f}/{vt:.0f} GB", _heat_rgb(pct, 85, 94, pal)))
    cpu = _num(system.get("cpu"))
    if cpu is not None:
        items.append(("CPU", cpu / 100.0, f"{cpu:.0f}%", pal["accent"]))
    ru, rt = _num(system.get("ram_used")), _num(system.get("ram_total"))
    if ru is not None and rt is not None and rt > 0:
        pct = 100.0 * ru / rt
        items.append(("RAM", pct / 100.0, f"{ru:.0f}/{rt:.0f} GB", _heat_rgb(pct, 85, 94, pal)))
    disk = _num(system.get("disk_free"))
    if disk is not None and width >= 84:
        d_rgb = _heat_rgb(disk, 20, 5, pal, low=True)
        items.append(("Disk", None, f"{disk:.0f} GB free", d_rgb))
    if not items:
        return ""
    sep = _paint("   ", pal["muted"], color)
    bar_w = 10 if width >= 132 else (7 if width >= 96 else (5 if width >= 74 else 0))
    cells = []
    for label, frac, txt, rgb in items:
        val = _paint(txt, rgb if rgb != pal["accent"] else pal["text"], color, bold=(rgb == pal["bad"]))
        if frac is not None and bar_w >= 4:
            cells.append(f"{_paint(label, pal['muted'], color)} {_mini_bar(frac, bar_w, rgb, pal, color)} {val}")
        else:
            cells.append(f"{_paint(label, pal['muted'], color)} {val}")
    line = sep.join(cells)
    if visible_len(line) > width and bar_w > 0:
        cells = []
        for label, frac, txt, rgb in items:
            if label == "Disk" and width < 90:
                continue
            val = _paint(txt, rgb if rgb != pal["accent"] else pal["text"], color)
            cells.append(f"{_paint(label, pal['muted'], color)} {val}")
        line = _paint("  ", pal["muted"], color).join(cells)
    return truncate_visible(line, width)


def _render_sparklines(fps_hist: Any, gpu_hist: Any, system: dict[str, Any], fps_now: float | None,
                       width: int, tall: bool, pal: dict[str, tuple[int, int, int]], color: str) -> list[str]:
    fps_vals = [n for n in (_num(x) for x in _as_list(fps_hist)) if n is not None]
    gpu_vals = [n for n in (_num(x) for x in _as_list(gpu_hist)) if n is not None]
    if not fps_vals and not gpu_vals:
        return []
    cur_fps = fps_now if fps_now is not None else (fps_vals[-1] if fps_vals else None)
    fps_lbl = "Speed"
    fps_stat = (f"{cur_fps:.1f} fps" if cur_fps is not None else "--")
    if fps_vals and width >= 96:
        fps_stat += f"  peak {max(fps_vals):.1f}"
    gpu_lbl = _short_gpu(system.get("gpu_name")) or "GPU"
    gpu_now = _num(system.get("gpu"))
    if gpu_now is None and gpu_vals:
        gpu_now = gpu_vals[-1]
    gpu_stat = f"{gpu_now:.0f}%" if gpu_now is not None else "--"
    if _num(system.get("gpu_temp")) is not None:
        gpu_stat += f" · {_num(system.get('gpu_temp')):.0f}°C"

    def one(label: str, vals: list[float], stat: str, rgb: tuple[int, int, int], w: int,
            lo: float | None = None, hi: float | None = None) -> list[str]:
        if tall:
            t_row, b_row = _sparkline_2row(vals, w, rgb, pal, color, lo=lo, hi=hi)
            head = f"{_paint(label, pal['muted'], color)}  {_paint(stat, pal['text'], color, bold=True)}"
            return [pad_visible(head, w), t_row, b_row]
        prefix = f"{_paint(label, pal['muted'], color)} "
        suffix = f" {_paint(stat, pal['text'], color)}"
        sw = max(8, w - visible_len(prefix) - visible_len(suffix))
        return [pad_visible(prefix + _sparkline(vals, sw, rgb, pal, color, lo=lo, hi=hi) + suffix, w)]

    if fps_vals and gpu_vals and width >= 90:
        gap = 4
        col_w = (width - gap) // 2
        left = one(fps_lbl, fps_vals, fps_stat, pal["accent"], col_w, lo=0.0)
        g_rgb = _heat_rgb(_num(system.get("gpu_temp")) or 0, 78, 85, pal)
        right = one(gpu_lbl, gpu_vals, gpu_stat, g_rgb, width - col_w - gap, lo=0.0, hi=100.0)
        return [f"{l}{' ' * gap}{r}" for l, r in zip(left, right)]
    if fps_vals:
        return one(fps_lbl, fps_vals, fps_stat, pal["accent"], width, lo=0.0)
    g_rgb = _heat_rgb(_num(system.get("gpu_temp")) or 0, 78, 85, pal)
    return one(gpu_lbl, gpu_vals, gpu_stat, g_rgb, width, lo=0.0, hi=100.0)


def _render_downloads(downloads: Any, width: int, max_rows: int, pal: dict[str, tuple[int, int, int]],
                      color: str, tick: int) -> list[str]:
    items = [_as_dict(d) for d in _as_list(downloads)]
    if not items or max_rows <= 0:
        return []
    out: list[str] = []
    for d in items[:max_rows]:
        nm = clean_text(d.get("name")) or "file"
        done, total, speed = _num(d.get("done")) or 0, _num(d.get("total")) or 0, _num(d.get("speed"))
        frac = _frac(done, total)
        info = f"{int(round(frac * 100)):>3}%"
        if width >= 72 and total > 0:
            info += f"  {_fmt_bytes(done)} / {_fmt_bytes(total)}"
        if width >= 88 and speed is not None and speed > 0:
            info += f"  {_fmt_bytes(speed)}/s"
        w_name = min(28, max(10, width // 4))
        bar_w = max(6, width - w_name - visible_len(info) - 6)
        bar = _bar(frac, bar_w, pal, color, tick=tick, glint=False, c1=pal["accent"], c2=pal["ok"])
        out.append(truncate_visible(f"{_paint('↓', pal['accent'], color)} {_paint(pad_visible(_ellipsize(nm, w_name), w_name), pal['text'], color)}  {bar}  {_paint(info, pal['muted'], color)}", width))
    return out


def _render_queue(queue_raw: Any, paused: bool, q_left: Any, width: int, max_rows: int,
                  pal: dict[str, tuple[int, int, int]], color: str, tick: int, box: _Box | None = None) -> list[str]:
    items = [_as_dict(q) for q in _as_list(queue_raw)]
    if not items or max_rows <= 0:
        return []
    counts = {"running": 0, "queued": 0, "done": 0, "cancelled": 0, "error": 0}
    for q in items:
        st = str(q.get("state") or "queued").lower()
        counts[st if st in counts else "queued"] += 1
    header_parts = [f"Queue · {len(items)}"]
    if counts["queued"]:
        header_parts.append(f"{counts['queued']} waiting")
    if counts["done"]:
        header_parts.append(f"{counts['done']} done")
    if counts["error"]:
        header_parts.append(f"{counts['error']} problem")
    if paused:
        header_parts.append("paused")
    elif _num(q_left) is not None and _num(q_left) > 0:
        header_parts.append(f"swap work about {_fmt_short(q_left)} left")
    hdr_cap = max(8, width - 5)
    while len(header_parts) > 1 and visible_len(" · ".join(header_parts)) > hdr_cap:
        header_parts.pop()
    header = " · ".join(header_parts)
    rule = box.rule(_paint(header, pal["muted"], color)) if box else _inline_rule(_paint(header, pal["muted"], color), width, pal, color)
    if max_rows == 1:
        return [rule]

    rows_avail = max_rows - 1
    show_col_hdr = rows_avail >= 3 and width >= 66
    body_cap = rows_avail - (1 if show_col_hdr else 0)

    # Window around running item, else first queued item.
    if len(items) <= body_cap:
        start, end = 0, len(items)
    else:
        focus = next((i for i, q in enumerate(items) if str(q.get("state") or "").lower() == "running"), None)
        if focus is None:
            focus = next((i for i, q in enumerate(items) if str(q.get("state") or "").lower() == "queued"), 0)
        if body_cap <= 1:
            start, end = focus, focus + 1
        else:
            cap = max(1, body_cap - 1)  # leave one line for "... more"
            start = focus if cap == 1 else max(0, min(len(items) - cap, focus - 1))
            end = start + cap

    narrow = width < 78
    w_idx, w_st, w_fr, w_fps, w_t = (3, 9, 11, 7, 8) if narrow else (3, 10, 14, 9, 9)
    fixed = w_idx + w_st + w_fr + (0 if narrow else w_fps) + w_t + (4 if narrow else 5)
    w_note = 0 if width < 108 else min(28, (width - fixed) // 3)
    w_name = max(10, width - fixed - w_note - (1 if w_note else 0))

    lines = [rule]
    if show_col_hdr:
        hdr = [pad_visible("#", w_idx, ">"), pad_visible("STATE", w_st), pad_visible("FILE", w_name),
               pad_visible("FRAMES", w_fr, ">")]
        if not narrow:
            hdr.append(pad_visible("SPEED", w_fps, ">"))
        hdr.append(pad_visible("TIME", w_t, ">"))
        if w_note:
            hdr.append(pad_visible("NOTE", w_note))
        lines.append(_paint(" ".join(hdr), pal["muted"], color))

    state_word = {"running": "running", "queued": "waiting", "done": "done", "cancelled": "stopped", "error": "problem"}
    for idx in range(start, end):
        q = items[idx]
        st = str(q.get("state") or "queued").lower()
        nm = clean_text(q.get("name")) or f"item {idx + 1}"
        done, total = _int(q.get("done")), _int(q.get("total"))
        fr_txt = f"{_fmt_count(done)}/{_fmt_count(total)}" if (total and total > 0) else (_fmt_count(done) if done is not None else "--")
        fps = _num(q.get("fps"))
        fps_txt = f"{fps:.1f}" if fps is not None and fps > 0 else "--"
        el_txt = _fmt_short(q.get("elapsed")) if _num(q.get("elapsed")) is not None else "--"
        note = clean_text(q.get("message"))
        if st == "running":
            mark, rgb = "▸", pal["accent"]
        else:
            mark, key = _STAGE_MARK.get(st, ("○", "muted"))
            rgb = pal[key]
        st_cell = f"{mark} {state_word.get(st, 'waiting')}"
        cells = [pad_visible(str(idx + 1), w_idx, ">"), pad_visible(st_cell, w_st), pad_visible(_ellipsize(nm, w_name), w_name),
                 pad_visible(fr_txt, w_fr, ">")]
        if not narrow:
            cells.append(pad_visible(fps_txt, w_fps, ">"))
        cells.append(pad_visible(el_txt, w_t, ">"))
        if w_note:
            cells.append(truncate_visible(note, w_note))
        row = " ".join(cells)
        lines.append(_paint(row, rgb if st != "done" else pal["text"], color, bold=(st == "running")))
    if start > 0 or end < len(items):
        more = []
        if start > 0:
            more.append(f"{start} earlier")
        if end < len(items):
            more.append(f"{len(items) - end} more below")
        if body_cap > 1:
            lines.append(_paint("  … " + " · ".join(more), pal["muted"], color))
    return lines


def _render_notes(notes_raw: Any, width: int, max_rows: int, pal: dict[str, tuple[int, int, int]],
                  color: str) -> list[str]:
    items = [_as_dict(n) for n in _as_list(notes_raw)]
    if not items or max_rows <= 0:
        return []
    out: list[str] = []
    for n in items[-max_rows:]:
        lvl = str(n.get("level") or "info").lower()
        ch, key = _NOTE_MARK.get(lvl, ("·", "muted"))
        stamp = _fmt_clock(n.get("time"))
        txt = clean_text(n.get("text"))
        cnt = _int(n.get("count"))
        tail = f" (×{cnt})" if cnt is not None and cnt > 1 else ""
        head = f"{_paint(stamp, pal['muted'], color)}  " if stamp else ""
        mark = _paint(ch, pal[key], color, bold=(lvl == "bad"))
        body_max = max(8, width - visible_len(head) - 4 - len(tail))
        body = truncate_visible(txt, body_max)
        out.append(truncate_visible(f"{head}{mark}  {_paint(body, pal[key] if lvl in ('warn', 'bad') else pal['text'], color)}{_paint(tail, pal['muted'], color)}", width))
    return out


def _render_footer(keys_raw: Any, flash: Any, width: int, pal: dict[str, tuple[int, int, int]],
                   color: str) -> str:
    msg = clean_text(flash)
    if msg:
        return truncate_visible(f"{_paint('▸', pal['hot'], color, bold=True)} {_paint(msg, pal['text'], color, bold=True)}", width)
    keys = [k for k in _as_list(keys_raw) if isinstance(k, (list, tuple)) and len(k) >= 2]
    if not keys:
        return ""
    sep = "   " if width >= 76 else "  "
    parts = []
    for k, label in keys:
        ks, ls = clean_text(k), clean_text(label)
        if ks and ls:
            parts.append(f"{_paint(f'[{ks}]', pal['accent'], color, bold=True)} {_paint(ls, pal['muted'], color)}")
    line = sep.join(parts)
    if visible_len(line) > width:
        line = "  ".join(f"{_paint(clean_text(k), pal['accent'], color, bold=True)} {_paint(clean_text(l), pal['muted'], color)}" for k, l in keys)
    return truncate_visible(line, width)


def _render_url_line(url: str, label: str, width: int, pal: dict[str, tuple[int, int, int]], color: str) -> str:
    """Print URL in one contiguous piece with zero escape codes inside it."""
    if not url:
        return ""
    prefix = f"{_paint(label, pal['muted'], color)}  " if label else ""
    if visible_len(prefix) + visible_len(url) <= width:
        return prefix + url
    if visible_len(url) <= width:
        return url
    return truncate_visible(url, width)


# ── idle & starting screens ───────────────────────────────────────────────────────────────────────────────────────

def _render_idle(snap: dict[str, Any], width: int, height: int, pal: dict[str, tuple[int, int, int]],
                 color: str, tick: int) -> list[str]:
    url = _clean_url(snap.get("url"))
    msg = clean_text(snap.get("message")) or "Ready when you are."
    phone = _int(snap.get("phone"))
    last = _as_dict(snap.get("last")) if isinstance(snap.get("last"), dict) else None
    out: list[str] = []

    if height >= 28 and width >= 66:
        wm = _wordmark("RECAST", large=False)
        mask = _theatre_mask(12, 4, tick=20) if width >= 88 else []
        for i in range(max(len(wm), len(mask))):
            wrow = wm[i] if i < len(wm) else ""
            head = _grad_text(wrow.ljust(25), pal["accent"], pal["hot"], color, bold=True, phase=i * 0.06)
            if i == 3:
                head = _paint("Personal face swap studio", pal["muted"], color)
            if mask and i < len(mask):
                m_part = _grad_text(mask[i], pal["accent"], pal["hot"], color, bold=False, phase=0.25)
                out.append(truncate_visible(f"{head}   {m_part}", width))
            else:
                out.append(truncate_visible(head.rstrip(), width))
        if not mask:
            out.append(_paint("Personal face swap studio", pal["muted"], color))
        out.append("")

    # Status + URL hero
    dot = _paint("●", pal["ok"], color, bold=True)
    out.append(truncate_visible(f"{dot}  {_paint(msg, pal['ok'], color, bold=True)}", width))
    if url:
        out.append(_render_url_line(url, "Open in your browser", width, pal, color))
    if phone is not None:
        p_txt = "No phones connected" if phone <= 0 else ("1 phone connected" if phone == 1 else f"{phone} phones connected")
        out.append(_paint(f"·  {p_txt}", pal["muted"], color))

    # Two-column How to begin / Made last on wide displays, stacked when narrow.
    two_col = last is not None and width >= 96 and height >= 16
    if two_col:
        out.append("")
        gap = 5
        col_w = (width - gap) // 2
        r_w = width - col_w - gap
        ok = bool(last.get("ok"))
        nm = clean_text(last.get("name")) or "Last job"
        st_txt = _paint("✓ Finished", pal["ok"], color, bold=True) if ok else _paint("✗ Stopped", pal["bad"], color, bold=True)
        bits = []
        if _num(last.get("elapsed")) is not None:
            bits.append(_fmt_short(last.get("elapsed")))
        if _int(last.get("done")) is not None:
            bits.append(f"{_fmt_count(last.get('done'))} frames")
        if _num(last.get("fps")) is not None and _num(last.get("fps")) > 0:
            bits.append(f"{_num(last.get('fps')):.1f} fps")
        lmsg = clean_text(last.get("timing_summary")) or clean_text(last.get("message"))
        left_blk = [
            _inline_rule(_paint("How to begin", pal["muted"], color), col_w, pal, color),
            f"  {_paint('1.', pal['accent'], color, bold=True)}  {_paint('Add a photo of the face you want to use', pal['text'], color)}",
            f"  {_paint('2.', pal['accent'], color, bold=True)}  {_paint('Pick a photo or video to change', pal['text'], color)}",
            f"  {_paint('3.', pal['accent'], color, bold=True)}  {_paint('Press Start — results save themselves', pal['text'], color)}",
        ]
        right_blk = [
            _inline_rule(_paint("Made last", pal["muted"], color), r_w, pal, color),
            f"  {st_txt}  {_paint(_ellipsize(nm, max(10, r_w - 16)), pal['text'], color, bold=True)}",
            f"  {_paint(' · '.join(bits), pal['muted'], color)}" if bits else "",
            f"  {_paint(_ellipsize(lmsg, max(10, r_w - 4)), pal['muted'], color)}" if lmsg else "",
        ]
        sep = f"  {_paint('│', pal['track'], color)}  "
        for l_row, r_row in zip(left_blk, right_blk):
            out.append(truncate_visible(pad_visible(l_row, col_w) + sep + pad_visible(r_row, r_w), width))
    else:
        if height >= 16:
            out.append("")
            out.append(_inline_rule(_paint("How to begin", pal["muted"], color), width, pal, color))
            for num, txt in (
                ("1", "Add a photo of the face you want to use"),
                ("2", "Pick a photo or video to change"),
                ("3", "Press Start — your result saves automatically"),
            ):
                out.append(truncate_visible(f"  {_paint(num + '.', pal['accent'], color, bold=True)}  {_paint(txt, pal['text'], color)}", width))
        if last and height >= 12:
            out.append("")
            ok = bool(last.get("ok"))
            nm = clean_text(last.get("name")) or "Last job"
            st_txt = _paint("✓ Finished", pal["ok"], color, bold=True) if ok else _paint("✗ Stopped", pal["bad"], color, bold=True)
            bits = [nm]
            if _num(last.get("elapsed")) is not None:
                bits.append(_fmt_short(last.get("elapsed")))
            if _int(last.get("done")) is not None:
                bits.append(f"{_fmt_count(last.get('done'))} frames")
            if _num(last.get("fps")) is not None and _num(last.get("fps")) > 0:
                bits.append(f"{_num(last.get('fps')):.1f} fps")
            out.append(_inline_rule(_paint("Made last", pal["muted"], color), width, pal, color))
            out.append(truncate_visible(f"  {st_txt}   {_paint(' · '.join(bits), pal['text'], color)}", width))
            lmsg = clean_text(last.get("timing_summary")) or clean_text(last.get("message"))
            if lmsg:
                out.append(truncate_visible(f"  {_paint(lmsg, pal['muted'], color)}", width))
    return out


def _render_starting(snap: dict[str, Any], width: int, height: int, pal: dict[str, tuple[int, int, int]],
                     color: str, tick: int) -> list[str]:
    url = _clean_url(snap.get("url"))
    msg = clean_text(snap.get("message")) or "Getting Recast ready…"
    out: list[str] = []
    if height >= 18 and width >= 54:
        wm = _wordmark("RECAST", large=False)
        for i, row in enumerate(wm):
            out.append(_grad_text(row, pal["accent"], pal["hot"], color, bold=True, phase=i * 0.08))
        out.append("")
    out.append(truncate_visible(f"{_paint(_spin(tick), pal['warn'], color, bold=True)}  {_paint(msg, pal['text'], color, bold=True)}", width))
    bar_w = max(12, width)
    out.append(_bar(0.35, bar_w, pal, color, tick=tick, glint=True))
    if url:
        out.append(_render_url_line(url, "Will open at", width, pal, color))
    return out


# ── public API ────────────────────────────────────────────────────────────────────────────────────────────────────

def compose(snap: Any, width: int, height: int, theme: str = "nebula",
            color: str = "true", detailed: bool = False) -> list[str]:
    """Compose the full live dashboard panel within `width` x `height`."""
    width, height = int(width or 0), int(height or 0)
    if width <= 0 or height <= 0:
        return []
    pal = _theme(theme)
    cm = _mode(color)
    s = _as_dict(snap)
    tick = _int(s.get("tick")) or 0
    state = str(s.get("state") or "ready").lower()
    if state not in _STATE_META:
        state = "ready"
    version = clean_text(s.get("version"))
    now = _num(s.get("now"))
    started = _num(s.get("started"))
    phone = _int(s.get("phone"))
    system = _as_dict(s.get("system"))
    job = _as_dict(s.get("job")) if isinstance(s.get("job"), dict) else None
    paused = state == "paused"

    if width < 20 or height < 5:
        badge = f"RECAST {version}".strip()
        st_lbl = _STATE_META[state][0]
        body = [f"{badge} · {st_lbl}"]
        if job:
            body.append(f"{int(round(_frac(job.get('done'), job.get('total')) * 100))}% {clean_text(job.get('name'))}")
        elif _clean_url(s.get("url")):
            body.append(_clean_url(s.get("url")))
        return _finalize(body, width, height, cm)

    box = _Box(width, pal, cm)
    brand = _paint("RECAST", pal["accent"], cm, bold=True)
    ver_p = f" {_paint(version, pal['muted'], cm)}" if version else ""
    left_hdr = f"{brand}{ver_p}  {_state_pill(state, pal, cm)}"
    right_bits: list[str] = []
    if job and _num(job.get("elapsed")) is not None:
        right_bits.append(_fmt_dur(job.get("elapsed")))
    elif now is not None and started is not None and now >= started and width >= 92:
        right_bits.append(f"up {_fmt_short(now - started)}")
    if phone is not None and phone > 0 and width >= 80:
        right_bits.append("1 phone" if phone == 1 else f"{phone} phones")
    clk = _fmt_clock(now)
    if clk:
        right_bits.append(clk)
    right_hdr = _paint(" · ".join(right_bits), pal["muted"], cm) if right_bits else ""

    footer_str = _render_footer(s.get("keys"), s.get("flash"), box.inner, pal, cm)
    meters_str = _render_meters(system, box.inner, pal, cm)
    has_footer = bool(footer_str) and height >= 7
    body_cap = height - 2 - (1 if has_footer else 0)

    # Assemble prioritised sections so short terminals degrade cleanly.
    sections: list[tuple[str, list[str]]] = []

    if job is not None and state in ("working", "paused", "error"):
        if state == "error":
            emsg = re.sub(r"(?i)^problem:\s*", "", clean_text(s.get("message"))) or "Something went wrong."
            sections.append(("error", [truncate_visible(f"{_paint('✗ Problem:', pal['bad'], cm, bold=True)} {_paint(emsg, pal['text'], cm)}", box.inner)]))
        want_film = height >= 16 or (height >= 12 and not s.get("queue"))
        want_looks = height >= 20
        hero = _render_hero_working(s, job, box.inner, height, pal, cm, tick, paused, want_film, want_looks)
        sections.append(("hero", hero))
        stages = _as_list(job.get("stages"))
        if stages:
            compact_stages = height < 22 or (detailed and height < 26)
            sections.append(("stages", _render_stages(stages, box.inner, pal, cm, tick, compact=compact_stages)))
        pipeline = _as_list(job.get("pipeline_steps"))
        if pipeline and height >= 18:
            sections.append(("pipeline", _render_pipeline_steps(pipeline, box.inner, pal, cm, tick)))
    elif state == "starting":
        sections.append(("starting", _render_starting(s, box.inner, body_cap, pal, cm, tick)))
    elif state == "error":
        emsg = re.sub(r"(?i)^problem:\s*", "", clean_text(s.get("message"))) or "Something went wrong."
        err_lines = [truncate_visible(f"{_paint('✗ Problem:', pal['bad'], cm, bold=True)} {_paint(emsg, pal['text'], cm, bold=True)}", box.inner)]
        url = _clean_url(s.get("url"))
        if url:
            err_lines.append(_render_url_line(url, "Address", box.inner, pal, cm))
        if isinstance(s.get("last"), dict):
            last = s["last"]
            err_lines.append(truncate_visible(_paint(f"Last job: {clean_text(last.get('name'))} · {clean_text(last.get('message'))}", pal["muted"], cm), box.inner))
        sections.append(("error", err_lines))
    else:
        sections.append(("idle", _render_idle(s, box.inner, body_cap, pal, cm, tick)))

    # Used lines so far (always keep core hero/idle + stages if room).
    rendered: list[tuple[str, list[str]]] = []
    used = 0
    for kind, lines in sections:
        if used + len(lines) <= body_cap:
            rendered.append((kind, lines))
            used += len(lines)
        elif kind == "stages" and used < body_cap:
            compact = _render_stages(job.get("stages") if job else [], box.inner, pal, cm, tick, compact=True)
            if compact:
                rendered.append((kind, compact[:body_cap - used]))
                used += len(compact[:body_cap - used])
        elif kind in ("hero", "idle", "starting", "error"):
            fit = lines[:max(1, body_cap - used)]
            rendered.append((kind, fit))
            used += len(fit)

    rem = body_cap - used

    # Optional sparklines (FPS + GPU) when room allows.
    fps_hist = job.get("fps_history") if job else None
    gpu_hist = s.get("gpu_history")
    want_spark = detailed or height >= 21
    spark_lines: list[str] = []
    if want_spark and rem >= 2:
        tall_spark = (detailed and height >= 30 and rem >= 6) or (width >= 136 and height >= 30 and rem >= 6)
        cand = _render_sparklines(fps_hist, gpu_hist, system, _num(job.get("fps")) if job else None,
                                  box.inner, tall=tall_spark, pal=pal, color=cm)
        if cand and len(cand) <= rem:
            spark_lines = cand
            rem -= len(spark_lines)
        elif tall_spark:
            cand = _render_sparklines(fps_hist, gpu_hist, system, _num(job.get("fps")) if job else None,
                                      box.inner, tall=False, pal=pal, color=cm)
            if cand and len(cand) <= rem:
                spark_lines = cand
                rem -= len(spark_lines)

    # System meters line.
    meter_lines: list[str] = []
    if meters_str and rem >= 1:
        meter_lines = [meters_str]
        rem -= 1

    # Downloads strip (skip when tiny terminal already has a queue).
    dl_lines: list[str] = []
    if s.get("downloads") and rem >= 1 and not (height <= 12 and s.get("queue")):
        dl_cap = min(3 if not detailed else 5, rem)
        dl_lines = _render_downloads(s.get("downloads"), box.inner, dl_cap, pal, cm, tick)
        rem -= len(dl_lines)

    # Queue table.
    notes_raw = _as_list(s.get("notes"))
    q_lines: list[str] = []
    q_raw = _as_list(s.get("queue"))
    if q_raw and rem >= 2:
        q_reserve = min(len(notes_raw) + 1, 6 if detailed else 3) if (detailed and notes_raw) else 0
        q_cap = min(len(q_raw) + 2, 12 if detailed else 7, max(2, rem - q_reserve))
        q_lines = _render_queue(q_raw, bool(s.get("queue_paused")), s.get("queue_left"),
                                box.inner, q_cap, pal, cm, tick)
        rem -= len(q_lines)

    # Recent notes (detailed brings up to 50).
    note_lines: list[str] = []
    if notes_raw and rem >= 2:
        n_cap = min(len(notes_raw), 50 if detailed else 4, rem - 1)
        note_body = _render_notes(notes_raw, box.inner, n_cap, pal, cm)
        if note_body:
            note_lines = [_inline_rule(_paint("Notes", pal["muted"], cm), box.inner, pal, cm)] + note_body
            rem -= len(note_lines)

    # Assemble blocks in visual order.
    blocks: list[list[str]] = [lines for _, lines in rendered if lines]
    if spark_lines:
        blocks.append(spark_lines)
    if meter_lines:
        blocks.append(meter_lines)
    if dl_lines:
        blocks.append(dl_lines)
    if q_lines:
        blocks.append(q_lines)
    if note_lines:
        blocks.append(note_lines)

    # Add breathing room (blank rows) when height allows.
    gaps = len(blocks) + (1 if has_footer else 0)
    airy = rem >= gaps + 1

    # Also show URL unobtrusively on bottom border while working when wide enough.
    bot_right = ""
    if job and box.width >= 90:
        url = _clean_url(s.get("url"))
        if url and len(url) + 12 < box.width:
            bot_right = url

    lines_out = [box.top(left_hdr, right_hdr)]
    for i, blk in enumerate(blocks):
        if airy and i > 0:
            lines_out.append(box.row())
        elif airy and i == 0 and rem >= gaps + 2:
            lines_out.append(box.row())
        for ln in blk:
            lines_out.append(box.row(ln))
    if has_footer:
        if airy:
            lines_out.append(box.row())
        lines_out.append(box.rule() if height >= 20 else box.row(_paint("─" * box.inner, pal["track"], cm)))
        lines_out.append(box.row(footer_str))
    lines_out.append(box.bottom(bot_right))

    # Guarantee we never exceed height even with extra rule row.
    if len(lines_out) > height:
        # Rebuild tightly without extra blank/rule lines.
        lines_out = [box.top(left_hdr, right_hdr)]
        for blk in blocks:
            for ln in blk:
                if len(lines_out) < height - (2 if has_footer else 1):
                    lines_out.append(box.row(ln))
        if has_footer:
            lines_out.append(box.row(footer_str))
        lines_out.append(box.bottom(bot_right))

    return _finalize(lines_out, width, height, cm)


def opening(tick: int, width: int, theme: str = "nebula", color: str = "true") -> list[str]:
    """Start-up picture: RECAST block wordmark with gradient and optional braille theatre mask."""
    width = int(width or 0)
    if width <= 0:
        return []
    t = max(0, min(20, int(tick or 0)))
    pal = _theme(theme)
    cm = _mode(color)
    prog = _clamp(t / 15.0)
    sheen = (t - 15) / 5.0 if 15 <= t < 20 else -1.0

    use_mask = width >= 66
    large = width >= 46
    wm = _wordmark("RECAST", large=large)
    mask = _theatre_mask(16, len(wm), tick=t) if use_mask else []
    gap = "    " if use_mask else ""
    max_w = max(len(r) for r in wm) + (len(gap) + len(mask[0]) if mask else 0)
    pad_l = max(0, (width - max_w) // 2)

    lines: list[str] = [""]
    for ri, wrow in enumerate(wm):
        combined = wrow.ljust(max(len(r) for r in wm))
        if mask:
            combined += gap + mask[ri]
        out_chars: list[str] = []
        n = max(1, len(combined) - 1)
        for ci, ch in enumerate(combined):
            if ch == " ":
                out_chars.append(" ")
                continue
            pos = ci / n
            if prog < 1.0 and pos > prog + 0.04:
                out_chars.append(" ")
                continue
            if prog < 1.0 and pos > prog - 0.06:
                spark = _lerp(pal["hot"], (236, 238, 244), 0.55)
                out_chars.append(_paint("░" if (ci + ri) % 2 else ch, spark, cm, bold=True))
                continue
            rgb = _lerp(pal["accent"], pal["hot"], pos)
            if 0.0 <= sheen <= 1.0 and abs(pos - sheen) < 0.12:
                rgb = _lerp(rgb, (238, 240, 246), (0.12 - abs(pos - sheen)) / 0.12 * 0.65)
            out_chars.append(_paint(ch, rgb, cm, bold=True))
        lines.append(" " * pad_l + "".join(out_chars).rstrip())

    if t >= 10:
        tag = "Personal face swap studio"
        lines.append("")
        tpad = max(0, (width - len(tag)) // 2)
        lines.append(" " * tpad + _paint(tag, pal["muted"], cm))
    if t < 20:
        bar_w = min(38, max(12, width - 8))
        bpad = max(0, (width - bar_w) // 2)
        lines.append(" " * bpad + _bar(t / 20.0, bar_w, pal, cm, tick=t, glint=True))
    return _finalize(lines, width, None, cm)


def receipt(job: Any, ok: bool, width: int, theme: str = "nebula", color: str = "true") -> list[str]:
    """Compact finished card (3 to 6 lines) left in scroll history after a job."""
    width = int(width or 0)
    if width <= 0:
        return []
    pal = _theme(theme)
    cm = _mode(color)
    j = _as_dict(job)
    name = clean_text(j.get("name")) or "Job"
    kind = _KIND_LABEL.get(str(j.get("kind") or "swap").lower(), "Face swap")
    done = _int(j.get("done"))
    total = _int(j.get("total"))
    elapsed = _num(j.get("elapsed"))
    fps = _num(j.get("fps"))
    msg = clean_text(j.get("message"))
    stage_wall = _as_dict(j.get("stage_wall_s"))
    model_times = _as_dict(j.get("model_timings_ms"))
    model_calls = _as_dict(j.get("model_calls"))
    audit_file = clean_text(j.get("audit_file"))
    has_audit = any(key in j and j.get(key) is not None
                    for key in ("stage_wall_s", "model_timings_ms", "model_calls", "audit_file"))

    status = _paint("✓ Finished" if ok else "✗ Stopped", pal["ok"] if ok else pal["bad"], cm, bold=True)
    right = _paint(_fmt_short(elapsed), pal["muted"], cm) if elapsed is not None else ""

    if width < 16:
        narrow = [f"{'OK' if ok else 'STOP'} {name}", msg or kind, _fmt_short(elapsed)]
        if has_audit and audit_file:
            narrow.append(f"Audit: {audit_file}")
        return _finalize(narrow, width, 10 if has_audit else 6, cm)

    box = _Box(min(width, 96), pal, cm)
    detail_bits = [kind]
    if done is not None and total is not None and total > 0:
        detail_bits.append(f"{_fmt_count(done)}/{_fmt_count(total)} frames")
    elif done is not None:
        detail_bits.append(f"{_fmt_count(done)} frames")
    if fps is not None and fps > 0:
        detail_bits.append(f"{fps:.1f} fps avg")
    size = clean_text(j.get("size"))
    if size:
        detail_bits.append(size)

    results = [clean_text(r) for r in _as_list(j.get("results")) if clean_text(r)]
    cap = 6
    detail_text = " · ".join(detail_bits)
    detail_line = _paint(detail_text, pal["muted"], cm)
    if has_audit and j.get("verified") is True:
        verified_plain = " | Verified"
        if visible_len(detail_text) + visible_len(verified_plain) <= box.inner:
            detail_line += _paint(verified_plain, pal["ok"], cm)
    out = [
        box.top(status, right),
        box.row(_paint(name, pal["text"], cm, bold=True)),
        box.row(detail_line),
    ]
    if has_audit:
        cap = 10
        stage_labels = (("scan", "Scan"), ("prepass", "Prepass"), ("swap", "Swap"), ("finalize", "Finalize"))
        def stage_time(value):
            seconds = _num(value)
            return f"{seconds:.1f}s" if seconds is not None and seconds < 60 else _fmt_short(seconds)

        stage_parts = [f"{label} {stage_time(stage_wall[key])}"
                       for key, label in stage_labels if _num(stage_wall.get(key)) is not None]
        if stage_parts:
            out.append(box.row(_paint("Stages: " + " · ".join(stage_parts), pal["muted"], cm)))

        model_labels = {"analysis": "Detect", "swapper": "Swapper", "mask": "Mask",
                        "enhancer": "Enhancer", "composite": "Composite"}
        model_parts = []
        for key in ("analysis", "swapper", "mask", "enhancer", "composite"):
            ms = _num(model_times.get(key))
            calls = _int(model_calls.get(key))
            if ms is None and calls is None:
                continue
            ms = max(0.0, ms or 0.0)
            count = max(0, calls or 0)
            total_text = f"{ms / 1000:.1f}s" if ms >= 1000 else f"{ms:.0f}ms"
            avg_text = f"{ms / count:.1f}ms/call" if count else "0ms/call"
            model_parts.append(f"{model_labels[key]} {total_text} ({avg_text} × {count})")
        if model_parts:
            model_rows, current = [], "Models: "
            for part in model_parts:
                candidate = current + (" · " if current != "Models: " else "") + part
                if visible_len(candidate) > box.inner and current != "Models: ":
                    model_rows.append(current)
                    current = "  " + part
                else:
                    current = candidate
            if current.strip():
                model_rows.append(current)
            for row in model_rows[:3]:
                out.append(box.row(_paint(truncate_visible(row, box.inner), pal["muted"], cm)))
        if audit_file:
            out.append(box.row(_paint(f"Audit: {audit_file}", pal["accent"], cm)))
    if results:
        shown = ", ".join(results[:2]) + (f" (+{len(results) - 2} more)" if len(results) > 2 else "")
        out.append(box.row(_paint(f"Saved: {shown}", pal["text"], cm)))
    if msg and not (ok and msg == "Finished") and not (has_audit and len(out) + 2 > cap):
        out.append(box.row(_paint(msg, pal["ok"] if ok else pal["warn"], cm)))
    out.append(box.bottom())
    return _finalize(out, width, cap, cm)


def steps(snap_steps: Any, width: int, height: int, theme: str = "nebula",
          color: str = "true", tick: int = 0) -> list[str]:
    """Installer / updater progress panel within `width` x `height`."""
    width, height = int(width or 0), int(height or 0)
    if width <= 0 or height <= 0:
        return []
    pal = _theme(theme)
    cm = _mode(color)
    s = _as_dict(snap_steps)
    title = clean_text(s.get("title")) or "Setting up Recast"
    elapsed = _num(s.get("elapsed"))
    ok = s.get("ok")
    items = [_as_dict(x) for x in _as_list(s.get("steps"))]
    last_line = clean_text(s.get("line"))
    news = [clean_text(x) for x in _as_list(s.get("news")) if clean_text(x)]

    box = _Box(width, pal, cm)
    if ok is True:
        badge = _paint("✓ Done", pal["ok"], cm, bold=True)
    elif ok is False:
        badge = _paint("✗ Problem", pal["bad"], cm, bold=True)
    else:
        badge = _paint(_spin(tick), pal["accent"], cm, bold=True)
    hdr_l = f"{badge}  {_paint(title, pal['accent'], cm, bold=True)}"
    hdr_r = _paint(_fmt_short(elapsed), pal["muted"], cm) if elapsed is not None else ""

    done_n = sum(1 for x in items if str(x.get("state") or "").lower() in ("done", "skipped"))
    frac = done_n / len(items) if items else (1.0 if ok is True else 0.0)

    body: list[str] = []
    if items:
        pct_s = f" {done_n}/{len(items)}"
        bar_w = max(8, box.inner - len(pct_s) - 1)
        body.append(_bar(frac, bar_w, pal, cm, tick=tick, glint=(ok is None)) + _paint(pct_s, pal["muted"], cm))

    rem = max(0, height - 2 - len(body))
    news_reserve = 2 if (news and rem >= 5) else 0
    line_reserve = 1 if (last_line and rem >= 3) else 0
    step_cap = max(1, rem - line_reserve - news_reserve) if items else 0
    body.extend(_render_stages(items[:step_cap], box.inner, pal, cm, tick, compact=False))

    rem = max(0, height - 2 - len(body))
    if last_line and rem >= 1:
        body.append(truncate_visible(_paint("› ", pal["muted"], cm) + _paint(last_line, pal["text"], cm), box.inner))
        rem -= 1
    if news and rem >= 2:
        body.append(_inline_rule(_paint("What's new", pal["muted"], color=cm), box.inner, pal, cm))
        for subj in news[:max(0, rem - 1)]:
            body.append(truncate_visible(f"  {_paint('·', pal['accent'], cm)} {_paint(subj, pal['text'], cm)}", box.inner))

    out = [box.top(hdr_l, hdr_r)]
    for ln in body[:max(0, height - 2)]:
        out.append(box.row(ln))
    out.append(box.bottom())
    return _finalize(out, width, height, cm)


# ── demo CLI ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _demo_snaps() -> dict[str, dict[str, Any]]:
    now = 1798486320.0
    working = {
        "now": now, "tick": 7, "version": "0.2.0", "url": "http://127.0.0.1:8600",
        "state": "working", "message": "Swapping faces", "started": now - 420, "phone": 1,
        "system": {
            "gpu_name": "NVIDIA GeForce RTX 4070", "gpu": 91, "gpu_temp": 71, "gpu_watts": 158,
            "vram_used": 7.4, "vram_total": 12.0, "cpu": 38, "ram_used": 14.2, "ram_total": 32.0, "disk_free": 184,
        },
        "gpu_history": [42, 55, 78, 86, 89, 92, 91, 90, 93, 92, 88, 90, 94, 92, 91, 90, 89, 93, 92, 91, 90, 91],
        "job": {
            "name": "holiday_dinner.mp4", "kind": "swap", "message": "Swapping faces smoothly",
            "done": 1240, "total": 3000, "kept": 980, "fps": 28.4,
            "fps_history": [18, 22, 26, 27.5, 28, 29.1, 28.4, 27.8, 28.9, 29.4, 28.2, 27.9, 28.6, 29.0, 28.7, 28.1, 28.4, 28.8, 29.2, 28.4],
            "elapsed": 43.6, "seconds_left": 62.0,
            "stages": [
                {"name": "Read video", "state": "done", "seconds": 0.8, "note": "1920×1080 · 30 fps"},
                {"name": "Find faces", "state": "done", "seconds": 4.2, "note": "3,000 frames scanned"},
                {"name": "Swap faces", "state": "running", "seconds": 38.6, "note": "1,240 / 3,000 frames"},
                {"name": "Save file", "state": "waiting", "seconds": None, "note": ""},
            ],
            "looks": [("Face", "HyperSwap Zero"), ("Detail", "GPEN Zero"), ("Mask", "XSeg Zero")],
            "size": "1920×1080", "part": "Part 2 of 4",
        },
        "queue": [
            {"name": "intro_clip.mp4", "state": "done", "done": 900, "total": 900, "fps": 29.1, "elapsed": 30.9, "message": "Saved"},
            {"name": "holiday_dinner.mp4", "state": "running", "done": 1240, "total": 3000, "fps": 28.4, "elapsed": 43.6, "message": "Swapping"},
            {"name": "beach_sunset.mp4", "state": "queued", "done": 0, "total": 1800, "fps": None, "elapsed": None, "message": "Waiting"},
            {"name": "birthday_cake.mp4", "state": "queued", "done": 0, "total": 2400, "fps": None, "elapsed": None, "message": "Waiting"},
        ],
        "queue_paused": False, "queue_left": 212,
        "downloads": [{"name": "hyperswap_zero.onnx", "done": 412 * 1024**2, "total": 640 * 1024**2, "speed": 38.4 * 1024**2}],
        "notes": [
            {"time": now - 90, "level": "good", "text": "intro_clip.mp4 finished and saved", "count": 1},
            {"time": now - 25, "level": "warn", "text": "Brief blurry turn kept original face", "count": 3},
        ],
        "keys": [("P", "Pause"), ("D", "Details"), ("T", "Theme"), ("Q", "Stop")],
        "flash": None,
    }
    idle = {
        "now": now, "tick": 2, "version": "0.2.0", "url": "http://127.0.0.1:8600",
        "state": "ready", "message": "Ready when you are.", "started": now - 1280, "phone": 1,
        "system": {
            "gpu_name": "NVIDIA GeForce RTX 4070", "gpu": 4, "gpu_temp": 38, "gpu_watts": 14,
            "vram_used": 1.2, "vram_total": 12.0, "cpu": 6, "ram_used": 9.4, "ram_total": 32.0, "disk_free": 184,
        },
        "gpu_history": [5, 4, 4, 6, 5, 4, 3, 4, 5, 4, 3, 4],
        "job": None,
        "last": {"name": "holiday_dinner.mp4", "ok": True, "message": "Saved in your output folder", "elapsed": 105.6, "done": 3000, "fps": 28.4},
        "queue": [],
        "notes": [{"time": now - 300, "level": "good", "text": "Models warmed up and ready", "count": 1}],
        "keys": [("O", "Open browser"), ("D", "Details"), ("T", "Theme"), ("Q", "Quit")],
        "flash": None,
    }
    paused = dict(working, state="paused", message="Paused", queue_paused=True)
    starting = {
        "now": now, "tick": 5, "version": "0.2.0", "url": "http://127.0.0.1:8600",
        "state": "starting", "message": "Loading face models onto your graphics card…", "started": now - 8,
        "system": {"gpu_name": "RTX 4070", "gpu": 12, "vram_used": 2.1, "vram_total": 12.0, "cpu": 44, "ram_used": 10.5, "ram_total": 32.0},
        "keys": [("Q", "Stop")],
    }
    problem = {
        "now": now, "tick": 1, "version": "0.2.0", "url": "http://127.0.0.1:8600",
        "state": "error", "message": "Error: Graphics memory filled up. Try closing another app and press Start again.",
        "system": {"gpu_name": "RTX 4070", "gpu": 0, "gpu_temp": 44, "vram_used": 11.8, "vram_total": 12.0, "cpu": 9, "ram_used": 16.0, "ram_total": 32.0, "disk_free": 4.2},
        "last": {"name": "clip.mp4", "ok": False, "message": "Stopped at frame 812", "elapsed": 31.0, "done": 812, "fps": 26.2},
        "keys": [("R", "Retry"), ("Q", "Quit")],
    }
    return {"working": working, "idle": idle, "paused": paused, "starting": starting, "error": problem}


if __name__ == "__main__":
    import argparse
    import shutil
    import sys

    parser = argparse.ArgumentParser(description="Preview Recast terminal screens.")
    parser.add_argument("--width", type=int, default=0)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("--theme", default="")
    parser.add_argument("--color", choices=("true", "256", "none"), default="true")
    parser.add_argument("--state", default="")
    parser.add_argument("--detailed", action="store_true")
    parser.add_argument("--animate", action="store_true")
    args = parser.parse_args()

    ts = shutil.get_terminal_size((120, 35))
    W = args.width or ts.columns
    H = args.height or min(35, max(12, ts.lines - 2))
    snaps = _demo_snaps()
    step_demo = {
        "title": "Updating Recast", "elapsed": 18.4, "ok": None,
        "steps": [
            {"name": "Download update", "state": "done", "seconds": 4.2, "note": "v0.2.0"},
            {"name": "Check files", "state": "done", "seconds": 1.1, "note": "all clean"},
            {"name": "Install packages", "state": "running", "seconds": 13.1, "note": "almost done"},
            {"name": "Restart Recast", "state": "waiting", "seconds": None, "note": ""},
        ],
        "line": "Collecting numpy>=1.26 (already satisfied)",
        "news": ["Faster face tracking on long clips", "New live terminal dashboard with themes", "Better pause and resume"],
    }

    if args.animate:
        for t in range(21):
            sys.stdout.write("\x1b[2J\x1b[H")
            sys.stdout.write("\n".join(opening(t, W, theme=args.theme or "nebula", color=args.color)) + "\n")
            sys.stdout.flush()
            time.sleep(0.06)
        base = dict(snaps["working"])
        for t in range(24):
            s = dict(base, tick=t, job=dict(base["job"], done=1240 + t * 50, elapsed=43.6 + t * 0.4))
            sys.stdout.write("\x1b[2J\x1b[H")
            sys.stdout.write("\n".join(compose(s, W, H, theme=args.theme or "nebula", color=args.color, detailed=args.detailed)) + "\n")
            sys.stdout.flush()
            time.sleep(0.12)
    else:
        chosen_theme = args.theme or "nebula"
        if args.state:
            lines = compose(snaps[args.state], W, H, theme=chosen_theme, color=args.color, detailed=args.detailed)
            print("\n".join(lines))
        else:
            print("\n".join(opening(20, W, theme=chosen_theme, color=args.color)))
            print()
            for name, sn in snaps.items():
                print(f"=== {name} ({chosen_theme}, {W}x{H}) ===")
                print("\n".join(compose(sn, W, H, theme=chosen_theme, color=args.color, detailed=args.detailed)))
                print()
            print("=== receipt ===")
            print("\n".join(receipt(snaps["working"]["job"], True, min(W, 80), theme=chosen_theme, color=args.color)))
            print()
            print("=== steps ===")
            print("\n".join(steps(step_demo, min(W, 90), min(H, 16), theme=chosen_theme, color=args.color, tick=3)))
            print()
            for th in themes():
                print(f"=== theme: {th} ===")
                print("\n".join(compose(snaps["working"], W, min(H, 18), theme=th, color=args.color)))
                print()
