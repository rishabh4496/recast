"""HyperSwap Zero: Recast's own swap model, made on the user's computer.

FaceFusion publishes three HyperSwap models (1a, 1b and 1c) with the same
structure and closely related weights. The average of their weights is a fourth
model of the same size and speed that keeps more of the source face and gives a
cleaner picture than 1a.

Only this recipe is part of Recast. The published files come from their own
download page, are checked, and are blended here once.
"""
import hashlib
import os
import threading

import numpy as np

from roop import model_files

FILE = 'hyperswap_zero_256.onnx'
OUTPUT_SHA256 = '844a4a44d084d35fe0ee57158b698c5168cd87f4dff1e299d13da73b0391f1c3'
SOURCE = model_files.URLS['hyperswap_1a_256.onnx'].removesuffix('hyperswap_1a_256.onnx')
# The blend is only right for exactly these files.
PARTS = {
    'hyperswap_1a_256.onnx': 'c0e98a8a03a238f461ed3d2570e426b49f46745ee400854a60dceeb70c246add',
    'hyperswap_1b_256.onnx': '5124031789c42f71b9558fb71954ef7aedb6da7ed9fac79293e23c61a792a73e',
    'hyperswap_1c_256.onnx': '5528c2d76fe9986c99d829278987ef9f3a630cb606db7628d02b57b330f406a5',
}
KEEP = 'hyperswap_1a_256.onnx'  # stays, it is the plain HyperSwap of the model list
_LOCK = threading.Lock()
build_listeners = []


def _building(path, state):
    for listener in tuple(build_listeners):
        listener(path, state)


def make_hyperswap_zero(folder=None, source=SOURCE, parts=None) -> str:
    """Path of the blended model, made first if it is not there yet."""
    folder = os.path.abspath(folder or os.environ.get("RECAST_MODELS_DIR") or model_files.MODELS_DIR)
    check_published_output = parts is None
    parts = PARTS if parts is None else parts
    path = os.path.join(folder, FILE)
    with _LOCK:
        if os.path.isfile(path):
            if check_published_output and _sha256(path) == OUTPUT_SHA256:
                return path
            if not check_published_output:
                try:
                    import onnx
                    onnx.load(path)
                    return path
                except Exception:
                    pass
            os.remove(path)
        files = []
        names = list(parts)
        model_files.fetch(*names, folder=folder, urls={name: source + name for name in names})
        for name, checksum in parts.items():
            files.append(os.path.join(folder, name))
            if _sha256(files[-1]) != checksum:
                raise IOError(f'{name} is not the published file. Delete it from {folder} and try again.')
        print('[blend] Making HyperSwap Zero, this happens once...')
        unfinished = path + '.part'
        try:
            _building(path, 'building')
            average(files, unfinished)
            _building(path, 'building')
            os.replace(unfinished, path)
            _building(path, 'done')
        finally:
            if os.path.exists(unfinished):
                os.remove(unfinished)
        for file in files:
            if os.path.basename(file) != KEEP:
                os.remove(file)
        return path


def average(files, destination):
    """Write the model whose weights are the mean of those in `files`."""
    import onnx
    from onnx import numpy_helper

    sums, model = {}, None
    for file in files:
        model = onnx.load(file)
        weights = {i.name: numpy_helper.to_array(i) for i in model.graph.initializer}
        weights = {name: w for name, w in weights.items() if w.dtype.kind == 'f'}
        shapes = {name: w.shape for name, w in weights.items()}
        if sums and shapes != {name: w.shape for name, w in sums.items()}:
            raise ValueError(f'{os.path.basename(file)} has another structure than the others')
        for name, weight in weights.items():
            sums[name] = sums.get(name, 0) + weight.astype(np.float64)
    for initializer in model.graph.initializer:
        if initializer.name in sums:
            kind = numpy_helper.to_array(initializer).dtype
            mean = (sums[initializer.name] / len(files)).astype(kind)
            initializer.CopyFrom(numpy_helper.from_array(mean, initializer.name))
    onnx.save(model, destination)


def _sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()
