import os

import numpy as np
import onnx
import onnxruntime

from roop.blend import FILE as HYPERSWAP_ZERO, make_hyperswap_zero
from roop.fast_models import open_model
from roop.model_files import URLS, fetch as fetch_files
from roop.typing import Face
from roop.utilities import resolve_relative_path, run_batch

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
        if self.plugin_options is not None and (self.plugin_options["devicename"] != plugin_options["devicename"] or self.name != name):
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
        cache_path = resolve_relative_path('../models/inswapper_128_emap.npy')
        if not os.path.exists(cache_path):
            np.save(cache_path, onnx.numpy_helper.to_array(onnx.load(model_path).graph.initializer[-1]))
        return np.load(cache_path)


    def _latent(self, source_face):
        if self.name == 'alphaface':  # wants the length of the embedding too
            return source_face.embedding.reshape((1, -1)).astype(np.float32)
        latent = source_face.normed_embedding.reshape((1, -1))
        if self.name == 'inswapper':
            latent = latent @ self.emap
            latent /= np.linalg.norm(latent)
        return latent.astype(np.float32)


    def Run(self, source_face: Face, target_face: Face, tiles) -> np.ndarray:
        """Swap several tiles (N, 3, size, size), RGB from 0 to 1, of one face."""
        latent = self._latent(source_face)
        tiles = tiles - self.scale_in[0]
        tiles /= self.scale_in[1]
        tiles = tiles.astype(np.float32)
        feed = {"target": tiles, "source": np.repeat(latent, len(tiles), axis=0)}
        result = run_batch(self.session, None, feed)[0]
        result = result * self.scale_out[1]
        result += self.scale_out[0]
        return result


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
