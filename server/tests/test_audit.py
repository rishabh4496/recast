"""Durable, safe swap audit records."""
import json
import tempfile
import unittest
from pathlib import Path

from server.audit import AuditStore


class AuditStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AuditStore(Path(self.temp.name) / "job-audits")
        self.record = {
            "id": "a" * 32,
            "created": 100.0,
            "started": 101.0,
            "finished": 120.0,
            "outcome": "done",
            "targets": [{"name": "clip.mp4", "frames": 500, "done": 500}],
            "models": {"swapper": "hyperswap_zero", "enhancer": "gpen_zero", "mask": "xseg_zero"},
            "provider": "CUDA",
            "settings": {"video_codec": "h264_nvenc"},
            "stage_wall_s": {"scan": 1.0, "prepass": 2.0, "swap": 13.0, "finalize": 3.0},
            "report": {"verified": True, "finalize": {"output_bytes": 42}},
        }

    def test_save_and_get_record_after_store_is_recreated(self):
        saved = self.store.save(self.record)
        self.assertEqual(saved["format"], "recast-swap-audit")
        self.assertEqual(saved["version"], 1)
        second_process = AuditStore(Path(self.temp.name) / "job-audits")
        self.assertEqual(second_process.get(self.record["id"]), saved)
        self.assertEqual(second_process.list(), [saved])

    def test_list_is_newest_first_and_obeys_limit(self):
        one = self.store.save(self.record)
        two = self.store.save({**self.record, "id": "b" * 32, "finished": 140.0})
        three = self.store.save({**self.record, "id": "c" * 32, "finished": 130.0})
        self.assertEqual([item["id"] for item in self.store.list(2)], [two["id"], three["id"]])
        self.assertEqual(self.store.list(0), [])

    def test_rejects_invalid_ids_without_touching_outside_directory(self):
        for value in ("../outside", "../" + "a" * 27, "A" * 32, "b" * 31):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.save({**self.record, "id": value})
            with self.assertRaises(ValueError):
                self.store.get(value)
        self.assertEqual(list(Path(self.temp.name).glob("outside*")), [])

    def test_bad_or_foreign_records_are_ignored(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        (self.store.root / ("d" * 32 + ".json")).write_text("{broken", "utf-8")
        (self.store.root / ("e" * 32 + ".json")).write_text(
            json.dumps({"format": "other", "version": 1, "id": "e" * 32}), "utf-8")
        self.assertIsNone(self.store.get("d" * 32))
        self.assertIsNone(self.store.get("e" * 32))
        self.assertEqual(self.store.list(), [])

    def test_oversized_corrupt_record_is_not_loaded(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        path = self.store.root / ("f" * 32 + ".json")
        path.write_text(" " * (AuditStore.MAX_RECORD_BYTES + 1), "utf-8")
        self.assertIsNone(self.store.get("f" * 32))

    def test_rejects_non_json_values(self):
        with self.assertRaises(ValueError):
            self.store.save({**self.record, "bad": float("nan")})

    def test_stage_and_model_timings_survive_success_cancel_and_error_receipts(self):
        for index, outcome in enumerate(("done", "cancelled", "error")):
            job_id = f"{index + 1:032x}"
            record = {**self.record, "id": job_id, "outcome": outcome,
                      "stage_wall_s": {"scan": 4.2, "prepass": 1.8, "swap": 38.6, "finalize": 2.1},
                      "model_timings_ms": {"analysis": 420, "swapper": 2800, "enhancer": 3600},
                      "model_calls": {"analysis": 200, "swapper": 200, "enhancer": 200}}
            saved = self.store.save(record)
            self.assertEqual(saved["outcome"], outcome)
            self.assertEqual(saved["stage_wall_s"]["swap"], 38.6)
            self.assertEqual(saved["model_timings_ms"]["swapper"], 2800)
            self.assertEqual(saved["model_calls"]["enhancer"], 200)

    def test_runtime_engine_settings_survive_audit_round_trip(self):
        runtime = {"engine_choice": "tensorrt", "precision": "mixed", "threads": 5,
                   "keep_models": True, "faster_note": "on"}
        saved = self.store.save({**self.record, "runtime": runtime})
        self.assertEqual(saved["runtime"], runtime)
        self.assertEqual(self.store.get(self.record["id"])["runtime"], runtime)


if __name__ == "__main__":
    unittest.main()
