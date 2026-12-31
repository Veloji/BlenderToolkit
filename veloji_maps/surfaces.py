"""An agent chooses receivers and optional caster sets by name. No selection, mode or light edits."""
import hashlib
import json
from pathlib import Path

import bpy
import numpy as np

from velojimaps_visual import pack2

from . import scene_visual as sv
from .scene_visual import BAKED, REPEAT

GROUND = "mat.ground@1"
APP_SUN = (0.114, -0.639, 0.761)      # toward the app's fixed sun, azimuth 169.9 degrees, 49.55 high


def _animated(owner):
    data = getattr(owner, "animation_data", None)
    return data and (data.action or data.drivers or data.nla_tracks)


def _exclude(obj):
    if obj.name not in bpy.context.scene.objects or obj.type != "MESH":
        return "outside scene or not a mesh"
    if obj.get("veloji_lod_from_mm", 0):
        return "alternate mesh LOD"
    if obj.hide_render or not obj.visible_get():
        return "hidden"
    parent = obj
    while parent is not None:
        if (_animated(parent) or _animated(parent.data) or parent.constraints or parent.rigid_body
                or parent.particle_systems):
            return "animated, constrained or simulated"
        parent = parent.parent
    if obj.modifiers or obj.data.shape_keys or not obj.data.polygons:
        return "use a static mesh with applied modifiers"
    for slot in obj.material_slots:
        mat = slot.material
        if mat and (_animated(mat) or _animated(mat.node_tree)):
            return "animated material"
    return None


def _photo(mat):
    nodes = mat.node_tree.nodes if mat and mat.node_tree else []
    photos = [n for n in nodes if n.type == 'TEX_IMAGE' and n.label == 'veloji:photo']
    return photos[0] if len(photos) == 1 and photos[0].image else None


def _receiver(obj):
    if not obj.is_editable or obj.override_library or obj.mode != "OBJECT" or len(obj.users_scene) != 1:
        return "use a local mesh in Object Mode in one scene"
    if len(obj.material_slots) != 1 or obj.material_slots[0].link != 'DATA':
        return "use one material on the mesh data"
    mat = obj.material_slots[0].material
    if not mat or mat.get("veloji_material") not in (GROUND, REPEAT, BAKED):
        return "use a tileable ground, repeat or baked photo"
    node = _photo(mat)
    if not node or node.image.source != "FILE" or node.image.packed_file or node.image.is_dirty:
        return "link one saved veloji:photo file"
    if node.image.colorspace_settings.name != "sRGB" or not node.image.filepath:
        return "link a static sRGB file"
    if not obj.data.uv_layers or node.projection != 'FLAT' or node.inputs['Vector'].is_linked:
        return "use Flat projection and put the mapping directly into UV0"
    return None


def _describe(obj):
    skip = _exclude(obj)
    row = dict(name=obj.name, casts=not skip and bool(obj.get("veloji_shadow_cast", True)))
    if skip:
        return dict(row, skip=skip)
    row.update(materials=sorted({s.material.get("veloji_material", "?") if s.material else "?"
                                 for s in obj.material_slots})[:6],
               ground=bool(obj.get("veloji_ground", False)))
    reason = _receiver(obj)
    if reason:
        return dict(row, receiver=False, reason=reason)
    layers = obj.data.uv_layers
    uv = sv._array(layers[0].uv, "vector", 2)
    has_tiles = bool((uv < 0).any() or (uv > 1).any())
    key = row["materials"][0]
    suggestion = ("inspect tileability and water mask" if key == GROUND and not has_tiles else
                  "native_repeat" if key == GROUND else "bake_shadows")
    return dict(row, receiver=True, uv1=len(layers) > 1, tiledUV0=has_tiles, suggestion=suggestion)


def plan(offset, limit):
    if type(offset) != int or offset < 0 or type(limit) != int or not 1 <= limit <= 12:
        return _failure("surface_page", "Use a nonnegative offset and a limit of 1..12.")
    bpy.context.view_layer.update()
    objects = sv._objects("VLJ_Scenery")
    rows = [_describe(obj) for obj in objects[offset:offset+limit]]
    return dict(ok=True, total=len(objects), offset=offset, objects=rows,
                next=offset+len(rows) if offset+len(rows) < len(objects) else None)


def _failure(code, fix):
    return dict(ok=False, error=code, fix=fix)


def _sun(direction):
    if direction is not None:
        if (not isinstance(direction, (list, tuple)) or len(direction) != 3 or
                not all(type(v) in (float, int) for v in direction)):
            raise ValueError("Pass [x,y,z] toward the sun in Blender world coordinates.")
        vec, name = np.asarray(direction, dtype=np.float64), "agent"
    else:
        lights = sorted((o for o in bpy.context.scene.objects if o.type == "LIGHT" and o.data.type == "SUN"
                         and o.visible_get() and not o.hide_render and o.data.energy > 0),
                        key=lambda o: (-o.data.energy, o.name))
        if lights:
            vec, name = np.asarray(lights[0].matrix_world.col[2][:3]), lights[0].name
        else:
            vec, name = np.array(APP_SUN), "app"
    length = np.linalg.norm(vec)
    if not np.isfinite(length) or length < 1e-8 or vec[2] <= 0:
        raise ValueError("Use a finite sun direction above the horizon (Z > 0).")
    return vec / length, name


def _casters(obj, objects, names, sun):
    if names is not None and (not isinstance(names, (list, tuple)) or not names or
                              not all(isinstance(n, str) for n in names)):
        raise ValueError("Pass a list of static caster names or omit casters for automatic discovery.")
    eligible = {o.name: o for o in objects if o != obj and o.get("veloji_shadow_cast", True) and not _exclude(o)}
    if names is not None:
        invalid = set(names) - eligible.keys()
        if invalid:
            raise ValueError(f"{sorted(invalid)[0]} cannot cast. Check surface_plan() and exclude the receiver.")
        return [eligible[name] for name in sorted(set(names))]
    # A parallel light cannot cast across disjoint projections onto its perpendicular plane.
    x = np.cross(sun, (1., 0., 0.) if abs(sun[0]) < .9 else (0., 1., 0.))
    basis = np.stack((x, np.cross(sun, x), sun)).T

    def bounds(o):
        mat = np.asarray(o.matrix_world)
        corners = (np.asarray(o.bound_box) @ mat[:3, :3].T + mat[:3, 3]) @ basis
        return corners.min(axis=0), corners.max(axis=0)

    low, high = bounds(obj)
    result = []
    for other in eligible.values():
        lo, hi = bounds(other)
        if np.all(hi >= low) and np.all(lo[:2] <= high[:2]):
            result.append(other)
    return result


def _shadow_image(raw):
    digest = hashlib.sha256(raw).hexdigest()
    directory = Path(bpy.data.filepath).parent / "veloji-shadows"
    directory.mkdir(exist_ok=True)
    file = directory / (digest + ".png")
    try:
        with file.open("xb") as stream:
            stream.write(raw)
    except FileExistsError:
        if file.read_bytes() != raw:
            raise ValueError("The existing shadow file changed. Move it aside and retry.")
    image = bpy.data.images.load(str(file), check_existing=False)
    image.filepath = "//veloji-shadows/" + file.name
    return image


def _group(obj):
    return obj.get("veloji_group", obj.name)


def _used(obj):
    """The materials on the faces of the mesh as it is exported, by slot."""
    polygons = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.polygons
    slots = obj.material_slots
    return {int(i): slots[int(i)].material for i in np.unique(sv._array(polygons, "material_index", dtype=np.int32))
            if i < len(slots)}


def _cannot_follow(level, old, bake):
    """Why a mesh level cannot take the base's new material and what to do about it, or None."""
    if not level.is_editable:
        return "cannot be edited (linked from a library: make the object and its data local first)"
    if level.mode != "OBJECT":
        return "cannot be edited (not in Object Mode: leave the other mode first)"
    if not level.data.is_editable:
        return "cannot take a material (the mesh is linked from a library: make it local first)"
    mesh = level.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    if not mesh.uv_layers:
        return "cannot repeat the photo yet (add UV0 for the repeating photo)"
    if bake:
        for index, mat in _used(level).items():
            problem = mat == old and sv.shadow_uv_problem(mesh, index)
            if problem:
                return f"cannot show the shadows yet ({problem})"
    return None


def _plan_levels(obj, objects, bake):
    """Levels must hold exactly the materials of their base meshes. Choose those that can follow obj to a new one.

    Returns None without levels, else all their names, the ones that follow and the distances whose levels will not
    fit the base meshes. In `wanted`, the materials of those, None is the new one: it gets its name when it is made."""
    old = obj.material_slots[0].material
    members = [o for o in objects if o.type == "MESH" and _group(o) == _group(obj)]
    levels = [o for o in members if o.get("veloji_lod_from_mm", 0)]
    if not levels:
        return None
    others = [mat for o in members if o != obj and o not in levels for mat in _used(o).values()]
    follow, reasons = [], {}
    for level in levels:
        if old not in _used(level).values():
            continue
        reason = _cannot_follow(level, old, bake)
        if reason:
            reasons.setdefault(reason, []).append(level.name)
        elif old not in others:
            follow.append(level)
    wanted = {mat.name for mat in others if mat} | {None}
    distances = {}
    for level in levels:
        held = {None if mat == old and level in follow else mat.name for mat in _used(level).values() if mat}
        names, materials = distances.setdefault(level["veloji_lod_from_mm"], ([], set()))
        names.append(level.name)
        materials |= held
    stuck = [(start, names) for start, (names, materials) in sorted(distances.items()) if materials != wanted]
    return dict(names=[o.name for o in levels], follow=follow, reasons=reasons, stuck=stuck, wanted=wanted,
                base=obj.name, bake=bake)


def _level_notice(plan, material=None):
    """Say what happens to the levels. A preview has no name for the new material yet.

    A group can have hundreds of level objects and an answer has 8 KiB, so name a few: result["levels"] names all."""
    text = [] if material else ["With apply=True:"]
    follow = sv.some([o.name for o in plan["follow"]])
    if follow and material:
        text.append(f"{follow} also changed to the new material {material}.")
    elif follow:
        text.append(f"{follow} {'get' if len(plan['follow']) > 1 else 'gets'} the new material too.")
    if follow and plan["bake"]:
        text.append("Keep the UV1 layout of the levels the same as the base's.")
    text += [f"{sv.some(names)} {reason}." for reason, names in plan["reasons"].items()]
    if plan["stuck"]:
        needed = [material or "the new material", *sorted(name for name in plan["wanted"] if name)]
        places = [f"at {start / 1000:g} m the level ({sv.some(names)})" for start, names in plan["stuck"]]
        places = sv.some(places, 900)
        text.append(f"{places[0].upper()}{places[1:]} must hold exactly the materials of the base meshes: "
                    f"{sv.some(needed, 300)}.")
        many = sum(len(names) for _, names in plan["stuck"]) > 1
        text.append("Until then the map does not build. Assign them" +
                    (", with the base's UV1 layout for the shadows," if plan["bake"] else "") +
                    (" or detach each of these levels, for example:" if many else " or detach the level:"))
        base, name = (json.dumps(name, ensure_ascii=False) for name in (plan["base"], plan["stuck"][0][1][0]))
        text.append(f"v.set_mesh_lod({base}, {name}, 0, apply=True)")
    return [dict(code="mesh_levels", message=" ".join(text))]


def _follow(levels, old, new, changed):
    """Give the levels the new material. Record each step in changed before taking it, for _unfollow."""
    copies = {}
    for level in levels:
        mesh = level.data
        # Another object with the same mesh, such as a linked duplicate elsewhere, keeps its material.
        if mesh.name not in copies and any(o.data == mesh and o not in levels for o in bpy.data.objects):
            copies[mesh.name] = mesh.copy()
        copy = copies.get(mesh.name)
        slots = [i for i, slot in enumerate(level.material_slots) if slot.material == old]
        changed.append((level, mesh, copy, slots))
        if copy:
            level.data = copy
        for i in slots:
            level.material_slots[i].material = new


def _unfollow(old, changed):
    for level, mesh, copy, slots in reversed(changed):
        level.data = mesh
        for i in slots:
            level.material_slots[i].material = old
    for copy in {step[2] for step in changed if step[2]}:
        bpy.data.meshes.remove(copy)


def _install(obj, key, uv=None, raw=None, levels=()):
    original = obj.data
    mesh = original.copy()
    changed = []
    mat = image = backup = group = None
    try:
        mat = original.materials[0].copy()
        mesh.materials[0] = mat
        result = sv.set_material(mat.name, key, {})
        if not result["ok"]:
            raise ValueError(result["fix"])
        if key == BAKED:
            image = _shadow_image(raw)
            nodes = mat.node_tree.nodes
            mask = next(n for n in nodes if n.type == "TEX_IMAGE" and n.label == "veloji:shadow")
            mask.image = image
            layers = mesh.uv_layers
            if len(layers) < 2:
                layers.new(name=sv.SHADOW_UV, do_init=False)
            layers[1].uv.foreach_set("vector", np.ascontiguousarray(uv, dtype=np.float32).ravel())
            mask.inputs['Vector'].links[0].from_node.uv_map = layers[1].name
        mesh.uv_layers[0].active_render = True
        mesh.update()
        backup = obj.copy()
        backup.name = obj.name + " (source)"
        group = bpy.data.collections.new("Veloji surface sources")
        group.hide_render = group.hide_viewport = True
        bpy.context.scene.collection.children.link(group)
        group.objects.link(backup)
        obj.data = mesh
        _follow(levels, original.materials[0], mat, changed)
        return dict(backup=backup.name, material=mat.name, shadow=image.name if image else None)
    except Exception:
        _unfollow(original.materials[0], changed)
        if obj.data == mesh:
            obj.data = original
        if backup:
            bpy.data.objects.remove(backup, do_unlink=True)
        if group:
            bpy.data.collections.remove(group)
        bpy.data.meshes.remove(mesh)
        if mat:
            bpy.data.materials.remove(mat)
        if image:
            bpy.data.images.remove(image)
        raise


def prepare(object_name, *, apply, bake=False, casters=None, sun_direction=None, resolution=None, strength=None):
    if type(apply) is not bool:
        return _failure("surface_apply", "Use a boolean for apply.")
    bpy.context.view_layer.update()
    objects = sv._objects("VLJ_Scenery")
    obj = next((o for o in objects if o.name == object_name), None)
    if not obj:
        return _failure("surface_object", "Choose a mesh name from surface_plan().")
    issue = _exclude(obj) or _receiver(obj)
    if issue:
        return _failure("surface_receiver", issue)
    mat = obj.material_slots[0].material
    if not bake and mat["veloji_material"] == BAKED:
        return _failure("surface_receiver", "Baked already repeats UV0. Keep the existing shadow.")
    key = BAKED if bake else REPEAT
    result = dict(ok=True, applied=False, object=obj.name, key=key, extraTriangles=0, minApp=pack2.MIN_APP)
    if mat["veloji_material"] == GROUND:
        result["review"] = "Use tileable dry land only. Ground alpha water and atlas clamping are lost."
    levels = _plan_levels(obj, objects, bake)
    if levels:
        result["levels"] = levels["names"]
        if bake or mat["veloji_material"] != REPEAT:
            result["notices"] = _level_notice(levels)

    def install(*shadow):
        result.update(_install(obj, key, *shadow, levels=levels["follow"] if levels else ()), applied=True)
        if levels:
            result["notices"] = _level_notice(levels, result["material"])

    if apply and (not bpy.data.filepath or not sv.linked_path(_photo(mat).image.filepath.replace(chr(92), "/"))):
        return _failure("surface_file", "Save the .blend and link the photo with a relative path.")
    if not bake:
        if apply and mat["veloji_material"] != REPEAT:
            install()
        return result
    if type(resolution) != int or not 32 <= resolution <= 4096 or resolution & (resolution-1):
        return _failure("shadow_resolution", "Use a power of two from 32 to 4096.")
    if type(strength) not in (float, int) or not 0 < strength <= 1:
        return _failure("shadow_strength", "Use 0 < strength <= 1 in linear light.")
    try:
        from . import shadow
        sun, light = _sun(sun_direction)
        blockers = _casters(obj, objects, casters, sun)
        uv, mapping = shadow.mapping(obj, resolution)
        result.update(casterCount=len(blockers), casters=[o.name for o in blockers], sunDirection=sun.tolist(),
                      sun=light, resolution=resolution, strength=strength, uv1=mapping)
        if apply:
            if not blockers:
                return _failure("shadow_empty", "No static casters overlap. Check the sun and surface_plan().")
            raw, shaded, covered = shadow.bake(obj, uv, blockers, sun, resolution, strength)
            if not shaded:
                return _failure("shadow_empty", "No shadows reached the receiver. Check the sun, masks and UV1.")
            install(uv, raw)
            result.update(shadedTexels=shaded, coveredTexels=covered)
        return result
    except ValueError as exc:
        return _failure("shadow_setup", str(exc))
