"""Regression coverage for the Phase B core engine and TensorRT fixes."""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import roop.ProcessMgr as pm
import roop.capturer as capturer
import roop.core as core
import roop.faster as faster
import roop.face_util as face_util
import roop.fast_models as fast_models
import roop.globals as g
import roop.processors.FaceSwapInsightFace as swap_module
import roop.processors.Mask_Clip2Seg as clip_module
import roop.trt as trt
import roop.utilities as utilities


class Clip2SegFixes(unittest.TestCase):
    def test_model_input_uses_the_selected_device(self):
        import torch

        class DeviceCheckingModel:
            def __init__(self):
                self.device = None
                self.input_device = None

            def to(self, device):
                self.device = device
                return self

            def __call__(self, pictures, prompts):
                self.input_device = pictures.device
                if pictures.device != self.device:
                    raise RuntimeError(f"input on {pictures.device}, model on {self.device}")
                return [torch.zeros((len(prompts), 1, 256, 256), dtype=torch.float32)]

        processor = clip_module.Mask_Clip2Seg()
        processor.plugin_options = {"devicename": "meta"}
        processor.model_clip = DeviceCheckingModel().to(torch.device("meta"))

        result = processor.Run(np.zeros((32, 32, 3), np.uint8), "face")

        self.assertEqual(processor.model_clip.input_device, torch.device("meta"))
        self.assertEqual(result.shape, (32, 32))

    def test_clip2seg_processor_is_reused_across_preview_initialization(self):
        manager = pm.ProcessMgr(None)
        processor = clip_module.Mask_Clip2Seg()
        processor.plugin_options = {"devicename": "cpu"}
        processor.model_clip = SimpleNamespace(to=mock.Mock())
        manager.processors = [processor]
        options = SimpleNamespace(processors={"mask_clip2seg": {}}, use_3d_recon=False,
                                  use_source_bank=False)

        with mock.patch.object(pm, "get_device", return_value="cpu"), \
                mock.patch.object(pm, "str_to_class", return_value=None) as load:
            manager.initialize([], [], options)

        self.assertEqual(manager.processors, [processor])
        self.assertIsNotNone(processor.model_clip)
        load.assert_not_called()

    def test_empty_prompt_returns_a_single_channel_neutral_mask(self):
        frame = np.full((13, 19, 3), 20, np.uint8)
        swapped = np.full((13, 19, 3), 200, np.uint8)
        processor = clip_module.Mask_Clip2Seg()
        for prompt in ("", "   ", " , , "):
            mask = processor.Run(frame, prompt)
            self.assertEqual(mask.shape, frame.shape[:2])
            self.assertTrue(np.all(mask == 0))
            manager = pm.ProcessMgr(None)
            manager.options = SimpleNamespace(masking_text=prompt)
            blended = manager.process_mask(processor, frame, swapped)
            np.testing.assert_array_equal(blended, swapped)


class TensorRTProfiles(unittest.TestCase):
    def test_inswapper_profile_covers_sixteen_pixel_boost_tiles(self):
        profile = faster._input_shapes("inswapper_128.onnx")
        self.assertEqual(profile["target"]["min"], (1, 3, 128, 128))
        self.assertEqual(profile["target"]["opt"], (4, 3, 128, 128))
        self.assertEqual(profile["target"]["max"], (16, 3, 128, 128))
        self.assertEqual(profile["source"]["max"], (16, 512))

    def test_all_dynamic_models_have_profiles_for_the_shapes_the_processors_use(self):
        cases = {
            "GPEN-BFR-512.v4-test.onnx": {"face": (1, 512, 512, 3)},
            "hyperswap_1a_256.onnx": {"target": (1, 3, 256, 256), "source": (1, 512)},
            "alphaface_256.onnx": {"target": (1, 3, 256, 256), "source": (1, 512)},
            "GFPGANv1.4.onnx": {"input": (1, 3, 512, 512)},
            "restoreformer_plus_plus.onnx": {"input": (1, 3, 512, 512)},
        }
        self.assertEqual(faster._input_shapes("CodeFormerv0.1.onnx"), {})
        self.assertEqual(faster._input_shapes("GPEN-BFR-512.onnx"), {})
        for model, shapes in cases.items():
            with self.subTest(model=model):
                profiles = faster._input_shapes(model)
                for name, shape in shapes.items():
                    self.assertIn(name, profiles)
                    self.assertEqual(profiles[name]["opt"], shape)

    def test_inswapper_uses_fp32_in_tensor_rtx(self):
        original = g.tensorrt_wanted
        try:
            g.tensorrt_wanted = True
            with mock.patch.object(faster.os.path, "isfile", return_value=True), \
                    mock.patch("roop.trt.TensorRTSession") as session:
                session.return_value = object()
                faster.session("inswapper_128.onnx", ["CUDAExecutionProvider"], mock.Mock(), "fake")
            self.assertEqual(session.call_args.kwargs["precision"], "FP32")
        finally:
            g.tensorrt_wanted = original

    def test_profiles_do_not_override_fixed_model_dimensions(self):
        import onnx
        from onnx import TensorProto, helper

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "fixed.onnx")
            input_info = helper.make_tensor_value_info("target", TensorProto.FLOAT, [1, 3, 256, 256])
            onnx.save(helper.make_model(helper.make_graph([], "fixed", [input_info], [])), path)
            session = object.__new__(trt.TensorRTSession)
            session.model_path = path
            session._model_for_build = path
            session.input_shapes = {"target": faster._profile((1, 3, 256, 256),
                                                                 (4, 3, 256, 256),
                                                                 (16, 3, 256, 256))}
            profile = session._resolve_input_shapes()["target"]
        self.assertEqual(profile, {"min": (1, 3, 256, 256),
                                   "opt": (1, 3, 256, 256),
                                   "max": (1, 3, 256, 256)})


class TensorRTPreviewSafety(unittest.TestCase):
    def test_live_preview_waits_for_batch_tensorrt_turn(self):
        old_manager = core._preview_process_mgr
        old_providers = g.execution_providers
        entered = threading.Event()
        started = threading.Event()

        class Preview:
            def initialize(self, *args):
                pass

            def process_frame(self, frame, **kwargs):
                entered.set()
                return frame

        core._preview_process_mgr = Preview()
        g.execution_providers = ["TensorrtExecutionProvider"]
        self.assertTrue(pm._gpu_lock.acquire(timeout=1))
        worker = threading.Thread(target=lambda: (started.set(), core.live_swap(np.zeros((2, 2, 3), np.uint8), None)))
        try:
            worker.start()
            self.assertTrue(started.wait(1))
            self.assertFalse(entered.wait(0.1))
        finally:
            pm._gpu_lock.release()
            worker.join(2)
            core._preview_process_mgr = old_manager
            g.execution_providers = old_providers
        self.assertFalse(worker.is_alive())
        self.assertTrue(entered.is_set())


class CpuOnlyFixes(unittest.TestCase):
    def test_force_cpu_overrides_selected_providers_and_device(self):
        old_cfg, old_providers = g.CFG, g.execution_providers
        try:
            g.CFG = SimpleNamespace(force_cpu=True)
            g.execution_providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
            self.assertEqual(utilities.get_device(), "cpu")
        finally:
            g.CFG, g.execution_providers = old_cfg, old_providers

    def test_inference_session_receives_only_cpu_provider_when_forced(self):
        old_cfg = g.CFG
        try:
            g.CFG = SimpleNamespace(force_cpu=True)
            with mock.patch.object(faster, "session", return_value="session") as create:
                self.assertEqual(utilities.create_inference_session("model.onnx", None,
                                                                    ["CUDAExecutionProvider"]), "session")
            self.assertEqual(create.call_args.args[1], ["CPUExecutionProvider"])
        finally:
            g.CFG = old_cfg

    def test_forced_cpu_uses_the_original_model_graph(self):
        old_cfg = g.CFG
        try:
            g.CFG = SimpleNamespace(force_cpu=True)
            with mock.patch.object(fast_models, "_fast_file") as rewrite, \
                    mock.patch.object(fast_models, "create_inference_session", return_value="session") as create:
                self.assertEqual(fast_models.open_model("inswapper_128.onnx",
                                                        providers=["CUDAExecutionProvider"]), "session")
            rewrite.assert_not_called()
            self.assertEqual(create.call_args.args[2], ["CPUExecutionProvider"])
        finally:
            g.CFG = old_cfg

    def test_cached_face_analysis_is_rebuilt_with_cpu_when_forced(self):
        names = ("CFG", "g_current_face_analysis", "g_desired_face_analysis", "tensorrt_wanted",
                 "default_det_size", "det_score_threshold")
        old_globals = {name: getattr(g, name) for name in names}
        old_analyser, old_force, old_threshold = (face_util.FACE_ANALYSER,
                                                   face_util._current_force_cpu,
                                                   face_util._current_det_thresh)
        previous = SimpleNamespace(det_thresh=0.5, det_model=SimpleNamespace(det_thresh=0.5))
        face_util.FACE_ANALYSER = previous
        face_util._current_force_cpu = False
        g.CFG = SimpleNamespace(force_cpu=True)
        g.g_current_face_analysis = g.g_desired_face_analysis = ["detection"]
        g.tensorrt_wanted = True

        class Model:
            def __init__(self):
                self.session = object()
                self.det_thresh = 0.5

        class Analysis:
            def __init__(self, name, root, providers, allowed_modules):
                self.providers = providers
                self.models = {"detection": Model()}
                self.det_model = self.models["detection"]

            def prepare(self, ctx_id, det_size, det_thresh):
                self.det_thresh = det_thresh
                self.det_model.det_thresh = det_thresh

        try:
            with mock.patch.object(face_util.insightface.app, "FaceAnalysis", Analysis), \
                    mock.patch.object(face_util.os.path, "isfile", return_value=False):
                analyser = face_util.get_face_analyser()
            self.assertIsNot(analyser, previous)
            self.assertEqual(analyser.providers, ["CPUExecutionProvider"])
        finally:
            face_util.FACE_ANALYSER, face_util._current_force_cpu, face_util._current_det_thresh = (
                old_analyser, old_force, old_threshold)
            for name, value in old_globals.items():
                setattr(g, name, value)


class CaptureRetry(unittest.TestCase):
    def test_failed_capture_is_not_cached_and_same_path_is_retried(self):
        old_path, old_capture, old_total = (capturer.current_video_path,
                                             capturer.current_capture,
                                             capturer.current_frame_total)

        class ClosedCapture:
            def isOpened(self):
                return False

            def get(self, _property):
                return 0

            def set(self, *_args):
                pass

            def read(self):
                return False, None

            def release(self):
                pass

        try:
            capturer.current_video_path = None
            capturer.current_capture = None
            with mock.patch.object(capturer, "Video", side_effect=lambda path: ClosedCapture()) as open_video:
                self.assertIsNone(capturer.get_video_frame("missing.mp4"))
                self.assertIsNone(capturer.get_video_frame("missing.mp4"))
            self.assertEqual(open_video.call_count, 2)
            self.assertIsNone(capturer.current_video_path)
        finally:
            capturer.current_video_path, capturer.current_capture, capturer.current_frame_total = (
                old_path, old_capture, old_total)


class BatchImageErrors(unittest.TestCase):
    def setUp(self):
        self.was_processing = g.processing
        g.processing = True
        self.manager = pm.ProcessMgr(None)
        self.manager.process_frame = lambda frame, paints=(): frame

    def tearDown(self):
        g.processing = self.was_processing

    def test_failed_decode_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            source = str(Path(folder, "source.png"))
            Path(source).write_bytes(b"image")
            with mock.patch.object(pm.cv2, "imdecode", return_value=None):
                self.manager.process_frames([source], ["out.png"], [source], None, {})
        self.assertEqual(self.manager.num_failed_frames, 1)

    def test_decode_exception_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            source = str(Path(folder, "source.png"))
            Path(source).write_bytes(b"image")
            with mock.patch.object(pm.cv2, "imdecode", side_effect=ValueError("invalid image")):
                self.manager.process_frames([source], ["out.png"], [source], None, {})
        self.assertEqual(self.manager.num_failed_frames, 1)

    def test_failed_write_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            source = str(Path(folder, "source.png"))
            Path(source).write_bytes(b"image")
            with mock.patch.object(pm.cv2, "imdecode", return_value=np.zeros((2, 2, 3), np.uint8)), \
                    mock.patch.object(pm.cv2, "imwrite", return_value=False):
                self.manager.process_frames([source], ["out.png"], [source], None, {})
        self.assertEqual(self.manager.num_failed_frames, 1)

    def test_write_exception_is_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            source = str(Path(folder, "source.png"))
            Path(source).write_bytes(b"image")
            with mock.patch.object(pm.cv2, "imdecode", return_value=np.zeros((2, 2, 3), np.uint8)), \
                    mock.patch.object(pm.cv2, "imwrite", side_effect=OSError("disk full")):
                self.manager.process_frames([source], ["out.png"], [source], None, {})
        self.assertEqual(self.manager.num_failed_frames, 1)

    def test_duplicate_source_paths_write_to_distinct_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            source = str(Path(folder, "source.png"))
            Path(source).write_bytes(b"image")
            with mock.patch.object(pm.cv2, "imdecode", return_value=np.zeros((2, 2, 3), np.uint8)), \
                    mock.patch.object(pm.cv2, "imwrite", return_value=True) as write:
                self.manager.process_frames([source, source], ["first.png", "second.png"],
                                            [source, source], None, {})
        self.assertEqual([call.args[0] for call in write.call_args_list], ["first.png", "second.png"])


class DetectorErrors(unittest.TestCase):
    def test_detector_runtime_failure_is_not_reported_as_no_face(self):
        manager = pm.ProcessMgr(None)
        with mock.patch.object(pm, "get_all_faces_auto", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Face detection failed"):
                manager.find_faces(np.zeros((2, 2, 3), np.uint8))

    def test_genuine_no_face_remains_an_empty_result(self):
        manager = pm.ProcessMgr(None)
        with mock.patch.object(pm, "get_all_faces_auto", return_value=[]):
            self.assertEqual(manager.find_faces(np.zeros((2, 2, 3), np.uint8)), [])

    def test_detector_error_is_logged_by_face_util_and_remains_distinct(self):
        frame = np.zeros((2, 2, 3), np.uint8)
        with mock.patch.object(face_util, "_retry_with_border", side_effect=ValueError("detector broke")), \
                mock.patch("builtins.print") as log:
            self.assertIsNone(face_util.get_all_faces(frame))
        self.assertIn("Face detection failed", log.call_args.args[0])


class PosedAlphaFaceEmbedding(unittest.TestCase):
    def test_posed_embedding_updates_the_raw_alpha_face_embedding(self):
        from insightface.app.common import Face

        source = Face(embedding=np.array([1.0, 0.0], dtype=np.float32))
        posed = Face(embedding=np.array([0.0, 3.0], dtype=np.float32))
        result = pm._with_posed_embedding(source, posed)
        processor = swap_module.FaceSwapInsightFace()
        processor.name = "alphaface"
        np.testing.assert_array_equal(processor._latent(result), [[0.0, 3.0]])
        np.testing.assert_allclose(result.normed_embedding, [0.0, 1.0])
        np.testing.assert_array_equal(source.embedding, [1.0, 0.0])


class CachedProgressProcess(unittest.TestCase):
    def test_progress_reuses_the_module_process_object(self):
        manager = pm.ProcessMgr(None)
        progress = SimpleNamespace(n=0, set_postfix=mock.Mock(), update=mock.Mock())
        process = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=1024 ** 3))
        with mock.patch.object(pm, "_PROCESS", process), \
                mock.patch.object(pm.psutil, "Process") as create:
            manager.update_progress(progress)
            manager.update_progress(progress)
        create.assert_not_called()
        self.assertEqual(progress.update.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
