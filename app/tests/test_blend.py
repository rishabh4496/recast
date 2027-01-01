"""HyperSwap Zero is the mean of the published models, made once, and never out of a wrong file."""
import functools
import hashlib
import http.server
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import onnx
import onnxruntime
from onnx import TensorProto, helper, numpy_helper

from roop import blend

NAMES = list(blend.PARTS)


def small_model(path, weight, shape=(2, 3)):
    """y = x * weight, with a 16-bit weight and a whole number that must stay as it is."""
    graph = helper.make_graph(
        [helper.make_node('Mul', ['x', 'w'], ['m']), helper.make_node('Reshape', ['m', 's'], ['y'])], 'g',
        [helper.make_tensor_value_info('x', TensorProto.FLOAT16, shape)],
        [helper.make_tensor_value_info('y', TensorProto.FLOAT16, [6])],
        [numpy_helper.from_array(np.full(shape, weight, np.float16), 'w'), numpy_helper.from_array(np.array([6], np.int64), 's')])
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid('', 17)], ir_version=8), str(path))


class BlendTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.web, self.models = Path(self.dir.name, 'web'), Path(self.dir.name, 'models')
        self.web.mkdir(), self.models.mkdir()
        for name, weight in zip(NAMES, (1, 2, 6)):
            small_model(self.web / name, weight)
        self.asked = []
        outer = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                outer.asked.append(self.path.strip('/'))
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(self.web)))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.parts = {name: hashlib.sha256((self.web / name).read_bytes()).hexdigest() for name in NAMES}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def make(self):
        return blend.make_hyperswap_zero(str(self.models), f'http://127.0.0.1:{self.server.server_port}/', self.parts)

    def make_with_test_checksums(self):
        with mock.patch.dict(blend.model_files.SHA256, self.parts):
            return self.make()

    def files(self):
        return sorted(os.listdir(self.models))

    def test_the_mean_is_made_once_and_the_spare_parts_go(self):
        path = self.make_with_test_checksums()
        out = onnxruntime.InferenceSession(path, providers=['CPUExecutionProvider']).run(None, {'x': np.ones((2, 3), np.float16)})[0]
        np.testing.assert_array_equal(out, np.full(6, 3, np.float16))
        self.assertEqual(self.files(), sorted([blend.FILE, blend.KEEP]))
        self.assertEqual(self.make_with_test_checksums(), path)
        self.assertEqual(len(self.asked), 3)

    def test_a_file_that_is_there_is_not_downloaded_again(self):
        (self.models / blend.KEEP).write_bytes((self.web / blend.KEEP).read_bytes())
        self.make_with_test_checksums()
        self.assertEqual(sorted(self.asked), sorted(NAMES[1:]))

    def test_a_corrupt_cached_blend_is_rebuilt_from_verified_parts(self):
        (self.models / blend.FILE).write_bytes(b"corrupt cached model")
        path = self.make_with_test_checksums()
        try:
            output = onnxruntime.InferenceSession(path, providers=['CPUExecutionProvider']).run(
                None, {'x': np.ones((2, 3), np.float16)})[0]
        except Exception as exc:
            self.fail(f"a corrupt cached blend was returned instead of rebuilt: {exc}")
        np.testing.assert_array_equal(output, np.full(6, 3, np.float16))
        self.assertEqual(sorted(self.asked), sorted(NAMES))

    def test_a_wrong_file_is_refused(self):
        small_model(self.web / NAMES[2], 7)
        with self.assertRaisesRegex(IOError, NAMES[2]):
            self.make_with_test_checksums()
        self.assertNotIn(blend.FILE, self.files())

    def test_another_structure_is_refused(self):
        small_model(self.web / NAMES[1], 2, (3, 2))
        self.parts[NAMES[1]] = hashlib.sha256((self.web / NAMES[1]).read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            self.make_with_test_checksums()
        self.assertEqual(self.files(), sorted(NAMES))

    def test_a_stop_while_writing_leaves_no_model(self):
        def write_half(files, destination):
            Path(destination).write_bytes(b'half')
            raise KeyboardInterrupt
        with mock.patch.object(blend, 'average', write_half), self.assertRaises(KeyboardInterrupt):
            self.make_with_test_checksums()
        self.assertEqual(self.files(), sorted(NAMES))
        self.make_with_test_checksums()
        self.assertIn(blend.FILE, self.files())

    def test_two_at_once_make_it_once(self):
        with mock.patch.dict(blend.model_files.SHA256, self.parts), \
                mock.patch.object(blend, 'average', wraps=blend.average) as average:
            threads = [threading.Thread(target=self.make) for _ in range(3)]
            [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(average.call_count, 1)

    def test_default_model_folder_uses_selected_external_models_directory(self):
        app_models = Path(self.dir.name, 'app-models')
        source = f'http://127.0.0.1:{self.server.server_port}/'
        with mock.patch.dict(os.environ, {'RECAST_MODELS_DIR': str(self.models)}), \
                mock.patch.object(blend.model_files, 'MODELS_DIR', str(app_models)), \
                mock.patch.dict(blend.model_files.SHA256, self.parts), \
                mock.patch.object(blend, 'PARTS', self.parts):
            path = blend.make_hyperswap_zero(source=source)
        self.assertEqual(Path(path), self.models / blend.FILE)


if __name__ == '__main__':
    unittest.main()
