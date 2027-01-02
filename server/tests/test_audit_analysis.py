"""The audit's numbers: the engine's stopwatch, the words about what they mean, the samples and the live record."""
import sys
import threading
import time
import unittest
from pathlib import Path

from server import diagnose
from server.monitor import COLUMNS, Monitor, Timeline
from server.tests.test_api import ApiCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
from roop import telemetry  # noqa: E402


def record(ident="now", outcome="done", swapper_ms=12.0, seconds=100.0, frames=2000, **extra):
    base = {
        "id": ident, "outcome": outcome, "kind": "swap", "provider": "CUDA",
        "models": {"swapper": "hyperswap_zero", "enhancer": "gpen_zero", "mask": "xseg_zero"},
        "runtime": {"engine_choice": "tensorrt", "precision": "mixed", "threads": 5, "faster_note": "on"},
        "settings": {"resolution": 256, "swap_steps": 1}, "video": {"width": 1920, "height": 1080},
        "frame_counts": {"done": frames, "total": frames}, "stage_wall_s": {"swap": seconds, "finalize": 4.0},
        "model_calls": {"swapper": frames, "composite": frames},
        "model_timings_ms": {"swapper": swapper_ms * frames, "composite": 5.0 * frames},
        "model_stats": {"swapper": {"p50_ms": swapper_ms}}, "pipeline": {"frame": {"calls": frames, "ms": 90_000}},
        "host": {"vram_total_gb": 12.0, "vram_peak_gb": 7.0}, "report": {"finalize": {"verified": True}},
        "stage_details": [{"id": "swap", "label": "Swap", "state": "done"},
                          {"id": "finalize", "label": "Finalize", "state": "done"}],
    }
    base.update(extra)
    return base


class MeterTest(unittest.TestCase):
    def test_the_wait_for_the_card_is_not_part_of_a_model(self):
        meter, card = telemetry.Meter(), threading.Lock()
        card.acquire()

        def work():
            waited, started = meter.start("swapper")
            with meter.turn(card):
                pass
            meter.finish("swapper", waited, started)

        thread = threading.Thread(target=work)
        thread.start()
        time.sleep(0.1)
        card.release()
        thread.join()
        found = telemetry.describe(meter.snapshot()[0])
        self.assertGreater(found["wait_gpu"]["ms"], 60)
        self.assertLess(found["swapper"]["ms"], 40)

    def test_threads_add_up_and_ended_ones_keep_their_numbers(self):
        meter = telemetry.Meter()

        def work():
            for _ in range(500):
                meter.add("mask", 2_000_000)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        for _ in range(2):      # reading twice must not count the ended threads twice
            found = telemetry.describe(meter.snapshot()[0])["mask"]
            self.assertEqual((found["calls"], found["ms"]), (2000, 4000.0))
        self.assertAlmostEqual(found["p50_ms"], 2.0, delta=0.5)
        meter.reset()
        self.assertEqual(meter.snapshot(), ({}, None))

    def test_buckets_keep_a_time_within_a_quarter(self):
        for us in (1, 7, 90, 1_500, 33_000, 900_000):
            self.assertAlmostEqual(telemetry.bucket_ms(telemetry.bucket(us * 1024)), us * 1.024 / 1000,
                                   delta=us * 1.024 / 1000 * 0.5 + 0.001)


class DiagnoseTest(unittest.TestCase):
    def ids(self, found):
        return [one["id"] for one in found]

    def analyse(self, current, earlier=(), **extra):
        return diagnose.analyse(current, diagnose.baseline(list(earlier), current), **extra)

    def test_a_first_run_is_not_called_slow(self):
        out = self.analyse(record())
        self.assertEqual(self.ids(out["findings"]), ["healthy"])
        self.assertEqual({row["verdict"] for row in out["models"]}, {"no_reference"})

    def test_a_model_slower_than_on_earlier_runs_is_named(self):
        earlier = [record(f"old{index}") for index in range(3)]
        out = self.analyse(record(swapper_ms=40.0, seconds=260.0), earlier)
        self.assertEqual(out["findings"][0]["id"], "slow_swapper")
        self.assertEqual(out["findings"][0]["level"], "bad")
        self.assertIn("slow_run", self.ids(out["findings"]))
        self.assertEqual(next(row for row in out["models"] if row["id"] == "swapper")["usual_ms"], 12.0)

    def test_runs_with_other_models_are_no_reference(self):
        other = record("old", models={"swapper": "inswapper_128", "enhancer": None, "mask": None})
        self.assertEqual(self.analyse(record(swapper_ms=40.0), [other])["usual"]["runs"], 0)

    def test_a_card_filled_by_another_program(self):
        host = {"vram_total_gb": 12.0, "vram_peak_gb": 11.8, "outside_peak_gb": 7.0, "shared_peak_gb": 2.0,
                "others": [["python.exe (myapp)", 6.5]]}
        found = self.analyse(record(host=host))["findings"]
        self.assertEqual((found[0]["id"], found[0]["level"]), ("gpu_shared", "bad"))
        self.assertIn("python.exe (myapp) (6.5 GB)", found[0]["detail"])

    def test_a_busy_card_that_still_holds_everything_is_not_a_problem(self):
        host = {"vram_total_gb": 12.0, "vram_peak_gb": 11.4, "outside_peak_gb": 5.3, "shared_peak_gb": 0.3}
        self.assertEqual(self.analyse(record(host=host))["findings"][0]["level"], "warn")
        host["vram_peak_gb"] = 9.0
        self.assertEqual(self.analyse(record(host=host))["findings"][0]["level"], "info")

    def test_a_card_that_is_busy_but_produces_nothing_is_found(self):
        columns = ["done", "fps", "gpu", "watts", "vram_gb"]
        good, stuck = [500, 35.0, 60, 150, 10.0], [600, 0.3, 100, 68, 11.6]
        rows = [good] * 30 + [stuck] * 60 + [good] * 30
        telemetry = {"interval_s": 1, "columns": columns, "rows": rows}
        found = self.analyse(record(telemetry=telemetry))["findings"][0]
        self.assertEqual((found["id"], found["level"]), ("crawl", "bad"))
        self.assertIn("60 seconds", found["title"])
        self.assertIn("68 W", found["detail"])
        # Finishing the file also makes the speed drop, with the card idle: that is no fault.
        telemetry["rows"] = [good] * 60 + [[600, 0.0, 5, 40, 9.0]] * 60
        self.assertNotIn("crawl", self.ids(self.analyse(record(telemetry=telemetry))["findings"]))

    def test_a_running_job_that_stands_still(self):
        out = self.analyse(record(outcome="running", report={}), live={"stalled_s": 45})
        self.assertEqual(out["findings"][0]["id"], "stalled")

    def test_time_left_uses_the_speed_now_and_says_what_it_leaves_out(self):
        current = record(outcome="running", frame_counts={"done": 500, "total": 2000},
                         stage_details=[{"id": "swap", "state": "running"}, {"id": "finalize", "state": "pending"}])
        found = diagnose.forecast(current, {}, recent_fps=30.0, elapsed=20.0, converting=True)
        self.assertEqual((found["eta_s"], found["unknown"]), (50.0, ["finalize", "convert"]))
        usual = diagnose.baseline([record("old", conversion=[{"seconds": 40.0}])], current)
        found = diagnose.forecast(current, usual, recent_fps=30.0, elapsed=20.0, converting=True)
        self.assertEqual((found["eta_s"], found["unknown"]), (94.0, []))

    def test_no_speed_and_no_earlier_run_gives_no_guess(self):
        current = record(outcome="running", frame_counts={"done": 0, "total": 2000})
        self.assertIsNone(diagnose.forecast(current, {})["eta_s"])

    def test_a_failed_check_is_the_first_finding(self):
        report = {"finalize": {"verified": False, "warnings": ["colour tags differ from source"]}}
        found = self.analyse(record(outcome="error", report=report))["findings"]
        self.assertEqual(found[0]["id"], "unverified")
        self.assertNotIn("job_failed", self.ids(found))


class TimelineTest(unittest.TestCase):
    def test_a_long_job_keeps_a_bounded_number_of_points_over_its_whole_length(self):
        timeline = Timeline(most=8)
        for second in range(1000):
            timeline.add([second, second * 20] + [10.0] * (len(COLUMNS) - 2))
        found = timeline.dump()
        self.assertLessEqual(len(found["rows"]), 8)
        self.assertEqual(found["rows"][-1][:2], [999, 999 * 20])
        self.assertLess(found["rows"][0][0], found["interval_s"])
        self.assertEqual(found["rows"][0][2], 10.0)


class RateTest(unittest.TestCase):
    def test_the_time_before_the_first_frame_does_not_count_as_slowness(self):
        monitor = Monitor(type("J", (), {"done": 0, "start_done": 0, "id": "j"})(), None, None)
        for second in range(1, 13):     # ten seconds of loading, then 40 frames a second
            monitor.timeline.add([second, max(0, second - 10) * 40] + [None] * (len(COLUMNS) - 2))
        self.assertEqual(monitor._rate(13, 120), 40.0)
        self.assertIsNone(Monitor(monitor.job, None, None)._rate(5, 0))


class LiveAuditTest(ApiCase):
    def test_a_running_job_has_an_audit(self):
        self.engine.release.clear()
        job = self.start()
        for _ in range(500):
            live = self.client.get(f"/api/jobs/{job['id']}/audit")
            if live.json().get("started"):
                break
            time.sleep(0.01)
        self.assertEqual(live.status_code, 200, live.text)
        self.assertEqual((live.json()["id"], live.json()["outcome"]), (job["id"], "running"))
        self.assertTrue(live.json()["analysis"]["findings"])
        self.engine.release.set()
        self.assertEqual(self.wait(job)["state"], "done")
        for _ in range(500):    # the record is written just after the job turns done
            saved = self.client.get(f"/api/audits/{job['id']}")
            if saved.status_code == 200:
                break
            time.sleep(0.01)
        self.assertEqual(saved.json()["outcome"], "done")
        self.assertIn("telemetry", saved.json())

    def test_the_list_leaves_the_samples_out_and_is_not_sent_twice(self):
        self.wait(self.start())
        first = self.client.get("/api/audits")
        self.assertNotIn("telemetry", first.json()[0])
        again = self.client.get("/api/audits", headers={"If-None-Match": first.headers["ETag"]})
        self.assertEqual(again.status_code, 304)

    def test_an_unknown_job_has_none(self):
        self.assertEqual(self.client.get("/api/jobs/nope/audit").status_code, 404)


if __name__ == "__main__":
    unittest.main()
