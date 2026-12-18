"""The reference reader of vspl@1, one splat file (FV/VISUAL.md section 2): the checks of section 2.3 in their order.

read(raw) takes the raw (decoded) bytes and gives the splats' arrays, or refuses with the code of the first failing
check: splat_header, splat_version, splat_count, splat_size, splat_header_value, splat_reserved,
splat_position_value, splat_position_bounds, splat_rotation_zero, splat_rotation_value, splat_pad,
splat_scale_value. The scale cap is splatScaleMaxCm of spec/visual_limits.json, one cap for every map.
Standard library only.
"""

import math
import struct
import sys
from array import array

from velojimaps import limits
from velojimaps.visual.gzipstrict import Refused, load_limits

MAGIC = b"VSPL"
HEADER = 96
SPLATS_MAX = limits.SPLATS_PER_FILE_MAX
HALF_MAX = 0x7BFF


def cap_half(cap_cm):
    """The bits of the largest finite half-float not above cap_cm (a scale half passes when its bits are at most
    this: a half's bits order like its value while the sign bit is 0)."""
    try:
        bits = struct.unpack("<H", struct.pack("<e", float(cap_cm)))[0]
    except OverflowError:
        return HALF_MAX
    if struct.unpack("<e", struct.pack("<H", bits))[0] > cap_cm:
        bits -= 1
    return min(bits, HALF_MAX)


CAP_HALF = cap_half(load_limits()["splatScaleMaxCm"])


def _native(a):
    if sys.byteorder != "little":
        a.byteswap()
    return a


class Splats:
    """One vspl@1 file's content: count, bounds ((min x, y, z), (max x, y, z)), positions (array 'f', x y z per
    splat), packed (array 'I', four words per splat), colours (bytes, B G R A per splat)."""

    __slots__ = ("count", "bounds", "positions", "packed", "colours")

    def __init__(self, count, bounds, positions, packed, colours):
        self.count = count
        self.bounds = bounds
        self.positions = positions
        self.packed = packed
        self.colours = colours


def read(raw, cap=None):
    raw = bytes(raw)
    top = CAP_HALF if cap is None else cap
    if len(raw) < HEADER or raw[:4] != MAGIC:
        raise Refused("splat_header", "not a vspl@1 file")
    layout, version, n = struct.unpack_from("<HHI", raw, 4)
    if layout != 32 or version != 1:
        raise Refused("splat_version", f"layout {layout}, version {version}")
    if not 1 <= n <= SPLATS_MAX:
        raise Refused("splat_count", f"{n} splats")
    if len(raw) != HEADER + 32 * n:
        raise Refused("splat_size", f"{len(raw)} bytes, not {HEADER + 32 * n}")
    bounds = struct.unpack_from("<6f", raw, 12)
    lo, hi = bounds[:3], bounds[3:]
    if not all(math.isfinite(v) for v in bounds) or any(lo[a] > hi[a] for a in range(3)):
        raise Refused("splat_header_value", "the bounds")
    if any(raw[36:HEADER]):
        raise Refused("splat_reserved", "bytes 36 to 95")
    o = HEADER
    positions = _native(array("f", raw[o:o + 12 * n]))
    if not all(map(math.isfinite, positions)):
        raise Refused("splat_position_value", "a position that is not finite")
    for a in range(3):
        column = positions[a::3]
        if min(column) < lo[a] or max(column) > hi[a]:
            raise Refused("splat_position_bounds", "a position outside the bounds")
    o += 12 * n
    words = _native(array("I", raw[o:o + 16 * n]))
    halves = _native(array("H", raw[o:o + 16 * n]))
    if any(not (x | y) for x, y in zip(words[0::4], words[1::4])):
        raise Refused("splat_rotation_zero", "a rotation of four zeros")
    if any(0x8000 in halves[k::8] for k in range(4)):
        raise Refused("splat_rotation_value", "a rotation value of -32768")
    if any(halves[7::8]):
        raise Refused("splat_pad", "the high 16 bits of Packed[3]")
    if any(max(halves[k::8]) > top for k in (4, 5, 6)):
        raise Refused("splat_scale_value", "a scale that is negative, not finite or over the cap")
    o += 16 * n
    return Splats(n, (tuple(lo), tuple(hi)), positions, words, raw[o:o + 4 * n])
