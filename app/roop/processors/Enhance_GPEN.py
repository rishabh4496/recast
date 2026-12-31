import cv2
import numpy as np

from roop.any_angle import scale_of
from roop.fast_models import open_model
from roop.gpen_graph import MIX_AT
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Face, Frame, FaceSet
from roop.utilities import _max_batch_for, resolve_relative_path, run_batch

# picture size -> (file, download)
FILES = {
    256: ('GPEN-BFR-256.onnx', URLS['GPEN-BFR-256.onnx']),
    512: ('GPEN-BFR-512.onnx', URLS['GPEN-BFR-512.onnx']),
    1024: ('GPEN-BFR-1024.onnx', URLS['GPEN-BFR-1024.onnx']),
}
MODELS = {'256': [256], '512': [512], '1024': [1024], 'zero': [256, 1024]}

# GPEN Zero changes from the small to the large network while the square around
# the face grows between these sizes in the picture. In between it mixes both,
# so that nothing jumps when somebody walks towards the camera.
SMALL, LARGE = 256, 352


class Enhance_GPEN():
    """GPEN at one of three sizes, or GPEN Zero: the small network for small
    faces and the large one for large faces. Zero takes only the fine detail
    from them and keeps the shape, light and likeness of the swap."""
    plugin_options:dict = None
    model = None

    processorname = 'gpen'
    type = 'enhance'

    def __init__(self):
        self.sessions = {}


    def Initialize(self, plugin_options:dict):
        model = plugin_options.get('model', '512')
        if self.sessions and (self.plugin_options['devicename'] != plugin_options['devicename'] or self.model != model):
            self.Release()
        self.plugin_options, self.model = plugin_options, model
        for size in MODELS[model]:
            if size not in self.sessions:
                file, url = FILES[size]
                fetch_files(file)
                self.sessions[size] = open_model(file)


    def Run(self, source_faceset: FaceSet, target_face: Face, temp_frame: Frame) -> Frame:
        try:
            import torch
            if torch.is_tensor(temp_frame):
                try:
                    return self.Run_cuda(source_faceset, target_face, temp_frame)
                except (RuntimeError, ValueError):
                    was_chw = temp_frame.ndim == 3
                    pictures = temp_frame.unsqueeze(0) if was_chw else temp_frame
                    pictures = pictures.detach().cpu().permute(0, 2, 3, 1).numpy()
                    result, scale = self._run_numpy(
                        source_faceset, target_face, pictures[0] if was_chw else pictures)
                    output = torch.from_numpy(np.ascontiguousarray(result))
                    if output.ndim == 3:
                        output = output.permute(2, 0, 1).contiguous()
                    else:
                        output = output.permute(0, 3, 1, 2).contiguous()
                    return output, scale
        except ImportError:
            pass
        return self._run_numpy(source_faceset, target_face, temp_frame)


    def _run_numpy(self, source_faceset, target_face, temp_frame):
        pictures = np.asarray(temp_frame)
        single = pictures.ndim == 3
        if self.model == 'zero':
            result = self._zero(pictures, pictures.shape[-3] / scale_of(target_face.matrix))
        else:
            result = self._enhance(pictures, MODELS[self.model][0], 'result')
        if single and result.ndim == 4:
            result = result[0]
        return result, result.shape[-3] / pictures.shape[-3]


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


    def Run_cuda(self, source_faceset: FaceSet, target_face: Face, temp_frame):
        """Enhance a BGR CHW/NCHW tensor without moving model results to host."""
        import torch
        from roop.gpu_composite import gpu_composite_available, resize_torch

        if not gpu_composite_available():
            raise RuntimeError("GPEN CUDA tensor execution is unavailable")
        if not torch.is_tensor(temp_frame) or temp_frame.ndim not in (3, 4):
            raise ValueError("CUDA GPEN input must be a CHW or NCHW tensor")
        sizes = MODELS[self.model]
        if any(size not in self.sessions or not self._supports_run_cuda(self.sessions[size]) for size in sizes):
            raise RuntimeError("GPEN has no CUDA tensor runners")
        single = temp_frame.ndim == 3
        pictures = temp_frame.unsqueeze(0) if single else temp_frame
        if self.model == 'zero':
            on_screen = pictures.shape[-2] / scale_of(target_face.matrix)
            result = self._zero_cuda(pictures, on_screen)
        else:
            result = self._enhance_cuda(pictures, sizes[0], 'result')
        if single and result.ndim == 4:
            result = result[0]
        return result, result.shape[-2] / pictures.shape[-2]


    def _zero_cuda(self, face, on_screen):
        import torch
        from roop.gpu_composite import resize_torch

        large = float(np.clip((on_screen - SMALL) / (LARGE - SMALL), 0, 1))
        if large == 0:
            return self._enhance_cuda(face, 256, 'detail')
        fine = self._enhance_cuda(face, 1024, 'detail')
        if large == 1:
            return fine
        small = self._enhance_cuda(face, 256, 'detail')
        small = resize_torch(small, (1024, 1024), 'bicubic')
        return (fine.to(torch.float32) * large + small.to(torch.float32) * (1 - large)) \
            .round().clamp(0, 255).to(torch.uint8)


    def _enhance_cuda(self, face, size, kind):
        import torch
        import torch.nn.functional as F
        from roop.gpu_composite import resize_torch

        session = self.sessions[size]
        single = face.ndim == 3
        batch = face.unsqueeze(0) if single else face
        stream = None
        if batch.is_cuda:
            cur = torch.cuda.current_stream(batch.device)
            if cur.cuda_stream != torch.cuda.default_stream(batch.device).cuda_stream:
                stream = cur
        if batch.shape[-2] > size or batch.shape[-1] > size:
            batch = resize_torch(batch, (size, size), 'area')
        input_name = session.get_inputs()[0].name
        if input_name == 'face':
            feed_tensor = batch.permute(0, 2, 3, 1).contiguous()
            feed = {'face': feed_tensor}
            max_batch = _max_batch_for(session, feed) or feed_tensor.shape[0]
            if feed_tensor.shape[0] > max_batch:
                parts = [
                    self._run_cuda(session, [kind], {'face': feed_tensor[i:i + max_batch].contiguous()}, stream=stream)[0]
                    for i in range(0, feed_tensor.shape[0], max_batch)
                ]
                result = torch.cat(parts, dim=0)
            else:
                result = self._run_cuda(session, [kind], feed, stream=stream)[0]
            if result.ndim == 4 and result.shape[-1] == 3:
                result = result.permute(0, 3, 1, 2).contiguous()
            if result.dtype != torch.uint8:
                result = result.round().clamp(0, 255).to(torch.uint8)
            return result[0] if single else result

        raw_batch = batch
        if batch.shape[-2] < size or batch.shape[-1] < size:
            batch = resize_torch(batch, (size, size), 'bicubic')
        planes = (batch[:, [2, 1, 0]].to(torch.float32) - 127.5) / 127.5
        planes_c = planes.contiguous()
        feed = {input_name: planes_c}
        max_batch = _max_batch_for(session, feed) or planes_c.shape[0]
        if planes_c.shape[0] > max_batch:
            parts = [
                self._run_cuda(session, None, {input_name: planes_c[i:i + max_batch].contiguous()}, stream=stream)[0]
                for i in range(0, planes_c.shape[0], max_batch)
            ]
            planes = torch.cat(parts, dim=0)
        else:
            planes = self._run_cuda(session, None, feed, stream=stream)[0]
        result = ((planes + 1.0) * 127.5)[:, [2, 1, 0]].clamp(0, 255)
        if kind == 'detail':
            side = min(raw_batch.shape[-2], MIX_AT)
            originals = resize_torch(raw_batch, (side, side), 'area').to(torch.float32)
            enhanced = resize_torch(result, (side, side), 'area')
            missing = originals - enhanced
            kernel_1d = torch.as_tensor(cv2.getGaussianKernel(3, 0.5, cv2.CV_32F).reshape(-1).copy(),
                                        dtype=torch.float32, device=batch.device)
            kernel = (kernel_1d[:, None] * kernel_1d[None, :]).view(1, 1, 3, 3)
            kernel = kernel.expand(3, 1, 3, 3).contiguous()
            missing = F.conv2d(F.pad(missing, (1, 1, 1, 1), mode='replicate'), kernel, groups=3)
            if side != size:
                missing = resize_torch(missing, (size, size), 'bilinear')
            result = result + missing
        result = result.round().clamp(0, 255).to(torch.uint8)
        return result[0] if single else result


    def _zero(self, face, on_screen):
        """`on_screen` is the side in pixels that the square of the face covers."""
        large = np.clip((on_screen - SMALL) / (LARGE - SMALL), 0, 1)
        if large == 0:
            return self._enhance(face, 256, 'detail')
        fine = self._enhance(face, 1024, 'detail')
        if large == 1:
            return fine
        small = self._enhance(face, 256, 'detail')
        if fine.ndim == 4:
            small = np.stack([resized(item, 1024) for item in small])
            return np.stack([cv2.addWeighted(a, large, b, 1 - large, 0) for a, b in zip(fine, small)])
        return cv2.addWeighted(fine, large, resized(small, 1024), 1 - large, 0)


    def _enhance(self, face, size, kind):
        """`result`: the picture GPEN makes. `detail`: the face with only the
        detail from it that is finer than the pixels of the swap."""
        session = self.sessions[size]
        single = face.ndim == 3
        batch = face[None] if single else face
        if batch.shape[1] > size or batch.shape[2] > size:
            batch = np.stack([resized(item, size) for item in batch])
        if session.get_inputs()[0].name == 'face':     # see gpen_graph.py
            result = run_batch(session, [kind], {'face': batch})[0]
            if result.dtype != np.uint8:
                result = np.rint(result).clip(0, 255).astype(np.uint8)
            return result[0] if single else result

        planes = np.concatenate([cv2.dnn.blobFromImage(
            resized(item, size), scalefactor=1 / 127.5,
            size=(size, size), mean=(127.5, 127.5, 127.5), swapRB=True,
            crop=False, ddepth=cv2.CV_32F) for item in batch])
        planes = run_batch(session, None, {session.get_inputs()[0].name: planes})[0]
        np.add(planes, 1, out=planes)
        np.multiply(planes, 127.5, out=planes)
        result = np.stack([cv2.merge((item[2], item[1], item[0])) for item in planes])
        np.clip(result, 0, 255, out=result)
        if kind == 'detail':
            details = []
            for original, enhanced in zip(batch, result):
                side = min(original.shape[0], MIX_AT)
                missing = resized(original, side).astype(np.float32) - resized(enhanced, side)
                missing = cv2.GaussianBlur(missing, (3, 3), 0.5, borderType=cv2.BORDER_REPLICATE)
                details.append(enhanced + cv2.resize(missing, (size, size), interpolation=cv2.INTER_LINEAR))
            result = np.stack(details)
        result = np.rint(result).clip(0, 255).astype(np.uint8)
        return result[0] if single else result


    def Release(self):
        sessions, self.sessions = self.sessions, {}
        for session in sessions.values():
            if callable(getattr(session, 'close', None)):
                session.close()


def resized(picture, size):
    if picture.shape[0] == size:
        return picture
    return cv2.resize(picture, (size, size), interpolation=cv2.INTER_AREA if picture.shape[0] > size else cv2.INTER_CUBIC)
