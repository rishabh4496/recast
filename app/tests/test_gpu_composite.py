"""CPU tensor parity checks for compositing, light matching, and steadying."""
import os
import sys
import unittest
from unittest import mock

import cv2
import numpy as np
import torch
from skimage.metrics import structural_similarity

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roop import steady as steady_module
from roop.gpu_composite import (
    blend_roi_torch,
    gaussian_blur_torch,
    gpu_composite_available,
    match_edges_torch,
    process_mask_torch,
    remap_torch,
    resize_torch,
    warp_affine_torch,
)
from roop.light import match_light, match_light_torch
from roop.steady import FINE, KEEP, Link, steady
from roop.ProcessMgr import ProcessMgr


def _hwc(tensor):
    if tensor.ndim == 3:
        return tensor.permute(1, 2, 0).cpu().numpy()
    return tensor.cpu().numpy()


def _parity(reference, actual, label):
    reference = np.asarray(reference).astype(np.float32)
    actual = np.asarray(actual).astype(np.float32)
    self_assert = unittest.TestCase()
    self_assert.assertEqual(reference.shape, actual.shape, label)
    if reference.ndim == 3 and reference.shape[-1] > 1:
        ssim = structural_similarity(reference, actual, data_range=255, channel_axis=-1)
    else:
        ssim = structural_similarity(reference.squeeze(), actual.squeeze(), data_range=255)
    mae = float(np.abs(reference - actual).mean() / 255)
    self_assert.assertGreaterEqual(ssim, 0.995, f"{label}: SSIM {ssim:.8f}")
    self_assert.assertLessEqual(mae, 1.5 / 255, f"{label}: MAE {mae:.8f}")
    print(f"PARITY {label}: SSIM={ssim:.8f} MAE={mae:.8f} ({mae * 255:.5f}/255)")
    return ssim, mae


def _reference_light(face, original, matte, amount):
    """The pre-tensor OpenCV implementation, kept as the parity oracle."""
    small, size = (64, 64), face.shape[1::-1]
    cover = cv2.resize(matte, small, interpolation=cv2.INTER_AREA)
    inside = cover > 0.5
    amount *= min(inside.sum() / 100, 1)
    if amount <= 0:
        return face
    new, old = (cv2.log(cv2.resize(picture, small, interpolation=cv2.INTER_AREA).astype(np.float32) + 8)
                for picture in (face, original))
    off_new = new - np.median(new[inside], axis=0)
    off_old = old - np.median(old[inside], axis=0)

    def skin(off):
        light = off.mean(2)
        colour = np.abs(off - light[:, :, None]).max(2)
        around = cv2.GaussianBlur(light * inside, (0, 0), 7, borderType=cv2.BORDER_CONSTANT) \
            / (cv2.GaussianBlur(inside.astype(np.float32), (0, 0), 7, borderType=cv2.BORDER_CONSTANT) + 1e-6)
        return np.exp(-((light - around) / 0.45) ** 2 - (colour / 0.45) ** 2)

    weight = cover * skin(off_new) * skin(off_old)
    known = np.dstack([(old - new) * weight[:, :, None], weight]).astype(np.float32)
    spread = cv2.GaussianBlur(known, (0, 0), 7, borderType=cv2.BORDER_CONSTANT) + known.mean((0, 1)) * 0.05
    gain = np.clip(spread[:, :, :3] / (spread[:, :, 3:] + 1e-6), -0.75, 0.75) * np.float32(amount)
    gain = cv2.resize(cv2.exp(gain), size, interpolation=cv2.INTER_LINEAR)
    lit = cv2.add(face, (8, 8, 8, 0), dtype=cv2.CV_32F)
    cv2.multiply(lit, gain, dst=lit)
    cv2.subtract(lit, (8, 8, 8, 0), dst=lit)
    tint = old - old.mean(2, keepdims=True)
    varies = (tint - cv2.GaussianBlur(tint, (0, 0), 7, borderType=cv2.BORDER_CONSTANT))[inside].std(0).max()
    plain = float(np.clip((0.065 - varies) / (0.065 - 0.04), 0, 1)) * amount
    if plain > 0:
        tone_known = np.dstack([tint * cover[:, :, None], cover]).astype(np.float32)
        tone = cv2.GaussianBlur(tone_known, (0, 0), 7, borderType=cv2.BORDER_CONSTANT) + tone_known.mean((0, 1)) * 0.05
        tone = cv2.resize(cv2.exp(tone[:, :, :3] / (tone[:, :, 3:] + 1e-6)), size, interpolation=cv2.INTER_LINEAR)
        grey = cv2.merge([cv2.cvtColor(cv2.max(lit, 0), cv2.COLOR_BGR2GRAY)] * 3)
        lit = cv2.addWeighted(cv2.multiply(grey, tone), plain, lit, 1 - plain, 0)
    return cv2.convertScaleAbs(cv2.max(lit, 0, dst=lit))


def _reference_steady_composite(original, change, old, where, trust, size):
    if old.shape[0] != size:
        old = cv2.resize(old, (size, size), interpolation=cv2.INTER_LINEAR)
    factor = size / 256
    where = cv2.resize(where, (size, size), interpolation=cv2.INTER_LINEAR) * factor + (factor - 1) / 2
    old = cv2.remap(old, where, None, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    apart = cv2.resize(cv2.absdiff(old, change), (256, 256), interpolation=cv2.INTER_AREA)
    apart = cv2.GaussianBlur(apart.astype(np.float32).mean(2) / FINE, (0, 0), 2)
    stay = KEEP * trust * np.exp(-(apart / 14.0) ** 2)
    stay = cv2.resize(stay.astype(np.float32), (size, size), interpolation=cv2.INTER_LINEAR)
    blended = cv2.blendLinear(old.astype(np.float32), change.astype(np.float32), stay, 1 - stay)
    blended = np.rint(blended).astype(np.int16)
    return cv2.addWeighted(original, 1, blended, 1 / FINE, 0, dtype=cv2.CV_8U)


class GPUCompositeParityTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(4108)

    def test_gpu_available_check_is_safe_and_boolean(self):
        self.assertIsInstance(gpu_composite_available(), bool)
        with mock.patch("torch.cuda.is_available", return_value=False):
            self.assertIs(gpu_composite_available(), False)
        with mock.patch("torch.cuda.is_available", return_value=True):
            self.assertIs(gpu_composite_available(), True)

    def test_affine_and_remap_match_opencv_pixel_centres(self):
        image = self.rng.uniform(0, 255, (73, 91, 3)).astype(np.float32)
        matrix = np.array([[0.91, -0.12, 9.35], [0.12, 0.91, -4.8]], np.float32)
        for padding, cv_border in (("border", cv2.BORDER_REPLICATE), ("zeros", cv2.BORDER_CONSTANT)):
            with self.subTest(padding=padding):
                expected = cv2.warpAffine(image, matrix, (87, 69), flags=cv2.INTER_LINEAR, borderMode=cv_border)
                actual = _hwc(warp_affine_torch(torch.from_numpy(image.transpose(2, 0, 1)), matrix,
                                                (69, 87), padding_mode=padding))
                _parity(expected, actual, f"warp_affine_{padding}")

        map_x, map_y = np.meshgrid(np.arange(70, dtype=np.float32), np.arange(62, dtype=np.float32))
        map_xy = np.dstack((map_x + 1.37, map_y - 0.62))
        expected = cv2.remap(image, map_xy, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        actual = _hwc(remap_torch(torch.from_numpy(image.transpose(2, 0, 1)), map_xy))
        _parity(expected, actual, "remap")

    def test_gaussian_blur_matches_opencv_reflect101(self):
        image = self.rng.uniform(0, 255, (3, 71, 67)).astype(np.float32)
        expected = cv2.GaussianBlur(image.transpose(1, 2, 0), (0, 0), 2.7, borderType=cv2.BORDER_REFLECT_101)
        actual = _hwc(gaussian_blur_torch(torch.from_numpy(image), 0, 2.7))
        _parity(expected, actual, "gaussian_blur")

    def test_match_edges_matches_process_manager(self):
        face = self.rng.integers(20, 220, (128, 128, 3), dtype=np.uint8)
        original = np.clip(face.astype(np.int16) + self.rng.integers(-35, 36, face.shape), 0, 255).astype(np.uint8)
        y, x = np.mgrid[:128, :128]
        matte = np.clip((52 - np.sqrt((x - 64) ** 2 + (y - 64) ** 2)) / 12, 0, 1).astype(np.float32)
        expected = ProcessMgr.match_edges(face, original, matte)
        actual = _hwc(match_edges_torch(torch.from_numpy(face.transpose(2, 0, 1)),
                                        torch.from_numpy(original.transpose(2, 0, 1)),
                                        torch.from_numpy(matte)))
        _parity(expected, actual, "match_edges")

    def test_blend_and_process_mask_semantics(self):
        target = self.rng.integers(0, 256, (3, 67, 81), dtype=np.uint8)
        face = self.rng.integers(0, 256, target.shape, dtype=np.uint8)
        matte = self.rng.random((67, 81), dtype=np.float32)
        expected_blend = np.rint((1 - matte[:, :, None]) * target.transpose(1, 2, 0)
                                 + matte[:, :, None] * face.transpose(1, 2, 0)).clip(0, 255).astype(np.uint8)
        actual_blend = _hwc(blend_roi_torch(torch.from_numpy(target), torch.from_numpy(face), torch.from_numpy(matte)))
        _parity(expected_blend, actual_blend, "blend_roi")

        expected_mask = ((1 - matte[:, :, None]) * target.transpose(1, 2, 0).astype(np.float32)
                         + matte[:, :, None] * face.transpose(1, 2, 0).astype(np.float32)).astype(np.uint8)
        actual_mask = _hwc(process_mask_torch(torch.from_numpy(face), torch.from_numpy(target), torch.from_numpy(matte)))
        _parity(expected_mask, actual_mask, "process_mask")

    def test_tensor_resize_matches_opencv_area_and_linear(self):
        image = self.rng.uniform(0, 255, (3, 128, 112)).astype(np.float32)
        for mode, interpolation in (("area", cv2.INTER_AREA), ("bilinear", cv2.INTER_LINEAR)):
            expected = cv2.resize(image.transpose(1, 2, 0), (64, 57), interpolation=interpolation)
            actual = _hwc(resize_torch(torch.from_numpy(image), (57, 64), mode=mode))
            _parity(expected, actual, f"resize_{mode}")


class LightParityTest(unittest.TestCase):
    def test_light_cpu_and_tensor_paths_match_original_opencv(self):
        rng = np.random.default_rng(963)
        yy, xx = np.mgrid[:256, :256].astype(np.float32)
        matte = np.clip((94 - np.sqrt((xx - 128) ** 2 + (yy - 127) ** 2)) / 18, 0, 1).astype(np.float32)
        base = np.empty((256, 256, 3), np.float32)
        texture = rng.normal(0, 5, (256, 256)).astype(np.float32)
        base[:, :, 0] = 98 + texture + 15 * xx / 256
        base[:, :, 1] = 126 + texture + 20 * yy / 256
        base[:, :, 2] = 166 + texture
        face = np.clip(base, 0, 255).astype(np.uint8)
        original = np.clip(base * np.array([0.78, 0.92, 1.1], np.float32) + 5, 0, 255).astype(np.uint8)
        gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
        gray = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        cases = (
            ("color", original, matte),
            ("gray_film", gray, matte),
            ("black", np.zeros_like(face), matte),
            ("white", np.full_like(face, 255), matte),
            ("empty_matte", face.copy(), np.zeros_like(matte)),
        )
        for name, old, cover in cases:
            with self.subTest(name=name):
                expected = _reference_light(face, old, cover, 0.8)
                with mock.patch("roop.light.gpu_composite_available", return_value=False):
                    cpu_actual = match_light(face, old, cover, 0.8)
                _parity(expected, cpu_actual, f"match_light_cpu_{name}")

                tensor_actual = _hwc(match_light_torch(torch.from_numpy(face.transpose(2, 0, 1)),
                                                       torch.from_numpy(old.transpose(2, 0, 1)),
                                                       torch.from_numpy(cover), 0.8))
                _parity(expected, tensor_actual, f"match_light_torch_{name}")


class SteadyParityTest(unittest.TestCase):
    def test_steady_tensor_blend_matches_original_opencv(self):
        rng = np.random.default_rng(214)
        yy, xx = np.mgrid[:256, :256].astype(np.float32)
        where = np.dstack((xx + 0.27, yy - 0.19))
        trust = rng.random((256, 256), dtype=np.float32)
        for size in (256, 512):
            with self.subTest(size=size):
                original = rng.integers(45, 205, (size, size, 3), dtype=np.uint8)
                change = rng.integers(-70, 71, (size, size, 3), dtype=np.int16)
                old_size = 256 if size == 512 else size
                old = rng.integers(-70, 71, (old_size, old_size, 3), dtype=np.int16)
                expected = _reference_steady_composite(original, change, old, where, trust, size)
                actual, actual_change = steady_module._steady_tensor(original, change, old, where, trust, size, device="cpu")
                _parity(expected, actual, f"steady_tensor_blend_{size}")
                self.assertEqual(actual_change.dtype, np.int16)
                self.assertEqual(actual_change.shape, (size, size, 3))
                self.assertFalse(np.array_equal(actual_change, change))

    def test_steady_finishes_link_and_falls_back_on_cuda_runtime_error(self):
        rng = np.random.default_rng(91)
        original = rng.integers(30, 220, (256, 256, 3), dtype=np.uint8)
        face = np.clip(original.astype(np.int16) + 10, 0, 255).astype(np.uint8)
        prev = Link()
        prev.show(original.copy())
        prev.finish(np.full((256, 256, 3), 80, dtype=np.int16))
        link = Link(prev)
        yy, xx = np.mgrid[:256, :256].astype(np.float32)
        where = np.dstack((xx, yy))
        trust = np.full((256, 256), 0.7, np.float32)
        with mock.patch.object(steady_module, "_follow", return_value=(where, trust)), \
                mock.patch.object(steady_module, "STEADY_GPU_MIN_SIZE", 256), \
                mock.patch.object(steady_module, "gpu_composite_available", return_value=True), \
                mock.patch.object(steady_module, "_steady_tensor", side_effect=RuntimeError("CUDA OOM")):
            out = steady(face.copy(), original, link)
        self.assertEqual(out.shape, original.shape)
        self.assertTrue(link._done.is_set())
        self.assertIsNotNone(link.change)

    def test_steady_cpu_fallback_and_gray_cache(self):
        rng = np.random.default_rng(71)
        original = rng.integers(20, 230, (256, 256, 3), dtype=np.uint8)
        face = np.clip(original.astype(np.int16) + 7, 0, 255).astype(np.uint8)
        previous_change = np.full((256, 256, 3), 96, dtype=np.int16)
        previous = Link()
        previous.small = original.copy()
        previous.change = previous_change
        previous._seen.set()
        previous._done.set()
        yy, xx = np.mgrid[:256, :256].astype(np.float32)
        where = np.dstack((xx, yy))
        trust = np.full((256, 256), 0.8, np.float32)
        expected = _reference_steady_composite(original, np.full_like(face, 112, dtype=np.int16),
                                               previous_change, where, trust, 256)
        link = Link(previous)
        with mock.patch.object(steady_module, "_follow", return_value=(where, trust)), \
                mock.patch.object(steady_module, "gpu_composite_available", return_value=False):
            actual = steady(face.copy(), original, link)
        _parity(expected, actual, "steady_cpu_fallback")
        self.assertIsNone(link.before)

        first, second = Link(), Link()
        second.before = first
        with mock.patch.object(steady_module.cv2, "cvtColor", wraps=cv2.cvtColor) as convert:
            steady(face.copy(), original, first)
            steady(face.copy(), original, second)
        self.assertEqual(convert.call_count, 2, "one grayscale conversion per Link.show")


if __name__ == "__main__":
    unittest.main()
