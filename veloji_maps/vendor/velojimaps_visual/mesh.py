"""The mesh writer: faces to vmesh@1 files (FV/VISUAL.md section 3).

The input is a mesh as Blender holds it: vertex positions (metres, the map frame relative to the mesh's placement),
the corners of the faces (each corner a vertex index; faces of 3 or 4 corners, one after another), and per corner the
normal, UV0 and, optionally, UV1, UV2, the colour and the tangent with its bitangent sign. UVs are taken as the file
writes them (uv_from_blender turns Blender's into the file's); a colour is a float in [0, 1] or a byte.

- A quad a, b, c, d is cut along its shorter diagonal, a-c or b-d (squared lengths in binary64), ties to a-c:
  (a, b, c), (a, c, d) or (a, b, d), (b, c, d). Triangles keep the faces' order and winding.
- Corners become vertices by their stored values (the vertex, the octahedral normal, the tangent with its sign, UV0,
  UV1 and UV2), in order of first corner; a vertex takes the colour of its first corner.
- Normals and tangents are written octahedral, snorm16 rounded half away from zero, computed in binary64.
- A mesh over a cap (262,144 vertices, 1,048,576 indices, or a file over 32 MiB raw or 16 MiB stored) is cut on a
  256 m grid of triangle centres in the map frame, cells in row-major order (north rows from south to north, east
  columns from west to east inside a row); each piece is one file of the same mesh. A cell that is still over a cap is
  refused (mesh_count, or stored_too_large / raw_too_large for its bytes).
"""

import struct

import numpy as np

from velojimaps import limits
from velojimaps_visual import VisualError, gz

F32 = np.float32
MAGIC = b"VMSH"
HEADER_BYTES = 64
GRID_M = 256.0
VERTICES_MAX = limits.MESH_VERTICES_MAX
INDICES_MAX = limits.MESH_INDICES_MAX
RAW_MAX = limits.VISUAL_FILE_RAW_MAX
STORED_MAX = limits.VISUAL_FILE_STORED_MAX
FLAG_UV1, FLAG_COLOUR, FLAG_TANGENTS, FLAG_UV2 = 1, 2, 4, 8


def round_half_away(x):
    """Round to the nearest integer, halves away from zero."""
    x = np.asarray(x, np.float64)
    return np.sign(x) * np.floor(np.abs(x) + 0.5)


def octahedral(n):
    """The octahedral snorm16 pair (int16) of each vector of n (the vectors need not be unit)."""
    n = np.asarray(n, np.float64).reshape(-1, 3)
    total = np.abs(n).sum(1)
    total = np.where(total > 0, total, 1.0)
    p = n[:, :2] / total[:, None]
    sx = np.where(p[:, 0] >= 0, 1.0, -1.0)
    sy = np.where(p[:, 1] >= 0, 1.0, -1.0)
    folded = np.stack([(1.0 - np.abs(p[:, 1])) * sx, (1.0 - np.abs(p[:, 0])) * sy], 1)
    p = np.where((n[:, 2] < 0)[:, None], folded, p)
    return round_half_away(np.clip(p, -1.0, 1.0) * 32767.0).astype(np.int16)


def uv_from_blender(uv):
    """Blender's UVs as the file writes them: v_file = float32(1) - float32(v_blender), in binary32."""
    out = np.array(uv, F32, copy=True).reshape(-1, 2)
    out[:, 1] = F32(1) - out[:, 1]
    return out


def colour_bytes(colours):
    """RGBA8 of colours: bytes as they are, floats round_half_up(clamp(c, 0, 1) x 255)."""
    c = np.asarray(colours)
    if c.dtype == np.uint8:
        return c.reshape(-1, 4)
    x = np.clip(c.astype(np.float64), 0.0, 1.0) * 255.0
    return np.floor(x + 0.5).astype(np.uint8).reshape(-1, 4)


def _triangles(pos, corners, sizes):
    """The corner indices (T, 3) of the faces' triangles, in face order."""
    if ((sizes != 3) & (sizes != 4)).any():
        if (sizes > 4).any():
            raise VisualError("mesh_ngon", "a face with more than 4 corners")
        raise ValueError("a face has fewer than 3 corners")
    starts = np.concatenate([[0], np.cumsum(sizes)[:-1]]).astype(np.int64)
    tris = starts[sizes == 3][:, None] + np.arange(3)[None, :]
    q = starts[sizes == 4]
    a, b, c, d = q, q + 1, q + 2, q + 3
    p = pos.astype(np.float64)
    ac = ((p[corners[a]] - p[corners[c]]) ** 2).sum(1)
    bd = ((p[corners[b]] - p[corners[d]]) ** 2).sum(1)
    use_ac = (ac <= bd)[:, None, None]
    pairs = np.where(use_ac, np.stack([np.stack([a, b, c], 1), np.stack([a, c, d], 1)], 1),
                     np.stack([np.stack([a, b, d], 1), np.stack([b, c, d], 1)], 1))
    # put every face's triangles back in face order
    order_tri = np.concatenate([starts[sizes == 3], np.repeat(q, 2)])
    second = np.concatenate([np.zeros(len(tris), np.int64), np.tile([0, 1], len(q))])
    all_tris = np.concatenate([tris, pairs.reshape(-1, 3)])
    order = np.lexsort((second, order_tri))
    return all_tris[order]


class _Corners:
    """Every corner's stored values, and the key that makes corners one vertex."""

    def __init__(self, pos, corners, normals, uv0, uv1, uv2, colours, tangents, signs):
        self.vertex = corners
        self.pos = pos
        self.nrm = octahedral(normals)
        self.uv0 = uv0
        self.uv1 = uv1
        self.uv2 = uv2
        self.col = None if colours is None else colour_bytes(colours)
        if tangents is None:
            self.tan = None
        else:
            sign = np.where(np.asarray(signs, np.float64) < 0, -32767, 32767).astype(np.int16)
            self.tan = np.concatenate([octahedral(tangents), sign[:, None], np.zeros((len(sign), 1), np.int16)], 1)
        parts = [corners.astype("<i8").view(np.uint8).reshape(len(corners), -1),
                 self.nrm.astype("<i2").view(np.uint8).reshape(len(corners), -1)]
        for extra in (self.tan, uv0, uv1, uv2):
            if extra is not None:
                little = extra.astype("<i2" if extra.dtype == np.int16 else "<f4")
                parts.append(np.ascontiguousarray(little).view(np.uint8).reshape(len(corners), -1))
        key = np.ascontiguousarray(np.concatenate(parts, 1))
        self.key = key.view(np.dtype((np.void, key.shape[1]))).ravel()
        self.flags = ((FLAG_UV1 if uv1 is not None else 0) | (FLAG_COLOUR if colours is not None else 0)
                      | (FLAG_TANGENTS if tangents is not None else 0) | (FLAG_UV2 if uv2 is not None else 0))


def _encode(c, tris):
    """The raw bytes of one vmesh@1 file holding the triangles tris (corner indices)."""
    used = np.unique(tris)
    _, first, inverse = np.unique(c.key[used], return_index=True, return_inverse=True)
    order = np.argsort(first, kind="stable")
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    vertex_of = np.full(len(c.key), -1, np.int64)
    vertex_of[used] = rank[inverse.ravel()]
    sel = used[first[order]]
    idx = vertex_of[tris].ravel()
    pos = c.pos[c.vertex[sel]]
    nv, ni = len(sel), len(idx)
    if not (3 <= nv <= VERTICES_MAX and 3 <= ni <= INDICES_MAX):
        return None, (nv, ni)
    bounds = np.concatenate([pos.min(0), pos.max(0)]).astype("<f4").tobytes()
    head = MAGIC + struct.pack("<HHIII", 1, 1, nv, ni, c.flags) + bounds + bytes(20)
    arrays = [pos.astype("<f4"), c.nrm[sel].astype("<i2")]
    if c.tan is not None:
        arrays.append(c.tan[sel].astype("<i2"))
    arrays.append(c.uv0[sel].astype("<f4"))
    for extra in (c.uv1, c.uv2):
        if extra is not None:
            arrays.append(extra[sel].astype("<f4"))
    if c.col is not None:
        arrays.append(c.col[sel].astype("u1"))
    arrays.append(idx.astype("<u4"))
    return head + b"".join(np.ascontiguousarray(a).tobytes() for a in arrays), (nv, ni)


def _fits(raw):
    if raw is None or len(raw) > RAW_MAX:
        return False
    codec, stored = gz.stored(raw)
    return len(stored) <= STORED_MAX


def _map_points(points, placement):
    """Points (M, 3) relative to a placement, in the map frame (metres, binary64): t + s R(q) p."""
    if placement is None:
        return points
    q = np.asarray(placement["rotE9"], np.float64)
    q = q / np.sqrt((q * q).sum())
    w, u = q[0], q[1:]
    t = np.cross(u, points) * 2.0
    rotated = points + w * t + np.cross(u, t)
    s = placement["scalePpb"] / 1e9
    origin = np.array([placement["eastUm"], placement["northUm"], placement["upUm"]], np.float64) / 1e6
    return origin + s * rotated


def mesh_files(positions, corners, face_sizes, normals, uv0, uv1=None, uv2=None, colours=None, tangents=None,
               signs=None, placement=None):
    """The raw bytes of the vmesh@1 files of one mesh, in order (one file, or the pieces of the grid split)."""
    pos = np.ascontiguousarray(positions, dtype=F32).reshape(-1, 3)
    corners = np.asarray(corners, np.int64).ravel()
    sizes = np.asarray(face_sizes, np.int64).ravel()
    count = len(corners)
    if int(sizes.sum()) != count or (count and (corners.min() < 0 or corners.max() >= len(pos))):
        raise ValueError("face sizes and corners disagree, or a corner names no vertex")

    def per_corner(values, width, name):
        if values is None:
            return None
        values = np.ascontiguousarray(values, dtype=F32).reshape(-1, width)
        if len(values) != count:
            raise ValueError(f"{name}: one row per corner")
        return values

    uv0 = per_corner(uv0, 2, "uv0")
    uv1 = per_corner(uv1, 2, "uv1")
    uv2 = per_corner(uv2, 2, "uv2")
    if uv2 is not None and uv1 is None:
        raise VisualError("mesh_header", "UV2 only with UV1")
    if (tangents is None) != (signs is None):
        raise ValueError("tangents and their signs go together")
    normals = np.asarray(normals, np.float64).reshape(-1, 3)
    if len(normals) != count or (colours is not None and len(np.asarray(colours).reshape(-1, 4)) != count):
        raise ValueError("normals and colours: one row per corner")
    if tangents is not None:
        tangents = np.asarray(tangents, np.float64).reshape(-1, 3)
        if len(tangents) != count or len(np.asarray(signs).ravel()) != count:
            raise ValueError("tangents and signs: one row per corner")
    if count == 0 or len(sizes) == 0:
        raise VisualError("mesh_count", "a mesh without faces")
    if not np.isfinite(pos[corners]).all() or any(
            u is not None and not np.isfinite(u).all() for u in (uv0, uv1, uv2)):
        raise VisualError("mesh_value", "a position or UV that is not finite")
    tris = _triangles(pos, corners, sizes)
    c = _Corners(pos, corners, normals, uv0, uv1, uv2, colours, tangents,
                 None if signs is None else np.asarray(signs).ravel())
    whole, counts = _encode(c, tris)
    if counts[0] < 3:
        raise VisualError("mesh_count", f"{counts[0]} vertices")
    if _fits(whole):
        return [whole]
    centres = pos.astype(np.float64)[corners[tris]].mean(1)
    mapped = _map_points(centres, placement)
    east = np.floor(mapped[:, 0] / GRID_M).astype(np.int64)
    north = np.floor(mapped[:, 1] / GRID_M).astype(np.int64)
    cells = np.stack([north, east], 1)
    keys, cell_of = np.unique(cells, axis=0, return_inverse=True)
    order = np.lexsort((keys[:, 1], keys[:, 0]))
    pieces = []
    for cell in order:
        piece, (nv, ni) = _encode(c, tris[cell_of.ravel() == cell])
        if piece is None:
            raise VisualError("mesh_count", f"a 256 m cell holds {nv} vertices and {ni} indices")
        if len(piece) > RAW_MAX:
            raise VisualError("raw_too_large", "a 256 m cell's file is over 32 MiB raw")
        if not _fits(piece):
            raise VisualError("stored_too_large", "a 256 m cell's file is over 16 MiB stored")
        pieces.append(piece)
    return pieces


def file_vertices(raw):
    """V of one vmesh@1 file."""
    return struct.unpack_from("<I", raw, 8)[0]


def _face_order(sizes):
    """Reverse a mirrored face around its first vertex, preserving its original quad diagonals."""
    ends = np.cumsum(sizes, dtype=np.int64)
    starts = ends - sizes
    first = np.repeat(starts, sizes)
    indices = np.arange(int(ends[-1]))
    return np.where(indices == first, first, first + np.repeat(ends, sizes) - indices)


def _bake_slot(slot, matrix):
    linear = matrix[:3, :3]
    out = dict(slot)
    out["positions"] = np.asarray(slot["positions"], np.float64) @ linear.T + matrix[:3, 3]
    out["normals"] = np.asarray(slot["normals"], np.float64) @ np.linalg.pinv(linear)
    if slot.get("tangents") is not None:
        out["tangents"] = np.asarray(slot["tangents"], np.float64) @ linear.T
    if np.linalg.det(linear) < 0:
        order = _face_order(np.asarray(slot["faceSizes"]))
        if out.get("signs") is not None:
            out["signs"] = -np.asarray(out["signs"])
        for key in ("corners", "normals", "uv0", "uv1", "uv2", "colours", "tangents", "signs"):
            if out.get(key) is not None:
                out[key] = np.asarray(out[key])[order]
    return out


def _group_files(slots, place):
    if len(slots) == 1:
        data = slots[0]
    else:
        data = {}
        for key in ("positions", "normals", "faceSizes"):
            data[key] = np.concatenate([slot[key] for slot in slots])
        corners = []
        offset = 0
        for slot in slots:
            corners.append(np.asarray(slot["corners"]) + offset)
            offset += len(slot["positions"])
        data["corners"] = np.concatenate(corners)
        defaults = {"uv0": (0., 0.), "uv1": (0., 0.), "uv2": (0., 0.), "colours": (255,) * 4,
                    "tangents": (1., 0., 0.), "signs": 1.}
        for key, default in defaults.items():
            if any(slot.get(key) is not None for slot in slots):
                arrays = []
                for slot in slots:
                    arr = slot.get(key)
                    if arr is None:
                        shape = (len(slot["corners"]), *np.shape(default))
                        arr = np.broadcast_to(default, shape)
                    arrays.append(arr)
                data[key] = np.concatenate(arrays)
    uv0 = data.get("uv0")
    if uv0 is None:
        uv0 = np.zeros((len(data["corners"]), 2), dtype=F32)
    return mesh_files(data["positions"], data["corners"], data["faceSizes"], data["normals"], uv0,
                      data.get("uv1"), data.get("uv2"), data.get("colours"), data.get("tangents"), data.get("signs"),
                      placement=place)


def build_groups(objects, *, cache=None, prepared=False):
    """One material per output row. Combine member geometry in authored object order."""
    from velojimaps.visual import placement
    from velojimaps_visual.source import check_mesh_lods, is_similarity

    objects = list(objects)
    check_mesh_lods(objects)
    grouped = {}
    # Process base members first to preserve their material order and stable ids.
    for obj in sorted(objects, key=lambda o: (o.get("lodFromMm", 0), o["object"])):
        for slot in obj["slots"]:
            sizes = np.asarray(slot["faceSizes"])
            if np.any((sizes != 3) & (sizes != 4)):
                raise VisualError("mesh_ngon", "add a Triangulate modifier (Quad Method: Shortest Diagonal)")
            grouped.setdefault(obj["group"], {}).setdefault(slot["material"], []).append((obj, slot))
    rows = []
    used_names = set(grouped)
    for group, materials in grouped.items():
        suffix = 1
        for material, members in materials.items():
            matrix = np.asarray(members[0][0]["matrix"], np.float64)
            shared = is_similarity(matrix, tolerance=1e-6) and all(np.array_equal(matrix, o["matrix"]) for o, _ in members)
            if shared:
                linear = matrix[:3, :3]
                left, _, right = np.linalg.svd(linear)
                place = placement.from_map_basis(matrix[:3, 3], left @ right, float(np.linalg.norm(linear, axis=0).mean()))
                slots = [slot for _, slot in members]
            else:
                place = placement.from_map_basis((0, 0, 0), np.eye(3), 1)
                slots = [_bake_slot(slot, np.asarray(o["matrix"], np.float64)) for o, slot in members]
            code = placement.check(place)
            if code:
                raise VisualError(code, group)
            name = group
            if len(materials) > 1:
                while True:
                    tail = "-" + str(suffix)
                    name = group[:63 - len(tail)] + tail
                    suffix += 1
                    if name not in used_names:
                        used_names.add(name)
                        break
            # Choose the frame above using every level, then encode each level separately.
            levels = {}
            for (obj, _), slot in zip(members, slots):
                levels.setdefault(obj.get("lodFromMm", 0), []).append(slot)
            members = [(o, slot) for o, slot in members if not o.get("lodFromMm", 0)]
            own = sorted({tuple(r) for o, _ in members for r in o["needMm"]})
            needed = [list(r) for r in own] if all(o["needMm"] for o, _ in members) else []
            draws = [o["drawMm"] for o, _ in members]

            def encode(batch):
                if cache is None:
                    return _group_files(batch, place)
                return cache.mesh_files(batch, place, lambda: _group_files(batch, place), prepared=prepared)

            row = {"id": name, "material": material, "placement": place, "files": encode(levels.pop(0)),
                   "members": [o["name"] for o, _ in members], "ground": any(o["ground"] for o, _ in members),
                   "needMm": needed, "drawMm": max(draws) if all(v is not None for v in draws) else None}
            if levels:
                row["lods"] = [{"fromMm": start, "files": encode(batch)} for start, batch in levels.items()]
            rows.append(row)
    return rows
