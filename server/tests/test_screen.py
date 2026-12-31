"""Tests for Recast's pure terminal dashboard renderer."""
import math
import random
import re
import unittest

from server import screen

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07")
_SIZES = ((1, 1), (10, 3), (35, 6), (60, 12), (80, 24), (120, 35), (180, 50), (256, 60), (320, 60))
_STATES = ("starting", "ready", "working", "paused", "error", "unknown", None)
_KINDS = ("swap", "draft", "redo", "edit", None)
_BAD_TEXTS = (
    "Error: something broke\x1b[31m red\x1b[0m",
    "error: lowercase\twith\nbreaks\r\n",
    "\x1b]0;evil title\x07中文文件名🎬.mp4",
    "café e\u0301 👨‍👩‍👧‍👦 🚀 clip.mp4",
    "MyERROR:boom",
    "x" * 240,
    "",
    None,
)


def _rand_snap(rng: random.Random) -> dict:
    def maybe(val):
        return rng.choice((val, None))

    now = maybe(1798486320.0)
    snap: dict = {}
    if rng.random() > 0.2:
        snap["now"] = now
    if rng.random() > 0.2:
        snap["tick"] = rng.choice((0, 1, 7, 42, -3, None))
    if rng.random() > 0.2:
        snap["version"] = maybe("0.2.0")
    if rng.random() > 0.2:
        snap["url"] = rng.choice(("http://127.0.0.1:8600", "http://127.0.0.1:8600/\x1b[31m", None))
    if rng.random() > 0.2:
        snap["state"] = rng.choice(_STATES)
    if rng.random() > 0.2:
        snap["message"] = rng.choice(_BAD_TEXTS)
    if rng.random() > 0.2:
        snap["started"] = rng.choice((1798486000.0, -5, math.nan, None))
    if rng.random() > 0.2:
        snap["phone"] = rng.choice((0, 1, 3, -1, None))
    if rng.random() > 0.2:
        snap["system"] = rng.choice((None, {}, {
            "gpu_name": rng.choice(_BAD_TEXTS),
            "gpu": rng.choice((0, 50, 99, 120, -1, math.inf, None)),
            "gpu_temp": rng.choice((32, 79, 88, None)),
            "gpu_watts": rng.choice((14, 180, None)),
            "vram_used": rng.choice((0, 7.4, 11.9, None)),
            "vram_total": rng.choice((0, 12.0, None)),
            "cpu": rng.choice((0, 44, 100, None)),
            "ram_used": rng.choice((4, 30, None)),
            "ram_total": rng.choice((0, 32, None)),
            "disk_free": rng.choice((2, 15, 200, None)),
        }))
    if rng.random() > 0.2:
        snap["gpu_history"] = rng.choice((None, [], [rng.uniform(-5, 110) for _ in range(rng.randint(1, 80))]))
    if rng.random() > 0.3:
        snap["job"] = rng.choice((None, {}, {
            "name": rng.choice(_BAD_TEXTS),
            "kind": rng.choice(_KINDS),
            "message": rng.choice(_BAD_TEXTS),
            "done": rng.choice((0, 50, 1200, 9999, None)),
            "total": rng.choice((0, 100, 3000, -10, None)),
            "kept": rng.choice((0, 500, None)),
            "fps": rng.choice((0, 28.4, math.nan, None)),
            "fps_history": rng.choice((None, [], [rng.uniform(0, 60) for _ in range(rng.randint(0, 60))])),
            "elapsed": rng.choice((0, 43.2, 4000, None)),
            "seconds_left": rng.choice((0, 62.0, 99999999, None)),
            "stages": rng.choice((None, [], [
                {"name": rng.choice(_BAD_TEXTS), "state": rng.choice(("waiting", "running", "done", "failed", "skipped", None)),
                 "seconds": rng.choice((None, 0.5, 42.0)), "note": rng.choice(_BAD_TEXTS)}
                for _ in range(rng.randint(0, 5))
            ])),
            "looks": rng.choice((None, [], [("Face", "HyperSwap Zero"), ("Detail", "Error: bad"), ("bad",)])),
            "size": rng.choice(("1920×1080", "4K", None)),
            "part": rng.choice(("Part 2 of 4", None)),
        }))
    if rng.random() > 0.3:
        snap["last"] = rng.choice((None, {}, {
            "name": rng.choice(_BAD_TEXTS), "ok": rng.choice((True, False, None)),
            "message": rng.choice(_BAD_TEXTS), "elapsed": maybe(12.5), "done": maybe(400), "fps": maybe(24.0),
        }))
    if rng.random() > 0.3:
        snap["queue"] = rng.choice((None, [], [
            {"name": rng.choice(_BAD_TEXTS), "state": rng.choice(("queued", "running", "done", "cancelled", "error", None)),
             "done": maybe(100), "total": maybe(500), "fps": maybe(20.0), "elapsed": maybe(5.0),
             "message": rng.choice(_BAD_TEXTS)}
            for _ in range(rng.randint(0, 8))
        ]))
    snap["queue_paused"] = rng.choice((True, False, None))
    snap["queue_left"] = rng.choice((None, 0, 120.0))
    if rng.random() > 0.4:
        snap["downloads"] = [{"name": rng.choice(_BAD_TEXTS), "done": rng.randint(0, 500), "total": rng.choice((0, 500)), "speed": maybe(12.0)}]
    if rng.random() > 0.4:
        snap["notes"] = [
            {"time": now, "level": rng.choice(("info", "good", "warn", "bad", None)),
             "text": rng.choice(_BAD_TEXTS), "count": rng.choice((1, 3, None))}
            for _ in range(rng.randint(0, 10))
        ]
    if rng.random() > 0.3:
        snap["keys"] = [("P", "Pause"), ("D", "Details"), ("S", "Stop")]
    if rng.random() > 0.5:
        snap["flash"] = rng.choice(_BAD_TEXTS)
    return snap


class ScreenTest(unittest.TestCase):
    def assert_fits(self, lines: list[str], width: int, height: int | None, color: str):
        if height is not None:
            self.assertLessEqual(len(lines), height, f"too tall: {len(lines)} > {height}")
        for line in lines:
            self.assertNotIn("error:", line.lower(), line)
            self.assertNotIn("\n", line)
            self.assertNotIn("\r", line)
            if color == "none":
                self.assertNotIn("\x1b", line, repr(line))
            self.assertLessEqual(screen.visible_len(line), width, f"too wide ({screen.visible_len(line)} > {width}): {line!r}")

    def test_themes_match_spec(self):
        self.assertEqual(screen.themes(), ["nebula", "synthwave", "terminal", "ember", "ocean", "paper"])

    def test_fuzz_random_snapshots_and_sizes(self):
        rng = random.Random(42)
        all_themes = screen.themes()
        for _ in range(40):
            snap = _rand_snap(rng)
            w, h = rng.choice(_SIZES)
            th = rng.choice(all_themes)
            cm = rng.choice(("true", "256", "none"))
            det = rng.choice((False, True))
            self.assert_fits(screen.compose(snap, w, h, theme=th, color=cm, detailed=det), w, h, cm)
        # Missing/None snapshot and zero/negative dimensions never raise.
        for bad in (None, {}, {"job": "oops"}):
            self.assert_fits(screen.compose(bad, 80, 24, color="none"), 80, 24, "none")
        self.assertEqual(screen.compose({}, 0, 10), [])
        self.assertEqual(screen.compose({}, 80, 0), [])

    def test_wide_chars_and_escape_stripping(self):
        snap = {
            "now": 1798486320.0, "tick": 3, "version": "0.2.0", "url": "http://127.0.0.1:8600",
            "state": "working", "message": "Error: \x1b[31mbad\x1b[0m 中文",
            "job": {
                "name": "测试视频_🎬_👨‍👩‍👧‍👦_Error:boom.mp4", "kind": "swap",
                "message": "e\u0301 \t tab\nline Error: inside",
                "done": 40, "total": 100, "kept": 20, "fps": 12.0, "fps_history": [10, 12],
                "elapsed": 3.0, "seconds_left": 5.0,
                "stages": [{"name": "步骤一", "state": "running", "seconds": 3.0, "note": "\x1b]0;hi\x07Error: note"}],
            },
            "notes": [{"time": 1798486310.0, "level": "bad", "text": "Error: failed 日本語 🔥", "count": 2}],
        }
        for w, h in ((60, 12), (80, 24), (120, 35)):
            for cm in ("true", "256", "none"):
                lines = screen.compose(snap, w, h, color=cm)
                self.assert_fits(lines, w, h, cm)
                plain = "\n".join(_ANSI.sub("", ln) for ln in lines)
                self.assertNotIn("error:", plain.lower())
                self.assertIn("Problem:", plain)
                self.assertNotIn("\x1b]0;", "\n".join(lines))

    def test_url_is_contiguous_without_escapes(self):
        url = "http://127.0.0.1:8600"
        snaps = screen._demo_snaps()
        for state in ("idle", "working"):
            for cm in ("true", "256", "none"):
                lines = screen.compose(snaps[state], 120, 35, color=cm)
                self.assertTrue(any(url in ln for ln in lines), f"{state}/{cm}: url missing or split by escapes")
        no_url = dict(snaps["starting"], url=None)
        joined = "\n".join(screen.compose(no_url, 120, 35, color="none"))
        self.assertNotIn("http://", joined)

    def test_edit_job_kind(self):
        snap = {
            "now": 1798486320.0, "tick": 2, "version": "0.2.0", "url": "http://127.0.0.1:8600",
            "state": "working", "message": "Editing",
            "job": {
                "name": "trim_clip.mp4", "kind": "edit", "message": "Cutting frames",
                "done": 45, "total": 100, "fps": None, "fps_history": [],
                "elapsed": None, "seconds_left": None, "looks": [],
                "stages": [{"name": "Make the edited file", "state": "running", "seconds": None, "note": "Cutting frames"}],
            },
        }
        lines = screen.compose(snap, 100, 28, color="none")
        self.assert_fits(lines, 100, 28, "none")
        text = "\n".join(lines)
        self.assertIn("Video edit", text)
        self.assertNotIn("estimating time left", text)

    def test_stage_lines_show_live_progress_and_detail(self):
        snap = dict(screen._demo_snaps()["working"])
        snap["job"] = dict(snap["job"], message="Scanning the video for frames that need a swap", stages=[
            {"id": "scan", "name": "Scan", "state": "running", "progress": 0.4,
             "seconds": 12.0, "note": "Scanned 400 of 1,000 frames"},
            {"id": "prepass", "name": "Prepass", "state": "waiting", "progress": 0.0,
             "seconds": None, "note": ""},
            {"id": "swap", "name": "Swap", "state": "waiting", "progress": 0.0,
             "seconds": None, "note": ""},
            {"id": "finalize", "name": "Finalize", "state": "waiting", "progress": 0.0,
             "seconds": None, "note": ""},
        ])
        lines = screen.compose(snap, 160, 35, color="none")
        self.assert_fits(lines, 160, 35, "none")
        text = "\n".join(lines)
        self.assertIn("Scanning the video", text)
        self.assertIn("Scan", text)
        self.assertIn("40%", text)
        self.assertIn("Scanned 400 of 1,000 frames", text)

    def test_active_scan_prepass_and_finalize_drive_the_hero(self):
        base = dict(screen._demo_snaps()["working"])
        job = dict(base["job"])
        for stage_id, name in (("scan", "Scan"), ("prepass", "Prepass"), ("finalize", "Finalize")):
            with self.subTest(stage=stage_id):
                snap = dict(base, tick=4)
                snap["job"] = dict(job, active_stage={
                    "id": stage_id, "name": name, "progress": 0.4, "done": 400, "total": 1000,
                    "remaining": 600, "rate": 42.1, "eta_s": 14, "note": "Checking frame flow",
                })
                lines = screen.compose(snap, 160, 35, color="none")
                self.assert_fits(lines, 160, 35, "none")
                text = "\n".join(lines)
                self.assertIn(f"{name} 40%", text)
                self.assertIn("400 / 1,000 frames", text)
                self.assertIn("600 left", text)
                self.assertIn("42.1 fps", text)
                self.assertIn("14s left", text)
                self.assertIn("ready at about", text)

    def test_swap_hero_shows_remaining_frames_rate_and_eta(self):
        snap = dict(screen._demo_snaps()["working"])
        snap["job"] = dict(snap["job"], active_stage={
            "id": "swap", "name": "Swap", "progress": 0.4, "done": 1240, "total": 3000,
            "remaining": 1760, "rate": 28.4, "eta_s": 62, "note": "Swapping",
        })
        text = "\n".join(screen.compose(snap, 160, 35, color="none"))
        self.assertIn("1,240 / 3,000 frames", text)
        self.assertIn("1,760 left", text)
        self.assertIn("28.4 fps", text)
        self.assertIn("1m 02s left", text)

    def test_queue_eta_is_explicitly_limited_to_swap_work(self):
        snap = dict(screen._demo_snaps()["working"])
        snap["queue"] = [
            {"name": "current.mp4", "state": "running", "done": 400, "total": 1000},
            {"name": "waiting.mp4", "state": "queued", "done": 0, "total": 1000},
        ]
        snap["queue_left"] = 120
        text = "\n".join(screen.compose(snap, 160, 35, color="none"))
        self.assertIn("swap work about 2m 00s left", text)

    def test_pipeline_steps_show_live_model_cost_and_active_step(self):
        snap = dict(screen._demo_snaps()["working"])
        snap["job"] = dict(snap["job"], pipeline_steps=[
            {"id": "analysis", "label": "Detect", "model": "InsightFace", "avg_ms": 2.1, "calls": 10},
            {"id": "swapper", "label": "Swapper", "model": "HyperSwap Zero", "avg_ms": 14.3, "calls": 10, "active": True},
            {"id": "mask", "label": "Mask", "model": "XSeg Zero", "avg_ms": 3.2, "calls": 10},
            {"id": "enhancer", "label": "Enhancer", "model": "GPEN Zero", "avg_ms": 18.1, "calls": 10},
            {"id": "composite", "label": "Composite", "model": "Composite", "avg_ms": 0.8, "calls": 10},
        ])
        lines = screen.compose(snap, 180, 35, color="none")
        self.assert_fits(lines, 180, 35, "none")
        text = "\n".join(lines)
        self.assertIn("Swap steps", text)
        self.assertIn("HyperSwap Zero", text)
        self.assertIn("14.3ms/f", text)
        self.assertIn("XSeg Zero", text)

    def test_detailed_shows_many_notes(self):
        snap = dict(screen._demo_snaps()["idle"])
        snap["notes"] = [{"time": 1798486000.0 + i, "level": "info", "text": f"Note number {i}", "count": 1} for i in range(50)]
        normal = screen.compose(snap, 120, 50, color="none", detailed=False)
        detailed = screen.compose(snap, 120, 50, color="none", detailed=True)
        self.assertLessEqual(sum("Note number " in ln for ln in normal), 4)
        self.assertGreater(sum("Note number " in ln for ln in detailed), 10)

    def test_minimal_tick_churn_for_pinokio_logs(self):
        snaps = screen._demo_snaps()
        for cm, max_diff in (("true", 2), ("none", 1)):
            a = screen.compose(dict(snaps["working"], tick=1), 120, 35, color=cm)
            b = screen.compose(dict(snaps["working"], tick=2), 120, 35, color=cm)
            changed = sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))
            self.assertLessEqual(changed, max_diff, f"{cm}: {changed} lines changed on tick")
            ia = screen.compose(dict(snaps["idle"], tick=1), 120, 35, color=cm)
            ib = screen.compose(dict(snaps["idle"], tick=2), 120, 35, color=cm)
            self.assertEqual(ia, ib, f"idle churned in {cm} mode")

    def test_receipt_card_and_results(self):
        job = {"name": "clip.mp4", "kind": "swap", "done": 300, "total": 300, "elapsed": 12.0,
               "fps": 25.0, "message": "Error: minor hiccup", "results": ["clip recast.mp4"]}
        for ok in (True, False):
            for cm in ("true", "256", "none"):
                lines = screen.receipt(job, ok, 120, color=cm)
                self.assertGreaterEqual(len(lines), 3)
                self.assertLessEqual(len(lines), 6)
                self.assert_fits(lines, 120, 6, cm)
                plain = "\n".join(_ANSI.sub("", ln) for ln in lines)
                self.assertIn("clip recast.mp4", plain)

    def test_audit_receipt_shows_stage_model_and_file_details_without_overflow(self):
        job = {"name": "holiday_dinner.mp4", "kind": "swap", "done": 300, "total": 300,
               "elapsed": 48.0, "fps": 25.0, "message": "Finished", "results": ["holiday recast.mp4"],
               "stage_wall_s": {"scan": 4.2, "prepass": 1.8, "swap": 38.6, "finalize": 2.1},
               "model_timings_ms": {"analysis": 420, "swapper": 2800, "enhancer": 3600},
               "model_calls": {"analysis": 200, "swapper": 200, "enhancer": 200},
               "audit_file": "job-audits/0123456789abcdef.json", "verified": True}
        for width in (36, 50, 80, 120, 180):
            for cm in ("true", "256", "none"):
                with self.subTest(width=width, color=cm):
                    lines = screen.receipt(job, True, width, color=cm)
                    self.assertLessEqual(len(lines), 10)
                    self.assert_fits(lines, width, 10, cm)
                    plain = "\n".join(_ANSI.sub("", line) for line in lines)
                    self.assertIn("Stages:", plain)
                    self.assertIn("Scan 4.2s", plain)
                    self.assertIn("Models:", plain)
                    if width >= 50:
                        self.assertIn("2.1ms/call", plain)
                    if width >= 80:
                        self.assertIn("Verified", plain)
                    self.assertIn("Audit:", plain)
                    self.assertIn("job-audits", plain)

    def test_opening_animation_and_widths(self):
        for w in (36, 60, 80, 120):
            for t in (0, 5, 15, 20):
                for cm in ("true", "256", "none"):
                    lines = screen.opening(t, w, color=cm)
                    self.assert_fits(lines, w, None, cm)
        self.assertEqual(screen.opening(20, 120, color="none"), screen.opening(99, 120, color="none"))

    def test_wide_dashboard_uses_the_full_terminal_width(self):
        snap = dict(screen._demo_snaps()["starting"], tick=2, url=None)
        for width in (161, 180, 256, 320):
            lines = screen.compose(snap, width, 35, color="none")
            self.assert_fits(lines, width, 35, "none")
            self.assertEqual(screen.visible_len(lines[0]), width)
            self.assertEqual(screen.visible_len(lines[-1]), width)

    def test_starting_status_has_a_subtle_moving_spinner(self):
        snap = dict(screen._demo_snaps()["starting"], url=None, message="Warming the default swap models")
        first = screen.compose(dict(snap, tick=0), 180, 35, color="none")
        second = screen.compose(dict(snap, tick=1), 180, 35, color="none")
        first_status = next(line for line in first if "Warming the default swap models" in line)
        second_status = next(line for line in second if "Warming the default swap models" in line)
        self.assertNotEqual(first_status, second_status)
        self.assertEqual(screen.visible_len(first_status), screen.visible_len(second_status))

    def test_steps_panel(self):
        data = {
            "title": "Updating Recast", "elapsed": 10.0, "ok": None,
            "steps": [
                {"name": "Download", "state": "done", "seconds": 3.0, "note": "ok"},
                {"name": "Install", "state": "running", "seconds": 7.0, "note": "Error: retry"},
                {"name": "Restart", "state": "waiting", "seconds": None, "note": ""},
            ],
            "line": "Error: pip warning\x1b[33m text\x1b[0m",
            "news": ["Faster tracking", "New terminal screen"],
        }
        for w, h in ((50, 8), (90, 16), (120, 24)):
            for cm in ("true", "256", "none"):
                self.assert_fits(screen.steps(data, w, h, color=cm, tick=4), w, h, cm)


if __name__ == "__main__":
    unittest.main()
