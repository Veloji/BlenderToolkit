"""Author one set of vertical wall faces for the procedural building material."""
import math

KINDS = ("house", "apartments", "shops", "offices", "industrial", "blank")
DEFAULT_COLOUR = (.62, .48, .33, 1.)


def _problem(code, fix):
    return {"ok": False, "error": code, "fix": fix}


def _wall(mesh, face, transform, normals):
    """Measure along the exterior face in metres, including parent transforms."""
    from mathutils import Vector

    if len(face.vertices) != 4:
        return None
    normal = (normals @ face.normal).normalized()
    if abs(normal.z) > .0001 or normal.length < .99:
        return None
    tangent = Vector((-normal.y, normal.x, 0.)).normalized()
    start = mesh.vertices[face.vertices[0]].co
    offsets = [transform @ (mesh.vertices[i].co - start) for i in face.vertices]
    distances = [tangent.dot(p) for p in offsets]
    elevations = [p.z for p in offsets]
    length = max(distances) - min(distances)
    height = max(elevations) - min(elevations)
    if not all(math.isfinite(a) and a >= .001 for a in (length, height)):
        return None
    corners = []
    for p, d, z in zip(offsets, distances, elevations):
        u, v = (d - min(distances)) / length, (z - min(elevations)) / height
        # Reject skewed or folded quads instead of stretching a rectangular facade.
        if (abs(u - round(u)) > .0001 or abs(v - round(v)) > .0001
                or abs(p.dot(normal)) > .0001 * max(length, height)):
            return None
        corners.append((round(u), round(v)))
    if len(set(corners)) != 4 or any(a[0] != b[0] and a[1] != b[1]
                                     for a, b in zip(corners, corners[1:] + corners[:1])):
        return None
    return length, height, corners


def _slot(mesh):
    import bpy
    from . import scene_visual

    for idx, mat in enumerate(mesh.materials):
        if mat and mat.get("veloji_material") == "mat.building@1":
            return idx, None
    mat = bpy.data.materials.new("Veloji Facade")
    try:
        result = scene_visual.set_material(mat.name, "mat.building@1", {})
        if not result["ok"]:
            raise ValueError(result["fix"])
        mesh.materials.append(mat)
    except Exception:
        if not mat.users:
            bpy.data.materials.remove(mat)
        raise
    return len(mesh.materials) - 1, mat


def _unit(value):
    return type(value) in (float, int) and 0 <= value <= 1


def prepare_facades(object_name, *, kind="house", seed=.5, colour=DEFAULT_COLOUR, apply=False):
    """Validate first, then swap only the requested object's mesh, leaving shared users intact."""
    import bpy
    import numpy as np
    from . import scene_visual

    if (type(apply) is not bool or not isinstance(object_name, str) or kind not in KINDS or not _unit(seed)
            or not isinstance(colour, (tuple, list)) or len(colour) != 4 or not all(_unit(v) for v in colour)):
        return _problem("facade_arguments", "Choose a facade kind, a seed and four linear RGBA values from 0 to 1.")
    if bpy.context.scene.get("veloji_quest_archive") is not None:
        return _problem("quest_archive", "Open an editable scenery project to map walls.")
    obj = bpy.data.objects.get(object_name)
    scenery = bpy.data.collections.get("VLJ_Scenery")
    if (not obj or obj.type != "MESH" or not scenery or obj.name not in scenery.all_objects
            or obj.name not in bpy.context.scene.objects):
        return _problem("facade_object", "Choose one mesh in VLJ_Scenery.")
    if (obj.mode != "OBJECT" or obj.library or obj.data.library or obj.modifiers or obj.data.shape_keys
            or any(slot.link != "DATA" for slot in obj.material_slots)):
        return _problem("facade_object", "Use an editable static mesh in Object Mode with data-linked materials.")
    bpy.context.view_layer.update()
    mesh = obj.data
    selected = [p for p in mesh.polygons if p.select and not p.hide]
    if not selected:
        return _problem("facade_selection", "Select vertical wall faces in Edit Mode and return to Object Mode.")
    if len(selected) != len(mesh.polygons) and not mesh.materials:
        return _problem("material_unknown", "Assign a material to the other faces first.")
    attribute = mesh.attributes.get("Color")
    if attribute and (attribute.domain != "CORNER" or attribute.data_type not in ("FLOAT_COLOR", "BYTE_COLOR")):
        return _problem("facade_colour", "Convert the Color attribute to a face-corner colour before mapping walls.")
    transform = obj.matrix_world.to_3x3()
    try:
        normals = transform.inverted().transposed()
    except ValueError:
        return _problem("facade_transform", "Give the wall mesh a nonzero scale on all axes.")
    walls = {}
    area = 0.
    for face in selected:
        wall = _wall(mesh, face, transform, normals)
        if not wall:
            return _problem("facade_shape", f"Face {face.index} needs a vertical rectangular quad with a level base.")
        walls[face.index] = wall
        area += wall[0] * wall[1]
    result = {"ok": True, "object": obj.name, "applied": apply, "walls": len(walls),
              "areaM2": round(area, 4), "kind": kind, "seed": seed, "colour": list(colour)}
    if not apply:
        return result

    copy = mesh.copy()
    new_material = None
    try:
        slot, new_material = _slot(copy)
        for _ in range(3 - len(copy.uv_layers)):
            copy.uv_layers.new(name=f"UV{len(copy.uv_layers)}", do_init=False)
        tint = copy.color_attributes.get("Color")
        if not tint:
            tint = copy.color_attributes.new(name="Color", type="FLOAT_COLOR", domain="CORNER")
            # Leave unselected faces white where no tint was previously present. White brightens Fixed Leaves: keep
            # those unpainted, all four channels zero. The same for Alpha Cutout, which the app draws without this
            # colour: its leaves may become fixed ones later.
            leaves = [i for i, m in enumerate(copy.materials)
                      if m and m.get("veloji_material") in scene_visual.CUTOUTS]
            of_leaves = np.isin(scene_visual._array(copy.polygons, "material_index", dtype=np.int32), leaves)
            fill = np.ones((len(tint.data), 4), dtype=np.float32)
            fill[np.repeat(of_leaves, scene_visual._array(copy.polygons, "loop_total", dtype=np.int32))] = 0
            tint.data.foreach_set("color", fill.ravel())
        # If imported normals already exist they can override flat shading.
        # Preserve the non-wall corners while giving each wall its own normal.
        custom = None
        if copy.has_custom_normals:
            existing = scene_visual._array(mesh.corner_normals, "vector", 3)
            copy.attributes.remove(copy.attributes["custom_normal"])
            custom = copy.attributes.new("custom_normal", "FLOAT_VECTOR", "CORNER")
            custom.data.foreach_set("vector", existing.ravel())
        layers = list(copy.uv_layers)[:3]
        tint = copy.color_attributes["Color"]
        for index, (length, height, coordinates) in walls.items():
            face = copy.polygons[index]
            face.material_index = slot
            face.use_smooth = False
            for i, (u, v) in zip(face.loop_indices, coordinates):
                # The writer flips V for every UV layer. The game expects
                # (s,h), (kind,seed), (wall length,wall height), in that order.
                layers[0].uv[i].vector = (u * length, 1. - v * height)
                layers[1].uv[i].vector = (KINDS.index(kind), 1. - seed)
                layers[2].uv[i].vector = (length, 1. - height)
                tint.data[i].color = colour
                if custom:
                    custom.data[i].vector = face.normal
        copy.update()
        obj.data = copy
    except Exception:
        if not copy.users:
            bpy.data.meshes.remove(copy)
        if new_material and not new_material.users:
            bpy.data.materials.remove(new_material)
        raise
    return result
