"""Regression tests for round 5 engine bug fixes (CPU-only, no downloads)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np
import torch
from PIL import Image

import roop.capturer as capturer
import roop.core as core
import roop.expression_keep as expr_keep
import roop.expression_reenact as expr_reenact
import roop.face_3d_recon as r3d
import roop.face_frontalize as ff
import roop.face_util as face_util
import roop.ffmpeg_writer as ffmpeg_writer
import roop.frame_times as frame_times
import roop.globals as g
import roop.ProcessMgr as pm
import roop.util_ffmpeg as util_ffmpeg
import roop.utilities as util
from roop.processors.Enhance_CodeFormer import Enhance_CodeFormer
from roop.processors.Enhance_DMDNet import Enhance_DMDNet, get_component_location
from roop.processors.Enhance_GFPGAN import Enhance_GFPGAN
from roop.processors.Enhance_RestoreFormerPPlus import Enhance_RestoreFormerPPlus
from roop.processors.FaceSwapInsightFace import FaceSwapInsightFace
from roop.processors.Mask_XSeg import Mask_XSeg
from roop.processors.Mask_XSegZero import Mask_XSegZero


class Box(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


def make_face(x1, y1, x2, y2, emb=(1.0, 0.0)):
    return Box(
        bbox=np.array([x1, y1, x2, y2], np.float32),
        kps=np.array([[x1 + 10, y1 + 10], [x2 - 10, y1 + 10], [(x1 + x2) / 2, (y1 + y2) / 2],
                      [x1 + 15, y2 - 15], [x2 - 15, y2 - 15]], np.float32),
        embedding=np.array(emb, np.float32),
        normed_embedding=np.array(emb, np.float32) / max(np.linalg.norm(emb), 1e-6),
        mask_offsets=[0, 0, 0, 0, 20.0, 10.0],
    )


class Round5EngineTests(unittest.TestCase):
    def test_ref3d_is_opencv_convention_and_frontalize_does_not_flip(self):
        ref = r3d._REF3D_68
        # Symmetric jaw with chin at index 8 centered at x=0
        self.assertEqual(float(ref[8, 0]), 0.0)
        self.assertGreater(ref[8, 1], ref[19, 1])  # chin below brow (+Y down)
        self.assertLess(ref[30, 2], ref[0, 2])     # nose tip closer than cheek (+Z away)

        lm_frontal = (ref[:, :2] * 80.0 + 256.0).astype(np.float32)
        rvec, _ = r3d.estimate_pose(lm_frontal, 512)
        yaw, pitch = r3d.decompose_yaw_pitch(rvec)
        self.assertLess(abs(np.degrees(yaw)), 5.0)
        self.assertLess(abs(np.degrees(pitch)), 5.0)

        frontal_2d = ff.get_frontal_landmarks_from_pose(lm_frontal, 512)
        self.assertGreater(frontal_2d[8, 1], frontal_2d[19, 1])
        _, M_f = ff.frontalize_crop(np.zeros((512, 512, 3), np.uint8), lm_frontal)
        self.assertIsNotNone(M_f)
        self.assertGreater(M_f[1, 1], 0.0)

    def test_frontalize_rejects_reflection_and_defrontalize_handles_singular(self):
        lm = np.random.RandomState(0).rand(68, 2).astype(np.float32) * 200 + 100
        flipped = lm.copy()
        flipped[:, 1] = 512 - flipped[:, 1]
        img = np.full((512, 512, 3), 42, np.uint8)
        out, M = ff.frontalize_crop(img, lm, frontal_lm68=flipped)
        self.assertIsNone(M)
        self.assertIs(out, img)
        singular = np.zeros((2, 3), np.float64)
        self.assertIs(ff.defrontalize_crop(img, singular), img)

    def test_warp_source_to_pose_does_not_mirror_flip(self):
        img = np.zeros((256, 256, 3), np.uint8)
        img[:, :128] = 255
        ref = r3d._REF3D_68
        src_lm = (ref[:, :2] * 40.0 + 128.0).astype(np.float32)
        # Rotate +30 deg around Y
        angle = np.radians(30.0)
        R = np.array([[np.cos(angle), 0, np.sin(angle)], [0, 1, 0], [-np.sin(angle), 0, np.cos(angle)]])
        rot = ref @ R.T
        tgt_lm = (rot[:, :2] * 40.0 + 128.0).astype(np.float32)
        out = r3d.warp_source_to_pose(img, src_lm, tgt_lm, img_size=256)
        self.assertGreater(out[:, :64].mean(), out[:, 192:].mean())

    def test_expression_reenact_indices_match_buffalo_106(self):
        self.assertEqual(expr_reenact._LOWER_LIP_MID, 60)
        self.assertEqual(set(expr_reenact._INNER_LIP_UPPER), {66, 62, 70})
        self.assertEqual(set(expr_reenact._INNER_LIP_LOWER), {54, 60, 57})
        # Disgusted must raise upper inner lip points, not lower lip point 53/57
        disg = expr_reenact.EXPRESSION_PRESETS["Disgusted"]
        self.assertLess(disg[66, 1], 0.0)
        self.assertLess(disg[70, 1], 0.0)
        self.assertEqual(disg[53, 1], 0.0)
        self.assertEqual(disg[57, 1], 0.0)

    def test_expression_keep_profile_dx_zero_uses_nose_direction(self):
        # Left-facing profile: nose is to the left of the eye midpoint
        kps = np.array([[250, 200], [260, 200], [251, 230], [248, 260], [258, 260]], np.float32)
        # Verify facing_right is False -> visible eye is index 1 (x=260), not index 0 (x=250)
        orig = np.full((512, 512, 3), 80, np.uint8)
        fake = orig.copy()
        # Simulate bright hallucinated sclera around right-most visible eye (index 1: 260, 200)
        cv2.circle(fake, (260, 200), 12, (230, 230, 230), -1)
        matte = np.ones((512, 512), np.float32)
        out = expr_keep.preserve_blinks(fake, orig, matte, lm_crop=None, kps_crop=kps, profile_dx=0.0)
        self.assertLess(out[200, 260].mean(), fake[200, 260].mean())

    def test_subsample_non_multiple_of_model_output_size(self):
        m = pm.ProcessMgr(None)
        swap = SimpleNamespace(type="swap", model_output_size=256, Run=lambda *a: a[2])
        m.processors = [swap]
        m.input_face_datas = [SimpleNamespace(faces=[make_face(0, 0, 100, 100)])]
        m.options = SimpleNamespace(
            subsample_size=384, num_swap_steps=1, restore_original_mouth=False,
            inner_mouth_blend=0.0, expression_strength=0.0, blend_ratio=0.8, match_light=0.0,
        )
        frame = np.zeros((300, 300, 3), np.uint8)
        out = m.process_face(0, make_face(50, 50, 200, 200), frame)
        self.assertEqual(out.shape, frame.shape)

    def test_choose_bounds_checks_selected_index(self):
        m = pm.ProcessMgr(None)
        m.input_face_datas = [SimpleNamespace(faces=[make_face(0, 0, 10, 10)])]
        m.target_face_datas = []
        f0 = make_face(10, 10, 80, 80)
        for mode in ("first", "all"):
            for idx in (-1, 1, 5):
                m.options = SimpleNamespace(swap_mode=mode, selected_index=idx, face_distance_threshold=0.5)
                self.assertEqual(m._choose([f0]), [])
                pairs, _ = m._choose_tracked([(SimpleNamespace(identity=None, choice=None), f0)],
                                             SimpleNamespace(tracks=[]))
                self.assertEqual(pairs, [])

    def test_choose_tracked_assigns_matched_target_index(self):
        m = pm.ProcessMgr(None)
        m.input_face_datas = [object(), object()]
        m.target_face_datas = [make_face(0, 0, 10, 10, [1.0, 0.0]), make_face(0, 0, 10, 10, [0.0, 1.0])]
        m.options = SimpleNamespace(swap_mode="selected", selected_index=0, face_distance_threshold=0.8)
        e0 = np.array([0.65, 0.76], np.float32)
        e1 = np.array([0.05, 0.998], np.float32)
        tr0 = SimpleNamespace(identity=e0 / np.linalg.norm(e0), choice=None)
        tr1 = SimpleNamespace(identity=e1 / np.linalg.norm(e1), choice=None)
        f0 = make_face(0, 0, 50, 50, tr0.identity)
        f1 = make_face(100, 0, 150, 50, tr1.identity)
        pairs, _ = m._choose_tracked([(tr0, f0), (tr1, f1)], SimpleNamespace(tracks=[tr0, tr1]))
        self.assertEqual(sorted((idx, 0 if f is f0 else 1) for idx, f in pairs), [(0, 0), (1, 1)])
        self.assertEqual(tr0.choice, 0)
        self.assertEqual(tr1.choice, 1)

    def test_unicode_image_write_and_detect_dimensions(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "source_日本語.png"
            dst = Path(td) / "output_日本語.png"
            img = np.full((48, 80, 3), 120, np.uint8)
            ok, buf = cv2.imencode(".png", img)
            self.assertTrue(ok)
            buf.tofile(str(src))
            self.assertEqual(util.detect_dimensions(str(src)), (80, 48))

            m = pm.ProcessMgr(None)
            m.input_face_datas = []
            g.processing = True
            m.process_frames([str(src)], [str(dst)], [(0, str(src))], lambda: None, {})
            self.assertTrue(dst.exists())
            self.assertEqual(m.num_failed_frames, 0)

    def test_still_images_do_not_leak_state_across_files(self):
        m = pm.ProcessMgr(None)
        m.input_face_datas = [SimpleNamespace(faces=[make_face(0, 0, 10, 10)])]
        m.target_face_datas = []
        m._unused_models = lambda: set()
        m.options = SimpleNamespace(swap_mode="all", selected_index=0, face_distance_threshold=0.5,
                                    max_num_reuse_frame=15, steady_video=False, subsample_size=128)
        m.process_face = lambda idx, f, frame: np.full_like(frame, 200)
        g.no_face_action = pm.eNoFaceAction.USE_LAST_SWAPPED
        g.processing = True
        with tempfile.TemporaryDirectory() as td:
            p1, p2 = Path(td) / "a.png", Path(td) / "b.png"
            o1, o2 = Path(td) / "oa.png", Path(td) / "ob.png"
            for p, val in ((p1, 0), (p2, 10)):
                ok, buf = cv2.imencode(".png", np.full((50, 50, 3), val, np.uint8))
                buf.tofile(str(p))
            with mock.patch.object(pm, "get_all_faces_auto", side_effect=[[make_face(5, 5, 45, 45)], []]), \
                 mock.patch.object(pm, "_detect_face_in_roi") as roi:
                m.process_frames([str(p1), str(p2)], [str(o1), str(o2)], [(0, str(p1)), (1, str(p2))], lambda: None, {})
            roi.assert_not_called()
            out2 = cv2.imdecode(np.fromfile(str(o2), dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(int(out2.mean()), 10)

    def test_capturer_webp_cache_copy_mtime_and_release(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "anim.webp"
            Image.new("RGB", (16, 16), (255, 0, 0)).save(
                p, format="WEBP", save_all=True, append_images=[Image.new("RGB", (16, 16), (0, 255, 0))], duration=100)
            a = capturer.get_video_frame(str(p), 1)
            orig_px = tuple(int(x) for x in a[0, 0])
            a[0, 0] = (1, 2, 3)
            b = capturer.get_video_frame(str(p), 1)
            self.assertEqual(tuple(int(x) for x in b[0, 0]), orig_px)
            # Overwrite with a different colour and bump mtime
            Image.new("RGB", (16, 16), (0, 0, 255)).save(
                p, format="WEBP", save_all=True, append_images=[Image.new("RGB", (16, 16), (0, 0, 255))], duration=100)
            st = os.stat(p)
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
            c = capturer.get_video_frame(str(p), 1)
            self.assertGreater(int(c[0, 0, 0]), 200)  # blue channel in BGR
            capturer.release_video()
            self.assertIsNone(capturer._awebp_frames)

    def test_create_gif_returns_bool_and_rejects_zero_dims(self):
        with mock.patch.object(util, "detect_dimensions", return_value=(0, 0)), \
             mock.patch.object(util_ffmpeg, "run_ffmpeg") as rf:
            self.assertFalse(util_ffmpeg.create_gif_from_video("in.mp4", "out.gif", target_fps=10.0))
            rf.assert_not_called()
        with mock.patch.object(util, "detect_dimensions", return_value=(160, 120)), \
             mock.patch.object(util_ffmpeg, "run_ffmpeg", return_value=False):
            self.assertFalse(util_ffmpeg.create_gif_from_video("in.mp4", "out.gif", target_fps=10.0))

    def test_apply_mouth_area_odd_kernel_symmetric(self):
        m = pm.ProcessMgr(None)
        frame = np.zeros((100, 100, 3), np.uint8)
        cutout = np.full((30, 30, 3), 255, np.uint8)
        poly = np.array([[15, 15], [15, 15], [15, 15]], np.int32)
        out = m.apply_mouth_area(frame.copy(), cutout, (35, 35, 65, 65), poly, mouth_blend=5.0)
        ys, xs = np.where(out[:, :, 0] > 0)
        self.assertAlmostEqual(xs.mean(), 50.0, delta=0.05)
        self.assertAlmostEqual(ys.mean(), 50.0, delta=0.05)

    def test_inner_mouth_mask_roi_rejects_nan(self):
        m = pm.ProcessMgr(None)
        lm = np.zeros((106, 2), np.float32)
        lm[54] = [np.nan, np.nan]
        mask, _ = m.create_inner_mouth_mask_roi(lm, (100, 100, 3), 20.0)
        self.assertIsNone(mask)

    def test_process_mask_torch_handles_2d_mask(self):
        m = pm.ProcessMgr(None)
        m.options = SimpleNamespace(masking_text="hair")
        proc = SimpleNamespace(Run=lambda f, kw: np.full((64, 64), 0.5, np.float32))
        tgt = torch.zeros((3, 256, 256), dtype=torch.uint8)
        src = torch.full((3, 256, 256), 200, dtype=torch.uint8)
        out = m.process_mask(proc, src, tgt, paint=None)
        self.assertEqual(tuple(out.shape), (3, 256, 256))

    def test_estimate_norm_supports_non_112_128_sizes(self):
        lmk = np.array([[38, 52], [74, 52], [56, 72], [42, 92], [71, 92]], np.float32)
        M = face_util.estimate_norm(lmk, 300)
        self.assertEqual(M.shape, (2, 3))
        self.assertTrue(np.all(np.isfinite(M)))

    def test_has_image_extension_requires_dot(self):
        self.assertTrue(util.has_image_extension("a.png"))
        self.assertTrue(util.has_image_extension("b.WEBP"))
        self.assertFalse(util.has_image_extension("foo_png"))
        self.assertFalse(util.has_image_extension("bar.myjpg"))

    def test_ffmpeg_writer_clamps_1px_to_2px(self):
        with mock.patch("roop.ffmpeg_writer.sp.Popen") as popen:
            ffmpeg_writer.FFMPEG_VideoWriter("x.mp4", (1, 100), 25, codec="libx264", crf=23)
            cmd = popen.call_args[0][0]
            vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale=2:100", vf)

    def test_faceswap_partial_init_and_zero_embedding(self):
        fs = FaceSwapInsightFace()
        with mock.patch("roop.processors.FaceSwapInsightFace.fetch", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                fs.Initialize({"devicename": "cpu", "model": "inswapper"})
        with mock.patch("roop.processors.FaceSwapInsightFace.fetch", side_effect=RuntimeError("reached_fetch")):
            with self.assertRaisesRegex(RuntimeError, "reached_fetch"):
                fs.Initialize({"devicename": "cpu", "model": "hyperswap"})
        fs.name = "inswapper"
        fs.emap = np.eye(512, dtype=np.float32)
        lat = fs._latent(SimpleNamespace(normed_embedding=np.zeros(512, np.float32)))
        self.assertFalse(np.isnan(lat).any())

    def test_enhancer_release_after_partial_init_and_scale_factor(self):
        for cls in (Enhance_CodeFormer, Enhance_GFPGAN, Enhance_RestoreFormerPPlus, Mask_XSeg):
            inst = cls()
            inst.Release()  # must not raise AttributeError
        gf = Enhance_GFPGAN()
        gf.devicename = "cpu"
        gf.name = "custom_in"
        gf.output_name = "custom_out"
        bound = []
        class FakeIO:
            def bind_cpu_input(self, name, val): bound.append(("in", name))
            def bind_output(self, name, dev): bound.append(("out", name, dev))
            def copy_outputs_to_cpu(self): return [np.zeros((1, 3, 512, 512), np.float32)]
        gf.model_gfpgan = SimpleNamespace(io_binding=lambda: FakeIO(), run_with_iobinding=lambda io: None)
        _, scale = gf.Run(None, None, np.zeros((1024, 1024, 3), np.uint8))
        self.assertEqual(bound, [("in", "custom_in"), ("out", "custom_out", "cpu")])
        self.assertAlmostEqual(scale, 0.5)

    def test_dmdnet_clamps_edge_and_flat_boxes(self):
        lm_edge = np.zeros((68, 2), np.float32)
        lm_edge[17:22] = [10, 120]
        lm_edge[36:42] = [10, 140]
        lm_edge[22:27] = [80, 120]
        lm_edge[42:48] = [80, 140]
        lm_edge[29:36] = [40, 220]
        lm_edge[31] = [20, 240]
        lm_edge[35] = [60, 240]
        lm_edge[33] = [40, 250]
        lm_edge[48:68] = [10, 400]
        locs = get_component_location(lm_edge).int().numpy()
        self.assertTrue(np.all(locs >= 0))
        self.assertTrue(np.all(locs <= 511))
        self.assertTrue(np.all(locs[:, 2] - locs[:, 0] >= 8))
        self.assertTrue(np.all(locs[:, 3] - locs[:, 1] >= 8))

        locs_flat = get_component_location(np.full((68, 2), 256.0, np.float32)).int().numpy()
        self.assertTrue(np.all(locs_flat[:, 2] - locs_flat[:, 0] >= 8))
        self.assertTrue(np.all(locs_flat[:, 3] - locs_flat[:, 1] >= 8))

    def test_xseg_grayscale_and_xseg_zero_layout_mismatch(self):
        xs = Mask_XSeg()
        xs.devicename = "cpu"
        xs.model_inputs = [SimpleNamespace(name="x")]
        xs.model_outputs = [SimpleNamespace(name="y")]
        seen = []
        class FakeIO:
            def bind_cpu_input(self, name, val): seen.append(val.shape)
            def bind_output(self, name, dev): pass
            def copy_outputs_to_cpu(self): return [np.zeros((1, 256, 256, 1), np.float32)]
        xs.model_xseg = SimpleNamespace(io_binding=lambda: FakeIO(), run_with_iobinding=lambda io: None)
        xs.Run(np.zeros((64, 64), np.uint8), "")
        self.assertEqual(seen, [(1, 256, 256, 3)])

        xs.Run(np.zeros((64, 64, 1), np.uint8), "")
        self.assertEqual(seen, [(1, 256, 256, 3), (1, 256, 256, 3)])

        xz = Mask_XSegZero()
        xseg_zero_seen = []
        class FakeZeroSession:
            def get_inputs(self): return [SimpleNamespace(name="x")]
            def run(self, _, feed):
                xseg_zero_seen.append(feed["x"].shape)
                return [np.zeros((feed["x"].shape[0], 256, 256, 1), np.float32)]
        xz.sessions = [FakeZeroSession(), FakeZeroSession()]
        self.assertEqual(xz._run_numpy(np.zeros((256, 256, 3), np.uint8)).shape, (256, 256, 1))
        xseg_zero_seen.clear()
        self.assertEqual(xz._run_numpy(np.zeros((256, 256, 1), np.uint8)).shape, (256, 256, 1))
        self.assertEqual(xseg_zero_seen, [(1, 256, 256, 3), (1, 256, 256, 3)])
        xseg_zero_seen.clear()
        self.assertEqual(xz._run_numpy(np.zeros((2, 256, 256), np.uint8)).shape, (2, 256, 256, 1))
        self.assertEqual(xseg_zero_seen, [(2, 256, 256, 3), (2, 256, 256, 3)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
