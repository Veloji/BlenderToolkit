"""The reference reader of vmesh@2, a packed mesh file (docs/format/vmesh2.md).

A vmesh@2 file holds the same mesh as a vmesh@1 file: whole numbers in place of floats, each as its difference from the
one before, the bytes of the same weight side by side, which gzip then packs much smaller. unpack(raw) gives the raw bytes
of the vmesh@1 file with the same arrays, bit for bit the same on every reader, or refuses with the code of the first
failing check: mesh_header, mesh_count, mesh_size, mesh_value, mesh_bounds, mesh_index. read(raw) gives the mesh.
Standard library only.
"""

import math
import struct
import sys
from array import array
from itertools import accumulate

from velojimaps.visual import vmesh
from velojimaps.visual.gzipstrict import Refused
from velojimaps.visual.vmesh import COLOUR, INDICES_MAX, MAGIC, TANGENTS, UV1, UV2, VERTICES_MAX

FORMAT = "vmesh@2"
HEADER = 80
BLOCK = 32_768                 # values of one component whose bytes stand together
SHIFT_MAX = 30
WHOLE_MAX = 1 << 24            # every whole number up to it, times a power of two, is a float32
BITS_MIN, BITS_MAX = 2, 16
WIDTH_MAX = 4
SHIFTS, BITS, WIDTHS = 44, 51, 56             # where the header's bytes stand
# The groups of components in the file's order: (first width, components, the flag that brings them; 0: always there)
POSITIONS, NORMALS, TANGENT, TEXCOORDS = (0, 3, 0), (3, 2, 0), (5, 3, TANGENTS), ((8, 2, 0), (10, 2, UV1), (12, 2, UV2))
INDEX = 14
WIDTH_COUNT = 15


def _little(a):
    if sys.byteorder != "little":
        a.byteswap()
    return a


class Header:
    """The 80 bytes, checked as far as they can be without the arrays (mesh_header, then mesh_count)."""

    __slots__ = ("vertices", "indices", "flags", "bounds", "shifts", "bits", "widths")

    def __init__(self, raw):
        if len(raw) < HEADER or raw[:4] != MAGIC:
            raise Refused("mesh_header", "not a vmesh@2 file")
        version, fversion, self.vertices, self.indices, self.flags = struct.unpack_from("<HHIII", raw, 4)
        flags = self.flags
        if version != 2 or fversion != 1 or flags & ~0xF or (flags & UV2 and not flags & UV1):
            raise Refused("mesh_header", "version or flags")
        self.bounds = bytes(raw[20:44])
        self.shifts = raw[SHIFTS:SHIFTS + 7]
        self.bits = raw[BITS:BITS + 2]
        self.widths = raw[WIDTHS:WIDTHS + WIDTH_COUNT]
        if any(raw[BITS + 2:WIDTHS]) or any(raw[WIDTHS + WIDTH_COUNT:HEADER]):
            raise Refused("mesh_header", "pad")
        if self.shifts[0] > SHIFT_MAX or not BITS_MIN <= self.bits[0] <= BITS_MAX:
            raise Refused("mesh_header", "a shift or the normals' bits")
        for k, (_, _, flag) in enumerate(TEXCOORDS):
            pair = self.shifts[1 + 2 * k:3 + 2 * k]
            if max(pair) > (SHIFT_MAX if not flag or flags & flag else 0):
                raise Refused("mesh_header", "a UV's shift")
        if not (BITS_MIN <= self.bits[1] <= BITS_MAX if flags & TANGENTS else self.bits[1] == 0):
            raise Refused("mesh_header", "the tangents' bits")
        for first, count, flag in (POSITIONS, NORMALS, TANGENT, *TEXCOORDS, (INDEX, 1, 0)):
            here = not flag or flags & flag
            if any(not 1 <= w <= WIDTH_MAX if here else w for w in self.widths[first:first + count]):
                raise Refused("mesh_header", "a component's width")
        if not (3 <= self.vertices <= VERTICES_MAX and 3 <= self.indices <= INDICES_MAX) or self.indices % 3:
            raise Refused("mesh_count", f"{self.vertices} vertices, {self.indices} indices")

    def size(self):
        return (HEADER + self.vertices * (sum(self.widths[:INDEX]) + (4 if self.flags & COLOUR else 0))
                + self.indices * self.widths[INDEX])


def _columns(raw, at, count, widths):
    """The components of one group, each an array of its unsigned numbers, and where the group ends."""
    wide = [bytearray(4 * count) for _ in widths]
    for begin in range(0, count, BLOCK):
        n = min(BLOCK, count - begin)
        for k in range(max(widths)):
            for column, width in zip(wide, widths):
                if k < width:
                    column[4 * begin + k:4 * (begin + n):4] = raw[at:at + n]
                    at += n
    return [_little(array("I", bytes(column))) for column in wide], at


def _wrapped(value):
    """A sum as a 32-bit signed number, as every reader keeps it."""
    return ((value + 0x8000_0000) & 0xFFFF_FFFF) - 0x8000_0000


def _numbers(column, most, what):
    """The whole numbers of a component from its zigzag differences, none beyond +-most."""
    total = 0
    out = list(accumulate((z >> 1) ^ -(z & 1) for z in column))
    if min(out) < -most or max(out) > most:                 # never so in a good file; a wrapped sum can come back
        out = [total := _wrapped(total + ((z >> 1) ^ -(z & 1))) for z in column]
        if min(out) < -most or max(out) > most:
            raise Refused("mesh_value", what)
    return out


def _paired(columns, code, size):
    """Components side by side, as vmesh@1 stores them."""
    out = _little(array(code, bytes(size * len(columns) * len(columns[0]))))
    for k, column in enumerate(columns):
        out[k::len(columns)] = array(code, column)
    return _little(out).tobytes()


def _snorm16(numbers, bits):
    """n / (2^(bits-1) - 1) as snorm16, halves away from zero."""
    most = (1 << (bits - 1)) - 1
    if most == 32767:
        return numbers
    of = {n: (abs(n) * 65534 + most) // (2 * most) * (1 if n >= 0 else -1) for n in set(numbers)}
    return [of[n] for n in numbers]


def unpack(raw):
    """The raw bytes of the vmesh@1 file with the same mesh."""
    raw = bytes(raw)
    head = Header(raw)
    if len(raw) != head.size():
        raise Refused("mesh_size", f"{len(raw)} bytes, not {head.size()}")
    nv, flags, at = head.vertices, head.flags, HEADER
    out = [MAGIC, struct.pack("<HHIII", 1, 1, nv, head.indices, flags), head.bounds, bytes(20)]
    bounds = struct.unpack("<6f", head.bounds)
    if not all(map(math.isfinite, bounds)) or any(low > high for low, high in zip(bounds, bounds[3:])):
        raise Refused("mesh_value", "a bound that is not finite, or min over max")

    def group(spec):
        nonlocal at
        columns, at = _columns(raw, at, nv, head.widths[spec[0]:spec[0] + spec[1]])
        return columns

    def floats(spec, shifts, what):
        scales = [2.0 ** -s for s in shifts]
        return [[n * scale for n in _numbers(c, WHOLE_MAX, what)] for c, scale in zip(group(spec), scales)]

    places = floats(POSITIONS, head.shifts[:1] * 3, "a position")
    outside = any(min(c) < low or max(c) > high for c, low, high in zip(places, bounds, bounds[3:]))
    out.append(_paired(places, "f", 4))
    most = (1 << (head.bits[0] - 1)) - 1
    out.append(_paired([_snorm16(_numbers(c, most, "a normal"), head.bits[0]) for c in group(NORMALS)], "h", 2))
    if flags & TANGENTS:
        most = (1 << (head.bits[1] - 1)) - 1
        x, y, sign = group(TANGENT)
        x, y = (_snorm16(_numbers(c, most, "a tangent"), head.bits[1]) for c in (x, y))
        sign = _numbers(sign, 1, "a bitangent sign")
        if min(sign) < 0:
            raise Refused("mesh_value", "a bitangent sign")
        out.append(_paired([x, y, [-32767 if s else 32767 for s in sign], [0] * nv], "h", 2))
    for k, spec in enumerate(TEXCOORDS):
        if not spec[2] or flags & spec[2]:
            out.append(_paired(floats(spec, head.shifts[1 + 2 * k:3 + 2 * k], "a UV"), "f", 4))
    if outside:                                             # every value comes first
        raise Refused("mesh_bounds", "a position outside the bounds")
    if flags & COLOUR:
        columns, at = _columns(raw, at, nv, (1,) * 4)
        green, red, blue, alpha = (bytes(v & 255 for v in accumulate((z >> 1) ^ -(z & 1) for z in c)) for c in columns)
        rgba = bytearray(4 * nv)
        rgba[0::4] = bytes((r + g) & 255 for r, g in zip(red, green))
        rgba[1::4] = green
        rgba[2::4] = bytes((b + g) & 255 for b, g in zip(blue, green))
        rgba[3::4] = alpha
        out.append(bytes(rgba))
    (back,), at = _columns(raw, at, head.indices, head.widths[INDEX:])
    indices, new = [], 0
    for d in back:
        if d > new or new - d >= nv:
            raise Refused("mesh_index", "an index not below the vertex count")
        indices.append(new - d)
        if not d:
            new += 1
    out.append(_little(array("I", indices)).tobytes())
    return b"".join(out)


def read(raw):
    """The mesh, as velojimaps.visual.vmesh gives it."""
    return vmesh.read(unpack(raw))
