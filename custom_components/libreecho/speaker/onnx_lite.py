"""A small ONNX interpreter in numpy, enough for the WeSpeaker ResNet34 model.

Home Assistant OS runs on Alpine (musl), where onnxruntime has no wheels, so
the server-side voiceprint path cannot rely on it. The speaker model is a
plain ResNet (batch norm already folded into its convolutions) followed by
statistics pooling and one linear layer; the handful of operators it uses
are implemented here. When onnxruntime is installed it is used instead, and
the tests check that both give the same voiceprint.

Only the operators and attributes this model uses are supported; anything
else raises ``UnsupportedModel`` when the model is loaded, never mid-request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import struct
from typing import Any

import numpy as np


class UnsupportedModel(ValueError):
    """The model uses something this interpreter does not implement."""


# -- protobuf ---------------------------------------------------------------


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes):
    """Yield (field number, wire type, value) for one message."""
    pos, end = 0, len(buf)
    while pos < end:
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(buf, pos)
        elif wire == 1:
            value = buf[pos : pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = _varint(buf, pos)
            value = buf[pos : pos + length]
            pos += length
        elif wire == 5:
            value = buf[pos : pos + 4]
            pos += 4
        else:
            raise UnsupportedModel(f"protobuf wire type {wire}")
        yield number, wire, value


def _signed(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


def _packed_ints(wire: int, value: Any) -> list[int]:
    if wire == 0:
        return [_signed(value)]
    out, pos = [], 0
    while pos < len(value):
        item, pos = _varint(value, pos)
        out.append(_signed(item))
    return out


_DTYPES = {1: np.float32, 6: np.int32, 7: np.int64, 11: np.float64}


def _tensor(buf: bytes) -> tuple[str, np.ndarray]:
    dims: list[int] = []
    dtype = 1
    name = ""
    raw: bytes | None = None
    floats: list[float] = []
    ints: list[int] = []
    for number, wire, value in _fields(buf):
        if number == 1:
            dims += _packed_ints(wire, value)
        elif number == 2:
            dtype = value
        elif number == 4:
            if wire == 2:
                floats += struct.unpack(f"<{len(value) // 4}f", value)
            else:
                floats.append(struct.unpack("<f", value)[0])
        elif number == 7:
            ints += _packed_ints(wire, value)
        elif number == 8:
            name = value.decode()
        elif number == 9:
            raw = value
    if dtype not in _DTYPES:
        raise UnsupportedModel(f"tensor {name} has data type {dtype}")
    np_type = _DTYPES[dtype]
    if raw is not None:
        array = np.frombuffer(raw, dtype=np.dtype(np_type).newbyteorder("<")).astype(np_type)
    elif floats:
        array = np.array(floats, dtype=np_type)
    else:
        array = np.array(ints, dtype=np_type)
    return name, array.reshape(dims) if dims else array.reshape(())


def _attribute(buf: bytes) -> tuple[str, Any]:
    name = ""
    out: Any = None
    ints: list[int] = []
    floats: list[float] = []
    for number, wire, value in _fields(buf):
        if number == 1:
            name = value.decode()
        elif number == 2:
            out = struct.unpack("<f", value)[0]
        elif number == 3:
            out = _signed(value)
        elif number == 4:
            out = value
        elif number == 5:
            out = _tensor(value)[1]
        elif number == 7:
            floats += (
                list(struct.unpack(f"<{len(value) // 4}f", value))
                if wire == 2
                else [struct.unpack("<f", value)[0]]
            )
        elif number == 8:
            ints += _packed_ints(wire, value)
    if out is None:
        out = ints if ints else floats
    return name, out


@dataclass
class _Node:
    op: str
    inputs: list[str]
    outputs: list[str]
    attrs: dict[str, Any] = field(default_factory=dict)


SUPPORTED = {
    "Add", "Cast", "Concat", "Constant", "Conv", "Div", "Flatten", "Gather",
    "Gemm", "Mul", "ReduceMean", "ReduceProd", "Relu", "Shape", "Sqrt", "Sub",
    "Transpose", "Unsqueeze",
}  # fmt: skip


class Model:
    """A loaded model; ``run(feats)`` returns its first output."""

    def __init__(self, data: bytes) -> None:
        graph = next((v for n, _, v in _fields(data) if n == 7), None)
        if graph is None:
            raise UnsupportedModel("no graph")
        self.nodes: list[_Node] = []
        self.weights: dict[str, np.ndarray] = {}
        self.input = self.output = ""
        for number, _, value in _fields(graph):
            if number == 1:
                node = _Node("", [], [])
                for n, _, v in _fields(value):
                    if n == 1:
                        node.inputs.append(v.decode())
                    elif n == 2:
                        node.outputs.append(v.decode())
                    elif n == 4:
                        node.op = v.decode()
                    elif n == 5:
                        key, attr = _attribute(v)
                        node.attrs[key] = attr
                if node.op not in SUPPORTED:
                    raise UnsupportedModel(f"operator {node.op}")
                self.nodes.append(node)
            elif number == 5:
                name, array = _tensor(value)
                self.weights[name] = array
            elif number == 11 and not self.input:
                name = next(v.decode() for n, _, v in _fields(value) if n == 1)
                if name not in self.weights:
                    self.input = name
            elif number == 12 and not self.output:
                self.output = next(v.decode() for n, _, v in _fields(value) if n == 1)
        for node in self.nodes:
            if node.op == "Conv":
                if node.attrs.get("group", 1) != 1 or any(
                    d != 1 for d in node.attrs.get("dilations", [1, 1])
                ):
                    raise UnsupportedModel("grouped or dilated convolution")

    def run(self, feats: np.ndarray) -> np.ndarray:
        """Run the graph on one input array."""
        values: dict[str, Any] = dict(self.weights)
        values[self.input] = feats.astype(np.float32)
        for node in self.nodes:
            args = [values[name] if name else None for name in node.inputs]
            values[node.outputs[0]] = _OPS[node.op](args, node.attrs)
        return values[self.output]


def _conv(args, attrs):
    x, w = args[0], args[1]
    bias = args[2] if len(args) > 2 else None
    sh, sw = attrs.get("strides", [1, 1])
    pt, pl, pb, pr = attrs.get("pads", [0, 0, 0, 0])
    n, c, h, wd = x.shape
    out_c, _, kh, kw = w.shape
    if pt or pl or pb or pr:
        x = np.pad(x, ((0, 0), (0, 0), (pt, pb), (pl, pr)))
    oh = (x.shape[2] - kh) // sh + 1
    ow = (x.shape[3] - kw) // sw + 1
    if kh == 1 and kw == 1:
        cols = x[:, :, : oh * sh : sh, : ow * sw : sw]
        out = np.einsum("oc,nchw->nohw", w[:, :, 0, 0], cols, optimize=True)
    else:
        # im2col: (n, c*kh*kw, oh*ow) without copying windows one by one.
        s = x.strides
        windows = np.lib.stride_tricks.as_strided(
            x,
            shape=(n, c, kh, kw, oh, ow),
            strides=(s[0], s[1], s[2], s[3], s[2] * sh, s[3] * sw),
            writeable=False,
        )
        cols = windows.reshape(n, c * kh * kw, oh * ow)
        out = np.matmul(w.reshape(out_c, -1), cols).reshape(n, out_c, oh, ow)
    if bias is not None:
        out = out + bias.reshape(1, -1, 1, 1)
    return out.astype(np.float32, copy=False)


def _reduce_mean(args, attrs):
    return np.mean(args[0], axis=tuple(attrs["axes"]), keepdims=bool(attrs.get("keepdims", 1)))


def _gemm(args, attrs):
    a, b = args[0], args[1]
    if attrs.get("transA"):
        a = a.T
    if attrs.get("transB"):
        b = b.T
    out = attrs.get("alpha", 1.0) * (a @ b)
    if len(args) > 2 and args[2] is not None:
        out = out + attrs.get("beta", 1.0) * args[2]
    return out.astype(np.float32, copy=False)


def _flatten(args, attrs):
    x, axis = args[0], attrs.get("axis", 1)
    return x.reshape(int(np.prod(x.shape[:axis])), -1)


_OPS = {
    "Add": lambda a, _: a[0] + a[1],
    "Cast": lambda a, at: a[0].astype(_DTYPES[at["to"]]),
    "Concat": lambda a, at: np.concatenate(a, axis=at["axis"]),
    "Constant": lambda _, at: at["value"],
    "Conv": _conv,
    "Div": lambda a, _: a[0] / a[1],
    "Flatten": _flatten,
    "Gather": lambda a, at: np.take(a[0], a[1], axis=at.get("axis", 0)),
    "Gemm": _gemm,
    "Mul": lambda a, _: a[0] * a[1],
    "ReduceMean": _reduce_mean,
    "ReduceProd": lambda a, at: np.prod(a[0], keepdims=bool(at.get("keepdims", 1))),
    "Relu": lambda a, _: np.maximum(a[0], 0),
    "Shape": lambda a, _: np.array(a[0].shape, dtype=np.int64),
    "Sqrt": lambda a, _: np.sqrt(a[0]),
    "Sub": lambda a, _: a[0] - a[1],
    "Transpose": lambda a, at: np.transpose(a[0], at["perm"]),
    "Unsqueeze": lambda a, _: np.expand_dims(a[0], tuple(int(i) for i in np.atleast_1d(a[1]))),
}
