"""The splat writer: PLY rows to vspl@1 files (FV/VISUAL.md section 2).

- read_ply: a binary little-endian PLY of float32 properties, read by name (the 14 the recipe uses; others ignored).
- convert: section 2.5's recipe, operation by operation in binary32, which repeats the splat plugin's editor import of
  0.38: positions (z, x, -y); the rotation made unit twice (the PLY's own length, then FQuat4f::GetNormalized) and
  stored as four snorm16 by Unreal's RoundToInt; the three scales exp(s) x 100 cm in the order (2, 0, 1) as halves
  rounded to nearest even; the colour 0.5 + 0.2820948 f_dc to the power 2.2 and the alpha 1 / (1 + exp(-opacity)),
  x 255, clamped, truncated, in memory order B, G, R, A. exp and pow are computed in binary64 and rounded to binary32.
- level_files: one detail level to its vspl@1 files: the checks the writer makes (no splat, a position that is not
  finite, a scale over the cap or not finite), then at most 500,000 splats a file, a larger level cut in Morton order
  (section 2.4).
"""

import json
import os
import struct

import numpy as np

from velojimaps import limits
from velojimaps_visual import VisualError

F32 = np.float32
MAGIC = b"VSPL"
LAYOUT = 32
VERSION = 1
HEADER_BYTES = 96
SPLATS_PER_FILE_MAX = limits.SPLATS_PER_FILE_MAX
PLY_PROPERTIES = ("x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2",
                  "rot_0", "rot_1", "rot_2", "rot_3")
PLY_HEADER_MAX = 64 * 1024
LIMITS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "spec", "visual_limits.json")


def scale_cap_cm(path=LIMITS_FILE):
    """The splat scale cap in centimetres, splatScaleMaxCm of spec/visual_limits.json (one cap for every map)."""
    with open(path, "rb") as handle:
        data = handle.read(64 * 1024 + 1)
    if len(data) > 64 * 1024:
        raise ValueError(f"{path} is larger than 64 KiB")
    return json.loads(data.decode("ascii"))["limits"]["splatScaleMaxCm"]


def cap_half(cap_cm):
    """The bits of the largest finite half-float not above cap_cm: a scale half passes when its bits are at most this
    (a half's bits order like its value while the sign bit is 0; infinity and NaN are above every finite half)."""
    with np.errstate(over="ignore"):
        bits = int(np.array([cap_cm], np.float64).astype(np.float16).view(np.uint16)[0])
    if bits >= 0x7C00 or float(np.array([bits], np.uint16).view(np.float16)[0]) > cap_cm:
        bits -= 1
    return min(bits, 0x7BFF)


# --- PLY ---

def _bad_ply(detail):
    return VisualError("splat_file_format", detail)


def ply_header(data):
    """Validate the bounded header. Return the vertex count, property names and body offset."""
    end = data.find(b"end_header\n", 0, PLY_HEADER_MAX)
    if not data.startswith(b"ply\n") or end < 0:
        raise _bad_ply("not a PLY header ending in end_header")
    lines = data[:end].decode("ascii", "replace").split("\n")[1:-1]
    count = None
    names = []
    seen_format = False
    for line in lines:
        words = line.split(" ")
        if words[0] in ("comment", "obj_info"):
            continue
        if words[0] == "format":
            if words[1:] != ["binary_little_endian", "1.0"] or seen_format:
                raise _bad_ply("only binary_little_endian 1.0")
            seen_format = True
        elif words[0] == "element":
            if count is not None or len(words) != 3 or words[1] != "vertex" or not words[2].isdigit():
                raise _bad_ply("one element, vertex, with its count")
            count = int(words[2])
        elif words[0] == "property":
            if count is None or len(words) != 3 or words[1] not in ("float", "float32"):
                raise _bad_ply("float32 properties of the vertex element only")
            if words[2] in names:
                raise _bad_ply(f"property {words[2]} twice")
            names.append(words[2])
        else:
            raise _bad_ply(f"unknown header line {line[:40]!r}")
    if not seen_format or count is None:
        raise _bad_ply("no format or no vertex element")
    missing = [p for p in PLY_PROPERTIES if p not in names]
    if missing:
        raise _bad_ply("missing " + ", ".join(missing))
    return count, names, end + len(b"end_header\n")


def read_ply(data):
    """The rows (N, 14) float32 of a binary little-endian PLY, columns in PLY_PROPERTIES order."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("read_ply takes bytes")
    data = bytes(data)
    count, names, offset = ply_header(data)
    body = memoryview(data)[offset:]
    if len(body) != 4 * len(names) * count:
        raise _bad_ply(f"{len(body)} bytes of data, not {4 * len(names) * count}")
    table = np.frombuffer(body, "<f4").reshape(count, len(names))
    return np.ascontiguousarray(table[:, [names.index(p) for p in PLY_PROPERTIES]]).astype(F32)


def write_ply(rows):
    """A binary little-endian PLY of the rows (N, 14), properties in PLY_PROPERTIES order (for made-up sets)."""
    rows = np.ascontiguousarray(rows, dtype=F32)
    head = (f"ply\nformat binary_little_endian 1.0\nelement vertex {len(rows)}\n"
            + "".join(f"property float {p}\n" for p in PLY_PROPERTIES) + "end_header\n")
    return head.encode("ascii") + rows.astype("<f4").tobytes()


# --- the recipe (section 2.5) ---

def convert(rows):
    """positions (N, 3) float32, packed (N, 4) uint32, colours (N, 4) uint8 of PLY rows (N, 14)."""
    r = np.ascontiguousarray(rows, dtype=F32)
    if r.ndim != 2 or r.shape[1] != len(PLY_PROPERTIES):
        raise ValueError("rows must be (N, 14)")
    n = len(r)
    pos = np.stack([r[:, 2], r[:, 0], -r[:, 1]], 1)                              # step 2
    with np.errstate(all="ignore"):
        x, y, z, w = -r[:, 13], -r[:, 11], r[:, 12], r[:, 10]                    # step 3
        length = np.sqrt(((x * x + y * y) + z * z) + w * w)
        q = np.stack([x / length, y / length, z / length, w / length], 1)
        qq = q * q                                                               # step 4, the SSE path
        s = (qq[:, 0] + qq[:, 1]) + (qq[:, 2] + qq[:, 3])
        unit = s >= F32(1e-8)
        q = q * (F32(1) / np.sqrt(s))[:, None]
        q[~unit] = np.array([0, 0, 0, 1], F32)
        f = np.clip(q, F32(-1), F32(1)) * F32(32767)                             # step 5
        t = (f + f) + F32(0.5)
        snorm = (np.rint(t).astype(np.int64) >> 1).astype(np.int16).view(np.uint16).astype(np.uint32)
        e = np.exp(r[:, [9, 7, 8]].astype(np.float64)).astype(F32)               # step 6
        cm = F32(100) * e
        cm = np.where(cm >= F32(0), cm, F32(0))
        halves = cm.astype(np.float16).view(np.uint16).astype(np.uint32)
        c = F32(0.5) + F32(0.2820948) * r[:, 3:6]                                # step 7
        lin = np.power(c.astype(np.float64), np.float64(F32(2.2))).astype(F32)
        rgb = np.clip(lin * F32(255), F32(0), F32(255))
        rgb = np.where(np.isnan(rgb), F32(0), rgb).astype(np.uint8)
        ea = np.exp(-r[:, 6].astype(np.float64)).astype(F32)
        a = np.clip(F32(1) / (F32(1) + ea) * F32(255), F32(0), F32(255))
        a = np.where(np.isnan(a), F32(0), a).astype(np.uint8)
    packed = np.empty((n, 4), np.uint32)
    packed[:, 0] = snorm[:, 0] | (snorm[:, 1] << 16)
    packed[:, 1] = snorm[:, 2] | (snorm[:, 3] << 16)
    packed[:, 2] = halves[:, 0] | (halves[:, 1] << 16)
    packed[:, 3] = halves[:, 2]
    colours = np.stack([rgb[:, 2], rgb[:, 1], rgb[:, 0], a], 1)
    return pos, packed, colours


# --- the split (section 2.4) ---

def _spread(v):
    """The 21 low bits of v, one every third bit."""
    v = v & np.uint64(0x1FFFFF)
    for shift, mask in ((32, 0x1F00000000FFFF), (16, 0x1F0000FF0000FF), (8, 0x100F00F00F00F00F),
                        (4, 0x10C30C30C30C30C3), (2, 0x1249249249249249)):
        v = (v | (v << np.uint64(shift))) & np.uint64(mask)
    return v


def morton_order(pos):
    """The splats' order for cutting a level into parts: their 63-bit Morton codes on the level's bounds, quantised to
    21 bits an axis in binary64, x in bit 3k, y in 3k + 1, z in 3k + 2; ties by row number."""
    p = pos.astype(np.float64)
    lo, hi = p.min(0), p.max(0)
    code = np.zeros(len(p), np.uint64)
    for axis in range(3):
        if hi[axis] == lo[axis]:
            continue
        quant = np.floor((p[:, axis] - lo[axis]) * 2.0 ** 21 / (hi[axis] - lo[axis]))
        quant = np.minimum(quant, 2 ** 21 - 1).astype(np.uint64)
        code |= _spread(quant) << np.uint64(axis)
    return np.argsort(code, kind="stable")


# --- the file ---

def encode(pos, packed, colours):
    """The raw bytes of one vspl@1 file: the 96-byte header with tight bounds, then the three arrays."""
    n = len(pos)
    if not 1 <= n <= SPLATS_PER_FILE_MAX:
        raise VisualError("splat_count", f"{n} splats in one file")
    bounds = np.concatenate([pos.min(0), pos.max(0)]).astype("<f4").tobytes()
    head = MAGIC + struct.pack("<HHI", LAYOUT, VERSION, n) + bounds + bytes(HEADER_BYTES - 36)
    return (head + np.ascontiguousarray(pos).astype("<f4").tobytes()
            + np.ascontiguousarray(packed).astype("<u4").tobytes()
            + np.ascontiguousarray(colours).astype("u1").tobytes())


def check(pos, packed, cap_cm=None):
    """The writer's refusals for converted splats (the codes a reader gives for the file it would write)."""
    if len(pos) == 0:
        raise VisualError("splat_count", "a level without splats")
    if not np.isfinite(pos).all():
        raise VisualError("splat_position_value", "a position that is not finite")
    top = cap_half(scale_cap_cm() if cap_cm is None else cap_cm)
    halves = np.stack([packed[:, 2] & 0xFFFF, packed[:, 2] >> 16, packed[:, 3]], 1)
    if (halves > top).any():
        raise VisualError("splat_scale_value", "a scale over the cap or not finite")


def level_files(rows, cap_cm=None):
    """The raw bytes of the vspl@1 files of one detail level, in order: one file for at most 500,000 splats in row
    order, else parts of 500,000 in Morton order, the last part holding the rest."""
    pos, packed, colours = convert(rows)
    check(pos, packed, cap_cm)
    if len(pos) <= SPLATS_PER_FILE_MAX:
        return [encode(pos, packed, colours)]
    order = morton_order(pos)
    parts = []
    for start in range(0, len(order), SPLATS_PER_FILE_MAX):
        part = order[start:start + SPLATS_PER_FILE_MAX]
        parts.append(encode(pos[part], packed[part], colours[part]))
    return parts


def file_positions(raw):
    """The float positions (N, 3) of one vspl@1 file the writer wrote (for the index's core box)."""
    n = struct.unpack_from("<I", raw, 8)[0]
    return np.frombuffer(raw, "<f4", count=3 * n, offset=HEADER_BYTES).reshape(n, 3)


def file_count(raw):
    """N of one vspl@1 file."""
    return struct.unpack_from("<I", raw, 8)[0]
