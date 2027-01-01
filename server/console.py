"""A live panel at the bottom of the terminal, with everything else printed above it.

WHY. The server runs in Pinokio's terminal tab: a web terminal (xterm.js) on a Windows pseudo console. Pinokio also
keeps a log file of everything the server prints, so a panel that is repainted every second would fill that log with
escape codes. So the panel repaints only the rows that changed, and nothing at all when nothing did.

HOW THE PIECES FIT.
  * While started, `sys.stdout` and `sys.stderr` are proxies. Whatever else prints (uvicorn, a library, a traceback)
    comes in through a proxy and is collected into whole lines, written to the log file, and offered to `sieve`, which
    decides what the person should see. Kept lines are printed ABOVE the panel, so they scroll into the history and never
    mix with the panel. Only whole lines reach the screen: a half-written line would leave the cursor in the middle of
    the text, and the painter counts rows from the cursor.
  * The cursor always rests on the line just below the panel. Every move is relative to that line, so the painter never
    needs to know where the top of the screen is.
  * Outside standalone mode "Error:" is printed as "Problem:". Pinokio stops a program when "Error:" shows. Only
    `fatal()` prints it, for the message a program dies of.

LOCKS. `Console._lock` guards everything written to the terminal, and nothing is called while it is held: not the
sieve, not the log file, not a logging handler. A logging handler can be writing on another thread while it waits for
the console to print, so the console waiting on that handler would deadlock.
"""
import atexit
import logging
import os
import re
import shutil
import sys
import threading
import time
import unicodedata

from . import is_standalone
from .terminal_logs import History, redact, strip_esc as _strip_esc

SYNC_ON, SYNC_OFF = "\x1b[?2026h", "\x1b[?2026l"        # synchronized output: a terminal that knows it shows the frame at once
HIDE_CURSOR, SHOW_CURSOR = "\x1b[?25l", "\x1b[?25h"
RESET, ERASE_LINE, ERASE_BELOW = "\x1b[0m", "\x1b[K", "\x1b[J"

_SEQ = r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"    # CSI and OSC escape sequences
_SEQ_RE = re.compile(_SEQ)
_ANY_ESC = re.compile("(" + _SEQ + ")|\x1b")          # group 1 is a whole sequence; a lone ESC matches without it
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f]")  # controls that move the cursor or print nothing (TAB, LF, ESC stay)

_busy = threading.local()        # set while this thread is inside the sieve or the console's own work


# ── text ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _valid_esc(text):
    """Keep the escape sequences (colours) and drop a lone ESC, which would swallow the next character."""
    return _ANY_ESC.sub(lambda m: m.group(1) or "", text)


def _rows(lines, keep_color, safe=True):
    """One row per newline, TAB as four spaces and no control characters.
    Only Pinokio needs the "Error:" stop trigger suppressed for nonfatal lines."""
    safe = safe and not is_standalone()
    rows = []
    for line in lines:
        for part in str(line).split("\n"):
            part = part.replace("\t", "    ")
            part = _valid_esc(part) if keep_color else _strip_esc(part)
            part = _CTRL.sub("", part)
            rows.append(part.replace("Error:", "Problem:") if safe else part)
    return rows


def _captured(raw):
    """One whole printed line as the log and the sieve see it: escape codes gone, and of a bar redrawn with carriage
    returns only its last state (`10%\\r20%\\r30%` is `30%`)."""
    text = _strip_esc(raw).replace("\t", "    ").rstrip("\r")
    if "\r" in text:
        text = redact(text).rpartition("\r")[2]
    return _CTRL.sub("", text)


def _cells(ch):
    """Terminal columns of one character: a wide (Chinese, Japanese, emoji) one takes two, a combining mark none."""
    if ch < "\u0300":
        return 1
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _cut(text, width):
    """`text` cut to `width` columns. Escape sequences stay whole, and the colour is closed when the cut drops text,
    so a cut row cannot leave the next row coloured."""
    out, seen, i, coloured = [], 0, 0, False
    while i < len(text):
        m = _SEQ_RE.match(text, i)
        if m:
            out.append(m.group(0))
            i, coloured = m.end(), True
            continue
        w = _cells(text[i])
        if seen + w > width:
            if coloured:
                out.append(RESET)
            break
        out.append(text[i])
        seen += w
        i += 1
    return "".join(out)


# ── the environment ──────────────────────────────────────────────────────────────────────────────────────────────────

def _enable_vt():
    """Turn on escape-code processing for a classic Windows console. True when escapes will be honoured: also when the
    stream is not a console at all (a pseudo console, a pipe to a web terminal), where they pass straight through."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-11)                # standard output
        mode = ctypes.c_ulong()
        if not k32.GetConsoleMode(handle, ctypes.byref(mode)):
            return True
        return bool(k32.SetConsoleMode(handle, mode.value | 0x0004))   # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        return False


def _decide_live(out):
    """A panel only where a person watches a real terminal. RECAST_TERMINAL=live forces it, =plain turns it off; CI,
    TERM=dumb and a stream that is not a terminal turn it off too, since the escape codes would land in a log."""
    env = os.environ
    want = env.get("RECAST_TERMINAL", "").strip().lower()
    if want != "live":
        if want == "plain" or env.get("CI") or env.get("GITHUB_ACTIONS") or env.get("TERM", "").lower() == "dumb":
            return False
        try:
            if not out.isatty():
                return False
        except Exception:
            return False
    return _enable_vt()


def _decide_colors():
    """`none` when NO_COLOR is set (no-color.org), `true` on a terminal that shows 24-bit colour, else `256`."""
    env = os.environ
    if env.get("NO_COLOR"):
        return "none"
    if env.get("COLORTERM") or env.get("WT_SESSION") or "xterm" in env.get("TERM", "").lower():
        return "true"
    return "256"


def _stdin_is_tty():
    try:
        return bool(sys.stdin.isatty())
    except Exception:
        return False


def _move_log_handlers(old, new):
    """A logging handler keeps the stream it was made with, so it would write past the console. Never call this while
    the console lock is held: a handler that is writing holds its own lock and waits for ours."""
    for logger in (logging.root, *list(logging.root.manager.loggerDict.values())):
        for handler in getattr(logger, "handlers", ()):
            for a, b in zip(old, new):
                if isinstance(handler, logging.StreamHandler) and handler.stream is a:
                    try:
                        handler.setStream(b)
                    except Exception:
                        pass
                    break


class _Proxy:
    """What `sys.stdout` and `sys.stderr` are while a console runs. Writes go to the console; everything else answers
    like the real stream, so code that asks `isatty()`, `fileno()` or `encoding` gets the truth."""

    def __init__(self, real, console, is_error):
        self._real, self._console, self._is_error = real, console, is_error

    def write(self, text):
        return self._console._feed(self._is_error, text if isinstance(text, str) else str(text))

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        try:
            self._real.flush()
        except Exception:
            pass

    def isatty(self):
        try:
            return bool(self._real.isatty())
        except Exception:
            return False

    def fileno(self):
        return self._real.fileno()

    @property
    def encoding(self):
        return getattr(self._real, "encoding", None) or "utf-8"

    @property
    def errors(self):
        return getattr(self._real, "errors", None) or "strict"

    def __getattr__(self, name):
        return getattr(self._real, name)


# ── the console ──────────────────────────────────────────────────────────────────────────────────────────────────────

class Console:
    """The terminal panel. Create it, `start()` it, `show()` the panel, `stop()` it when the program ends.

    `out` is the real stream (default: `sys.stdout` now). `sieve(line, is_error_stream)` returns None to keep a printed
    line in the log only, or the text to print above the panel; without a sieve every line is printed. `log_path` is a
    file that gets every printed line with its time."""

    LOG_MAX_BYTES = 5_000_000        # then the file becomes `<path>.1` (replacing the older one) and a new file starts
    HOLD_PARTIAL = 8000              # characters of an unfinished line kept; more is a bar that never ends
    FULL_EVERY_S = 60.0              # a complete repaint this often: C libraries write past Python and can spoil the picture
    SETTLE_S, QUIET_S = 0.3, 1.5     # the silence before and after `announce()`

    def __init__(self, out=None, sieve=None, log_path=None):
        self._out = out if out is not None else sys.stdout
        self._sieve = sieve if sieve is not None else (lambda line, is_error: line)
        self._log_path = os.fspath(log_path) if log_path else None
        self.history = History()
        self.verbose = False         # True: every printed line goes above the panel, whatever the sieve says
        self._live = _decide_live(self._out)
        self._colors = _decide_colors()
        self._lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._partial = {}           # (is_error, thread id) -> an unfinished line
        self._continuation = threading.local()
        self._shown = []             # what show() was last given, uncut: it is cut to the size at each paint
        self._panel = []             # the rows on the screen now
        self._cur = 0                # the cursor's row, counted from the top of the panel
        self._painted_at = None      # when the last complete repaint was
        self._painted_size = None
        self._quiet_until = 0        # no panel before this time, see `announce()`
        self._clock = time.monotonic
        self._started = self._stopped = False
        self._orig = None
        self._proxies = None
        self._cursor_hidden = False
        self._stop_evt = threading.Event()
        self._key_fn = None
        self._key_thread = None
        self._log_fh = None
        self._log_size = 0
        self.write_errors = 0        # failed writes to the terminal or the log, counted and skipped

    @property
    def live(self):
        return self._live

    @property
    def colors(self):
        return self._colors

    def size(self):
        """(columns, lines) that the panel may use: one column and one line short, so nothing wraps at the edge."""
        cols, lines = self._terminal_size()
        return max(20, cols - 1), max(4, lines - 1)

    @staticmethod
    def _terminal_size():
        try:
            s = shutil.get_terminal_size((120, 30))
            return s.columns, s.lines
        except Exception:
            return 120, 30

    # -- lifecycle --

    def start(self):
        """Proxies in place of sys.stdout and sys.stderr, logging handlers moved over, cursor hidden (when live)."""
        with self._lock:
            if self._started or self._stopped:
                return
            self._started = True
            self._orig = (sys.stdout, sys.stderr)
            self._proxies = (_Proxy(self._orig[0], self, False), _Proxy(self._orig[1], self, True))
            sys.stdout, sys.stderr = self._proxies
            if self._live:
                self._raw(HIDE_CURSOR)
                self._cursor_hidden = True
        _move_log_handlers(self._orig, self._proxies)     # outside the lock: see the module note
        atexit.register(self.stop)

    def stop(self, leave=()):
        """Remove the panel, write the lines `leave`, give back the streams, handlers and cursor. Safe to call twice and
        from atexit. Whoever still holds a proxy prints plainly from now on."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self._stop_evt.set()
            if self._live and self._panel:
                buf = []
                self._goto(buf, 0)
                buf.append(ERASE_BELOW)
                self._raw("".join(buf))
            self._panel, self._shown, self._cur = [], [], 0
        with self._pending_lock:                          # a line that never got its end is still owed
            leftovers = [(key[0], text) for key, text in self._partial.items()]
            self._partial.clear()
        for is_error, text in leftovers:
            line = _captured(text)
            if line:
                self._one_line(is_error, line)
        with self._lock:
            if leave:
                self._raw("".join(row + "\n" for row in _rows(leave, self._live)))
            if self._cursor_hidden:
                self._raw(SHOW_CURSOR)
                self._cursor_hidden = False
            if self._orig is not None:
                if sys.stdout is self._proxies[0]:          # someone may have wrapped us since: only undo our own layer
                    sys.stdout = self._orig[0]
                if sys.stderr is self._proxies[1]:
                    sys.stderr = self._orig[1]
        if self._orig is not None:
            _move_log_handlers(self._proxies, self._orig)
        self._stop_key_thread()
        atexit.unregister(self.stop)
        with self._file_lock:
            if self._log_fh is not None:
                try:
                    self._log_fh.close()
                except Exception:
                    pass
                self._log_fh = None

    # -- the panel and what is printed above it --

    def show(self, lines):
        """Repaint the panel with `lines`. Only the rows that changed are written, in one write. A complete repaint
        follows a size change, something else printing (see `_emit_above`), and one minute without any."""
        if not self._live:
            return
        rows = _rows(list(lines), keep_color=True)
        with self._lock:
            if self._stopped:
                return
            self._shown = rows
            if self._clock() < self._quiet_until:
                return
            width, height = self.size()
            fitted = self._fit(rows)
            buf = []
            now = self._clock()
            if (self._painted_at is None or self._painted_size != (width, height)
                    or now - self._painted_at >= self.FULL_EVERY_S):
                self._paint_full(buf, fitted)
            else:
                self._paint_diff(buf, fitted)
            if buf:
                self._raw(SYNC_ON + "".join(buf) + SYNC_OFF)

    def above(self, lines):
        """Print `lines` permanently above the panel, into the scroll history. Plain text when not live."""
        lines = list(lines)
        # Capture the original lines before the live painter filters escape
        # sequences. Otherwise it can leave a control string's payload behind.
        logged = [self.history.append(row) for row in _rows(lines, keep_color=False)]
        self._emit_above(_rows(lines, keep_color=True) if self._live else logged)

    def announce(self, text):
        """Print one line that a program watching the terminal must not miss. Pinokio searches only the last 300
        characters of each piece of output, so a line sent together with a repaint of the panel is never seen: the
        panel goes away first, the line goes out alone, and the panel comes back a moment later."""
        text = self.history.append(text)
        with self._lock:
            if self._live and not self._stopped and self._panel:
                buf = []
                self._goto(buf, 0)
                self._raw("".join(buf) + ERASE_BELOW)
                self._panel = []
            if self._live:
                time.sleep(self.SETTLE_S)        # the pseudo console joins writes that follow each other closely
                self._quiet_until = self._clock() + self.QUIET_S
                self._painted_at = None
            self._raw("".join(row + "\n" for row in _rows([text], keep_color=False)))

    def log(self, text):
        """Write one line with the time to the log file only. Never the screen, never an exception."""
        try:
            line = _strip_esc(str(text)).replace("\n", " ")
            self._log_line(False, _CTRL.sub("", line.replace("\t", "    ")), tag="log")
        except Exception:
            self.write_errors += 1

    def fatal(self, text):
        """Print "Error: text" as it is. The one place the word reaches the screen: the program is about to end anyway.
        Works before start, while running and after stop(): then it is a plain line."""
        try:
            rows = _rows([text], keep_color=False, safe=False)
            rows[0] = "Error: " + rows[0]
            logged = [self._log_line(True, row) for row in rows]
            self._emit_above(rows if self._live else logged)
        except Exception:
            self.write_errors += 1

    def on_key(self, function):
        """Call `function(key)` for each key pressed, from a daemon thread. Only when stdin is a terminal; arrow keys
        and other two-byte keys are ignored."""
        self._key_fn = function
        t = self._key_thread
        if (t is not None and t.is_alive()) or self._stop_evt.is_set() or not _stdin_is_tty():
            return
        self._key_thread = threading.Thread(target=self._key_loop, name="console-keys", daemon=True)
        self._key_thread.start()

    # -- painting (the caller holds `_lock`) --

    def _fit(self, rows):
        width, height = self.size()
        return [_cut(row, width) for row in rows[:height]]

    def _goto(self, buf, row):
        """Move the cursor to column 1 of panel row `row`. Rows the cursor passes already exist on the screen."""
        d = row - self._cur
        if d < 0:
            buf.append(f"\x1b[{-d}F")
        elif d > 0:
            buf.append(f"\x1b[{d}E")
        self._cur = row

    def _paint_full(self, buf, rows):
        """Clear from the top of the panel down and write every row."""
        self._goto(buf, 0)
        buf.append(ERASE_BELOW)
        for row in rows:
            buf.append(row + ERASE_LINE + "\n")
        self._panel = rows
        self._cur = len(rows)
        self._painted_at = self._clock()
        self._painted_size = self.size()

    def _paint_diff(self, buf, rows):
        """Write only the rows that differ from what is on the screen, then fix the panel's length if it changed."""
        old = self._panel
        if rows == old:
            return
        n_old, n_new = len(old), len(rows)
        for i in range(min(n_old, n_new)):
            if old[i] != rows[i]:
                self._goto(buf, i)
                buf.append(rows[i] + ERASE_LINE)
        if n_new > n_old:
            self._goto(buf, n_old)                      # the line below the panel, where the new rows go
            for i in range(n_old, n_new):
                buf.append(rows[i] + ERASE_LINE + "\n")
                self._cur = i + 1
        elif n_new < n_old:
            self._goto(buf, n_new)
            buf.append(ERASE_BELOW)
        self._goto(buf, n_new)
        self._panel = rows

    def _emit_above(self, rows):
        """Print screen-ready `rows` above the panel: clear the panel, write the rows, draw the panel below them. All in one
        write, and a complete repaint, so no stale row is left behind. Plain lines when not live or after stop()."""
        if not rows:
            return
        with self._lock:
            if not self._live or self._stopped or self._clock() < self._quiet_until:
                self._raw("".join(row + "\n" for row in rows))
                return
            buf = []
            self._goto(buf, 0)
            if self._panel:
                buf.append(ERASE_BELOW)
            buf.append("".join(row + "\n" for row in rows))
            self._cur = 0                               # the text ended at the top of where the panel goes again
            self._paint_full(buf, self._fit(self._shown))
            self._raw(SYNC_ON + "".join(buf) + SYNC_OFF)

    def _raw(self, text):
        """Write to the real terminal. The caller holds `_lock`. A failed write is counted and skipped: the next repaint
        comes a moment later, and the server must not stop for a picture."""
        if not text:
            return
        out = self._out
        try:
            try:
                out.write(text)
            except UnicodeEncodeError:                  # a character this console cannot show: replaced, not raised
                enc = getattr(out, "encoding", None) or "ascii"
                out.write(text.encode(enc, "replace").decode(enc, "replace"))
            out.flush()
        except Exception:
            self.write_errors += 1

    # -- what other code prints --

    def _feed(self, is_error, text):
        """What a proxy takes. Whole lines go to the log and the sieve; after stop() the text goes to the terminal as it is."""
        if self._stopped:
            with self._lock:
                self._raw(text if is_standalone() else text.replace("Error:", "Problem:"))
            return len(text)
        outer = not getattr(_busy, "on", False)
        _busy.on = True
        try:
            for line in self._take_lines(is_error, text):
                if outer:
                    self._one_line(is_error, line)
                else:
                    # A print made by the sieve (or by a log line it wrote): the sieve is not asked again, which
                    # would loop. It is logged and printed as it is.
                    line = self._log_line(is_error, line)
                    self._emit_above(_rows([line], keep_color=False))
        finally:
            if outer:
                _busy.on = False
        return len(text)

    def _take_lines(self, is_error, text):
        """Complete lines of this stream and thread; the unfinished end waits for the next write."""
        key = (is_error, threading.get_ident())
        stream = "err" if is_error else "out"
        with self._pending_lock:
            prefix = self._partial.pop(key, None)
            if prefix is None and getattr(self._continuation, stream, False):
                # The header was too long or evicted. Discard its suffix up to
                # the next newline, even if it arrives over several writes.
                _, newline, text = text.partition("\n")
                if not newline:
                    return []
            *done, rest = ((prefix or "") + text).split("\n")
            setattr(self._continuation, stream, bool(rest))
            if len(rest) > self.HOLD_PARTIAL:
                # A progress bar can redraw indefinitely. Preserve a final CR
                # so the next write replaces the previous state.
                if "\r" in rest and redact(rest) == _strip_esc(rest):
                    last = rest.rstrip("\r").rpartition("\r")[2]
                    if rest.endswith("\r"):
                        rest = last + "\r" if len(last) < self.HOLD_PARTIAL else "\r"
                    else:
                        rest = last
                if len(rest) > self.HOLD_PARTIAL:
                    rest = ""
            if rest:
                if len(self._partial) >= 256:
                    self._partial.pop(next(iter(self._partial)))
                self._partial[key] = rest
        return [_captured(line) for line in done]

    def _one_line(self, is_error, line):
        logged = self._log_line(is_error, line)
        if not self._live:
            line = logged
        if self.verbose:
            shown = line
        else:
            try:
                shown = self._sieve(line, is_error)
            except Exception:                          # a sieve bug costs one line on the screen, not the server
                shown = None
        if shown is not None:
            self._emit_above(_rows([shown], keep_color=False))

    def _log_line(self, is_error, line, tag=None):
        """One line into the log file, rotated at LOG_MAX_BYTES. Nothing here calls logging or print."""
        line = self.history.append(line, is_error)
        if not self._log_path:
            return line
        name = tag or ("err" if is_error else "out")
        data = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {name} {line}\n"
        size = len(data.encode("utf-8", "replace"))
        with self._file_lock:
            try:
                if self._log_fh is None:
                    os.makedirs(os.path.dirname(os.path.abspath(self._log_path)), exist_ok=True)
                    self._log_fh = open(self._log_path, "a", encoding="utf-8", errors="replace")
                    self._log_size = os.path.getsize(self._log_path)
                if self._log_size and self._log_size + size > self.LOG_MAX_BYTES:
                    self._log_fh.close()
                    os.replace(self._log_path, self._log_path + ".1")
                    self._log_fh = open(self._log_path, "a", encoding="utf-8", errors="replace")
                    self._log_size = 0
                self._log_fh.write(data)
                self._log_fh.flush()
                self._log_size += size
            except Exception:
                self.write_errors += 1
                if self._log_fh is not None:
                    try:
                        self._log_fh.close()
                    except Exception:
                        pass
                    self._log_fh = None
        return line

    # -- keys --

    def _stop_key_thread(self):
        t = self._key_thread
        if t is not None and t is not threading.current_thread() and t.is_alive():
            t.join(timeout=0.5)

    def _key_loop(self):
        fd, old = None, None
        if os.name != "nt":
            try:
                import termios
                import tty
                fd = sys.stdin.fileno()
                old = termios.tcgetattr(fd)
                tty.setcbreak(fd)                       # single keys, no Enter; restored below
            except Exception:
                old = None
        try:
            while not self._stop_evt.is_set():
                try:
                    key = self._read_key(fd)
                except Exception:
                    break                               # the terminal went away: no keys from now on
                fn = self._key_fn
                if key and fn is not None:
                    try:
                        fn(key)
                    except Exception:
                        pass
                self._stop_evt.wait(0.05)
        finally:
            if old is not None:
                try:
                    import termios
                    termios.tcsetattr(fd, termios.TCSADRAIN, old)
                except Exception:
                    pass

    @staticmethod
    def _read_key(fd):
        """One key that is waiting, or None. Arrow keys send two or three bytes: all of them are dropped."""
        if os.name == "nt":
            import msvcrt
            if not msvcrt.kbhit():
                return None
            ch = msvcrt.getch()
            if ch in (b"\x00", b"\xe0"):
                if msvcrt.kbhit():
                    msvcrt.getch()
                return None
            return ch.decode("utf-8", "ignore") or None
        import select
        if not select.select([fd], [], [], 0.0)[0]:
            return None
        ch = os.read(fd, 1)
        if ch == b"\x1b":
            while select.select([fd], [], [], 0.0)[0]:
                os.read(fd, 1)
            return None
        return ch.decode("utf-8", "ignore") or None
