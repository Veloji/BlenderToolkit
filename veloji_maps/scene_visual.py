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

FOLIAGE = "mat.foliage@1"
CUTOFF = 0.30


def existing_mask(mat):
    """Recognize a single RGBA texture driving the active Principled colour and opacity.

    Never infer a material from a file name or an RGBA image alone. Ground
    uses its alpha channel for water. Only an explicit selection changes it.
    """
    if not mat or not mat.node_tree:
        return None
    nodes = mat.node_tree.nodes
    output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    if not output or not output.inputs["Surface"].is_linked:
        return None
    shader = output.inputs["Surface"].links[0].from_node
    if shader.type != "BSDF_PRINCIPLED":
        return None
    colour, alpha = shader.inputs["Base Color"], shader.inputs["Alpha"]
    if not colour.is_linked or not alpha.is_linked:
        return None
    tex = colour.links[0].from_node
    if tex.type != "TEX_IMAGE" or not tex.image or colour.links[0].from_socket != tex.outputs["Color"]:
        return None
    mask = alpha.links[0].from_node
    if mask.type == "MATH" and mask.operation == "GREATER_THAN" and not mask.inputs[1].is_linked:
        alpha = mask.inputs[0]
    return tex.image if alpha.is_linked and alpha.links[0].from_socket == tex.outputs["Alpha"] else None


def foliage_problem(image, cap):
    """Check Blender's original channel depth before RGB expands to opaque RGBA."""
    if image.source != "FILE" or not image.filepath:
        return "texture_colour", "link an sRGB RGBA image file with an alpha mask"
    if image.colorspace_settings.name != "sRGB" or image.alpha_mode not in ("STRAIGHT", "CHANNEL_PACKED"):
        return "texture_colour", "choose sRGB and Straight or Channel Packed alpha for the cutout"
    width, height = image.size
    if not width or not height:
        return "texture_colour", "relink a readable sRGB RGBA image with an alpha mask"
    if max(width, height) > cap:
        return "texture_too_large", f"resize the cutout image to at most {cap} pixels on each side"
    if image.depth not in (32, 64, 128):
        return "texture_colour", "use an RGBA file with a separate alpha channel, such as a transparent PNG"
    return None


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


def image_pixels(image, *, release=True):
    """Decode a linked image as top-row-first RGBA8. Limit temporary colour-conversion arrays to a strip."""
    from velojimaps_visual import VisualError
    if image.packed_file:
        raise VisualError("image_packed", "unpack the image and link its file")
    width, height = image.size
    # Blender 5.3 exposes byte-backed PNG pixels in their file encoding, including sRGB-tagged PNGs.
    linear_to_srgb = image.is_float and image.colorspace_settings.name == "sRGB"
    rgba = np.empty((height, width, 4), dtype=np.float32)
    image.pixels.foreach_get(rgba.reshape(-1))
    if release and image.source == "FILE" and not image.is_dirty:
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


def _cached_image_files(value, name, uses, tools, cache, prepared, cutouts):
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
        block = 4 if (name, colour, cap, sky) in cutouts else 6
        settings = {"colour": colour, "block": block, "preset": "medium", "mips": not sky,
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
            raw = texture.authored_file(pixels, colour, sky=sky, block=block, max_size=cap, tools=tools)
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
    cutouts = set()
    for mat in value.materials.values():
        entry = source.material_fields(mat, catalogue, mat["key"])
        for slot, image_name in mat["textures"].items():
            rule = entry["textures"][slot]
            uses.setdefault(image_name, set()).add((rule["colour"], rule["maxSize"], False))
            if entry["key"] == FOLIAGE:
                # Finer ASTC blocks for thin silhouettes. A shared ground
                # image keeps its own encoder settings and cache entry.
                problem = foliage_problem(bpy.data.images[image_name], rule["maxSize"])
                if problem:
                    raise source.VisualError(*problem)
                cutouts.add((image_name, rule["colour"], rule["maxSize"], False))
    if value.sky:
        uses.setdefault(value.sky["image"], set()).add(("srgb", None, True))
    for name in sorted(uses):
        ordered = sorted(uses[name], key=lambda item: (item[0], item[2], item[1] or 0))
        if cache is not None:
            yield from _cached_image_files(value, name, ordered, tools, cache, prepared, cutouts)
            continue
        pixels = image_pixels(bpy.data.images[name])
        for colour, cap, sky in ordered:
            use = name, colour, cap, sky
            yield use, texture.authored_file(pixels, colour, sky=sky, block=4 if use in cutouts else 6,
                                             max_size=cap, tools=tools)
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
    if entry["key"] == FOLIAGE:
        # Match the app's fixed test exactly. Equality passes, and there is no translucent range.
        mask = group.interface.new_socket(name="Alpha", in_out="INPUT", socket_type="NodeSocketFloat")
        mask.default_value = 1
        discard = group.nodes.new("ShaderNodeMath")
        discard.operation = "LESS_THAN"
        discard.inputs[1].default_value = CUTOFF
        discard.label = "Discard below 0.30"
        coverage = group.nodes.new("ShaderNodeMath")
        coverage.operation = "SUBTRACT"
        coverage.inputs[0].default_value = 1
        group.links.new(inputs.outputs["Alpha"], discard.inputs[0])
        group.links.new(discard.outputs[0], coverage.inputs[1])
        group.links.new(coverage.outputs[0], bsdf.inputs["Alpha"])
        inputs.location, discard.location, coverage.location = (-660, 0), (-460, -200), (-260, -200)
        output.location = (320, 0)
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
    detected = existing_mask(mat) if key == FOLIAGE else None
    preview = next((node for node in tree.nodes if node.type == "GROUP" and node.name == "Veloji Preview"), None)
    if preview is None:
        preview = tree.nodes.new("ShaderNodeGroup")
        preview.name = "Veloji Preview"
        preview.location = (-60, 370)
    for socket in preview.inputs:
        for link in list(socket.links):
            if link.from_node.type == "TEX_IMAGE" and link.from_node.label.startswith("veloji:"):
                tree.links.remove(link)
    preview.node_tree = _preview_group(entry)
    if key == FOLIAGE:
        mat.use_backface_culling = False
        mat.use_transparency_overlap = True
        mat.surface_render_method = "DITHERED"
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
            node.location = (preview.location.x - 350, preview.location.y)
        destination = preview.inputs.get(slot.title())
        if destination is None and slot == "photo":
            destination = preview.inputs.get("Colour")
        if destination is not None:
            tree.links.new(node.outputs["Color"], destination)
        if key == FOLIAGE and preview.inputs.get("Alpha"):
            if not node.image and detected:
                node.image = detected
            node.extension = "EXTEND"
            tree.links.new(node.outputs["Alpha"], preview.inputs["Alpha"])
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
        key = _key(mat, "material", None)
        textures = {}
        if mat.node_tree:
            if key == FOLIAGE:
                from velojimaps.visual.gzipstrict import load_catalogue
                cap = load_catalogue()[FOLIAGE]["textures"]["photo"]["maxSize"]
                photos = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.label == "veloji:photo"]
                if len(photos) > 1:
                    issues.append(source.refusal("material_param", mat.name, "keep one veloji:photo node"))
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.label.startswith("veloji:") and node.image:
                    slot = node.label[7:]
                    if key == FOLIAGE and slot == "photo":
                        problem = foliage_problem(node.image, cap)
                        if problem:
                            issues.append(source.refusal(problem[0], node.image.name, problem[1]))
                    textures[slot] = _image(node.image, value, issues)
        value.materials[mat.name] = {"key": key, "params": _key(mat, "params", {}),
                                     "textures": textures}
    return mat.name


def _geometry(mesh, tangents=True):
    corners = _array(mesh.loops, "vertex_index", dtype=np.int32)
    rows = {"corners": corners, "normals": _array(mesh.corner_normals, "vector", 3)}
    for number, layer in enumerate(list(mesh.uv_layers)[:3]):
        uv = _array(layer.uv, "vector", 2)
        uv[:, 1] = np.float32(1) - uv[:, 1]
        rows[f"uv{number}"] = uv
    if tangents and mesh.uv_layers:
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


def _expanded_tangents(positions, rows, sizes):
    # Blender rejects calc_tangents on n-gons. Give it only exported corners.
    temp = bpy.data.meshes.new("Veloji temporary tangent mesh")
    try:
        temp.vertices.add(len(positions))
        temp.vertices.foreach_set("co", positions.ravel())
        temp.loops.add(len(rows["corners"]))
        temp.loops.foreach_set("vertex_index", rows["corners"].ravel())
        temp.polygons.add(len(sizes))
        temp.polygons.foreach_set("loop_start", np.cumsum(sizes, dtype=np.int32)-sizes)
        temp.polygons.foreach_set("use_smooth", np.ones(len(sizes), dtype=bool))
        temp.update(calc_edges=True)
        temp.normals_split_custom_set(rows["normals"].tolist())
        uv = temp.uv_layers.new(name="UV0")
        original = rows["uv0"].copy()
        original[:, 1] = np.float32(1) - original[:, 1]
        uv.uv.foreach_set("vector", original.ravel())
        temp.calc_tangents(uvmap=uv.name)
        rows["tangents"] = _array(temp.loops, "tangent", 3)
        rows["signs"] = _array(temp.loops, "bitangent_sign")
    finally:
        bpy.data.meshes.remove(temp)


def _triangulated_faces(mesh, sizes, indices):
    """Expand only simple planar n-gons using Blender's evaluated loop indices."""
    mesh.calc_loop_triangles()
    faces = _array(mesh.loop_triangles, "polygon_index", dtype=np.int32)
    loops = _array(mesh.loop_triangles, "loops", 3, np.int32)
    selected = sizes > 4
    if np.any(sizes < 3) or np.any(sizes > 256):
        return None
    xyz = _array(mesh.vertices, "co", 3).astype(np.float64)
    verts = _array(mesh.loops, "vertex_index", dtype=np.int32)
    starts = _array(mesh.polygons, "loop_start", dtype=np.int32)
    offsets = np.r_[0, np.cumsum(sizes - 2, dtype=np.int64)]
    if not np.array_equal(faces, np.repeat(np.arange(len(sizes)), sizes - 2)):
        return None
    for i in np.flatnonzero(selected):
        pts = xyz[verts[starts[i]:starts[i]+sizes[i]]]
        relative = pts - pts[0]
        extent = np.max(np.abs(relative))
        if not np.isfinite(extent) or extent <= 0:
            return None
        relative /= extent
        normal = np.cross(relative, np.roll(relative, -1, axis=0)).sum(axis=0)
        length = np.linalg.norm(normal)
        if length < 1e-10:
            return None
        normal /= length
        if np.max(np.abs(relative @ normal)) > 1e-5:
            return None
        # Reject crossed edges, zero area ears and ambiguous collinear outlines.
        xy = np.delete(relative, np.argmax(np.abs(normal)), axis=1)
        edge = np.roll(xy, -1, axis=0) - xy
        delta = xy[None, :, :] - xy[:, None, :]
        cross = edge[:, None, 0] * delta[:, :, 1] - edge[:, None, 1] * delta[:, :, 0]
        spans = cross * np.roll(cross, -1, axis=1) <= 0
        ii,jj = np.triu_indices(len(xy), 2)
        separated = ((np.maximum(xy, xy+edge)[ii] < np.minimum(xy, xy+edge)[jj]) |
                     (np.maximum(xy, xy+edge)[jj] < np.minimum(xy, xy+edge)[ii])).any(axis=1)
        if np.any(spans[ii,jj] & spans[jj,ii] & ~separated & (jj-ii != len(xy)-1)):
            return None
        tri = relative[loops[offsets[i]:offsets[i+1]] - starts[i]]
        if np.any((np.cross(tri[:,1]-tri[:,0], tri[:,2]-tri[:,0]) @ normal) <= 1e-12):
            return None
    # Keep authored triangles and quads on their existing export path.
    order = np.repeat(np.arange(len(sizes)), np.where(selected, sizes-2, 1))
    new_sizes = np.where(selected, 3, sizes)[order]
    corners = np.empty(int(new_sizes.sum()), dtype=np.int32)
    expand = np.repeat(selected[order], new_sizes)
    corners[~expand] = np.flatnonzero(~np.repeat(selected, sizes))
    corners[expand] = loops[selected[faces]].ravel()
    return new_sizes, indices[order], corners


def read_mesh(obj, value, issues, payload=False, *, tangents=True):
    _unknown(obj, {"name", "group", "ground", "draw_mm", "need_mm"}, issues)
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.data
    sizes = _array(mesh.polygons, "loop_total", dtype=np.int32)
    indices = _array(mesh.polygons, "material_index", dtype=np.int32)
    slots = []
    corners = None
    if np.any((sizes != 3) & (sizes != 4)):
        expanded = _triangulated_faces(mesh, sizes, indices)
        if expanded is None:
            issues.append(source.refusal("mesh_ngon", obj.name,
                "use simple planar faces of up to 256 corners or triangulate the invalid face manually"))
            payload = False
        else:
            sizes, indices, corners = expanded
    if payload:
        positions = _array(mesh.vertices, "co", 3)
        rows = _geometry(mesh, tangents=tangents and corners is None)
        if corners is not None:
            rows = {key: arr[corners] for key, arr in rows.items()}
            if tangents and "uv0" in rows:
                _expanded_tangents(positions, rows, sizes)
    for index in np.unique(indices):
        material = obj.material_slots[int(index)].material if index < len(obj.material_slots) else None
        name = _material(material, value, issues)
        if material is None:
            issues.append(source.refusal("material_unknown", obj.name, "assign a catalogue material to each face"))
        elif value.materials[name]["key"] == FOLIAGE and not mesh.uv_layers:
            issues.append(source.refusal("material_param", obj.name, "add a UV map for the foliage photo (UV0)"))
        selection = indices == index
        slot = {"material": name, "faceSizes": sizes[selection]}
        if payload:
            mask = np.repeat(selection, sizes)
            slot.update(positions=positions, **{key: arr[mask] for key, arr in rows.items()})
        slots.append(slot)
    return {"name": _key(obj, "name", obj.name), "object": obj.name, "group": _key(obj, "group", obj.name),
            "ground": _key(obj, "ground", False), "matrix": np.array(evaluated.matrix_world, dtype=np.float64),
            "needMm": _key(obj, "need_mm", []), "drawMm": _key(obj, "draw_mm", None), "slots": slots}


def read(doc, *, payload=False, mesh_key=None):
    """With mesh_key, reduce each evaluated mesh immediately and skip derived tangents."""
    # Resolve pending parent edits before reading the splat frame, even without meshes.
    bpy.context.evaluated_depsgraph_get()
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
            row = read_mesh(obj, value, issues, payload, tangents=mesh_key is None)
            value.meshes.append(mesh_key(row) if mesh_key else row)
            del row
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
    # Inspect alpha only on explicit validation, once per image. Do not copy
    # pixels on every panel redraw or put them in the project fingerprint.
    if not any("error" in i for i in findings):
        photos = {m["textures"]["photo"] for m in value.materials.values() if m["key"] == FOLIAGE}
        for name in sorted(photos):
            image = bpy.data.images[name]
            pixels = np.empty(image.size[0] * image.size[1] * 4, dtype=np.float32)
            image.pixels.foreach_get(pixels)
            alpha = pixels[3::4]
            if alpha.max() < CUTOFF or alpha.min() >= CUTOFF:
                effect = "fully hidden" if alpha.max() < CUTOFF else "fully opaque"
                findings.append({"code": "foliage_uniform_mask", "where": name, "severity": "warning",
                                 "actor": "person", "fix": f"The cutout is {effect}. Check alpha against 0.30."})
            del alpha, pixels
    return [{"code": i["error"], "severity": "error", "where": i["where"], "fix": i["fix"], "actor": "person"}
            if "error" in i else i for i in findings]
