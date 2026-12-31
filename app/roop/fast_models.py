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
import tempfile
import threading

import numpy as np
import onnxruntime
import roop.globals
from roop.gpen_graph import lean_gpen
from roop.utilities import create_inference_session, models_dir, resolve_relative_path

# Raise this when a rewrite below changes, so old files are built again.
_VERSION = 4
_BUILD_LOCK = threading.Lock()


def _data_fast_models_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    data = os.environ.get("RECAST_DATA") or os.path.join(root, "data")
    return os.path.abspath(os.path.join(data, "fast_models"))


def _data_fast_models_dir() -> str:
    fallback = _data_fast_models_path()
    os.makedirs(fallback, exist_ok=True)
    return fallback


def _fast_models_dir(models_root=None) -> str:
    """Return a writable cache folder, keeping generated graphs out of read-only installs."""
    override = os.environ.get("RECAST_FAST_MODELS_DIR")
    if override:
        return os.path.abspath(override)
    folder = os.path.join(os.path.abspath(models_root or models_dir()), "fast")
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".recast-write-test-", delete=True):
            pass
        return os.path.abspath(folder)
    except OSError:
        return _data_fast_models_dir()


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
    folder = _fast_models_dir()
    stem = os.path.splitext(name)[0]
    with _BUILD_LOCK:
        folders = [folder]
        if not os.environ.get("RECAST_FAST_MODELS_DIR"):
            fallback = _data_fast_models_path()
            if os.path.abspath(fallback) != os.path.abspath(folder):
                folders.append(fallback)
        last_error = None
        for cache_folder in folders:
            # The size and date make a replaced model file count as a new one.
            path = os.path.join(cache_folder, f'{stem}.v{_VERSION}-{info.st_size:x}-{int(info.st_mtime):x}.onnx')
            if os.path.isfile(path):
                return path
            try:
                import onnx
                print(f'[fast_models] Preparing a faster {name}, this happens once...')
                os.makedirs(cache_folder, exist_ok=True)
                for old in os.listdir(cache_folder):
                    if old.startswith(f'{stem}.v'):
                        os.remove(os.path.join(cache_folder, old))
                unfinished = path + '.part'
                try:
                    onnx.save(_REWRITES[name](onnx.load(original)), unfinished)
                    os.replace(unfinished, path)
                except BaseException:
                    if os.path.exists(unfinished):
                        os.remove(unfinished)
                    raise
                return path
            except OSError as exc:
                last_error = exc
        raise last_error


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


def _symbolic_batch(value, symbol='tiles'):
    dims = value.type.tensor_type.shape.dim
    if not dims:
        return False
    if dims[0].dim_param:
        return True
    if dims[0].dim_value != 1:
        return False
    dims[0].ClearField('dim_value')
    dims[0].dim_param = symbol
    return True


def _constant_array(model, name):
    from onnx import numpy_helper

    for initializer in model.graph.initializer:
        if initializer.name == name:
            return numpy_helper.to_array(initializer)
    for node in model.graph.node:
        if node.op_type == 'Constant' and name in node.output:
            attr = next((a for a in node.attribute if a.name == 'value'), None)
            if attr is not None:
                return numpy_helper.to_array(attr.t)
    return None


def _first_shape_value(model, name, seen=None):
    values = _constant_array(model, name)
    if values is not None:
        values = np.asarray(values).reshape(-1)
        return int(values[0]) if values.size else None
    seen = set() if seen is None else seen
    if name in seen:
        return None
    seen.add(name)
    node = next((item for item in model.graph.node if name in item.output), None)
    if node is None or node.op_type != 'Concat':
        return None
    if next((a.i for a in node.attribute if a.name == 'axis'), 0) != 0:
        return None
    for part in node.input:
        value = _first_shape_value(model, part, seen)
        if value is not None:
            return value
    return None


def _hyperswap_zero_batch(model):
    """Widen HyperSwap Zero only when no shape input pins its batch to one.

    That checkpoint contains hand-built shape subgraphs. Keeping its original
    batch shape is safer than changing a Reshape or ConstantOfShape that was
    exported with a literal batch size.
    """
    import copy

    original = model

    shape_inputs = {
        'Reshape': (1,), 'ConstantOfShape': (0,), 'Expand': (1,),
        'Resize': (3,),
    }
    for node in model.graph.node:
        for index in shape_inputs.get(node.op_type, ()):
            if index >= len(node.input) or not node.input[index]:
                continue
            first = _first_shape_value(model, node.input[index])
            if first == 1:
                return model
    inputs = [value for value in model.graph.input if value.name in {'target', 'source'}]
    outputs = list(model.graph.output)
    if len(inputs) != 2 or len(outputs) != 1:
        return model
    if any(not value.type.tensor_type.shape.dim or
           (value.type.tensor_type.shape.dim[0].dim_value != 1 and
            not value.type.tensor_type.shape.dim[0].dim_param) for value in [*inputs, *outputs]):
        return model
    model = copy.deepcopy(model)
    inputs = [value for value in model.graph.input if value.name in {'target', 'source'}]
    outputs = list(model.graph.output)
    if not all(_symbolic_batch(value, 'tiles') for value in [*inputs, *outputs]):
        return model
    try:
        import onnx
        onnx.checker.check_model(model)
    except Exception:
        # Returning the untouched static graph is a valid and safe outcome.
        return original
    return model


def _has_dynamic_conv_weights(graph):
    """True when any Conv/ConvTranspose weight input is computed at runtime (e.g. StyleGAN modulation)."""
    constants = {item.name for item in graph.initializer}
    for node in graph.node:
        if node.op_type == 'Constant' and node.output:
            constants.add(node.output[0])
    for node in graph.node:
        if node.op_type in ('Conv', 'ConvTranspose') and len(node.input) > 1 and node.input[1]:
            if node.input[1] not in constants:
                return True
    return False


def _gpen_batch(model):
    """Make the lean GPEN graph's batch axis symbolic, including shape tensors."""
    import onnx
    from onnx import helper, numpy_helper

    import copy

    original = model
    if _has_dynamic_conv_weights(model.graph):
        return original
    model = copy.deepcopy(model)
    graph = model.graph
    data_input = next((value for value in graph.input if value.name == 'face'), None)
    if data_input is None or not _symbolic_batch(data_input, 'faces'):
        return model
    for value in graph.output:
        _symbolic_batch(value, 'faces')

    constants = {item.name: numpy_helper.to_array(item) for item in graph.initializer}
    makers = {output: node for node in graph.node for output in node.output}
    try:
        inferred = onnx.shape_inference.infer_shapes(model)
    except Exception:
        return original
    inferred_values = {value.name: value for value in
                       [*inferred.graph.input, *inferred.graph.value_info, *inferred.graph.output]}

    def static_shape(name, seen=None):
        if name in constants:
            arr = np.asarray(constants[name]).reshape(-1)
            return arr.astype(np.int64, copy=False) if arr.size else None
        seen = set() if seen is None else seen
        if name in seen:
            return None
        seen.add(name)
        node = makers.get(name)
        if node is None:
            return None
        if node.op_type == 'Constant':
            arr = _constant_array(model, name)
            return np.asarray(arr).reshape(-1).astype(np.int64, copy=False) if arr is not None else None
        if node.op_type == 'Concat' and next((a.i for a in node.attribute if a.name == 'axis'), 0) == 0:
            parts = [static_shape(item, seen) for item in node.input]
            if any(part is None for part in parts):
                return None
            return np.concatenate(parts)
        return None

    def shape_length(name, seen=None):
        values = static_shape(name)
        if values is not None:
            return len(values)
        value = inferred_values.get(name)
        if value is not None and value.type.HasField('tensor_type'):
            dims = value.type.tensor_type.shape.dim
            if len(dims) == 1 and dims[0].dim_value > 0:
                return int(dims[0].dim_value)
        seen = set() if seen is None else seen
        if name in seen:
            return None
        seen.add(name)
        node = makers.get(name)
        if node is None or node.op_type != 'Concat':
            return None
        lengths = [shape_length(item, seen) for item in node.input]
        return sum(lengths) if all(length is not None for length in lengths) else None

    changed = []
    new_nodes = []
    for node in graph.node:
        shape_index = {'Reshape': 1, 'ConstantOfShape': 0, 'Expand': 1, 'Resize': 3}.get(node.op_type)
        if shape_index is None or shape_index >= len(node.input) or not node.input[shape_index]:
            changed.append(node)
            continue
        old_shape = node.input[shape_index]
        values = static_shape(old_shape)
        first = _first_shape_value(model, old_shape)
        if first is None or first <= 0:
            changed.append(node)
            continue
        rank = shape_length(old_shape)
        if rank is None or (values is not None and rank != len(values)):
            # The lean GPEN graph's shape tensors are statically sized. If a
            # future rewrite introduces a dynamic rank, leave that graph safe.
            return original
        data_name = node.input[0] if node.op_type != 'ConstantOfShape' else 'face'
        if not data_name:
            changed.append(node)
            continue
        stem = f'{node.name or node.output[0]}__batchshape'
        batch_vector = stem + '_batch'
        new_nodes.append(helper.make_node('Shape', [data_name], [batch_vector],
                                          name=stem + '_shape', start=0, end=1))
        first_vector = batch_vector
        multiplier = first
        if multiplier != 1:
            scalar = stem + '_index'
            batch_scalar = stem + '_scalar'
            scale_name = stem + '_scale'
            scaled = stem + '_scaled'
            axes_name = stem + '_axes'
            first_vector = stem + '_first'
            graph.initializer.extend([
                numpy_helper.from_array(np.array(0, dtype=np.int64), scalar),
                numpy_helper.from_array(np.array(multiplier, dtype=np.int64), scale_name),
                numpy_helper.from_array(np.array([0], dtype=np.int64), axes_name),
            ])
            new_nodes.extend([
                helper.make_node('Gather', [batch_vector, scalar], [batch_scalar], name=stem + '_gather', axis=0),
                helper.make_node('Mul', [batch_scalar, scale_name], [scaled], name=stem + '_mul'),
                helper.make_node('Unsqueeze', [scaled, axes_name], [first_vector], name=stem + '_unsqueeze'),
            ])
        tail = stem + '_tail'
        new_nodes.append(helper.make_node(
            'Gather', [old_shape, stem + '_indices'], [tail], name=stem + '_gather_tail', axis=0))
        indices = stem + '_indices'
        graph.initializer.append(numpy_helper.from_array(np.arange(1, rank, dtype=np.int64), indices))
        updated_shape = stem + '_value'
        new_nodes.append(helper.make_node('Concat', [first_vector, tail], [updated_shape],
                                          name=stem + '_concat', axis=0))
        node.input[shape_index] = updated_shape
        changed.extend(new_nodes)
        changed.append(node)
        new_nodes.clear()

    del graph.node[:]
    graph.node.extend(changed)
    try:
        onnx.checker.check_model(model)
        # Shape inference catches stale fixed-batch value_info that the checker
        # alone does not flag, while allowing dimensions to remain symbolic.
        onnx.shape_inference.infer_shapes(model)
    except Exception:
        return original
    return model


def _gpen_rewrite(model):
    return _gpen_batch(lean_gpen(model))


_REWRITES = {'inswapper_128.onnx': _inswapper, 'xseg.onnx': _xseg, 'xseg_2.onnx': _xseg,
             'hyperswap_zero_256.onnx': _hyperswap_zero_batch,
             **{f'GPEN-BFR-{size}.onnx': _gpen_rewrite for size in (256, 512, 1024)}}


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
