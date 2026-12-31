"""The reader of vmesh@2 with numpy: the bytes and the refusals of velojimaps.visual.vmesh2.unpack, ten times
sooner. A large map has millions of packed vertices, and a build is checked before it takes the place of the last one.
"""

import struct

import numpy as np

from velojimaps.visual import vmesh2
from velojimaps.visual.gzipstrict import Refused
from velojimaps.visual.vmesh import COLOUR, MAGIC, TANGENTS
from velojimaps_visual import pack2


def _columns(raw, at, count, widths):
    """The components of one group, each an array of its unsigned numbers, and where the group ends."""
    wide = [np.zeros((count, 4), np.uint8) for _ in widths]
    for begin in range(0, count, vmesh2.BLOCK):
        n = min(vmesh2.BLOCK, count - begin)
        for k in range(max(widths)):
            for column, width in zip(wide, widths):
                if k < width:
                    column[begin:begin + n, k] = np.frombuffer(raw, np.uint8, n, at)
                    at += n
    return [column.view("<u4").ravel() for column in wide], at


def _sums(column, dtype):
    """The numbers from their zigzag differences, wrapping as the format says."""
    return np.cumsum((column >> 1).astype(dtype) ^ -(column & 1).astype(dtype), dtype=dtype)


def _numbers(column, most, what):
    out = _sums(column, np.int32)
    if out.min() < -most or out.max() > most:
        raise Refused("mesh_value", what)
    return out


def unpack(raw):
    """The raw bytes of the vmesh@1 file with the same mesh."""
    raw = bytes(raw)
    head = vmesh2.Header(raw)
    if len(raw) != head.size():
        raise Refused("mesh_size", f"{len(raw)} bytes, not {head.size()}")
    nv, flags, at = head.vertices, head.flags, vmesh2.HEADER
    out = [MAGIC, struct.pack("<HHIII", 1, 1, nv, head.indices, flags), head.bounds, bytes(20)]
    bounds = np.frombuffer(head.bounds, "<f4")
    if not np.isfinite(bounds).all() or (bounds[:3] > bounds[3:]).any():
        raise Refused("mesh_value", "a bound that is not finite, or min over max")

    def group(spec):
        nonlocal at
        columns, at = _columns(raw, at, nv, head.widths[spec[0]:spec[0] + spec[1]])
        return columns

    def floats(spec, shifts, what):
        return np.stack([np.ldexp(_numbers(c, vmesh2.WHOLE_MAX, what).astype("<f4"), -s)
                         for c, s in zip(group(spec), shifts)], 1)

    def pairs(columns, bits, what):
        most = (1 << (bits - 1)) - 1
        return pack2.pairs_of(np.stack([_numbers(c, most, what) for c in columns], 1).astype(np.int64), bits)

    places = floats(vmesh2.POSITIONS, head.shifts[:1] * 3, "a position")
    out.append(places)
    out.append(pairs(group(vmesh2.NORMALS), head.bits[0], "a normal").astype("<i2"))
    if flags & TANGENTS:
        x, y, sign = group(vmesh2.TANGENT)
        tangents = np.zeros((nv, 4), "<i2")
        tangents[:, :2] = pairs((x, y), head.bits[1], "a tangent")
        sign = _numbers(sign, 1, "a bitangent sign")
        if sign.min() < 0:
            raise Refused("mesh_value", "a bitangent sign")
        tangents[:, 2] = 32767 - 65534 * sign
        out.append(tangents)
    for k, spec in enumerate(vmesh2.TEXCOORDS):
        if not spec[2] or flags & spec[2]:
            out.append(floats(spec, head.shifts[1 + 2 * k:3 + 2 * k], "a UV"))
    if (places.min(0) < bounds[:3]).any() or (places.max(0) > bounds[3:]).any():      # every value comes first
        raise Refused("mesh_bounds", "a position outside the bounds")
    if flags & COLOUR:
        columns, at = _columns(raw, at, nv, (1,) * 4)
        green, red, blue, alpha = (_sums(c, np.uint8) for c in columns)
        out.append(np.stack([red + green, green, blue + green, alpha], 1))
    (back,), at = _columns(raw, at, head.indices, head.widths[vmesh2.INDEX:])
    fresh = back == 0
    new = np.cumsum(fresh) - fresh                           # how many vertices came before each index
    if (back > new).any() or (new - back >= nv).any():
        raise Refused("mesh_index", "an index not below the vertex count")
    out.append((new - back).astype("<u4"))
    return b"".join(part if isinstance(part, bytes) else part.tobytes() for part in out)
