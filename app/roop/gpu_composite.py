"""Small, reusable PyTorch compositing operations.

All image tensors use NCHW order. Single images may also be supplied as CHW
to the higher-level blend helpers. Floating-point inputs are left in their
input range (usually 0..255 for face images); integer outputs are rounded and
saturated in the same way as OpenCV's uint8 compositing operations.
"""
from functools import lru_cache

import cv2
import numpy as np
import torch
import torch.nn.functional as F


def gpu_composite_available():
    """Whether CUDA tensor compositing can run on this machine."""
    return bool(torch.cuda.is_available())


def _as_nchw(x):
    if x.ndim == 3:
        return x.unsqueeze(0), True
    if x.ndim == 4:
        return x, False
    raise ValueError("image tensors must have CHW or NCHW shape")


def _restore_shape(x, was_chw):
    return x[0] if was_chw else x


@lru_cache(maxsize=64)
def _area_weights(in_size, out_size):
    """Pixel-overlap weights used by OpenCV INTER_AREA resizing."""
    scale = in_size / out_size
    weights = np.zeros((out_size, in_size), np.float32)
    for out_index in range(out_size):
        start, end = out_index * scale, (out_index + 1) * scale
        first, last = int(np.floor(start)), min(in_size, int(np.ceil(end)))
        for in_index in range(first, last):
            overlap = min(end, in_index + 1) - max(start, in_index)
            if overlap > 0:
                weights[out_index, in_index] = overlap / scale
    return torch.from_numpy(weights)


def _round_to_dtype(x, dtype):
    if dtype == torch.uint8:
        return x.round().clamp(0, 255).to(dtype)
    if dtype in (torch.int8, torch.int16, torch.int32, torch.int64):
        limits = torch.iinfo(dtype)
        return x.round().clamp(limits.min, limits.max).to(dtype)
    return x.to(dtype)


def resize_torch(img_nchw, out_hw, mode="bilinear"):
    """Resize CHW/NCHW data with OpenCV-compatible pixel-centre alignment."""
    img, was_chw = _as_nchw(img_nchw)
    dtype = img.dtype
    values = img if dtype.is_floating_point else img.to(torch.float32)
    height, width = (int(out_hw[0]), int(out_hw[1]))
    if (height, width) == values.shape[-2:]:
        return _restore_shape(img, was_chw)
    if mode == "area":
        wy = _area_weights(values.shape[-2], height).to(device=values.device, dtype=values.dtype)
        wx = _area_weights(values.shape[-1], width).to(device=values.device, dtype=values.dtype)
        result = torch.matmul(torch.matmul(wy, values), wx.transpose(0, 1))
    elif mode in ("bilinear", "bicubic"):
        result = F.interpolate(values, size=(height, width), mode=mode, align_corners=False)
    elif mode == "nearest":
        result = F.interpolate(values, size=(height, width), mode=mode)
    else:
        raise ValueError("mode must be area, bilinear, bicubic, or nearest")
    return _restore_shape(_round_to_dtype(result, dtype), was_chw)


def _grid_for_maps(map_xy, height, width):
    """Convert absolute source pixel coordinates to grid_sample coordinates."""
    x = (2.0 * map_xy[..., 0] + 1.0) / width - 1.0
    y = (2.0 * map_xy[..., 1] + 1.0) / height - 1.0
    return torch.stack((x, y), dim=-1)


def remap_torch(img_nchw, map_xy, mode="bilinear", padding_mode="border"):
    """Sample each output pixel at its absolute source (x, y) coordinate."""
    img, was_chw = _as_nchw(img_nchw)
    dtype = img.dtype
    values = img if dtype.is_floating_point else img.to(torch.float32)
    maps = torch.as_tensor(map_xy, dtype=torch.float32, device=values.device)
    if maps.ndim == 3:
        maps = maps.unsqueeze(0)
    if maps.ndim != 4 or maps.shape[-1] != 2:
        raise ValueError("map_xy must have HxWx2 or NxHxWx2 shape")
    if maps.shape[0] == 1 and values.shape[0] != 1:
        maps = maps.expand(values.shape[0], -1, -1, -1)
    grid = _grid_for_maps(maps, values.shape[-2], values.shape[-1])
    result = F.grid_sample(values, grid, mode=mode, padding_mode=padding_mode, align_corners=False)
    return _restore_shape(_round_to_dtype(result, dtype), was_chw)


def warp_affine_torch(img_nchw, M_2x3, out_hw, mode="bilinear", padding_mode="border"):
    """Warp with an OpenCV source-to-destination 2x3 matrix.

    OpenCV's default warpAffine interprets ``M_2x3`` as source-to-destination
    and samples the inverse map at destination pixel centres. ``grid_sample``
    uses the same centre convention with ``align_corners=False``.
    """
    img, was_chw = _as_nchw(img_nchw)
    dtype = img.dtype
    values = img if dtype.is_floating_point else img.to(torch.float32)
    matrix = torch.as_tensor(M_2x3, dtype=torch.float64, device=values.device)
    if matrix.shape != (2, 3):
        raise ValueError("M_2x3 must have shape 2x3")
    inverse = torch.linalg.inv(torch.cat((matrix, matrix.new_tensor([[0.0, 0.0, 1.0]])), dim=0))[:2].to(torch.float32)
    out_h, out_w = int(out_hw[0]), int(out_hw[1])
    y, x = torch.meshgrid(
        torch.arange(out_h, dtype=torch.float32, device=values.device),
        torch.arange(out_w, dtype=torch.float32, device=values.device),
        indexing="ij",
    )
    source_x = inverse[0, 0] * x + inverse[0, 1] * y + inverse[0, 2]
    source_y = inverse[1, 0] * x + inverse[1, 1] * y + inverse[1, 2]
    grid = _grid_for_maps(torch.stack((source_x, source_y), dim=-1), values.shape[-2], values.shape[-1])
    result = F.grid_sample(values, grid.unsqueeze(0).expand(values.shape[0], -1, -1, -1),
                           mode=mode, padding_mode=padding_mode, align_corners=False)
    return _restore_shape(_round_to_dtype(result, dtype), was_chw)


@lru_cache(maxsize=64)
def _gaussian_kernel(ksize, sigma):
    kernel = cv2.getGaussianKernel(int(ksize), float(sigma), cv2.CV_32F).reshape(-1)
    return torch.from_numpy(kernel.copy())


@lru_cache(maxsize=64)
def _gaussian_kernel_on_device(ksize, sigma, device, dtype):
    return _gaussian_kernel(ksize, sigma).to(device=device, dtype=dtype)


def _kernel_size(ksize, sigma, dtype=torch.float32):
    if isinstance(ksize, (tuple, list)):
        if len(ksize) != 2 or int(ksize[0]) != int(ksize[1]):
            raise ValueError("only square Gaussian kernels are supported")
        size = int(ksize[0])
    else:
        size = int(ksize)
    if size == 0:
        # OpenCV GaussianBlur uses 3*sigma per side for 8-bit and 4*sigma for float32.
        factor = 3 if dtype == torch.uint8 else 4
        size = int(round(float(sigma) * factor * 2 + 1)) | 1
    if size <= 0 or size % 2 == 0:
        raise ValueError("Gaussian kernel size must be a positive odd number")
    return size


def _reflect101_pad(x, pad):
    """Pad like OpenCV BORDER_REFLECT_101, including pads wider than input."""
    if pad == 0:
        return x

    def indices(length):
        if length <= 1:
            return torch.zeros(length + 2 * pad, dtype=torch.long, device=x.device)
        raw = torch.arange(-pad, length + pad, device=x.device)
        period = 2 * (length - 1)
        folded = torch.remainder(raw, period)
        return torch.where(folded < length, folded, period - folded).long()

    return x.index_select(-2, indices(x.shape[-2])).index_select(-1, indices(x.shape[-1]))


def _gaussian_blur(x_nchw, ksize, sigma, border="reflect"):
    x, was_chw = _as_nchw(x_nchw)
    dtype = x.dtype
    values = x if dtype.is_floating_point else x.to(torch.float32)
    size = _kernel_size(ksize, sigma, dtype=dtype)
    kernel = _gaussian_kernel_on_device(size, float(sigma), values.device, values.dtype)
    channels = values.shape[1]
    pad = size // 2
    if border == "reflect":
        padded = _reflect101_pad(values, pad)
    elif border == "constant":
        padded = F.pad(values, (pad, pad, pad, pad), mode="constant", value=0)
    else:
        raise ValueError("border must be reflect or constant")
    horizontal_kernel = kernel.view(1, 1, 1, size).expand(channels, 1, 1, size)
    vertical_kernel = kernel.view(1, 1, size, 1).expand(channels, 1, size, 1)
    intermediate = F.conv2d(padded, horizontal_kernel, groups=channels)
    result = F.conv2d(intermediate, vertical_kernel, groups=channels)
    return _restore_shape(_round_to_dtype(result, dtype), was_chw)


def gaussian_blur_torch(x_nchw, ksize, sigma, border="reflect"):
    """Separable Gaussian blur, defaulting to OpenCV BORDER_REFLECT_101."""
    return _gaussian_blur(x_nchw, ksize, sigma, border=border)


def _to_float_chw(x):
    return x.to(torch.float32) if not x.dtype.is_floating_point else x


def _resize_single(x_chw, out_hw, mode):
    return resize_torch(x_chw, out_hw, mode=mode)


def _u8_result(x):
    return x.round().clamp(0, 255).to(torch.uint8)


def match_edges_torch(face_chw, orig_chw, matte_hw, edge_shift=35):
    """Match broad colour at the matte edge, equivalent to ProcessMgr.match_edges."""
    face = _to_float_chw(face_chw)
    original = _to_float_chw(orig_chw)
    matte = torch.as_tensor(matte_hw, dtype=torch.float32, device=face.device)
    if face.ndim != 3 or original.ndim != 3 or matte.ndim != 2:
        raise ValueError("face/orig must be CHW and matte must be HW")
    cover = _resize_single(matte.unsqueeze(0), (64, 64), "area")[0]
    edge = 4 * cover * (1 - cover)
    if float(edge.sum().item()) < 1:
        return face_chw
    old_small = _resize_single(original, (64, 64), "area")
    new_small = _resize_single(face, (64, 64), "area")
    gap = (old_small - new_small).clamp(-float(edge_shift), float(edge_shift))
    known = torch.cat((gap * edge.unsqueeze(0), edge.unsqueeze(0)), dim=0).unsqueeze(0)
    spread = sum(_gaussian_blur(known, 0, sigma, border="constant") / sigma ** 0.5
                 for sigma in (1.5, 4, 10, 25))
    shift_small = spread[0, :3] / (spread[0, 3:4] + 1e-6)
    shift = _resize_single(shift_small, face.shape[-2:], "bilinear")
    return _u8_result(face + shift) if face_chw.dtype == torch.uint8 else (face + shift).to(face_chw.dtype)


def blend_roi_torch(target_roi_chw, face_roi_chw, matte_roi_hw):
    """Blend a face over a target using the given 0..1 matte."""
    target = _to_float_chw(target_roi_chw)
    face = _to_float_chw(face_roi_chw)
    alpha = torch.as_tensor(matte_roi_hw, dtype=torch.float32, device=target.device)
    result = (1 - alpha.unsqueeze(0)) * target + alpha.unsqueeze(0) * face
    return _u8_result(result)


def process_mask_torch(swapped_chw, orig_chw, mask_hw):
    """Blend a model mask over a frame, preserving ProcessMgr's uint8 truncation."""
    swapped = _to_float_chw(swapped_chw)
    original = _to_float_chw(orig_chw)
    mask = torch.as_tensor(mask_hw, dtype=torch.float32, device=swapped.device)
    result = (1 - mask.unsqueeze(0)) * original + mask.unsqueeze(0) * swapped
    return result.clamp(0, 255).to(torch.uint8)
