"""Read the Blender scenery conventions into the writer's in-memory value."""
import math
import os
from pathlib import Path

import bpy
import numpy as np

from velojimaps import distance
from velojimaps_visual import source

from . import scene
from .scene import has_visual, linked_path


def _objects(collection):
    col = bpy.data.collections.get(collection)
    return sorted(col.all_objects, key=lambda o: o.name) if col else []


def _key(owner, key, default):
    return scene.plain(owner.get("veloji_" + key, default))


def _unknown(owner, known, issues):
    for key in owner.keys():
        if key.startswith("veloji_") and key[7:] not in known:
            issues.append({"code": "keys.unknown", "where": f"{owner.name}.{key}", "severity": "warning",
                           "actor": "person", "fix": "check the spelling against the scene conventions"})


def set_block_world(obj, world):
    """Import a known float64 PLY transform without losing its low bits in Blender's float32 object properties.

    The editable block carries the pose. Its ordinary parent inverse carries the small residual, so the viewport
    and a subsequent export use the same transform. Called when constructing a scene from a known placement.
    """
    from mathutils import Matrix

    parent = np.asarray(obj.parent.matrix_world, dtype=np.float64)
    local = np.linalg.solve(parent, np.asarray(world, dtype=np.float64))
    obj.matrix_basis = Matrix(local.tolist())
    rounded = np.asarray(obj.matrix_basis, dtype=np.float64)
    obj.matrix_parent_inverse = Matrix((local @ np.linalg.inv(rounded)).tolist())


def _read_block(obj, issues):
    _unknown(obj, {"type", "name", "fine", "coarse", "far", "need_mm"}, issues)
    levels = []
    for key in ("fine", "coarse", "far"):
        link = _key(obj, key, {})
        if not isinstance(link, dict):
            link = {}
        levels.append({"path": linked_path(link.get("file")), "sha256": link.get("sha256"), "splats": link.get("splats")})
    frame = obj.parent
    frame_world = np.asarray(frame.matrix_world, dtype=np.float64) if frame else np.eye(4)
    if frame and obj.parent_type == "OBJECT" and not obj.constraints:
        # Blender computes matrix_local from its single-precision world matrices; avoid undoing a large translation.
        world = frame_world @ np.asarray(obj.matrix_parent_inverse, dtype=np.float64) @ np.asarray(obj.matrix_basis, dtype=np.float64)
    else:
        world = np.array(obj.matrix_world, dtype=np.float64)
    for mod in obj.modifiers:
        if mod.type == "NODES" and mod.node_group and mod.node_group.name == "VLJ_SplatView@1":
            socket = mod.node_group.interface.items_tree.get("Pivot")
            if socket is not None:
                pivot = getattr(mod.properties.inputs, socket.identifier).value
                world[:3, 3] -= world[:3, :3] @ np.asarray(pivot, dtype=np.float64)
            break
    return {"name": _key(obj, "name", obj.name), "levels": levels, "matrix": world, "frame": frame_world,
            "needMm": _key(obj, "need_mm", [])}


def _array(items, prop, width=1, dtype=np.float32):
    data = np.empty(len(items) * width, dtype=dtype)
    items.foreach_get(prop, data)
    return data.reshape(-1, width) if width > 1 else data


def image_pixels(image):
    """Decode a linked image as top-row-first RGBA8. Limit temporary colour-conversion arrays to a strip."""
    from velojimaps_visual import VisualError
    if image.packed_file:
        raise VisualError("image_packed", "unpack the image and link its file")
    width, height = image.size
    # Blender 5.3 exposes byte-backed PNG pixels in their file encoding, including sRGB-tagged PNGs.
    linear_to_srgb = image.is_float and image.colorspace_settings.name == "sRGB"
    rgba = np.empty((height, width, 4), dtype=np.float32)
    image.pixels.foreach_get(rgba.reshape(-1))
    if image.source == "FILE" and not image.is_dirty:
        image.buffers_free()
    out = np.empty((height, width, 4), dtype=np.uint8)
    rows = max(1, 262144 // max(1, width))
    for start in range(0, height, rows):
        stop = min(height, start + rows)
        strip = rgba[start:stop]
        if linear_to_srgb:
            rgb = strip[:, :, :3]
            rgb[:] = np.where(rgb <= 0.0031308, 12.92 * rgb, 1.055 * np.maximum(rgb, 0) ** (1 / 2.4) - 0.055)
        out[height - stop:height - start] = np.floor(255 * np.clip(strip[::-1], 0, 1) + 0.5).astype(np.uint8)
    return out


def texture_pixels(value):
    """Read each referenced image on demand. A caller can encode it and release its array before asking for the next."""
    for name in value.textures:
        yield name, image_pixels(bpy.data.images[name])


def _cached_image_files(value, name, uses, tools, cache, prepared):
    import hashlib
    import json
    from velojimaps_visual import cache as cache_tools, index, texture

    image = bpy.data.images[name]
    if image.packed_file:
        raise source.VisualError("image_packed", "unpack the image and link its file")
    path = value.textures[name]["path"]
    file_sha = None
    interpretation = [image.colorspace_settings.name, image.alpha_mode]
    interpretations = cache.data.setdefault("imageSettings", {})
    if path and not image.is_dirty:
        file_sha = value.textures[name].get("sourceHash")
        if not file_sha:
            with path.open("rb") as file:
                file_sha = hashlib.file_digest(file, "sha256").hexdigest()
    pixel_sha = cache.memo.get(file_sha) if file_sha and interpretations.get(file_sha) == interpretation else None
    with open(texture.PIN_FILE, "rb") as pin:
        encoder_sha = json.load(pin)["binaries"][texture.platform_word()]["sha256"]
    pixels = None
    for colour, cap, sky in uses:
        settings = {"colour": colour, "block": 6, "preset": "medium", "mips": not sky,
                    "encoder": encoder_sha, "maxSize": cap or 0}
        recipe = cache_tools.key("texture", "ktx2astc@1", settings, [pixel_sha]) if pixel_sha else None
        item = cache.lookup(recipe) if recipe else None
        if not item and pixels is None:
            if file_sha:
                image.reload()
            pixels = image_pixels(image)
            pixel_sha = cache_tools.pixel_fingerprint(pixels)
            if file_sha:
                with path.open("rb") as file:
                    if hashlib.file_digest(file, "sha256").hexdigest() != file_sha:
                        raise OSError("the linked image changed while decoding")
                cache.memo[file_sha] = pixel_sha
                interpretations[file_sha] = interpretation
            recipe = cache_tools.key("texture", "ktx2astc@1", settings, [pixel_sha])
            item = cache.lookup(recipe)
        if item is None:
            raw = texture.authored_file(pixels, colour, sky=sky, max_size=cap, tools=tools)
            item = cache.put(recipe, index.visual_file("ktx2astc@1", raw))
        if prepared:
            from velojimaps_visual.build import WrittenFile
            file = WrittenFile.cached(cache, item)
        else:
            file = cache.raw(item)
        yield (name, colour, cap, sky), file


def encoded_textures(value, tools=None, *, cache=None, prepared=False):
    """Yield each encoded use of an image. Catalogue slots choose the file colour space and size cap."""
    from velojimaps.visual.gzipstrict import load_catalogue
    from velojimaps_visual import texture

    catalogue = load_catalogue()
    uses = {}
    for mat in value.materials.values():
        entry = source.material_fields(mat, catalogue, mat["key"])
        for slot, image_name in mat["textures"].items():
            rule = entry["textures"][slot]
            uses.setdefault(image_name, set()).add((rule["colour"], rule["maxSize"], False))
    if value.sky:
        uses.setdefault(value.sky["image"], set()).add(("srgb", None, True))
    for name in sorted(uses):
        ordered = sorted(uses[name], key=lambda item: (item[0], item[2], item[1] or 0))
        if cache is not None:
            yield from _cached_image_files(value, name, ordered, tools, cache, prepared)
            continue
        pixels = image_pixels(bpy.data.images[name])
        for colour, cap, sky in ordered:
            yield (name, colour, cap, sky), texture.authored_file(pixels, colour, sky=sky, max_size=cap, tools=tools)
        del pixels


def _image(image, value, issues):
    if image.name not in value.textures:
        if image.packed_file:
            issues.append(source.refusal("image_packed", image.name, "unpack the image and link its file"))
        srgb = image.colorspace_settings.name == "sRGB"
        value.textures[image.name] = {"name": image.name, "colourSpace": "srgb" if srgb else "linear",
                                      "path": linked_path(image.filepath.replace(os.sep, "/"))}
    return image.name


def _preview_group(entry):
    name = entry["preview"]
    group = bpy.data.node_groups.get(name)
    if group:
        return group
    group = bpy.data.node_groups.new(name, "ShaderNodeTree")
    inputs = group.nodes.new("NodeGroupInput")
    output = group.nodes.new("NodeGroupOutput")
    bsdf = group.nodes.new("ShaderNodeBsdfPrincipled")
    colour = group.interface.new_socket(name="Colour", in_out="INPUT", socket_type="NodeSocketColor")
    colour.default_value = (0.8, 0.8, 0.8, 1)
    rough = group.interface.new_socket(name="Roughness", in_out="INPUT", socket_type="NodeSocketFloat")
    rough.min_value, rough.max_value, rough.default_value = 0, 1, 1
    group.interface.new_socket(name="Surface", in_out="OUTPUT", socket_type="NodeSocketShader")
    group.links.new(inputs.outputs["Colour"], bsdf.inputs["Base Color"])
    group.links.new(inputs.outputs["Roughness"], bsdf.inputs["Roughness"])
    group.links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    return group


def set_material(name, key, params):
    from velojimaps.visual.gzipstrict import load_catalogue
    from velojimaps_visual import VisualError
    mat = bpy.data.materials.get(name) if isinstance(name, str) else None
    if mat is None:
        return {"ok": False, "error": "material_unknown", "fix": "choose an existing Blender material"}
    try:
        # Choosing a material comes before assigning the image in its picker. Export validates required slots.
        entry = source.material_fields({"key": key, "params": params}, load_catalogue(), name, require_images=False)
    except VisualError as exc:
        return {"ok": False, "error": exc.code, "fix": exc.detail}
    mat.use_nodes = True
    tree = mat.node_tree
    preview = next((node for node in tree.nodes if node.type == "GROUP" and node.name == "Veloji Preview"), None)
    if preview is None:
        preview = tree.nodes.new("ShaderNodeGroup")
        preview.name = "Veloji Preview"
    for socket in preview.inputs:
        for link in list(socket.links):
            if link.from_node.type == "TEX_IMAGE" and link.from_node.label.startswith("veloji:"):
                tree.links.remove(link)
    preview.node_tree = _preview_group(entry)
    params = {} if params is None else params
    if "Colour" in preview.inputs:
        preview.inputs["Colour"].default_value = [v / 1e6 for v in params.get("colour", [800000] * 3 + [1000000])]
    if "Roughness" in preview.inputs:
        preview.inputs["Roughness"].default_value = params.get("roughness", 1000000) / 1e6
    slots = entry["textures"]
    for node in tree.nodes:
        if node.type == "TEX_IMAGE" and node.label.startswith("veloji:") and node.label[7:] not in slots:
            node.label = node.label[7:]
    for slot in slots:
        label = "veloji:" + slot
        node = next((n for n in tree.nodes if n.type == "TEX_IMAGE" and n.label == label), None)
        if node is None:
            node = tree.nodes.new("ShaderNodeTexImage")
            node.label = label
        destination = preview.inputs.get(slot.title())
        if destination is None and slot == "photo":
            destination = preview.inputs.get("Colour")
        if destination is not None:
            tree.links.new(node.outputs["Color"], destination)
    output = next((n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    if output is None:
        output = tree.nodes.new("ShaderNodeOutputMaterial")
    if preview.outputs.get("Surface"):
        tree.links.new(preview.outputs["Surface"], output.inputs["Surface"])
    mat["veloji_material"] = key
    mat["veloji_params"] = params
    return {"ok": True, "material": mat.name, "key": key}


def _material(mat, value, issues):
    if mat is None:
        return ""
    if mat.name not in value.materials:
        _unknown(mat, {"material", "params"}, issues)
        textures = {}
        if mat.node_tree:
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.label.startswith("veloji:") and node.image:
                    slot = node.label[7:]
                    textures[slot] = _image(node.image, value, issues)
        value.materials[mat.name] = {"key": _key(mat, "material", None), "params": _key(mat, "params", {}),
                                     "textures": textures}
    return mat.name


def _geometry(mesh):
    corners = _array(mesh.loops, "vertex_index", dtype=np.int32)
    rows = {"corners": corners, "normals": _array(mesh.corner_normals, "vector", 3)}
    for number, layer in enumerate(list(mesh.uv_layers)[:3]):
        uv = _array(layer.uv, "vector", 2)
        uv[:, 1] = np.float32(1) - uv[:, 1]
        rows[f"uv{number}"] = uv
    if mesh.uv_layers:
        mesh.calc_tangents(uvmap=mesh.uv_layers[0].name)
        rows["tangents"] = _array(mesh.loops, "tangent", 3)
        rows["signs"] = _array(mesh.loops, "bitangent_sign")
    attr = mesh.color_attributes.get("Color")
    if attr and attr.domain in ("POINT", "CORNER"):
        rgba = _array(attr.data, "color", 4)
        if attr.domain == "POINT":
            rgba = rgba[corners]
        rows["colours"] = np.floor(np.clip(rgba, 0, 1) * 255 + 0.5).astype(np.uint8)
    return rows


def read_mesh(obj, value, issues, payload=False):
    _unknown(obj, {"name", "group", "ground", "draw_mm", "need_mm"}, issues)
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.data
    sizes = _array(mesh.polygons, "loop_total", dtype=np.int32)
    indices = _array(mesh.polygons, "material_index", dtype=np.int32)
    slots = []
    if np.any((sizes != 3) & (sizes != 4)):
        issues.append(source.refusal("mesh_ngon", obj.name, "add a Triangulate modifier (Quad Method: Shortest Diagonal)"))
        payload = False
    if payload:
        positions = _array(mesh.vertices, "co", 3)
        rows = _geometry(mesh)
    for index in np.unique(indices):
        material = obj.material_slots[int(index)].material if index < len(obj.material_slots) else None
        name = _material(material, value, issues)
        if material is None:
            issues.append(source.refusal("material_unknown", obj.name, "assign a catalogue material to each face"))
        selection = indices == index
        slot = {"material": name, "faceSizes": sizes[selection]}
        if payload:
            mask = np.repeat(selection, sizes)
            slot.update(positions=positions, **{key: arr[mask] for key, arr in rows.items()})
        slots.append(slot)
    return {"name": _key(obj, "name", obj.name), "object": obj.name, "group": _key(obj, "group", obj.name),
            "ground": _key(obj, "ground", False), "matrix": np.array(evaluated.matrix_world, dtype=np.float64),
            "needMm": _key(obj, "need_mm", []), "drawMm": _key(obj, "draw_mm", None), "slots": slots}


def read(doc, *, payload=False):
    """Meshes are in object-name order. Geometry and decoded pixels are loaded only for a build."""
    route = doc["VLJ_Route"]
    points = list(zip(*(route["points"][k] for k in scene.INT_KEYS)))
    lap = distance.dist_mm(points, route["cyclic"])[1] if len(points) > 1 else 0
    value = source.Scenery(lap_mm=lap, cyclic=route["cyclic"], settings=doc["VLJ_Map"].get("veloji_scenery", {}),
                           hidden=route["properties"].get("veloji_hidden_road_mm", []))
    issues = []
    for obj in _objects("VLJ_Splats"):
        if obj.get("veloji_type") == "splat_block":
            value.blocks.append(_read_block(obj, issues))
        elif obj.name == "VLJ_SplatFrame":
            _unknown(obj, set(), issues)
        else:
            issues.append(source.refusal("visual_parts_not_supported_yet", obj.name, "use a splat block in VLJ_Splats"))
    for obj in _objects("VLJ_Scenery"):
        if obj.type == "MESH":
            value.meshes.append(read_mesh(obj, value, issues, payload))
        else:
            issues.append(source.refusal("visual_parts_not_supported_yet", obj.name, "use a mesh in VLJ_Scenery"))
    world = bpy.context.scene.world
    if world and world.node_tree:
        for node in world.node_tree.nodes:
            if node.type == "TEX_ENVIRONMENT" and node.label == "veloji:sky" and node.image:
                image = _image(node.image, value, issues)
                rotation = 0.0
                links = node.inputs["Vector"].links
                if links and links[0].from_node.type == "MAPPING":
                    rotation = links[0].from_node.inputs["Rotation"].default_value.z
                value.sky = {"image": image, "yawMdeg": round(math.degrees(rotation) * 1000)}
    return value, issues


def issues_for(doc, *, check_hashes=False):
    value, findings = read(doc)
    findings.extend(source.check(value, check_hashes=check_hashes))
    return [{"code": i["error"], "severity": "error", "where": i["where"], "fix": i["fix"], "actor": "person"}
            if "error" in i else i for i in findings]
