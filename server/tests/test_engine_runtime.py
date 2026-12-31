import unittest

from server.engine import Engine


class EngineRuntimeTests(unittest.TestCase):
    def test_start_keeps_the_settings_used_for_this_runtime(self):
        engine = Engine()
        engine.engine_choice = "tensorrt"
        engine.precision = "fp16"
        engine.threads = 5
        engine._start = lambda: None

        engine.start()
        engine.engine_choice = "cuda"
        engine.precision = "mixed"
        engine.threads = 3
        engine.keep_models = False

        self.assertEqual(engine.runtime_settings, {
            "engine_choice": "tensorrt",
            "precision": "fp16",
            "threads": 5,
            "keep_models": True,
        })


if __name__ == "__main__":
    unittest.main()
