"""Faster versions of the bundled ONNX models for the CUDA provider.

The original files are never touched. The first time a model is needed, an
equivalent graph is written to models/fast/ and reused from then on:

* 16-bit weights and maths. Parts that overflow in 16 bits (mean of squares)
  stay in 32 bits.
* inswapper: hand-written instance normalisation becomes the built-in operator,
  and several tiles can be swapped in one run.
* GPEN: written anew with the same result, see gpen_graph.py. Its input `face`
  and output `result` are 8-bit BGR pictures.
* xseg and xseg_2: the CUDA provider has no transposed convolution with uneven padding and
  silently ran six of them on the CPU. Even padding plus a crop gives the same
  result and stays on the GPU.

Anything unexpected falls back to the original model.
"""
import os
import threading

import numpy as np
import onnxruntime
import roop.globals
from roop.gpen_graph import lean_gpen
from roop.utilities import create_inference_session, resolve_relative_path

# Raise this when a rewrite below changes, so old files are built again.
_VERSION = 4
_BUILD_LOCK = threading.Lock()


def open_model(name: str, sess_options=None, providers=None):
    """Session for models/<name>, the fast version if this computer can use it."""
    original = resolve_relative_path(f'../models/{name}')
    if getattr(getattr(roop.globals, 'CFG', None), 'force_cpu', False):
        providers = ['CPUExecutionProvider']
    else:
        providers = [_quick_start(p) for p in providers or roop.globals.execution_providers]
    if name in _REWRITES and _only_cuda(providers):
        try:
            return create_inference_session(_fast_file(original, name), sess_options, providers)
        except Exception as exc:
            print(f'[fast_models] Using the original {name}: {exc!r}')
    return create_inference_session(original, sess_options, providers)


def _quick_start(provider):
    """Let CUDA choose its convolutions by rule. Trying them all holds up the first
    face by 2 to 6 seconds per model and finds nothing faster for these."""
    name, options = provider if isinstance(provider, tuple) else (provider, {})
    if name != 'CUDAExecutionProvider':
        return provider
    return name, {'cudnn_conv_algo_search': 'HEURISTIC', **options}


def _only_cuda(providers) -> bool:
    first = providers[0] if providers else None
    return (first[0] if isinstance(first, tuple) else first) == 'CUDAExecutionProvider'


def _fast_file(original: str, name: str) -> str:
    info = os.stat(original)
    folder = resolve_relative_path('../models/fast')
    stem = os.path.splitext(name)[0]
    # The size and date make a replaced model file count as a new one.
    path = os.path.join(folder, f'{stem}.v{_VERSION}-{info.st_size:x}-{int(info.st_mtime):x}.onnx')
    with _BUILD_LOCK:
        if not os.path.isfile(path):
            import onnx
            print(f'[fast_models] Preparing a faster {name}, this happens once...')
            os.makedirs(folder, exist_ok=True)
            for old in os.listdir(folder):
                if old.startswith(f'{stem}.v'):
                    os.remove(os.path.join(folder, old))
            unfinished = path + '.part'
            onnx.save(_REWRITES[name](onnx.load(original)), unfinished)
            os.replace(unfinished, path)
    return path


# ── graph rewrites ───────────────────────────────────────────────────────────
def _inswapper(model):
    for value in [*model.graph.input, *model.graph.output]:
        value.type.tensor_type.shape.dim[0].dim_param = 'tiles'
    _fuse_instance_norm(model)
    # onnxruntime 1.19 gets 16-bit normalisation wrong for more than one tile.
    return _to_16_bit(model, keep_32=lambda node: node.op_type == 'InstanceNormalization')


def _xseg(model):
    _even_transposed_padding(model)
    return model  # masks change visibly in 16 bits, and it is quick enough in 32


_REWRITES = {'inswapper_128.onnx': _inswapper, 'xseg.onnx': _xseg, 'xseg_2.onnx': _xseg,
             **{f'GPEN-BFR-{size}.onnx': lean_gpen for size in (256, 512, 1024)}}


def _fuse_instance_norm(model):
    """(x - mean) * (1 / sqrt(mean((x - mean)²) + eps)) → InstanceNormalization"""
    from onnx import helper, numpy_helper

    graph = model.graph
    makers = {out: node for node in graph.node for out in node.output}
    constants = {i.name: i for i in graph.initializer}
    users = {}
    for node in graph.node:
        for name in node.input:
            users.setdefault(name, []).append(node)

    def made_by(name, kind):
        node = makers.get(name)
        return node if node is not None and node.op_type == kind else None

    def scalar(name):
        return float(numpy_helper.to_array(constants[name]).reshape(())) if name in constants else None

    for last in [n for n in graph.node if n.op_type == 'Mul']:
        centred, inverse = made_by(last.input[0], 'Sub'), made_by(last.input[1], 'Div')
        if not centred or not inverse or scalar(inverse.input[0]) != 1.0:
            continue
        root = made_by(inverse.input[1], 'Sqrt')
        plus = root and made_by(root.input[0], 'Add')
        variance = plus and made_by(plus.input[0], 'ReduceMean')
        square = variance and made_by(variance.input[0], 'Mul')
        mean = made_by(centred.input[1], 'ReduceMean')
        eps = scalar(plus.input[1]) if plus else None
        if (not square or not mean or eps is None or mean.input[0] != centred.input[0]
                or list(square.input) != [centred.output[0]] * 2):
            continue
        source = makers.get(centred.input[0])
        if source is None or source.op_type != 'Conv':
            continue
        channels = constants[source.input[1]].dims[0]
        prefix = last.output[0]
        graph.initializer.append(numpy_helper.from_array(np.ones(channels, np.float32), f'{prefix}_scale'))
        graph.initializer.append(numpy_helper.from_array(np.zeros(channels, np.float32), f'{prefix}_bias'))
        norm = helper.make_node('InstanceNormalization',
                                [centred.input[0], f'{prefix}_scale', f'{prefix}_bias'], [prefix],
                                name=f'{prefix}_norm', epsilon=eps)
        graph.node.insert(list(graph.node).index(last), norm)
        for node in (last, inverse, root, plus, variance, square, centred, mean):
            graph.node.remove(node)


def _even_transposed_padding(model):
    from onnx import helper, numpy_helper

    graph = model.graph
    for node in [n for n in graph.node if n.op_type == 'ConvTranspose']:
        pads = next((a for a in node.attribute if a.name == 'pads'), None)
        if pads is None:
            continue
        top, left, bottom, right = pads.ints
        if (top, left) == (bottom, right):
            continue
        del pads.ints[:]
        pads.ints.extend([0, 0, 0, 0])
        out = node.output[0]
        node.output[0] = f'{out}_uncropped'
        far = np.iinfo(np.int64).max
        parts = {'starts': [top, left], 'ends': [-bottom or far, -right or far], 'axes': [2, 3]}
        for key, value in parts.items():
            graph.initializer.append(numpy_helper.from_array(np.array(value, np.int64), f'{out}_{key}'))
        crop = helper.make_node('Slice', [node.output[0], *(f'{out}_{key}' for key in parts)], [out], name=f'{out}_crop')
        graph.node.insert(list(graph.node).index(node) + 1, crop)


def _to_16_bit(model, keep_32=lambda node: False):
    """16-bit weights and maths. Inputs, outputs and `keep_32` nodes stay 32-bit."""
    from onnx import TensorProto, helper, numpy_helper, shape_inference

    graph = model.graph
    for node in [n for n in graph.node if n.op_type == 'Constant']:
        tensor = graph.initializer.add()
        tensor.CopyFrom(node.attribute[0].t)
        tensor.name = node.output[0]
        graph.node.remove(node)

    known = shape_inference.infer_shapes(model).graph
    kinds = {v.name: v.type.tensor_type.elem_type for v in [*known.input, *known.value_info, *known.output]}
    weights = {i.name: i for i in graph.initializer}
    kinds.update((name, tensor.data_type) for name, tensor in weights.items())
    # Old files list their weights as inputs too, which would make them required.
    for value in [v for v in graph.input if v.name in weights]:
        graph.input.remove(value)
    outputs = {v.name for v in graph.output}
    stays_32 = {v.name for v in graph.input}
    versions, nodes = {}, []

    def cast(name, to):
        """Name of `name` in the other precision, converting it once."""
        bits = '16' if to == TensorProto.FLOAT16 else '32'
        if (name, to) not in versions:
            versions[name, to] = f'{name}__{bits}'
            if name in weights:
                values = numpy_helper.to_array(weights[name])
                small = np.finfo(np.float16).smallest_subnormal
                halves = np.clip(values, -65504, 65504).astype(np.float16)
                halves = np.where((halves == 0) & (values != 0), np.copysign(small, values), halves).astype(np.float16)
                graph.initializer.append(numpy_helper.from_array(halves, versions[name, to]))
            else:
                nodes.append(helper.make_node('Cast', [name], [versions[name, to]], name=versions[name, to], to=to))
        return versions[name, to]

    for node in list(graph.node):
        wide = keep_32(node)
        for i, name in enumerate(node.input):
            if kinds.get(name) != TensorProto.FLOAT:
                continue
            # Resize takes its region and scales in 32 bits whatever the picture is.
            want_32 = wide or (node.op_type in ('Resize', 'Upsample') and i > 0)
            if want_32 != (name in stays_32 or name in weights):
                node.input[i] = cast(name, TensorProto.FLOAT if want_32 else TensorProto.FLOAT16)
        nodes.append(node)
        for attribute in node.attribute if not wide else ():
            if node.op_type == 'Cast' and attribute.name == 'to' and attribute.i == TensorProto.FLOAT:
                attribute.i = TensorProto.FLOAT16
            elif node.op_type == 'ConstantOfShape' and attribute.t.data_type == TensorProto.FLOAT:
                attribute.t.CopyFrom(numpy_helper.from_array(numpy_helper.to_array(attribute.t).astype(np.float16)))
        for i, name in enumerate(node.output):
            if wide:
                stays_32.add(name)
            elif name in outputs and kinds.get(name) == TensorProto.FLOAT:
                node.output[i] = versions[name, TensorProto.FLOAT16] = f'{name}__16'
                nodes.append(helper.make_node('Cast', [node.output[i]], [name], name=f'{name}__32', to=TensorProto.FLOAT))
                stays_32.add(name)

    used = {name for node in nodes for name in node.input}
    kept = [tensor for tensor in graph.initializer if tensor.name in used]
    del graph.node[:], graph.initializer[:], graph.value_info[:]
    graph.node.extend(nodes)
    graph.initializer.extend(kept)
    return model
