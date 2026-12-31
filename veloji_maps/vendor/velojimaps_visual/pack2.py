"""The writer of vmesh@2 (docs/format/vmesh2.md): the raw bytes of a vmesh@1 file, packed.

Nothing is lost where the numbers lie on a grid already, as the mesh writer leaves them (velojimaps_visual.lean). A set of
floats on no grid is rounded to the finest one the format has for it, half a float32 step of its largest number.
"""

import struct

import numpy as np

from velojimaps.visual import vmesh, vmesh2
from velojimaps.visual.vmesh import COLOUR, TANGENTS, UV1, UV2
from velojimaps_visual import VisualError

MIN_APP = "0.44"               # the first app that reads the format; the ones before leave these meshes out
NORMAL_BITS = (10, 12, 16)     # tried in this order: the first that gives back every stored number


def _shift(values):
    """The smallest shift that makes every value whole, or the largest that keeps them within the format's whole numbers."""
    values = np.asarray(values, np.float64)
    most = float(np.abs(values).max())
    cap = vmesh2.SHIFT_MAX if most == 0 else min(vmesh2.SHIFT_MAX, int(np.floor(24 - np.log2(most))))
    if cap < 0:
        raise VisualError("mesh_value", "a number beyond 16,777,216, the largest the packed format holds")
    low, high = 0, cap
    while low < high:
        mid = (low + high) // 2
        scaled = np.ldexp(values, mid)
        if (scaled == np.rint(scaled)).all():
            high = mid
        else:
            low = mid + 1
    return low


def _whole(values, shift):
    return np.rint(np.ldexp(np.asarray(values, np.float64), shift)).astype(np.int64)


def numbers_of(pairs, bits):
    """The nearest whole numbers of `bits` bits to octahedral snorm16 pairs."""
    pairs = np.asarray(pairs, np.int64)
    most = (1 << (bits - 1)) - 1
    return np.sign(pairs) * ((np.abs(pairs) * 2 * most + 32767) // 65534)


def pairs_of(numbers, bits):
    """The snorm16 pairs a reader gives for them."""
    most = (1 << (bits - 1)) - 1
    return np.sign(numbers) * ((np.abs(numbers) * 65534 + most) // (2 * most))


def _snorm(pairs):
    """(numbers, bits) of octahedral snorm16 pairs."""
    for bits in NORMAL_BITS:
        n = numbers_of(pairs, bits)
        if (pairs_of(n, bits) == pairs).all():
            return n, bits
    raise ValueError("a normal of -32768")


def _zigzag(numbers):
    d = np.diff(numbers, prepend=0)
    return ((d << 1) ^ (d >> 63)).astype(np.uint32)


def _width(z):
    return max(1, (int(z.max()).bit_length() + 7) // 8)


def _planes(columns, widths):
    parts = [c.astype("<u4").view(np.uint8).reshape(-1, 4) for c in columns]
    out = []
    for begin in range(0, len(columns[0]), vmesh2.BLOCK):
        for k in range(max(widths)):
            out += [part[begin:begin + vmesh2.BLOCK, k].tobytes() for part, w in zip(parts, widths) if k < w]
    return b"".join(out)


def pack(raw):
    """The raw bytes of the vmesh@2 file of a vmesh@1 file's mesh (its vertices in the order of their first use)."""
    m = vmesh.read(raw)
    nv = m.vertices
    index = np.frombuffer(m.indices, np.uint32).astype(np.int64)
    used, first = np.unique(index, return_index=True)
    order = np.concatenate([used[np.argsort(first, kind="stable")], np.setdiff1d(np.arange(nv), used)])
    rank = np.empty(nv, np.int64)
    rank[order] = np.arange(nv)
    index = rank[index]

    def rows(values, width, dtype):
        return np.frombuffer(values, dtype).reshape(nv, width)[order]

    shifts, bits, widths = bytearray(7), bytearray(2), bytearray(vmesh2.WIDTH_COUNT)
    body = []

    def group(spec, columns):
        z = [_zigzag(c) for c in columns]
        widths[spec[0]:spec[0] + spec[1]] = own = bytes(_width(c) for c in z)
        body.append(_planes(z, own))

    positions = rows(m.positions, 3, np.float32)
    shifts[0] = _shift(positions)
    places = _whole(positions, shifts[0])
    stored = np.ldexp(places.astype(np.float64), -shifts[0]).astype("<f4")
    group(vmesh2.POSITIONS, places.T)
    normals, bits[0] = _snorm(rows(m.normals, 2, np.int16))
    group(vmesh2.NORMALS, normals.T)
    if m.flags & TANGENTS:
        t = rows(m.tangents, 4, np.int16)
        pair, bits[1] = _snorm(t[:, :2])
        group(vmesh2.TANGENT, [*pair.T, (t[:, 2] < 0).astype(np.int64)])
    for k, (spec, uv) in enumerate(zip(vmesh2.TEXCOORDS, (m.uv0, m.uv1, m.uv2))):
        if uv is not None:
            uv = rows(uv, 2, np.float32)
            for a in range(2):
                shifts[1 + 2 * k + a] = _shift(uv[:, a])
            group(spec, [_whole(uv[:, a], shifts[1 + 2 * k + a]) for a in range(2)])
    if m.flags & COLOUR:
        r, g, b, a = rows(m.colours, 4, np.uint8).astype(np.int64).T
        z = []
        for c in (g, r - g, b - g, a):
            d = np.diff(c, prepend=0).astype(np.int8).astype(np.int64)
            z.append(((d << 1) ^ (d >> 63)) & 255)
        body.append(_planes(z, (1,) * 4))
    highest = np.maximum.accumulate(np.concatenate([[-1], index[:-1]])) + 1
    back = (highest - index).astype(np.uint32)
    widths[vmesh2.INDEX] = _width(back)
    body.append(_planes([back], widths[vmesh2.INDEX:]))
    bounds = np.concatenate([stored.min(0), stored.max(0)]).astype("<f4").tobytes()
    head = (vmesh.MAGIC + struct.pack("<HHIII", 2, 1, nv, len(index), m.flags) + bounds
            + bytes(shifts) + bytes(bits) + bytes(3) + bytes(widths))
    return head + bytes(vmesh2.HEADER - len(head)) + b"".join(body)
