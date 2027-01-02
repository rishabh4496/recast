"""XSeg Zero: Recast's own mask, made of two published XSeg models.

Each model gives a face probability for every pixel. The two make different
mistakes, so their mean is more often right than either of them, and a steeper
curve around one half leaves fewer pixels where both faces show through each
other. On about 800 photos of covered faces it painted less over hands, hair and
glasses than XSeg does, and also left less of the original face behind.
"""
import threading

import cv2
import numpy as np
import onnxruntime

from roop.fast_models import open_model
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Frame
from roop.utilities import _max_batch_for, resolve_relative_path, run_batch

FILES = {name: URLS[name] for name in ('xseg.onnx', 'xseg_2.onnx')}
SOFT = 0.3          # how much of the probability range around one half is a soft edge
_LOCK = threading.Lock()


def fetch() -> None:
    with _LOCK:
        fetch_files(*FILES)


class Mask_XSegZero():
    plugin_options:dict = None

    processorname = 'mask_xseg_zero'
    type = 'mask'

    def __init__(self):
        self.sessions = []


    def Initialize(self, plugin_options:dict):
        if self.sessions and self.plugin_options['devicename'] != plugin_options['devicename']:
            self.Release()
        self.plugin_options = plugin_options
        if not self.sessions:
            onnxruntime.set_default_logger_severity(3)
            fetch()
            self.sessions = [open_model(file) for file in FILES]


    def Run(self, img1, keywords:str) -> Frame:
        """1 where the original stays, 0 where the new face goes (256 x 256 x 1)."""
        try:
            import torch
            if torch.is_tensor(img1):
                try:
                    return self.Run_cuda(img1, keywords)
                except (RuntimeError, ValueError):
                    was_chw = img1.ndim == 3
                    pictures = img1.unsqueeze(0) if was_chw else img1
                    pictures = pictures.detach().cpu().permute(0, 2, 3, 1).numpy()
                    result = self._run_numpy(pictures[0] if was_chw else pictures)
                    return torch.from_numpy(np.ascontiguousarray(result))
        except ImportError:
            pass
        return self._run_numpy(img1)


    def _run_numpy(self, img1) -> Frame:
        pictures = np.asarray(img1)
        single = pictures.ndim == 2
        if pictures.ndim == 2:
            pictures = cv2.cvtColor(pictures, cv2.COLOR_GRAY2BGR)
        elif pictures.ndim == 3:
            if pictures.shape[2] == 1:
                pictures = cv2.cvtColor(pictures, cv2.COLOR_GRAY2BGR)
                single = True
            elif pictures.shape[2] == 4:
                pictures = cv2.cvtColor(pictures, cv2.COLOR_BGRA2BGR)
                single = True
            elif pictures.shape[2] == 3:
                single = True
            else:
                pictures = np.stack([cv2.cvtColor(item, cv2.COLOR_GRAY2BGR) for item in pictures])
        elif pictures.ndim == 4:
            if pictures.shape[3] == 1:
                pictures = np.repeat(pictures, 3, axis=3)
            elif pictures.shape[3] == 4:
                pictures = np.stack([cv2.cvtColor(item, cv2.COLOR_BGRA2BGR) for item in pictures])
            elif pictures.shape[3] != 3:
                raise ValueError("XSeg Zero input must be grayscale, BGR, or BGRA")
        else:
            raise ValueError("XSeg Zero input must be an image or batch of images")
        if single:
            pictures = pictures[None]
        face = np.stack([cv2.resize(item, (256, 256)) for item in pictures]).astype(np.float32)
        face /= 255
        found = []
        for session in self.sessions:
            name = session.get_inputs()[0].name
            out = run_batch(session, None, {name: face})[0]
            if out.ndim == 4 and out.shape[1] == 1 and out.shape[-1] != 1:
                out = out.transpose(0, 2, 3, 1)
            found.append(out)
        result = np.mean(found, axis=0)
        result -= 0.5
        result /= SOFT
        result += 0.5
        np.clip(result, 0, 1, out=result)
        np.subtract(1, result, out=result)
        return result[0] if single else result


    @staticmethod
    def _supports_run_cuda(session):
        backend = getattr(session, 'fast', session)
        return callable(getattr(backend, 'run_cuda', None))


    @staticmethod
    def _run_cuda(session, output_names, inputs, stream=None):
        kw = {"stream": stream} if stream is not None else {}
        candidate = session
        while candidate is not None:
            timed = getattr(candidate, '_timed', None)
            raw = getattr(candidate, 'raw', None)
            runner = getattr(raw, 'run_cuda', None) if raw is not None else None
            if callable(timed) and callable(runner):
                return timed(runner, (output_names, inputs), kw)
            candidate = getattr(candidate, 'fast', None)
        return session.run_cuda(output_names, inputs, **kw)


    def Run_cuda(self, img1, keywords: str = ''):
        """Run XSeg Zero on a CHW/NCHW BGR tensor and retain the result there."""
        import torch
        from roop.gpu_composite import gpu_composite_available, resize_torch

        if (not gpu_composite_available() or not self.sessions
                or not all(self._supports_run_cuda(session) for session in self.sessions)):
            raise RuntimeError("XSeg Zero has no CUDA tensor runners")
        if not torch.is_tensor(img1) or img1.ndim not in (3, 4):
            raise ValueError("CUDA XSeg input must be a CHW or NCHW tensor")
        stream = None
        if img1.is_cuda:
            cur = torch.cuda.current_stream(img1.device)
            if cur.cuda_stream != torch.cuda.default_stream(img1.device).cuda_stream:
                stream = cur
        single = img1.ndim == 3
        pictures = img1.unsqueeze(0) if single else img1
        face = resize_torch(pictures, (256, 256), "bilinear").to(torch.float32).div_(255.0)
        feed_input = face.permute(0, 2, 3, 1).contiguous()
        found = []
        for session in self.sessions:
            name = session.get_inputs()[0].name
            feed = {name: feed_input}
            max_batch = _max_batch_for(session, feed) or feed_input.shape[0]
            if feed_input.shape[0] > max_batch:
                parts = [
                    self._run_cuda(session, None, {name: feed_input[i:i + max_batch].contiguous()}, stream=stream)[0]
                    for i in range(0, feed_input.shape[0], max_batch)
                ]
                result = torch.cat(parts, dim=0)
            else:
                result = self._run_cuda(session, None, feed, stream=stream)[0]
            if result.ndim == 4 and result.shape[-1] == 1:
                result = result[..., 0]
            elif result.ndim == 4 and result.shape[1] == 1:
                result = result[:, 0]
            found.append(result)
        result = torch.stack(found, dim=0).mean(0)
        result = ((result - 0.5) / SOFT + 0.5).clamp(0, 1)
        result = (1.0 - result).unsqueeze(-1).contiguous()
        return result[0] if single else result


    def Release(self):
        sessions, self.sessions = self.sessions, []
        for session in sessions:
            if callable(getattr(session, 'close', None)):
                session.close()
