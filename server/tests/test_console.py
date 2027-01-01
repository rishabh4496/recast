"""Tests for server/console.py. A fake VT screen shows what a person would see, so the tests check the screen, not the bytes:
after any sequence of panel repaints, prints and size changes the visible screen must be exactly history + panel."""
import io
import logging
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from server.console import HIDE_CURSOR, SHOW_CURSOR, Console

# One token of a VT stream: a CSI sequence, a newline, a carriage return, or any other character.
_TOKEN = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])|(\r?\n)|(\r)|(.)", re.S)
_ESC_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_TOKENS = ("abc", " ", "Error:", "\t", "\x1b[31m", "\x1b[0m", "http://127.0.0.1:8600", "x" * 7, "long-" * 9, "é", "")


class FakeTerminal:
    """A small VT screen: CR, LF with scrolling, CSI F/E (up/down to column 0), K and J (erase), and every other
    sequence ignored. Rows that scroll off the top go to `history`; `transcript()` is what a person sees, top down,
    through the cursor's row. `anomalies` counts cursor moves that would have left the screen: the painter must never
    make one."""

    def __init__(self, cols=40, rows=12, isatty=True, fileno=None, encoding="utf-8"):
        self.cols, self.rows = cols, rows
        self.encoding = encoding
        self._isatty, self._fd = isatty, fileno
        self.grid = [[" "] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.history = []
        self.raw = []
        self.total = 0
        self.anomalies = 0

    def isatty(self):
        return self._isatty

    def fileno(self):
        if self._fd is None:
            raise io.UnsupportedOperation("no file descriptor")
        return self._fd

    def flush(self):
        pass

    def write(self, text):
        if self.encoding == "ascii" and not text.isascii():
            raise UnicodeEncodeError("ascii", text, 0, 1, "not ascii")
        self.raw.append(text)
        self.total += len(text)
        for m in _TOKEN.finditer(text):
            if m.group(2):
                self._csi(m.group(1), m.group(2))
            elif m.group(3):
                self._newline()
            elif m.group(4):
                self.c = 0
            else:
                self._put(m.group(5))
        return len(text)

    def _put(self, ch):
        if self.c >= self.cols:
            self._newline()
        self.grid[self.r][self.c] = ch
        self.c += 1

    def _newline(self):
        self.c = 0
        if self.r == self.rows - 1:
            self.history.append(self._row_text(0))
            del self.grid[0]
            self.grid.append([" "] * self.cols)
        else:
            self.r += 1

    def _csi(self, params, final):
        n = int(params) if params.isdigit() else 1
        if final == "F":
            if self.r - n < 0:
                self.anomalies += 1
            self.r, self.c = max(0, self.r - n), 0
        elif final == "E":
            if self.r + n > self.rows - 1:
                self.anomalies += 1
            self.r, self.c = min(self.rows - 1, self.r + n), 0
        elif final == "K":
            self.grid[self.r][self.c:] = [" "] * (self.cols - self.c)
        elif final == "J" and params in ("", "0"):
            self.grid[self.r][self.c:] = [" "] * (self.cols - self.c)
            for i in range(self.r + 1, self.rows):
                self.grid[i] = [" "] * self.cols

    def _row_text(self, i):
        return "".join(self.grid[i]).rstrip()

    def transcript(self):
        return self.history + [self._row_text(i) for i in range(self.r + 1)]

    def below_cursor_blank(self):
        return all(self._row_text(i) == "" for i in range(self.r + 1, self.rows))


def model_line(text):
    """What the screen shows for one printed or shown line: colours gone, TAB as four spaces, Error: as Problem:."""
    return _ESC_COLOR.sub("", text).replace("\t", "    ").replace("Error:", "Problem:")


def wrapped(text, cols):
    """The rows a line of `text` takes on a screen `cols` wide (the terminal wraps it)."""
    return [text[i:i + cols].rstrip() for i in range(0, max(len(text), 1), cols)]


def rand_text(rng):
    return "".join(rng.choice(_TOKENS) for _ in range(rng.randint(0, 5)))


class Harness:
    """A live console on a fake screen, with a clock and a terminal size the test controls. It also keeps the expected
    screen, built from what was asked, so `check()` compares the two."""

    def __init__(self, case, cols=40, rows=12, isatty=True, fileno=None, encoding="utf-8", sieve=None, log_path=None):
        self.case = case
        self.term = FakeTerminal(cols, rows, isatty=isatty, fileno=fileno, encoding=encoding)
        self.sizes = [cols, rows]
        self.now = [0.0]
        with mock.patch.dict(os.environ, {"RECAST_TERMINAL": "live"}):     # forced: the checks would look at the runner
            self.console = Console(out=self.term, sieve=sieve, log_path=log_path)
        self.console._terminal_size = lambda: tuple(self.sizes)
        self.console._clock = lambda: self.now[0]
        self.expect_hist, self.shown, self.partial = [], [], ""
        self._saved_stdout = sys.stdout

    def start(self):
        sys.stdout = self.term                 # the console keeps this as the stream to give back
        self.console.start()
        self.case.addCleanup(self._finish)

    def _finish(self):
        self.console.stop()
        sys.stdout = self._saved_stdout

    def show(self, lines):
        self.console.show(lines)
        self.shown = list(lines)

    def above(self, lines):
        self.console.above(lines)
        for line in lines:
            self.expect_hist += wrapped(model_line(line), self.term.cols)

    def foreign(self, text, err=False):
        (sys.stderr if err else sys.stdout).write(text)
        if err:
            body = text                         # stderr lines always end, by construction of these tests
        else:
            body = self.partial + text
        *done, rest = body.split("\n")
        if not err:
            self.partial = rest
        for line in done:
            self.expect_hist += wrapped(model_line(line), self.term.cols)

    def resize(self, cols, rows):
        self.sizes = [cols, rows]
        self.show(self.shown)                   # the panel is refitted at once, as the next show would do

    def expected_panel(self):
        width, height = self.sizes[0] - 1, self.sizes[1] - 1
        return [model_line(line)[:width].rstrip() for line in self.shown][:height]

    def check(self, msg=""):
        want = self.expect_hist + self.expected_panel() + [""]
        self.case.assertEqual(self.term.transcript(), want, msg)
        self.case.assertTrue(self.term.below_cursor_blank(), msg)
        self.case.assertEqual(self.term.anomalies, 0, msg)

    def finish(self, leave=("bye",)):
        self.console.stop(leave=list(leave))
        if self.partial:
            self.expect_hist += wrapped(model_line(self.partial), self.term.cols)
            self.partial = ""
        self.expect_hist += [row for line in leave for row in wrapped(model_line(line), self.term.cols)]
        self.case.assertEqual(self.term.transcript(), self.expect_hist + [""])
        self.case.assertEqual(self.term.anomalies, 0)


class ScreenTests(unittest.TestCase):

    def test_random_sequences_match_the_screen_model(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                h = Harness(self)
                h.start()
                for step in range(300):
                    op = rng.random()
                    if op < 0.25:
                        h.show([rand_text(rng) for _ in range(rng.randint(0, 14))])
                    elif op < 0.40:
                        h.above([rand_text(rng) for _ in range(rng.randint(0, 3))])
                    elif op < 0.75:
                        h.foreign(rand_text(rng) + ("\n" if rng.random() < 0.7 else ""))
                    elif op < 0.85:
                        h.foreign(rand_text(rng) + "\n", err=True)
                    elif op < 0.92:
                        h.resize(rng.randint(24, 40), rng.randint(6, 12))
                    elif op < 0.96:
                        h.now[0] += rng.choice([1.0, 30.0, 61.0])
                    else:
                        h.show(h.shown)
                    h.check(f"seed {seed} step {step}")
                h.finish()

    def test_a_small_change_writes_a_few_bytes_and_no_change_writes_none(self):
        h = Harness(self)
        h.start()
        h.show([f"row {i:02d} " + "-" * 25 for i in range(10)])
        before = h.term.total
        h.show([f"row {i:02d} " + "-" * 25 if i != 3 else "row 03 changed" for i in range(10)])
        delta = h.term.total - before
        self.assertLess(delta, 80)
        before = h.term.total
        h.show([f"row {i:02d} " + "-" * 25 if i != 3 else "row 03 changed" for i in range(10)])
        self.assertEqual(h.term.total - before, 0)
        h.check()

    def test_a_complete_repaint_after_a_minute_and_after_a_size_change(self):
        h = Harness(self)
        h.start()
        lines = [f"row {i:02d} " + "-" * 25 for i in range(10)]
        h.show(lines)
        before = h.term.total
        h.now[0] += 61
        h.show(lines)
        self.assertGreater(h.term.total - before, 300)
        h.check()
        before = h.term.total
        h.sizes[0] = 30
        h.show(lines)
        self.assertGreater(h.term.total - before, 300)
        h.check()

    def test_panel_rows_are_cut_and_capped_to_the_terminal(self):
        h = Harness(self, cols=30, rows=8)
        h.start()
        h.show([f"line {i} " + "y" * 40 for i in range(20)])
        h.check()
        self.assertEqual(len(h.expected_panel()), 7)

    def test_colours_are_written_but_never_show_as_text(self):
        h = Harness(self)
        h.start()
        h.show(["\x1b[1;38;5;178mgold\x1b[0m title", "plain"])
        h.above(["\x1b[31mred\x1b[0m"])
        self.assertIn("\x1b[1;38;5;178m", "".join(h.term.raw))
        h.check()

    def test_an_address_arrives_in_one_piece(self):
        h = Harness(self)
        h.start()
        h.show(["open http://127.0.0.1:8600 now"])
        self.assertEqual(h.term.transcript()[-2], "open http://127.0.0.1:8600 now")

    def test_error_is_printed_as_problem_except_by_fatal(self):
        h = Harness(self)
        h.start()
        h.show(["Error: panel row"])
        h.foreign("Error: printed line\n")
        h.console.fatal("the end")
        self.assertNotIn("Error:", "\n".join(h.term.transcript()).replace("Error: the end", ""))
        self.assertIn("Problem: panel row", h.term.transcript())
        self.assertIn("Problem: printed line", h.term.transcript())
        self.assertIn("Error: the end", h.term.transcript())

    def test_stop_flushes_an_open_line_and_later_prints_are_plain(self):
        h = Harness(self)
        h.start()
        h.show(["panel"])
        proxy = sys.stdout
        h.foreign("no newline yet")
        h.console.stop(leave=["done"])
        self.assertEqual(h.term.transcript(), ["no newline yet", "done", ""])
        proxy.write("late\n")
        self.assertEqual(h.term.transcript(), ["no newline yet", "done", "late", ""])
        h.console.stop()                              # a second stop changes nothing
        self.assertEqual(h.term.transcript(), ["no newline yet", "done", "late", ""])
        self.assertIs(sys.stdout, h.term)
        self.assertEqual(h.term.raw.count(SHOW_CURSOR), 1)
        self.assertEqual(h.term.raw.count(HIDE_CURSOR), 1)


class ThreadTests(unittest.TestCase):

    def test_threads_print_while_the_panel_repaints(self):
        h = Harness(self)
        h.start()

        def worker(i):
            for j in range(150):
                sys.stdout.write(f"t{i} line {j}\n")

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(4)]
        for t in threads:
            t.start()
        for k in range(300):
            h.show([f"panel {k % 5}", "second row"])
        for t in threads:
            t.join(20)
        self.assertFalse(any(t.is_alive() for t in threads), "a thread is stuck: deadlock")
        h.console.stop()
        lines = [x for x in h.term.transcript() if re.match(r"t\d line \d+$", x)]
        self.assertEqual(len(lines), 600)
        for i in range(4):
            mine = [int(x.split()[-1]) for x in lines if x.startswith(f"t{i} ")]
            self.assertEqual(mine, list(range(150)))

    def test_a_logging_handler_writing_from_another_thread_does_not_deadlock(self):
        h = Harness(self)
        logger = logging.getLogger("recast.test.console")
        logger.propagate = False
        handler = logging.StreamHandler(h.term)        # made with the stream the console is about to replace
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        h.start()

        def worker(i):
            for j in range(100):
                logger.warning("log %d %d", i, j)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(3)]
        for t in threads:
            t.start()
        for k in range(200):
            h.show([f"panel {k % 3}"])
        for t in threads:
            t.join(20)
        self.assertFalse(any(t.is_alive() for t in threads), "a logging thread is stuck: deadlock")
        h.console.stop()
        got = [x for x in h.term.transcript() if x.startswith("log ")]
        self.assertEqual(len(got), 300)


class PlainAndLogTests(unittest.TestCase):
    def test_overflow_and_eviction_never_publish_a_credential_continuation(self):
        c, term = self.plain_console()
        c._feed(False, "x" * (c.HOLD_PARTIAL - 4) + "Authorization: ")
        c._feed(False, "SECRET\nvisible\n")
        c._feed(False, "Authorization: ")
        for n in range(255):
            c._partial[False, -n - 1] = "waiting"
        c._feed(True, "another writer")
        c._feed(False, "SECRET\nvisible\n")
        c._feed(False, "Authorization: Bearer \rSECRET\n")
        self.assertNotIn("SECRET", str(c.history.since(0)))
        self.assertEqual("".join(term.raw).count("visible"), 2)

    def test_long_progress_bar_keeps_trailing_carriage_return(self):
        c, term = self.plain_console()
        c._feed(False, "x" * c.HOLD_PARTIAL + "\rp1\r")
        c._feed(False, "p2\n")
        c._feed(False, "x" * c.HOLD_PARTIAL + "\r")
        c._feed(False, "p3\n")
        self.assertEqual("".join(term.raw), "p2\np3\n")

    def test_announce_and_print_strip_terminal_controls_before_redaction(self):
        c, term = self.plain_console()
        for sequence in ("\x1b[31m", "\x1bPpayload\x1b\\", "\x90payload\x9c", "\x9b31m", "\x1b7"):
            c.announce("Author" + sequence + "ization: SECRET")
            c._feed(False, "Author" + sequence + "ization: SECRET\n")
            with mock.patch.object(c, "_live", True), mock.patch.object(c, "_emit_above"):
                c.above(["Author" + sequence + "ization: SECRET"])
        for item in c.history.since(0)[1]:
            self.assertEqual(item["text"], "[redacted]")

    def test_standalone_keeps_error_spelling_in_history_and_redirected_output(self):
        for mode, expected in (("1", "ValueError: bad"), ("0", "ValueProblem: bad")):
            with mock.patch.dict(os.environ, RECAST_STANDALONE=mode):
                c, term = self.plain_console()
                c.above(["ValueError: bad"])
                c.announce("ValueError: bad")
                c._feed(True, "ValueError: bad\n")
                self.assertEqual(c.history.since(0)[1][0]["text"], expected)
                self.assertEqual("".join(term.raw), (expected + "\n") * 3)


    def plain_console(self, sieve=None, log_path=None, isatty=False, fileno=None, encoding="utf-8"):
        term = FakeTerminal(isatty=isatty, fileno=fileno, encoding=encoding)
        c = Console(out=term, sieve=sieve, log_path=log_path)
        self.addCleanup(c.stop)
        return c, term

    def test_not_live_prints_plain_lines_through_the_sieve_and_the_log(self):
        seen = []

        def sieve(line, is_error):
            seen.append((line, is_error))
            return f"kept: {line}" if "keep" in line else None

        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "server.log")
        c, term = self.plain_console(sieve=sieve, log_path=path)
        c.start()
        c.show(["panel is not drawn"])
        sys.stdout.write("keep me\n")
        sys.stdout.write("drop me\n")
        sys.stderr.write("keep err\n")
        c.above(["\x1b[31mred\x1b[0m", "http://127.0.0.1:8600"])
        c.stop()
        out = "".join(term.raw)
        self.assertEqual(out, "kept: keep me\nkept: keep err\nred\nhttp://127.0.0.1:8600\n")
        self.assertNotIn("\x1b", out)
        self.assertIn(("keep err", True), seen)
        with open(path, encoding="utf-8") as fh:
            logged = fh.read()
        self.assertIn("drop me", logged)
        self.assertIn("keep me", logged)

    def test_verbose_prints_everything(self):
        c, term = self.plain_console(sieve=lambda line, err: None)
        c.verbose = True
        c.start()
        sys.stdout.write("shown anyway\n")
        c.stop()
        self.assertIn("shown anyway\n", "".join(term.raw))

    def test_a_carriage_return_bar_keeps_only_its_last_state(self):
        c, term = self.plain_console()
        c.start()
        sys.stdout.write("10%\r20%\r30%\n")
        c.stop()
        self.assertEqual("".join(term.raw), "30%\n")

    def test_fatal_keeps_the_word_and_works_after_stop(self):
        c, term = self.plain_console()
        c.start()
        c.stop()
        c.fatal("it broke")
        self.assertEqual("".join(term.raw), "Error: it broke\n")

    def test_log_writes_a_timed_line_only_to_the_file(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "server.log")
        c, term = self.plain_console(log_path=path)
        c.log("a note\nover two lines")
        c.stop()
        self.assertEqual(term.raw, [])
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(text, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d log a note over two lines\n$")

    def test_the_log_rotates_and_keeps_one_old_file(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "server.log")
        c, term = self.plain_console(log_path=path)
        c.LOG_MAX_BYTES = 400
        c.start()
        for i in range(80):
            sys.stdout.write(f"line {i:03d} " + "z" * 20 + "\n")
        c.stop()
        self.assertLessEqual(os.path.getsize(path), 400)
        self.assertTrue(os.path.exists(path + ".1"))
        self.assertFalse(os.path.exists(path + ".2"))
        with open(path + ".1", encoding="utf-8") as fh, open(path, encoding="utf-8") as fh2:
            self.assertIn("line 079", fh2.read() + fh.read())

    def test_proxies_answer_like_the_real_stream(self):
        h = Harness(self, fileno=7, encoding="cp1252")
        h.start()
        self.assertEqual(sys.stdout.isatty(), True)
        self.assertEqual(sys.stdout.fileno(), 7)
        self.assertEqual(sys.stdout.encoding, "cp1252")
        h.console.stop()
        h2 = Harness(self, fileno=None)
        h2.start()
        with self.assertRaises(io.UnsupportedOperation):
            sys.stdout.fileno()

    def test_characters_the_console_cannot_show_do_not_raise(self):
        h = Harness(self, encoding="ascii")
        h.start()
        h.console.above(["café ☃"])
        h.show(["☃ panel"])
        sys.stdout.write("名前 printed\n")
        h.console.stop()
        self.assertTrue(any(line.startswith("caf") for line in h.term.transcript()))

    def test_a_failing_write_is_counted_and_the_server_goes_on(self):
        class Broken(FakeTerminal):
            fail = True

            def write(self, text):
                if self.fail:
                    self.fail = False
                    raise OSError("pipe closed")
                return super().write(text)

        term = Broken()
        with mock.patch.dict(os.environ, {"RECAST_TERMINAL": "live"}):
            c = Console(out=term)
        c._terminal_size = lambda: (40, 12)
        self.addCleanup(c.stop)
        c.show(["first"])
        c.show(["second"])
        self.assertEqual(c.write_errors, 1)
        self.assertEqual(term.transcript()[-2], "second")

    def test_a_sieve_that_raises_costs_one_line_only(self):
        calls = []

        def sieve(line, is_error):
            calls.append(line)
            if line == "bad":
                raise ValueError("sieve bug")
            return line

        c, term = self.plain_console(sieve=sieve)
        c.start()
        sys.stdout.write("bad\ngood\n")
        c.stop()
        self.assertEqual("".join(term.raw), "good\n")


class ModeTests(unittest.TestCase):

    def decide(self, isatty, env):
        with mock.patch.dict(os.environ, env, clear=True):
            return Console(out=FakeTerminal(isatty=isatty)).live

    def test_live_only_on_a_real_terminal(self):
        self.assertTrue(self.decide(True, {}))
        self.assertFalse(self.decide(False, {}))
        self.assertFalse(self.decide(True, {"RECAST_TERMINAL": "plain"}))
        self.assertFalse(self.decide(True, {"CI": "true"}))
        self.assertFalse(self.decide(True, {"GITHUB_ACTIONS": "true"}))
        self.assertFalse(self.decide(True, {"TERM": "dumb"}))
        self.assertTrue(self.decide(False, {"RECAST_TERMINAL": "live"}))

    def test_colours(self):
        cases = [({"NO_COLOR": "1", "COLORTERM": "truecolor"}, "none"), ({"COLORTERM": "truecolor"}, "true"),
                 ({"WT_SESSION": "abc"}, "true"), ({"TERM": "xterm-256color"}, "true"), ({"TERM": "vt100"}, "256"),
                 ({}, "256")]
        for env, want in cases:
            with self.subTest(env=env):
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(Console(out=FakeTerminal(isatty=False)).colors, want)

    def test_size_is_one_short_with_fallbacks(self):
        c = Console(out=FakeTerminal(isatty=False))
        c._terminal_size = lambda: (120, 30)
        self.assertEqual(c.size(), (119, 29))
        c._terminal_size = lambda: (320, 80)
        self.assertEqual(c.size(), (319, 79))
        c._terminal_size = lambda: (10, 2)
        self.assertEqual(c.size(), (20, 4))


class KeyTests(unittest.TestCase):

    def test_keys_are_read_only_on_a_terminal(self):
        c = Console(out=FakeTerminal(isatty=False))
        self.addCleanup(c.stop)
        with mock.patch("server.console._stdin_is_tty", return_value=False):
            c.on_key(lambda key: None)
        self.assertIsNone(c._key_thread)

    def test_keys_reach_the_function_from_a_thread(self):
        c = Console(out=FakeTerminal(isatty=False))
        keys = iter(["p", None, "q"])
        got, done = [], threading.Event()

        def fake_read(fd):
            return next(keys, None)

        def on(key):
            got.append(key)
            if key == "q":
                done.set()

        with mock.patch("server.console._stdin_is_tty", return_value=True), \
                mock.patch.object(Console, "_read_key", staticmethod(fake_read)):
            c.on_key(on)
            self.assertTrue(done.wait(3))
            c.stop()
        self.assertEqual(got, ["p", "q"])
        self.assertFalse(c._key_thread.is_alive())


if __name__ == "__main__":
    unittest.main()
