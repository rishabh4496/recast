"""GPEN written as a much smaller graph with the same result.

The published ONNX files rebuild every weight for every face and blur through a
chain of reshapes, transposes and pads. Here:

* The style scales whichever is smaller, the weights or the picture. How much a
  layer has to be scaled back follows from a small matrix product.
* Each blur takes the channels as a batch of grey pictures.
* Doubling the size of a large picture is one plain convolution that computes
  the four new pixels as channels. CUDA is slow at transposed convolutions.
* The gain of 1.41 after every activation is part of the layer that follows.
* The style is brought to a largest value of 1, which cancels out, so that 16
  bits are enough for the picture at every size.
* Pictures go in and come out as 8-bit BGR; the GPU does the conversion and
  enlarges the face to the size of the network.

There are two results: `result` is what GPEN makes, `detail` is the given face
with only the detail that is finer than its own pixels taken from GPEN.
"""
import numpy as np

GAIN = 2 ** 0.5
MIX_AT = 256             # the swap has no real detail beyond this size, even at 512 px
SHUFFLE_BELOW = 512      # inputs of a doubling step up to which one convolution is faster


class Net:
    """Collects the nodes and weights of an ONNX graph. Pictures are 16-bit."""

    def __init__(self):
        self.nodes, self.weights, self.count = [], [], 0

    def weight(self, values, dtype=np.float32):
        from onnx import numpy_helper
        self.count += 1
        name = f'w{self.count}'
        self.weights.append(numpy_helper.from_array(np.ascontiguousarray(values, dtype), name))
        return name

    def half(self, values):
        return self.weight(values, np.float16)

    def ints(self, *values):
        return self.weight(values, np.int64)

    def add(self, kind, *inputs, name=None, **attributes):
        from onnx import helper
        self.count += 1
        name = name or f'{kind.lower()}{self.count}'
        self.nodes.append(helper.make_node(kind, list(inputs), [name], name=f'{kind}_{name}', **attributes))
        return name

    def cast(self, name, dtype):
        from onnx import helper
        return self.add('Cast', name, to=helper.np_dtype_to_tensor_dtype(np.dtype(dtype)))

    def model(self, inputs, outputs):
        """`inputs` and `outputs` are (name, dtype, shape)."""
        from onnx import helper

        def info(name, dtype, shape):
            return helper.make_tensor_value_info(name, helper.np_dtype_to_tensor_dtype(np.dtype(dtype)), shape)
        graph = helper.make_graph(self.nodes, 'gpen', [info(*i) for i in inputs], [info(*o) for o in outputs], self.weights)
        return helper.make_model(graph, opset_imports=[helper.make_opsetid('', 17)], ir_version=8)


class Weights:
    """The learned numbers of a published GPEN file, in the order they are used."""

    def __init__(self, model):
        from onnx import numpy_helper
        nodes = [n for n in model.graph.node if n.op_type != 'Constant']
        values = {i.name: numpy_helper.to_array(i) for i in model.graph.initializer}
        self.size = model.graph.input[0].type.tensor_type.shape.dim[2].dim_value
        makers = {out: node for node in nodes for out in node.output}

        def learned(kind):
            return [[values[i] for i in n.input if i in values] for n in nodes if n.op_type == kind]

        self.blur = values['ecd1.0.0.kernel']
        self.blur_up = values['generator.convs.0.conv.blur.kernel']
        self.encoder = [w[0] for w in learned('Conv') if w]
        self.linear = [w[0] for w in learned('MatMul') if w]
        self.start = values['generator.input.input']
        self.styles = [w for w in learned('Gemm') if w]
        self.convs = [w[0][0] for w in learned('Mul') if w and w[0].ndim == 5]
        self.noise = [float(w[0].item()) for w in learned('Mul') if w and w[0].shape == (1,)]
        biases = [(n, w[0]) for n, w in zip([n for n in nodes if n.op_type == 'Add'], learned('Add')) if w]
        first = len(self.encoder)
        self.encoder_bias = [b.reshape(-1) for _, b in biases[:first]]
        self.linear_bias = [b.reshape(-1) for _, b in biases[first:first + len(self.linear)]]
        rest = biases[first + len(self.linear):]
        after_concat = [any(i in makers and makers[i].op_type == 'Concat' for i in n.input) for n, _ in rest]
        self.bias = [b for (_, b), yes in zip(rest, after_concat) if yes]
        self.rgb_bias = [b for (_, b), yes in zip(rest, after_concat) if not yes]


def _as_four_pixels(weight, blur):
    """3x3 transposed convolution of stride 2 plus blur -> a plain 3x3 one with
    four times the outputs, for DepthToSpace."""
    both = np.zeros((*weight.shape[:2], 6, 6))
    for y in range(4):
        for x in range(4):
            both[:, :, y:y + 3, x:x + 3] += weight.astype(np.float64) * blur[y, x]
    return np.concatenate([both[:, :, y::2, x::2][:, :, ::-1, ::-1] for y in (0, 1) for x in (0, 1)])


def _blurred(net, x, kernel, channels, side, pad):
    """The blur on its own: every channel is a grey picture of a batch."""
    x = net.add('Reshape', x, net.ints(channels, 1, side, side))
    x = net.add('Conv', x, net.half(kernel[None, None]), kernel_shape=[4, 4], pads=[pad] * 4)
    side += 2 * pad - 3
    return net.add('Reshape', x, net.ints(1, channels, side, side))


def _gpen(net, w, picture):
    """Append GPEN to `net`. Pictures are 16-bit RGB from -1 to 1."""
    # ── encoder ──────────────────────────────────────────────────────────────
    features, x = [], picture
    for i, (kernel, bias) in enumerate(zip(w.encoder, w.encoder_bias)):
        gain = GAIN if i else 1.0
        if i:
            x = _blurred(net, x, w.blur, kernel.shape[1], w.size >> (i - 1), 2)
        x = net.add('Conv', x, net.half(kernel * gain), net.half(bias), kernel_shape=kernel.shape[2:],
                    strides=[2, 2] if i else [1, 1])
        x = net.add('LeakyRelu', x, alpha=0.2)
        features.append(x)

    # ── style ────────────────────────────────────────────────────────────────
    style = net.add('Reshape', net.cast(x, np.float32), net.ints(1, -1))
    for i, (matrix, bias) in enumerate(zip(w.linear, w.linear_bias)):
        gain = GAIN if i != 1 else 1.0          # the normalisation below removes it
        style = net.add('Gemm', style, net.weight(matrix * gain), net.weight(bias))
        style = net.add('LeakyRelu', style, alpha=0.2)
        if i == 0:
            power = net.add('ReduceMean', net.add('Mul', style, style), axes=[1], keepdims=1)
            style = net.add('Div', style, net.add('Sqrt', net.add('Add', power, net.weight(1e-12))))

    # ── generator ────────────────────────────────────────────────────────────
    convs, styles, noises = iter(w.convs), iter(w.styles), iter(w.noise)
    biases, rgb_biases = list(w.bias), iter(w.rgb_bias)

    def styled(x, side, gain, up=False, rgb=False):
        """The next convolution, scaled by the style, and its bias."""
        kernel, (matrix, bias) = next(convs), next(styles)
        extra = next(rgb_biases).reshape(-1) if rgb else biases[0].reshape(-1)[:kernel.shape[0]]
        scale = net.add('Gemm', style, net.weight(matrix * GAIN), net.weight(bias), transB=1)
        back = None
        if rgb:
            kernel = kernel * gain
        else:
            scale = net.add('Div', scale, net.add('ReduceMax', net.add('Abs', scale), axes=[1], keepdims=1))
            power = (kernel.astype(np.float64) ** 2).sum((2, 3))
            total = net.add('MatMul', net.add('Mul', scale, scale), net.weight(power.T))
            back = net.add('Div', net.weight(gain), net.add('Sqrt', net.add('Add', total, net.weight(1e-8))))
        outs, ins = kernel.shape[:2]
        shuffle = up and ins <= SHUFFLE_BELOW
        if shuffle:
            kernel, up = _as_four_pixels(kernel, w.blur_up), False
            back = net.add('Gather', back, net.ints(*np.tile(np.arange(outs), 4)), axis=1)
        if up:
            kernel = kernel.transpose(1, 0, 2, 3)
        kind = 'ConvTranspose' if up else 'Conv'
        options = {'kernel_shape': kernel.shape[2:], 'strides': [2, 2] if up else [1, 1],
                   'pads': [0 if up else kernel.shape[2] // 2] * 4}
        if kernel.size < ins * side ** 2 + outs * (side * (2 if up or shuffle else 1)) ** 2:
            shapes = [(-1, 1, 1, 1), (1, -1, 1, 1)] if up else [(1, -1, 1, 1), (-1, 1, 1, 1)]
            weights = net.add('Mul', net.weight(kernel), net.add('Reshape', scale, net.ints(*shapes[0])))
            if back:
                weights = net.add('Mul', weights, net.add('Reshape', back, net.ints(*shapes[1])))
            given = [] if up else [net.half(np.tile(extra, 4 if shuffle else 1))]
            x = net.add(kind, x, net.cast(weights, np.float16), *given, **options)
        else:
            x = net.add('Mul', x, net.cast(net.add('Reshape', scale, net.ints(1, -1, 1, 1)), np.float16))
            x, given = net.add(kind, x, net.half(kernel), **options), []
            if back:
                x = net.add('Mul', x, net.cast(net.add('Reshape', back, net.ints(1, -1, 1, 1)), np.float16))
        if shuffle:
            x = net.add('DepthToSpace', x, blocksize=2, mode='DCR')
        elif up:
            x = _blurred(net, x, w.blur_up, outs, side * 2 + 1, 1)
        return x if given else net.add('Add', x, net.half(extra.reshape(1, -1, 1, 1)))

    def activated(x, feature):
        """Joined by the encoder's view at the same size."""
        # The features and the generator both leave out their gain of 1.41.
        bias = biases.pop(0)
        feature = net.add('Mul', feature, net.half(next(noises) * GAIN))
        feature = net.add('Add', feature, net.half(bias[:, bias.shape[1] // 2:]))
        return net.add('LeakyRelu', net.add('Concat', x, feature, axis=1), alpha=0.2)

    side = 4
    x = activated(styled(net.half(w.start), side, 1.0), features[-1])
    rgb = styled(x, side, GAIN, rgb=True)
    grow = net.half(np.repeat(w.blur_up[None, None], 3, 0))
    for feature in features[-2::-1]:
        x = activated(styled(x, side, GAIN, up=True), feature)
        side *= 2
        x = activated(styled(x, side, GAIN), feature)
        rgb = net.add('ConvTranspose', rgb, grow, group=3, kernel_shape=[4, 4], strides=[2, 2], pads=[1] * 4)
        rgb = net.add('Add', rgb, styled(x, side, GAIN, rgb=True))
    return rgb


def _picture_in(net, name):
    """8-bit BGR rows -> RGB planes from -1 to 1."""
    # TensorRT's ONNX parser does not accept Transpose on UInt8 tensors.
    x = net.add('Gather', net.add('Transpose', net.cast(name, np.float32), perm=[0, 3, 1, 2]),
                net.ints(2, 1, 0), axis=1)
    x = net.add('Div', x, net.weight(127.5))
    return net.add('Sub', x, net.weight(1.0))


def _resized(net, x, size, mode):
    return net.add('Resize', x, '', '', net.ints(1, 3, size, size), mode=mode,
                   **({'cubic_coeff_a': -0.75} if mode == 'cubic' else {}))


def _shrunk(net, x, side):
    """Average of whole blocks of pixels, `side` is a number in the graph."""
    block = net.add('Div', net.add('Shape', x, start=2, end=3), side)
    x = net.add('Reshape', x, net.add('Concat', net.ints(1, 3), side, block, side, block, axis=0))
    return net.add('ReduceMean', x, axes=[3, 5], keepdims=0)


def _picture_out(net, x, name):
    """RGB planes from -1 to 1 -> integer-valued float BGR rows."""
    x = net.add('Mul', net.add('Add', net.cast(x, np.float32), net.weight(1.0)), net.weight(127.5))
    x = net.add('Clip', net.add('Round', x), net.weight(0.0), net.weight(255.0))
    x = net.add('Gather', x, net.ints(2, 1, 0), axis=1)
    return net.add('Transpose', x, perm=[0, 2, 3, 1], name=name)


def lean_gpen(model):
    """The same GPEN with 8-bit pictures in and out."""
    w, net = Weights(model), Net()
    face = _picture_in(net, 'face')
    result = net.cast(_gpen(net, w, net.cast(_resized(net, face, w.size, 'cubic'), np.float16)), np.float32)
    result = net.add('Clip', result, net.weight(-1.0), net.weight(1.0))
    _picture_out(net, result, 'result')

    side = net.add('Min', net.add('Shape', face, start=2, end=3), net.ints(MIX_AT))
    missing = net.add('Sub', _shrunk(net, face, side), _shrunk(net, result, side))
    # A gentle blur, or the edges of the swap's own pixels would show.
    tap = np.exp(-np.arange(-1, 2) ** 2 / (2 * 0.5 ** 2))
    blur = np.repeat((np.outer(tap, tap) / tap.sum() ** 2)[None, None], 3, 0)
    missing = net.add('Pad', missing, net.ints(0, 0, 1, 1, 0, 0, 1, 1), mode='edge')
    missing = net.add('Conv', missing, net.weight(blur), group=3, kernel_shape=[3, 3])
    _picture_out(net, net.add('Add', result, _resized(net, missing, w.size, 'linear')), 'detail')
    return net.model([('face', np.uint8, [1, 'side', 'side', 3])],
                     [(name, np.float32, [1, w.size, w.size, 3]) for name in ('result', 'detail')])
