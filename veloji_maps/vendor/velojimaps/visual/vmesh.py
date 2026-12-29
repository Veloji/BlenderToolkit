"""The reference reader of vmesh@1, one mesh file (FV/VISUAL.md section 3): the checks of section 3.3 in their order.

read(raw) takes the raw (decoded) bytes and gives the mesh's arrays, or refuses with the code of the first failing
check: mesh_header, mesh_count, mesh_size, mesh_value, mesh_bounds, mesh_pad, mesh_index. Octahedral normals and
tangents, signs and colour bytes are valid for any bits. Standard library only.
"""

import math
import struct
import sys
from array import array

from velojimaps import limits
from velojimaps.visual.gzipstrict import Refused

MAGIC = b"VMSH"
HEADER = 64
UV1, COLOUR, TANGENTS, UV2 = 1, 2, 4, 8
VERTICES_MAX = limits.MESH_VERTICES_MAX
INDICES_MAX = limits.MESH_INDICES_MAX


def _native(a):
    if sys.byteorder != "little":
        a.byteswap()
    return a


class Mesh:
    """One vmesh@1 file's content: vertices, flags, bounds, and the arrays (array 'f' positions, uv0, uv1, uv2;
    array 'h' normals, tangents; bytes colours; array 'I' indices); an absent array is None."""

    __slots__ = ("vertices", "flags", "bounds", "positions", "normals", "tangents", "uv0", "uv1", "uv2", "colours",
                 "indices")

    def __init__(self, **values):
        for key in self.__slots__:
            setattr(self, key, values.get(key))


def size_of(nv, ni, flags):
    t, u, v, c = (flags >> 2) & 1, flags & 1, (flags >> 3) & 1, (flags >> 1) & 1
    return HEADER + nv * (12 + 4 + 8 * t + 8 + 8 * u + 8 * v + 4 * c) + 4 * ni


def read(raw):
    raw = bytes(raw)
    if len(raw) < HEADER or raw[:4] != MAGIC:
        raise Refused("mesh_header", "not a vmesh@1 file")
    version, fversion, nv, ni, flags = struct.unpack_from("<HHIII", raw, 4)
    if version != 1 or fversion != 1 or flags & ~0xF or (flags & UV2 and not flags & UV1) or any(raw[44:HEADER]):
        raise Refused("mesh_header", "version, flags or pad")
    if not (3 <= nv <= VERTICES_MAX and 3 <= ni <= INDICES_MAX) or ni % 3:
        raise Refused("mesh_count", f"{nv} vertices, {ni} indices")
    if len(raw) != size_of(nv, ni, flags):
        raise Refused("mesh_size", f"{len(raw)} bytes, not {size_of(nv, ni, flags)}")
    bounds = struct.unpack_from("<6f", raw, 20)
    o = HEADER

    def take(code, per, size):
        nonlocal o
        part = _native(array(code, raw[o:o + per * size * nv]))
        o += per * size * nv
        return part

    positions = take("f", 3, 4)
    normals = take("h", 2, 2)
    tangents = take("h", 4, 2) if flags & TANGENTS else None
    uv0 = take("f", 2, 4)
    uv1 = take("f", 2, 4) if flags & UV1 else None
    uv2 = take("f", 2, 4) if flags & UV2 else None
    colours = None
    if flags & COLOUR:
        colours = raw[o:o + 4 * nv]
        o += 4 * nv
    indices = _native(array("I", raw[o:o + 4 * ni]))
    lo, hi = bounds[:3], bounds[3:]
    finite = all(map(math.isfinite, bounds)) and all(lo[a] <= hi[a] for a in range(3))
    for part in (positions, uv0, uv1, uv2):
        if part is not None and not all(map(math.isfinite, part)):
            finite = False
    if not finite:
        raise Refused("mesh_value", "a bound, position or UV that is not finite, or min over max")
    for a in range(3):
        column = positions[a::3]
        if min(column) < lo[a] or max(column) > hi[a]:
            raise Refused("mesh_bounds", "a position outside the bounds")
    if tangents is not None and any(tangents[3::4]):
        raise Refused("mesh_pad", "a tangent's pad bytes")
    if max(indices) >= nv:
        raise Refused("mesh_index", "an index not below the vertex count")
    return Mesh(vertices=nv, flags=flags, bounds=(tuple(lo), tuple(hi)), positions=positions, normals=normals,
                tangents=tangents, uv0=uv0, uv1=uv1, uv2=uv2, colours=colours, indices=indices)


def check_shadow_uv(decoded, name):
    """UV0 may tile. The baked shadow must have a separate, bounded UV1 on every part."""
    if decoded.uv1 is None or any(x < 0 or x > 1 for x in decoded.uv1):
        raise Refused("mesh_value", f"{name}: mat.baked@1 requires UV1 within 0..1 on every part")


def check_billboard(decoded, name):
    """UV1 is a signed horizontal offset in metres, not normalized texture coordinates."""
    if decoded.uv1 is None or decoded.colours is None:
        raise Refused("mesh_value", f"{name}: mat.billboard@1 requires UV1 and RGBA on every part")
    offsets = iter(decoded.uv1)
    if any(east * east + north * north > 16.0 ** 2 for east, north in zip(offsets, offsets)):
        raise Refused("mesh_value", f"{name}: billboard offsets must be at most 16 m long")
