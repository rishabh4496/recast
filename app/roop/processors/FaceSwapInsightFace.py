import os
import roop.globals
import cv2
import numpy as np
import onnx
import onnxruntime

from roop.fast_models import open_model
from roop.typing import Face, Frame
from roop.utilities import resolve_relative_path



class FaceSwapInsightFace():
    plugin_options:dict = None
    model_swap_insightface = None

    processorname = 'faceswap'
    type = 'swap'


    def Initialize(self, plugin_options:dict):
        if self.plugin_options is not None:
            if self.plugin_options["devicename"] != plugin_options["devicename"]:
                self.Release()

        self.plugin_options = plugin_options
        if self.model_swap_insightface is None:
            model_path = resolve_relative_path('../models/inswapper_128.onnx')
            # emap is a small (512x512) weight pulled out of inswapper_128.onnx's
            # graph. Parsing the full ~550MB protobuf with onnx.load() just for
            # this array is redundant with the parses onnxruntime/TensorRT already
            # do to load the same model (and triggers libprotobuf's "dangerously
            # large protocol message" warning every launch). Cache it once so
            # later launches skip straight to the .npy file.
            emap_cache_path = resolve_relative_path('../models/inswapper_128_emap.npy')
            if os.path.exists(emap_cache_path):
                self.emap = np.load(emap_cache_path)
            else:
                graph = onnx.load(model_path).graph
                self.emap = onnx.numpy_helper.to_array(graph.initializer[-1])
                np.save(emap_cache_path, self.emap)
            self.devicename = self.plugin_options["devicename"].replace('mps', 'cpu')
            self.input_mean = 0.0
            self.input_std = 255.0
            #cuda_options = {"arena_extend_strategy": "kSameAsRequested", 'cudnn_conv_algo_search': 'DEFAULT'}            
            sess_options = onnxruntime.SessionOptions()
            sess_options.enable_cpu_mem_arena = False
            self.model_swap_insightface = open_model('inswapper_128.onnx', sess_options)



    def Run(self, source_face: Face, target_face: Face, tiles) -> np.ndarray:
        """Swap several 128 px tiles (N, 3, 128, 128) of one face."""
        latent = source_face.normed_embedding.reshape((1,-1))
        latent = np.dot(latent, self.emap)
        latent /= np.linalg.norm(latent)
        # Use the standard run() API rather than io_binding.  io_binding with
        # bind_output() (no device_type) leaves output placement to TensorRT,
        # which registers a device type that copy_outputs_to_cpu() has no
        # transfer path for, raising:
        #   "There's no data transfer registered for copying tensors from
        #    Device:[DeviceType:0 ...] to Device:[DeviceType:0 ...]"
        # run() handles all device transfers internally and works correctly
        # across CPU, CUDA, and TensorRT execution providers.
        session = self.model_swap_insightface
        latent = latent.astype(np.float32)
        # The original model file takes one tile at a time, the fast one any number.
        if session.get_inputs()[0].shape[0] == 1:
            return np.concatenate([session.run(None, {"target": tile[None], "source": latent})[0] for tile in tiles])
        return session.run(None, {"target": tiles, "source": np.repeat(latent, len(tiles), axis=0)})[0]


    def Release(self):
        del self.model_swap_insightface
        self.model_swap_insightface = None


                



