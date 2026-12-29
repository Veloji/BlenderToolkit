"""Opt-in repeat for mat.ground@1 on clamp-only clients.

The pure function uses the caller's UV convention. Cut triangles before
subtracting a tile's integer origin, preserving winding and attribute seams.
There is no sampler change and no texture duplication.
"""
import math

import numpy as np


class RepeatError(ValueError):
    def __init__(self, code, fix):
        self.code = code
        self.fix = fix
        super().__init__(fix)


MAX_VERTICES = 262144
MAX_TRIANGLES = 1048576 // 3
_LIMIT = "Split the source into smaller meshes or reduce the number of UV repeats."


def _check_bound(cap):
    if type(cap) is not int or not 3 <= cap <= MAX_VERTICES:
        raise RepeatError("repeat_limit", "Choose max_vertices from 3 to 262144.")


def _split(poly, axis):
    """Yield convex polygons in successive strips. Points carry UV and barycentric weights."""
    first = math.floor(min(p[axis] for p in poly))
    last = max(first, math.ceil(max(p[axis] for p in poly)) - 1)
    if last - first > MAX_VERTICES:
        raise RepeatError("repeat_limit", _LIMIT)
    for k in range(first, last):
        cut = k + 1
        left, right = [], []
        a = poly[-1]
        for b in poly:
            if a[axis] < cut < b[axis] or b[axis] < cut < a[axis]:
                # Canonical direction gives both sides of an edge the same cut.
                p, q = (a, b) if a[axis] < b[axis] else (b, a)
                t = (cut - p[axis]) / (q[axis] - p[axis])
                point = [x + t * (y - x) for x, y in zip(p, q)]
                point[axis] = cut
                # A line through a tile corner must not generate a sub-pixel sliver by rounding.
                other = point[1 - axis]
                if abs(other - round(other)) < 1e-12:
                    point[1 - axis] = round(other)
                left.append(point)
                right.append(point)
            if b[axis] <= cut:
                left.append(b)
            if b[axis] >= cut:
                right.append(b)
            a = b
        if len(left) >= 3:
            yield k, left
        poly = right
    if len(poly) >= 3:
        yield last, poly


def _corners(values, widths, n, f, label):
    a = np.asarray(values, dtype=np.float64)
    if a.ndim == 2 and a.shape[0] == n:
        a = a[f]
    if (a.ndim != 3 or a.shape[:2] != f.shape or a.shape[-1] not in widths or not np.isfinite(a).all()):
        raise RepeatError("repeat_attribute", f"Supply finite {label} values per vertex or per triangle corner.")
    return a


def split_repeat(positions, triangles, uv, *, normals=None, colours=None, max_vertices=180000):
    """Convert indexed triangles and UV0 into tile-local geometry, without Blender.

    Supply uv (2), normals (3), colours (3 or 4) per vertex or per corner
    with shape (triangle_count, 3, width). The result carries attributes
    per vertex. Tile seam vertices are split, interior edges are shared.
    The report estimates uncompressed VMSH geometry before tangent splits.
    """
    _check_bound(max_vertices)
    v = np.asarray(positions, dtype=np.float64)
    f = np.asarray(triangles)
    if (v.ndim != 2 or v.shape[1] != 3 or not np.isfinite(v).all() or
            f.ndim != 2 or f.shape[1] != 3 or f.dtype.kind not in "iu" or not len(f) or
            f.min() < 0 or f.max() >= len(v)):
        raise RepeatError("repeat_geometry", "Supply finite XYZ positions and valid indexed triangles.")
    if len(f) > MAX_TRIANGLES or len(v) > MAX_VERTICES:
        raise RepeatError("repeat_limit", _LIMIT)
    uv = _corners(uv, (2,), len(v), f, "UV0")
    if np.max(np.abs(uv)) >= 2**23:
        raise RepeatError("repeat_precision", "Move the UV map nearer its origin before repeating.")
    attr = [uv]
    if normals is not None:
        normals = _corners(normals, (3,), len(v), f, "normals")
        attr.append(normals)
    if colours is not None:
        colours = _corners(colours, (3, 4), len(v), f, "colours")
        attr.append(colours)
    # Share a cut only when the source edge and all of its corner data match.
    # This avoids welding nearby surfaces or smoothing a crease across a UV seam.
    source = np.concatenate((f[:, :, None].astype(float), *attr), axis=2)
    _, corner_ids = np.unique(source.reshape(-1, source.shape[-1]), axis=0, return_inverse=True)
    corner_ids = corner_ids.reshape(f.shape)
    vertices, uv0, faces, weights, rows, tiles = {}, [], [], [], [], set()
    for i, data in enumerate(uv):
        points = [(a, b, j == 0, j == 1, j == 2) for j, (a, b) in enumerate(data.tolist())]
        ids = corner_ids[i]
        for x, column in _split(points, 0):
            for y, part in _split(column, 1):
                tile = (x, y)
                tiles.add(tile)
                poly = []
                for p in part:
                    w = p[2:]
                    edge = tuple(sorted((ids[j], round(t, 13)) for j, t in enumerate(w) if t > 1e-13))
                    key = (tile, edge)
                    index = vertices.get(key)
                    if index is None:
                        index = len(vertices)
                        if index >= max_vertices:
                            raise RepeatError("repeat_limit", f"Would exceed {max_vertices} vertices. " + _LIMIT)
                        vertices[key] = index
                        rows.append(i)
                        weights.append(w)
                        uv0.append((p[0] - x, p[1] - y))
                    poly.append(index)
                for b, c in zip(poly[1:-1], poly[2:]):
                    if len({poly[0], b, c}) != 3:
                        continue
                    if len(faces) >= MAX_TRIANGLES:
                        raise RepeatError("repeat_limit", _LIMIT)
                    faces.append((poly[0], b, c))
    if not faces:
        raise RepeatError("repeat_geometry", "Remove degenerate faces and retry.")
    r = np.asarray(rows)
    w = np.asarray(weights, dtype=np.float64)

    def mix(a):
        return np.einsum("ni,nij->nj", w, a[r]).astype(np.float32)

    xyz = mix(v[f])
    tris = np.asarray(faces, dtype=np.int32)
    tex = np.asarray(uv0, dtype=np.float32).clip(0, 1)
    nor = None
    if normals is not None:
        nor = mix(normals)
        lens = np.linalg.norm(nor, axis=1)
        if np.any(lens <= 1e-12):
            raise RepeatError("repeat_normals", "Fix zero or opposing corner normals before repeating.")
        nor /= lens[:, None]
    col = mix(colours) if colours is not None else None
    if not np.isfinite(xyz).all():
        raise RepeatError("repeat_precision", "Check world coordinates and the mesh origin.")
    # A thin clipped triangle can collapse when Blender rounds positions to float32.
    q = xyz[tris].astype(np.float64)
    valid = np.any(np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]) != 0, axis=1)
    if not valid.all():
        if not valid.any():
            raise RepeatError("repeat_geometry", "Remove degenerate faces and retry.")
        keep, indices = np.unique(tris[valid], return_inverse=True)
        xyz, tex = xyz[keep], tex[keep]
        nor = nor[keep] if nor is not None else None
        col = col[keep] if col is not None else None
        tris = indices.reshape(-1, 3).astype(np.int32)
    report = dict(inputVertices=len(v), inputTriangles=len(f), outputVertices=len(xyz), outputTriangles=len(tris),
                  extraVertices=len(xyz) - len(v), extraTriangles=len(tris) - len(f), maxVertices=max_vertices,
                  tileCount=len(tiles), estimatedMeshBytes=64 + len(xyz) * (24 + 4 * (col is not None)) + 12 * len(tris),
                  collapsedTriangles=int((~valid).sum()))
    return dict(v=xyz, f=tris, uv=tex, normals=nor, colours=col, report=report)

def _prepare(obj, cap):
    import bpy
    from .scene_visual import _array
    from velojimaps_visual.mesh import _triangles

    _check_bound(cap)
    scenery = bpy.data.collections.get("VLJ_Scenery")
    if (obj is None or obj.type != "MESH" or scenery is None or
            obj.name not in scenery.all_objects or obj.name not in bpy.context.scene.objects):
        raise RepeatError("repeat_object", "Select one ground mesh in this scene's VLJ_Scenery collection.")
    mesh = obj.data
    if (obj.mode != 'OBJECT' or not obj.is_editable or obj.override_library or obj.animation_data or
            obj.modifiers or obj.vertex_groups or mesh.shape_keys or mesh.animation_data or obj.users_scene != (bpy.context.scene,)):
        raise RepeatError("repeat_static", "Use a local static mesh in one scene. Apply modifiers on a copy first.")
    if len(obj.material_slots) != 1 or obj.material_slots[0].link != 'DATA':
        raise RepeatError("repeat_material", "Use one mat.ground@1 material linked to the mesh data.")
    mat = obj.material_slots[0].material
    if not mat or mat.get("veloji_material") != "mat.ground@1":
        raise RepeatError("repeat_material", "Choose mat.ground@1 for tileable ground only.")
    nodes = mat.node_tree.nodes if mat.node_tree else []
    photos = [n for n in nodes if n.type == 'TEX_IMAGE' and n.label == 'veloji:photo']
    if len(photos) != 1 or photos[0].image is None:
        raise RepeatError("repeat_photo", "Assign one tileable photo to the veloji:photo image node.")
    if (photos[0].extension != 'REPEAT' or photos[0].projection != 'FLAT' or
            photos[0].inputs['Vector'].is_linked or len(mesh.uv_layers) != 1):
        raise RepeatError("repeat_uv", "Use one UV layer with Flat projection and Repeat. Bake mapping into UV0.")
    if len(mesh.vertices) > MAX_VERTICES or len(mesh.loops) > 3 * MAX_TRIANGLES:
        raise RepeatError("repeat_limit", _LIMIT)
    sizes = _array(mesh.polygons, "loop_total", dtype=np.int32)
    if not len(sizes) or np.any((sizes != 3) & (sizes != 4)):
        raise RepeatError("repeat_geometry", "Use triangles or quads. Triangulate n-gons first.")
    pos = _array(mesh.vertices, "co", 3)
    corners = _array(mesh.loops, "vertex_index", dtype=np.int32)
    indices = _triangles(pos, corners, sizes.astype(np.int64))
    tex = _array(mesh.uv_layers[0].uv, "vector", 2)
    if np.isfinite(tex).all() and tex.min() >= 0 and tex.max() <= 1:
        return None, dict(inputVertices=len(pos), inputTriangles=len(indices), outputVertices=len(pos),
                          outputTriangles=len(indices), extraVertices=0, extraTriangles=0, tileCount=1, maxVertices=cap,
                          estimatedMeshBytes=64 + len(pos) * (28 if mesh.color_attributes.get("Color") else 24)
                          + 12 * len(indices), collapsedTriangles=0)
    normals = _array(mesh.corner_normals, "vector", 3)
    colours = None
    attr = mesh.color_attributes.get("Color")
    if attr:
        if attr.domain not in ('POINT', 'CORNER'):
            raise RepeatError("repeat_attribute", "Use Color on points or face corners.")
        colours = _array(attr.data, "color", 4)
        colours = colours[corners[indices] if attr.domain == 'POINT' else indices]
    out = split_repeat(pos, corners[indices], tex[indices], normals=normals[indices], colours=colours,
                       max_vertices=cap)
    return out, out["report"]


def _install(obj, out):
    """Keep the original data and transform in a backup outside VLJ_Scenery.

    The exporting object retains its name, links, collection and road references.
    Commit only after the new geometry and recovery copy are ready.
    """
    import bpy

    original = obj.data
    mesh = bpy.data.meshes.new(original.name + " (tiled)")
    collection = backup = None
    try:
        v, f = out["v"], out["f"]
        mesh.vertices.add(len(v))
        mesh.vertices.foreach_set("co", v.ravel())
        mesh.loops.add(f.size)
        mesh.loops.foreach_set("vertex_index", f.ravel())
        mesh.polygons.add(len(f))
        mesh.polygons.foreach_set("loop_start", np.arange(0, f.size, 3, dtype=np.int32))
        mesh.polygons.foreach_set("use_smooth", np.ones(len(f), dtype=bool))
        mesh.update(calc_edges=True)
        layer = mesh.uv_layers.new(name=original.uv_layers[0].name, do_init=False)
        layer.uv.foreach_set("vector", out["uv"][f.ravel()].ravel())
        mesh.normals_split_custom_set_from_vertices(out["normals"].tolist())
        if out["colours"] is not None:
            colour = mesh.color_attributes.new(name="Color", type="FLOAT_COLOR", domain="POINT")
            colour.data.foreach_set("color", out["colours"].ravel())
        mesh.materials.append(original.materials[0])
        mesh.update()
        backup = obj.copy()
        backup.name = obj.name + " (before repeat)"
        collection = bpy.data.collections.new("Veloji repeat sources")
        collection.hide_render = collection.hide_viewport = True
        bpy.context.scene.collection.children.link(collection)
        collection.objects.link(backup)
        obj.data = mesh
        return backup.name
    except Exception:
        if obj.data == mesh:
            obj.data = original
        if backup is not None:
            bpy.data.objects.remove(backup, do_unlink=True)
        if collection is not None:
            bpy.data.collections.remove(collection)
        bpy.data.meshes.remove(mesh)
        raise


def repeat_ground(object_name, *, apply=False, max_vertices=180000):
    """Report the geometry cost, then optionally install the repeat-safe mesh."""
    import bpy

    try:
        if type(apply) is not bool:
            raise RepeatError("repeat_apply", "Use a boolean for apply.")
        obj = bpy.data.objects.get(object_name) if isinstance(object_name, str) else None
        out, report = _prepare(obj, max_vertices)
        backup = _install(obj, out) if out is not None and apply else None
        return dict(ok=True, object=obj.name, applied=backup is not None, backup=backup, **report)
    except RepeatError as exc:
        return {"ok": False, "error": exc.code, "fix": exc.fix}
