import os

import numpy as np
import onnx
import onnxruntime

from roop.blend import FILE as HYPERSWAP_ZERO, make_hyperswap_zero
from roop.fast_models import open_model
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Face
from roop.utilities import _max_batch_for, resolve_relative_path, run_batch

# file, download, picture size, (mean, std) of the input picture, of the output picture
MODELS = {
    'inswapper': ('inswapper_128.onnx', URLS['inswapper_128.onnx'], 128, (0.0, 1.0), (0.0, 1.0)),
    'hyperswap_zero': (HYPERSWAP_ZERO, None, 256, (0.5, 0.5), (0.5, 0.5)),  # made here, see roop/blend.py
    'hyperswap': ('hyperswap_1a_256.onnx', URLS['hyperswap_1a_256.onnx'], 256, (0.5, 0.5), (0.5, 0.5)),
    'alphaface': ('alphaface_256.onnx', URLS['alphaface_256.onnx'], 256, (0.0, 1.0), (0.0, 1.0)),
}


def fetch(name):
    """Make sure the files of a swap model are on this computer."""
    file, url = MODELS[name][:2]
    if file == HYPERSWAP_ZERO:
        make_hyperswap_zero()
    else:
        fetch_files(file)


class FaceSwapInsightFace():
    """The models that put the source face onto the target. All take an upright
    face cut out with the same template and an ArcFace embedding of the source."""
    plugin_options:dict = None
    session = None
    model_output_size = 128

    processorname = 'faceswap'
    type = 'swap'


    def Initialize(self, plugin_options:dict):
        name = plugin_options.get("model", "inswapper")
        if self.plugin_options is not None and (self.plugin_options["devicename"] != plugin_options["devicename"] or getattr(self, "name", None) != name):
            self.Release()

        self.plugin_options = plugin_options
        if self.session is None:
            file, _, self.model_output_size, self.scale_in, self.scale_out = MODELS[name]
            fetch(name)
            if name == 'inswapper':
                self.emap = self._inswapper_matrix(resolve_relative_path(f'../models/{file}'))
            sess_options = onnxruntime.SessionOptions()
            sess_options.enable_cpu_mem_arena = False
            self.session = open_model(file, sess_options)
            self.name = name


    @staticmethod
    def _inswapper_matrix(model_path):
        """A small weight inside inswapper_128.onnx. Parsing the full ~550MB file
        for it is slow, so it is kept in a file of its own."""
        cache_name = 'inswapper_128_emap.npy'
        cache_path = resolve_relative_path(f'../models/{cache_name}')
        if os.path.isfile(cache_path):
            try:
                return np.load(cache_path)
            except (OSError, ValueError, EOFError):
                pass  # a damaged cache can be rebuilt from the model below

        from roop.fast_models import _data_fast_models_path, _fast_models_dir

        fallback_paths = []
        try:
            fallback_paths.append(os.path.join(_fast_models_dir(), cache_name))
        except OSError:
            pass
        data_fallback = os.path.join(_data_fast_models_path(), cache_name)
        if os.path.abspath(data_fallback) not in {os.path.abspath(path) for path in fallback_paths}:
            fallback_paths.append(data_fallback)

        for fallback in fallback_paths:
            if os.path.isfile(fallback):
                try:
                    return np.load(fallback)
                except (OSError, ValueError, EOFError):
                    pass

        matrix = onnx.numpy_helper.to_array(onnx.load(model_path).graph.initializer[-1])

        def save_cache(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            unfinished = path + '.part'
            try:
                with open(unfinished, 'wb') as cache_file:
                    np.save(cache_file, matrix)
                os.replace(unfinished, path)
            except BaseException:
                if os.path.exists(unfinished):
                    os.remove(unfinished)
                raise

        try:
            save_cache(cache_path)
            return np.load(cache_path)
        except OSError:
            for fallback in fallback_paths:
                try:
                    if os.path.isfile(fallback):
                        return np.load(fallback)
                    save_cache(fallback)
                    return np.load(fallback)
                except (OSError, ValueError, EOFError):
                    continue
            return matrix


    def _latent(self, source_face):
        if self.name == 'alphaface':  # wants the length of the embedding too
            return source_face.embedding.reshape((1, -1)).astype(np.float32)
        latent = source_face.normed_embedding.reshape((1, -1))
        if self.name == 'inswapper':
            latent = latent @ self.emap
            norm = float(np.linalg.norm(latent))
            if norm > 1e-8:
                latent /= norm
        return latent.astype(np.float32)


    def Run(self, source_face: Face, target_face: Face, tiles) -> np.ndarray:
        """Swap several tiles (N, 3, size, size), RGB from 0 to 1, of one face."""
        try:
            import torch
            if torch.is_tensor(tiles):
                try:
                    return self.Run_cuda(source_face, target_face, tiles)
                except (RuntimeError, ValueError):
                    # Keep the established NumPy path available if CUDA cannot
                    # execute this model or its tensor handoff.
                    result = self._run_numpy(source_face, target_face, tiles.detach().cpu().numpy())
                    return torch.from_numpy(np.ascontiguousarray(result))
        except ImportError:
            pass
        return self._run_numpy(source_face, target_face, tiles)


    def _run_numpy(self, source_face, target_face, tiles):
        latent = self._latent(source_face)
        tiles = tiles - self.scale_in[0]
        tiles /= self.scale_in[1]
        tiles = tiles.astype(np.float32)
        feed = {"target": tiles, "source": np.repeat(latent, len(tiles), axis=0)}
        result = run_batch(self.session, None, feed)[0]
        result = result * self.scale_out[1]
        result += self.scale_out[0]
        return result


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


    def Run_cuda(self, source_face: Face, target_face: Face, tiles):
        """Run a normalized RGB tile batch on the model's CUDA session.

        `tiles` is NCHW float data in [0, 1]. Results stay on the input
        device, so XSeg and GPEN can consume them without a host copy.
        """
        import torch
        from roop.gpu_composite import gpu_composite_available

        if not gpu_composite_available() or not self._supports_run_cuda(self.session):
            raise RuntimeError("the face swap model has no CUDA tensor runner")
        if not torch.is_tensor(tiles) or tiles.ndim != 4:
            raise ValueError("CUDA face swap tiles must be an NCHW tensor")
        stream = None
        if tiles.is_cuda:
            cur = torch.cuda.current_stream(tiles.device)
            if cur.cuda_stream != torch.cuda.default_stream(tiles.device).cuda_stream:
                stream = cur
        latent = torch.as_tensor(self._latent(source_face), dtype=torch.float32, device=tiles.device)
        model_input = (tiles - self.scale_in[0]) / self.scale_in[1]
        feed = {
            "target": model_input.contiguous(),
            "source": latent.repeat(tiles.shape[0], 1).contiguous(),
        }
        max_batch = _max_batch_for(self.session, feed) or tiles.shape[0]
        if tiles.shape[0] > max_batch:
            parts = [
                self._run_cuda(
                    self.session, None,
                    {k: v[i:i + max_batch].contiguous() for k, v in feed.items()},
                    stream=stream,
                )[0]
                for i in range(0, tiles.shape[0], max_batch)
            ]
            result = torch.cat(parts, dim=0)
        else:
            result = self._run_cuda(self.session, None, feed, stream=stream)[0]
        return result * self.scale_out[1] + self.scale_out[0]


    def Run_steps(self, source_face: Face, target_face: Face, tiles, steps: int) -> np.ndarray:
        """Run repeated swaps, keeping intermediate tile tensors on CUDA when supported."""
        steps = max(1, int(steps))
        session = self.session
        if steps == 1 or not callable(getattr(session, 'run_torch', None)):
            result = np.asarray(tiles, dtype=np.float32)
            for _ in range(steps):
                result = np.rint(self.Run(source_face, target_face, result) * 255.0).clip(0, 255) / 255.0
                result = result.astype(np.float32)
            return result
        try:
            import torch

            latent = np.repeat(self._latent(source_face), len(tiles), axis=0)
            value = torch.as_tensor(np.ascontiguousarray(tiles), dtype=torch.float32, device='cuda')
            source = torch.as_tensor(np.ascontiguousarray(latent), dtype=torch.float32, device='cuda')
            for _ in range(steps):
                model_input = (value - self.scale_in[0]) / self.scale_in[1]
                result = session.run_torch(None, {'target': model_input.contiguous(), 'source': source})[0]
                value = result * self.scale_out[1] + self.scale_out[0]
                value = torch.round(value * 255.0).clamp(0, 255).div_(255.0)
            return value.cpu().numpy().astype(np.float32, copy=False)
        except Exception:
            # If this backend or device cannot use the torch path, preserve the
            # same per-step round-and-clamp behaviour through the normal API.
            result = np.asarray(tiles, dtype=np.float32)
            for _ in range(steps):
                result = np.rint(self.Run(source_face, target_face, result) * 255.0).clip(0, 255) / 255.0
                result = result.astype(np.float32)
            return result


    def Release(self):
        session, self.session = self.session, None
        if session is not None and callable(getattr(session, 'close', None)):
            session.close()
