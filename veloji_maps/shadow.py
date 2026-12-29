"""Directional CPU bake for static geometry. Operate on world positions and Blender UVs, bottom up."""
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from velojimaps_visual import mesh, texture
from . import scene_visual as sv


def _positions(obj):
    m = np.asarray(obj.matrix_world)
    return sv._array(obj.data.vertices, "co", 3) @ m[:3, :3].T + m[:3, 3]


def mapping(obj, size):
    data = obj.data
    if len(data.uv_layers) > 1:
        uv = sv._array(data.uv_layers[1].uv, "vector", 2)
        if not np.all((uv >= 0) & (uv <= 1)):
            raise ValueError("Keep the second UV layer (UV1) within 0..1.")
        return uv, data.uv_layers[1].name
    # Prefer the plane capturing the largest projected surface. Folded surfaces need a unique unwrap.
    data.calc_loop_triangles()
    xyz = _positions(obj)
    vertices = sv._array(data.loop_triangles, "vertices", 3, np.int32)
    tri = xyz[vertices]
    area = np.abs(np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])).sum(axis=0)
    axes = [i for i in range(3) if i != np.argmax(area)]
    plane = xyz[sv._array(data.loops, "vertex_index", dtype=np.int32)][:, axes]
    if np.min(np.ptp(plane, axis=0)) < 1e-6:
        raise ValueError("Supply unique, nondegenerate UV1 for this receiver.")
    norm = (plane - plane.min(axis=0)) / np.ptp(plane, axis=0)
    uv = ((norm * (size-8) + 4) / size).astype(np.float32)
    return uv, "project " + "".join("XYZ"[i] for i in axes)


def _geometry(obj):
    data = obj.data
    ids = sv._array(data.loops, "vertex_index", dtype=np.int32)
    sizes = sv._array(data.polygons, "loop_total", dtype=np.int32)
    # Match the exporter's shorter diagonal for quads. Blender handles larger n-gons.
    if np.all((sizes == 3) | (sizes == 4)):
        faces = mesh._triangles(sv._array(data.vertices, "co", 3), ids, sizes)
    else:
        data.calc_loop_triangles()
        faces = sv._array(data.loop_triangles, "loops", 3, np.int32)
    return _positions(obj), ids, faces


def _blockers(objects):
    from .surfaces import _photo
    vertices, triangles, masks, images = [], [], {}, {}
    start = offset = 0
    for obj in objects:
        xyz, ids, faces = _geometry(obj)
        vertices.append(xyz)
        triangles.append(ids[faces] + start)
        for i, slot in enumerate(obj.material_slots):
            if not slot.material or slot.material.get("veloji_material") not in sv.CUTOUTS:
                continue
            node = _photo(slot.material)
            if not node or not obj.data.uv_layers or sv.foliage_problem(node.image, 2048):
                raise ValueError(f"{obj.name} needs a linked RGBA cutout photo and UV0.")
            if node.image.name not in images:
                images[node.image.name] = sv.image_pixels(node.image, release=False)[::-1, :, 3].copy()
            alpha = images[node.image.name]
            uv = sv._array(obj.data.uv_layers[0].uv, "vector", 2)
            polys = obj.data.polygons
            slots = np.repeat(sv._array(polys, "material_index", dtype=np.int32),
                              sv._array(polys, "loop_total", dtype=np.int32))
            for face in np.flatnonzero(slots[faces[:, 0]] == i):
                masks[offset+face] = (uv[faces[face]], alpha)
        start += len(xyz)
        offset += len(faces)
    pts, tris = np.concatenate(vertices), np.concatenate(triangles)
    return BVHTree.FromPolygons(pts.tolist(), tris.tolist(), all_triangles=True), pts, tris, masks


def _blocked(start, direction, tree, pts, tris, masks):
    epsilon = direction * 0.003
    start = Vector(start)
    for _ in range(64):
        point, _, face, _ = tree.ray_cast(start + epsilon, direction)
        if face is None:
            return False
        if face not in masks:
            return True
        uv, alpha = masks[face]
        a, b, c = pts[tris[face]]
        u, v, p = b-a, c-a, np.asarray(point)-a
        uu, uv0, vv = u @ u, u @ v, v @ v
        det = uu*vv - uv0*uv0
        start = point
        if det <= 0:
            continue
        t = ((p @ u)*vv - (p @ v)*uv0)/det
        r = ((p @ v)*uu - (p @ u)*uv0)/det
        x, y = (uv[0]*(1-t-r) + uv[1]*t + uv[2]*r).clip(0, 1)
        h, w = alpha.shape
        if alpha[min(h-1, int(y*h)), min(w-1, int(x*w))] >= 255*sv.CUTOFF:
            return True
    raise ValueError("Over 64 transparent intersections. Split or simplify the caster set.")


def _gutter(values, coverage):
    """Dilate the first four padding pixels without wrapping either edge."""
    for _ in range(4):
        old = coverage.copy()
        for axis in (0, 1):
            for shift in (-1, 1):
                adjacent = np.roll(old, shift, axis)
                edge = [slice(None), slice(None)]
                edge[axis] = 0 if shift == 1 else -1
                adjacent[tuple(edge)] = False
                take = adjacent & ~coverage
                values[take] = np.roll(values, shift, axis)[take]
                coverage[take] = True


def bake(obj, uv, objects, sun, size, strength):
    xyz, ids, faces = _geometry(obj)
    scene = _blockers(objects)
    direction = Vector(sun)
    # 0 = free, 1 = occupied edge, 2 = interior. Permit touching edges, never stacked islands.
    coverage = np.zeros((size, size), dtype=np.uint8)
    dark = np.zeros_like(coverage, dtype=bool)
    pixels = uv.astype(np.float64) * size - .5
    for corners in faces:
        tri = pixels[corners]
        a, b, c = tri
        x1, y1 = b-a
        x2, y2 = c-a
        det = x1*y2 - x2*y1
        if abs(det) < 1e-10:
            raise ValueError("Degenerate UV1 triangle. Supply a unique UV1 unwrap before baking.")
        xmin, ymin = np.ceil(tri.min(axis=0)).astype(int)
        xmax, ymax = np.floor(tri.max(axis=0)).astype(int)
        world = xyz[ids[corners]]
        for row in range(ymin, ymax+1, 64):
            yy, xx = np.ogrid[row:min(ymax+1, row+64), xmin:xmax+1]
            tx, ty = xx-a[0], yy-a[1]
            u, v = (tx*y2-ty*x2)/det, (ty*x1-tx*y1)/det
            dist = np.minimum(np.minimum(u, v), 1-u-v)
            j, i = np.nonzero(dist >= -1e-8)
            y, x = j + row, i + xmin
            old = coverage[y, x]
            inside = dist[j, i] > 1e-8
            if np.any((old == 2) & inside):
                raise ValueError("UV1 islands overlap. Supply a unique UV1 unwrap before baking.")
            new = old == 0
            coverage[y, x] = np.maximum(old, 1+inside)
            if not new.any():
                continue
            s, t = u[j[new], i[new], None], v[j[new], i[new], None]
            points = world[0] + s*(world[1]-world[0]) + t*(world[2]-world[0])
            dark[y[new], x[new]] = np.fromiter((_blocked(p, direction, *scene) for p in points), bool, len(points))
    shaded, covered = int(dark.sum()), int(np.count_nonzero(coverage))
    _gutter(dark, coverage != 0)
    # Store a grayscale sRGB code. The app samples sRGB and multiplies the decoded linear value.
    linear = 1 - strength
    code = round(255 * (12.92*linear if linear <= .0031308 else 1.055*linear**(1/2.4)-.055))
    out = np.full((size, size, 4), 255, dtype=np.uint8)
    out[dark[::-1], :3] = code
    return texture._png(out), shaded, covered
