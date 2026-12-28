import os

import numpy as np
import onnx
import onnxruntime

from roop.blend import FILE as HYPERSWAP_ZERO, make_hyperswap_zero
from roop.fast_models import open_model
from roop.typing import Face
from roop.utilities import conditional_download, resolve_relative_path

ASSETS = 'https://github.com/facefusion/facefusion-assets/releases/download/'

# file, download, picture size, (mean, std) of the input picture, of the output picture
MODELS = {
    'inswapper': ('inswapper_128.onnx', 'https://huggingface.co/countfloyd/deepfake/resolve/main/inswapper_128.onnx', 128, (0.0, 1.0), (0.0, 1.0)),
    'hyperswap_zero': (HYPERSWAP_ZERO, None, 256, (0.5, 0.5), (0.5, 0.5)),  # made here, see roop/blend.py
    'hyperswap': ('hyperswap_1a_256.onnx', ASSETS + 'models-3.3.0/hyperswap_1a_256.onnx', 256, (0.5, 0.5), (0.5, 0.5)),
    'alphaface': ('alphaface_256.onnx', ASSETS + 'models-3.9.0/alphaface_256.onnx', 256, (0.0, 1.0), (0.0, 1.0)),
}


def fetch(name):
    """Make sure the files of a swap model are on this computer."""
    file, url = MODELS[name][:2]
    if file == HYPERSWAP_ZERO:
        make_hyperswap_zero()
    else:
        conditional_download(resolve_relative_path('../models'), [url], [file])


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
        tiles = (tiles - self.scale_in[0]) / self.scale_in[1]
        tiles = tiles.astype(np.float32)
        # Use the standard run() API rather than io_binding: binding the output
        # leaves its placement to TensorRT, which cannot be copied back.
        # The original model files take one tile at a time, the fast ones any number.
        size = {i.name: i.shape for i in self.session.get_inputs()}["target"][0]
        if len(tiles) > 1 and isinstance(size, int):
            result = np.concatenate([self.session.run(None, {"target": tile[None], "source": latent})[0] for tile in tiles])
        else:
            result = self.session.run(None, {"target": tiles, "source": np.repeat(latent, len(tiles), axis=0)})[0]
        return result * self.scale_out[1] + self.scale_out[0]


    def Release(self):
        self.session = None
