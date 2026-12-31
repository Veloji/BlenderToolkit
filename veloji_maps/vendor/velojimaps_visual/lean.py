"""Lean meshes: every number of a mesh file as fine as the app can show it, and no finer. Always on: a free float32 costs
all its bits in a download, and most of them are finer than a pixel.

- Tangents only for the materials with a normal map, and for a key this table does not know.
- UV0 and UV1 on an eighth of a texel of the picture they map, where they map one. A side that is no power of two counts
  as the next one. Metres (the offsets of leaves, the walls of a building, the road's own UVs) stay as they are.
- Normals of 10 bits (within 0.2 degrees) on photos; the ground, the horizon and walls keep 16.
- Positions on a grid of 1/65536 m in the map. A coarser one shows: at 1/16384 m a few layers of grass change places.
  It is coarser only where a mesh reaches more than 256 m from its placement, as a whole number of steps has 24 bits.
- An unturned mesh of true size stands on whole metres. The grids of two such meshes are then one grid, and a border they
  share comes out at the same places in both. An axis moves to the middle of its mesh only if it reaches too far for the
  finest grid that mesh can have: every digit of a placement counts towards the index's size.
- A triangle thinner than two steps may come out flat or turned over. Nothing opens there: its corners move with those of
  the triangles beside it.
"""

import numpy as np

from velojimaps_visual import VisualError, pack2

STEP_BITS = 16                 # 1/65536 m
REACH_M = 256.0
WHOLE_BITS = 24
METRE_UM = 1_000_000
UNTURNED = {"rotE9": [1_000_000_000, 0, 0, 0], "scalePpb": 1_000_000_000}
AXES = ("eastUm", "northUm", "upUm")

# The materials without a normal map: the pictures UV0 and UV1 map, and the bits of a normal
KNOWN = {
    "mat.baked@1": ("photo", "shadow", 10),
    "mat.billboard@1": ("photo", None, 10),
    "mat.building@1": (None, None, 16),
    "mat.far@1": (None, None, 16),
    "mat.foliage@1": ("photo", None, 10),
    "mat.ground@1": ("photo", None, 16),
    "mat.plain@1": (None, None, 10),
    "mat.repeat@1": ("photo", None, 10),
}
EXACT = {"tangents": True, "normalBits": 16, "uv0": [], "uv1": []}


def recipe(key, sizes=None):
    """What to keep of a mesh with this material. sizes: (width, height) of its pictures by slot."""
    if key not in KNOWN:
        return EXACT
    photo, shadow, bits = KNOWN[key]

    def shifts(slot):
        return [(8 * side - 1).bit_length() for side in sizes[slot]] if slot in (sizes or {}) else []

    return {"tangents": False, "normalBits": bits, "uv0": shifts(photo), "uv1": shifts(shadow)}


def recipes(materials, size):
    """The recipe of each of a scenery's materials, by its name. size(picture) gives a picture's width and height."""
    out = {}
    for name, material in materials.items():
        mapped = KNOWN.get(material["key"], ())[:2]
        out[name] = recipe(material["key"], {slot: size(picture) for slot, picture in material["textures"].items()
                                             if slot in mapped})
    return out


def _round(values, shift):
    """Values to the nearest multiple of 2^-shift, halves to the even one; no zero has a sign."""
    return np.ldexp(np.rint(np.ldexp(np.asarray(values, np.float64), shift)), -np.asarray(shift)) + 0.0


def uvs(values, shifts):
    return _round(values, shifts).astype(np.float32) if values is not None and shifts else values


def normals(pairs, bits):
    """Octahedral snorm16 pairs as `bits` bits hold them, in snorm16 again."""
    return pairs if bits == 16 else pack2.pairs_of(pack2.numbers_of(pairs, bits), bits).astype(np.int16)


def frame(slots, placement):
    """Where the vertices of one row of the index stand, all its levels together: {"placement", "shift"}, the placement
    written for them and the grid, 2^-shift of their own unit. The slots' positions are relative to `placement`."""
    low, high = np.full(3, np.inf), np.full(3, -np.inf)
    for slot in slots:
        points = np.asarray(slot["positions"])
        used = np.zeros(len(points), bool)
        used[np.asarray(slot["corners"])] = True
        points = points[used].astype(np.float64)
        if len(points):
            low, high = np.minimum(low, points.min(0)), np.maximum(high, points.max(0))
    if not (np.isfinite(low).all() and np.isfinite(high).all()):
        raise VisualError("mesh_value", "a mesh without faces or a position that is not finite")
    if all(placement[k] == v for k, v in UNTURNED.items()):
        was = np.array([placement[k] for k in AXES]) / METRE_UM
        low, high = low + was, high + was
        half = (high - low).max() / 2 + .5                   # the middle, to a whole metre
        limit = max(REACH_M, 2.0 ** np.ceil(np.log2(half)))
        near = np.trunc(was)
        far = np.maximum(near - low, high - near) > limit
        origin = np.where(far, np.rint((low + high) / 2), near)
        placement = dict(placement, **{k: int(v) * METRE_UM for k, v in zip(AXES, origin)})
        low, high = low - origin, high - origin
    shift = STEP_BITS + int(np.ceil(np.log2(placement["scalePpb"] / 1e9)))
    reach = max(np.abs(low).max(), np.abs(high).max())
    if reach > 0:
        shift = min(shift, int(np.floor(WHOLE_BITS - np.log2(reach))))
    return {"placement": placement, "shift": shift}


def places(points, placement, frame):
    """The points (relative to `placement`) as the file writes them, relative to the frame's placement."""
    offset = np.array([placement[k] - frame["placement"][k] for k in AXES]) / METRE_UM
    return _round(np.asarray(points, np.float64).reshape(-1, 3) + offset, frame["shift"]).astype(np.float32)
