"""Detector threshold updates should keep the face-analysis sessions warm."""
from contextlib import contextmanager
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import roop.face_util as face_util
import roop.globals as g


@contextmanager
def fake_analyser_builders():
    """Provide fake model objects, including sessions shaped like TensorRT wrappers."""
    analyses, detector_sessions, auxiliary_models = [], [], []

    class NativeTensorRTSession:
        pass

    class Model:
        def __init__(self, name):
            self.model_file = f"{name}.onnx"
            self.session = object()
            self.det_thresh = 0.5

    class Analysis:
        def __init__(self, name, root, providers, allowed_modules):
            self.models = {module: Model(module) for module in allowed_modules}
            self.det_model = self.models["detection"]
            self.allowed_modules = list(allowed_modules)
            analyses.append(self)

        def prepare(self, ctx_id, det_size, det_thresh):
            self.det_size = det_size
            self.det_thresh = det_thresh
            self.det_model.det_thresh = det_thresh

    class Scanner:
        def __init__(self, session):
            self.session = session

    def inference_session(path, _options, _providers):
        session = NativeTensorRTSession()
        detector_sessions.append(session)
        return session

    def open_model(name, providers=None):
        model = NativeTensorRTSession()
        auxiliary_models.append((name, model))
        return model

    with mock.patch.object(face_util.insightface.app, "FaceAnalysis", Analysis), \
            mock.patch.object(face_util.os.path, "isfile", return_value=True), \
            mock.patch.object(face_util, "create_inference_session", inference_session), \
            mock.patch.object(face_util, "open_model", open_model), \
            mock.patch.object(face_util, "SCRFD", Scanner):
        yield SimpleNamespace(analyses=analyses, detector_sessions=detector_sessions,
                              auxiliary_models=auxiliary_models)


class FaceThresholdUpdates(unittest.TestCase):
    def setUp(self):
        self.globals = {name: getattr(g, name) for name in (
            "CFG", "det_score_threshold", "draft", "execution_providers", "g_current_face_analysis",
            "g_desired_face_analysis", "tensorrt_wanted")}
        self.analyser = face_util.FACE_ANALYSER
        self.cached_threshold = face_util._current_det_thresh
        self.cached_force_cpu = face_util._current_force_cpu
        face_util.FACE_ANALYSER = None
        face_util._current_det_thresh = None
        g.CFG = SimpleNamespace(force_cpu=False)
        g.det_score_threshold = 0.5
        g.draft = False
        g.execution_providers = ["TensorrtExecutionProvider", "CPUExecutionProvider"]
        g.g_current_face_analysis = None
        g.g_desired_face_analysis = ["detection", "recognition", "landmark_2d_106", "landmark_3d_68"]
        g.tensorrt_wanted = True

    def tearDown(self):
        face_util.FACE_ANALYSER = self.analyser
        face_util._current_det_thresh = self.cached_threshold
        face_util._current_force_cpu = self.cached_force_cpu
        for name, value in self.globals.items():
            setattr(g, name, value)

    def test_threshold_changes_reuse_detector_and_native_sessions(self):
        with fake_analyser_builders() as built:
            analyser = face_util.get_face_analyser()
            detector_session = analyser.det_model.session._session
            scanner = analyser.scanner
            landmarker = analyser.landmarker

            # Draft only resizes input frames; it does not change analyser setup.
            g.draft = True
            for threshold in (0.55, 0.3, 0.5):
                g.det_score_threshold = threshold
                self.assertIs(face_util.get_face_analyser(), analyser)
                self.assertEqual(analyser.det_thresh, threshold)
                self.assertEqual(analyser.det_model.det_thresh, threshold)
                self.assertIs(analyser.det_model.session._session, detector_session)
                self.assertIs(analyser.scanner, scanner)
                self.assertIs(analyser.landmarker, landmarker)

            self.assertEqual(len(built.analyses), 1)
            self.assertEqual(len(built.detector_sessions), 4)
            self.assertEqual(len(built.auxiliary_models), 2)

            frame = np.zeros((16, 16, 3), dtype=np.uint8)
            with mock.patch.object(face_util, "find_faces", return_value=[]) as find_faces:
                g.det_score_threshold = 0.55
                face_util.get_all_faces_any_orientation(frame)
                self.assertEqual(find_faces.call_args.args[2], 0.55)

            with mock.patch.object(face_util, "measure", return_value=None) as measure:
                g.det_score_threshold = 0.3
                face_util.measure_face(frame, np.zeros((5, 2)), strictness=0.8)
                self.assertAlmostEqual(measure.call_args.args[3], 0.24)

    def test_changing_required_analysis_modules_still_rebuilds(self):
        with fake_analyser_builders() as built:
            original = face_util.get_face_analyser()
            g.det_score_threshold = 0.55
            self.assertIs(face_util.get_face_analyser(), original)

            g.g_desired_face_analysis = ["detection"]
            replacement = face_util.get_face_analyser()
            self.assertIsNot(replacement, original)
            self.assertEqual(replacement.det_size, (640, 640))
            self.assertEqual(replacement.det_thresh, 0.55)
            self.assertEqual(len(built.analyses), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
