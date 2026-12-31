"""Read the Blender scenery conventions into the writer's in-memory value."""
from contextlib import contextmanager
import filecmp
import hashlib
import math
import os
from pathlib import Path

import bpy
import numpy as np

from velojimaps import distance
from velojimaps_visual import lean, source

from . import scene
from .scene import has_visual, linked_path

FOLIAGE = "mat.foliage@1"
BILLBOARD = "mat.billboard@1"      # shown as Fixed Leaves: this add-on never writes leaves that turn toward the rider
CUTOUTS = (FOLIAGE, BILLBOARD)
PAINTED = {"mat.far@1", "mat.building@1"}      # drawn in the mesh's own colour attribute "Color"
STAND_IN = {"mat.road@1": (0.05, 0.05, 0.055), "mat.concrete@1": (0.33, 0.32, 0.30)}      # linear, preview only: the app draws its own
CUTOFF = 0.30
LEAF_GAIN = 1.25                   # the app multiplies photo x vertex colour by this
LEAF_NEUTRAL = 204                 # the vertex byte that leaves the photo unchanged: 204 / 255 x 1.25 = 1
REPEAT = "mat.repeat@1"
BAKED = "mat.baked@1"
SHADOW_UV = "VLJ_Shadow"
PHOTOS = ("mat.ground@1", REPEAT, BAKED)       # whose photo is stored as the creator chooses
DETAIL = {"fine": 4, "normal": 6, "light": 8}  # texels a side of one ASTC block
DETAIL_KEY = "veloji_detail"                   # on the image, absent for normal
SIDES = (256, 512, 1024, 2048, 4096)           # the largest side a picture may be stored with
SIDE_KEY = "veloji_side"                       # on the image, absent for the whole picture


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


def stored_size(size, side):
    """The pixels of a picture whose finest levels are left out until no side is over `side` (None: the whole picture)."""
    width, height = size
    while side and max(width, height) > side:
        width, height = max(1, width // 2), max(1, height // 2)
    return width, height


def foliage_problem(image, cap):
    """Check Blender's original channel depth before RGB expands to opaque RGBA."""
    if image.source != "FILE" or not image.filepath:
        return "texture_colour", "link an sRGB RGBA image file with an alpha mask"
    if image.colorspace_settings.name != "sRGB" or image.alpha_mode not in ("STRAIGHT", "CHANNEL_PACKED"):
        return "texture_colour", "choose sRGB and Straight or Channel Packed alpha for the cutout"
    width, height = image.size
    if not width or not height:
        return "texture_colour", "relink a readable sRGB RGBA image with an alpha mask"
    side = image.get(SIDE_KEY)
    if max(stored_size((width, height), side if side in SIDES else None)) > cap:
        return "texture_too_large", f"store the cutout with at most {cap} pixels a side: v.set_picture_size({image.name!r}, {cap})"
    if image.depth not in (32, 64, 128):
        return "texture_colour", "use an RGBA file with a separate alpha channel, such as a transparent PNG"
    return None


def some(names, size=90):
    """The first names, about `size` bytes of them, and how many others there are: for a message of bounded length."""
    shown = list(names[:1])
    for name in names[1:]:
        if len(", ".join([*shown, name]).encode("utf-8")) > size:
            break
        shown.append(name)
    rest = len(names) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest else "")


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


@contextmanager
def _stored_colours(image):
    """Blender multiplies a 16-bit picture's colour by its Straight alpha: black where the alpha is 0. Channel Packed
    reads the colours as the file stores them. Changing the setting reloads the file, so leave alone edited pictures
    and those whose file is away: Blender would drop the only copy."""
    mode = image.alpha_mode
    switch = (mode == "STRAIGHT" and image.source == "FILE" and not image.is_dirty and image.is_float
              and os.path.isfile(bpy.path.abspath(image.filepath, library=image.library)))
    if switch:
        image.alpha_mode = "CHANNEL_PACKED"
    try:
        yield
    finally:
        if switch:
            image.alpha_mode = mode


def interpretation(image):
    """How a linked file becomes pixels, for the build cache and the receipt of the last build. Raise the number when
    image_pixels reads files in another way: 2 keeps the colours of 16-bit pictures under alpha 0."""
    return [image.colorspace_settings.name, image.alpha_mode, 2]


def linear_to_srgb(rgb):
    return np.where(rgb <= 0.0031308, 12.92 * rgb, 1.055 * np.maximum(rgb, 0) ** (1 / 2.4) - 0.055)


def image_pixels(image, *, release=True):
    """Decode a linked image as top-row-first RGBA8. Limit temporary colour-conversion arrays to a strip."""
    from velojimaps_visual import VisualError
    if image.packed_file:
        raise VisualError("image_packed", "unpack the image and link its file")
    width, height = image.size
    # Blender 5.3 exposes byte-backed PNG pixels in their file encoding, including sRGB-tagged PNGs.
    linear = image.is_float and image.colorspace_settings.name == "sRGB"
    rgba = np.empty((height, width, 4), dtype=np.float32)
    with _stored_colours(image):
        image.pixels.foreach_get(rgba.reshape(-1))
    if release and image.source == "FILE" and not image.is_dirty:
        image.buffers_free()
    out = np.empty((height, width, 4), dtype=np.uint8)
    rows = max(1, 262144 // max(1, width))
    for start in range(0, height, rows):
        stop = min(height, start + rows)
        strip = rgba[start:stop]
        if linear:
            strip[:, :, :3] = linear_to_srgb(strip[:, :, :3])
        out[height - stop:height - start] = np.floor(255 * np.clip(strip[::-1], 0, 1) + 0.5).astype(np.uint8)
    return out


def texture_pixels(value):
    """Read each referenced image on demand. A caller can encode it and release its array before asking for the next."""
    for name in value.textures:
        yield name, image_pixels(bpy.data.images[name])


def picture_block(key, slot, detail):
    """The ASTC block of a picture in a material's slot. A photo is stored as chosen. Leaves need their sharp edges, paint,
    baked shadows and the sky their smooth steps: a choice there can only be finer than the rule."""
    rule = 4 if key in CUTOUTS else 6
    chosen = DETAIL.get(detail, rule)
    return chosen if slot == "photo" and key in PHOTOS else min(rule, chosen)


def _within(pixels, side):
    from velojimaps_visual import texture
    return texture.level_within(pixels, side) if side else pixels


def _cached_image_files(value, name, uses, tools, cache, prepared, blocks):
    import hashlib
    import json
    from velojimaps_visual import cache as cache_tools, index, texture

    image = bpy.data.images[name]
    if image.packed_file:
        raise source.VisualError("image_packed", "unpack the image and link its file")
    path = value.textures[name]["path"]
    file_sha = None
    settled = interpretation(image)
    interpretations = cache.data.setdefault("imageSettings", {})
    if path and not image.is_dirty:
        file_sha = value.textures[name].get("sourceHash")
        if not file_sha:
            with path.open("rb") as file:
                file_sha = hashlib.file_digest(file, "sha256").hexdigest()
    pixel_sha = cache.memo.get(file_sha) if file_sha and interpretations.get(file_sha) == settled else None
    with open(texture.PIN_FILE, "rb") as pin:
        encoder_sha = json.load(pin)["binaries"][texture.platform_word()]["sha256"]
    pixels, side = None, value.textures[name].get("side")
    for colour, cap, sky in uses:
        block = blocks[name, colour, cap, sky]
        settings = {"colour": colour, "block": block, "preset": "medium", "mips": not sky,
                    "encoder": encoder_sha, "maxSize": cap or 0, "side": side or 0}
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
                interpretations[file_sha] = settled
            recipe = cache_tools.key("texture", "ktx2astc@1", settings, [pixel_sha])
            item = cache.lookup(recipe)
        if item is None:
            try:
                raw = texture.authored_file(_within(pixels, side), colour, sky=sky, block=block, max_size=cap, tools=tools)
            except source.VisualError as error:
                if error.code != "texture_too_large":
                    raise
                raise source.VisualError(error.code, f"{name} has too many pixels: v.set_picture_size({name!r}, "
                                                     f"{min(cap or SIDES[-1], SIDES[-1])})") from error
            item = cache.put(recipe, index.visual_file("ktx2astc@1", raw))
        if prepared:
            from velojimaps_visual.build import WrittenFile
            file = WrittenFile.cached(cache, item)
        else:
            file = cache.raw(item)
        yield (name, colour, cap, sky), file


def source_hash(texture):
    """The SHA-256 of a linked picture's file, read once a build."""
    if "sourceHash" not in texture:
        with texture["path"].open("rb") as stream:
            texture["sourceHash"] = hashlib.file_digest(stream, "sha256").hexdigest()
    return texture["sourceHash"]


def mesh_recipes(value, cache):
    """How fine each material's meshes are written (lean.py). Blender decodes a whole picture to tell its size, so the
    cache remembers the sizes of the files it has seen."""
    sizes = cache.data.setdefault("imageSizes", {})

    def size(name):
        image, texture = bpy.data.images[name], value.textures[name]
        if image.is_dirty or not texture["path"]:
            return image.size
        digest = source_hash(texture)
        if digest not in sizes:
            sizes[digest] = list(image.size)
            image.buffers_free()
        return sizes[digest]

    return lean.recipes(value.materials, size)


def encoded_textures(value, tools=None, *, cache=None, prepared=False):
    """Yield each encoded use of an image. Catalogue slots choose the file colour space and size cap."""
    from velojimaps.visual.gzipstrict import load_catalogue
    from velojimaps_visual import texture

    catalogue = load_catalogue()
    uses = {}
    blocks = {}
    for mat in value.materials.values():
        entry = source.material_fields(mat, catalogue, mat["key"])
        for slot, image_name in mat["textures"].items():
            rule = entry["textures"][slot]
            uses.setdefault(image_name, set()).add((rule["colour"], rule["maxSize"], False))
            # A cutout and a ground that share an image differ in maxSize: each keeps its own block and cache entry.
            blocks[image_name, rule["colour"], rule["maxSize"], False] = picture_block(
                entry["key"], slot, value.textures[image_name].get("detail"))
            if entry["key"] in CUTOUTS:
                problem = foliage_problem(bpy.data.images[image_name], rule["maxSize"])
                if problem:
                    raise source.VisualError(*problem)
    if value.sky:
        name = value.sky["image"]
        uses.setdefault(name, set()).add(("srgb", None, True))
        blocks[name, "srgb", None, True] = picture_block(None, "sky", value.textures[name].get("detail"))
    for name in sorted(uses):
        ordered = sorted(uses[name], key=lambda item: (item[0], item[2], item[1] or 0))
        if cache is not None:
            yield from _cached_image_files(value, name, ordered, tools, cache, prepared, blocks)
            continue
        pixels = _within(image_pixels(bpy.data.images[name]), value.textures[name].get("side"))
        for colour, cap, sky in ordered:
            use = name, colour, cap, sky
            yield use, texture.authored_file(pixels, colour, sky=sky, block=blocks[use], max_size=cap, tools=tools)
        del pixels


def _file(image):
    """The whole path of a picture's file, wherever its .blend is; None without one."""
    path = bpy.path.abspath(image.filepath, library=image.library) if image.source == "FILE" and image.filepath else ""
    return os.path.normcase(os.path.realpath(path)) if path else None


def _same(one, other):
    """Whether two paths hold the same picture. A kit from another folder needs a copy of its pictures beside the map."""
    return one == other or bool(one and other and os.path.isfile(one) and os.path.isfile(other)
                                and filecmp.cmp(one, other, shallow=False))


def _image(image, value, issues):
    known = value.textures.get(image.name)
    if known and not bpy.data.libraries:
        return image.name                  # the names of a file's own pictures are unique
    srgb = image.colorspace_settings.name == "sRGB"
    picture = {"name": image.name, "colourSpace": "srgb" if srgb else "linear",
               "path": linked_path(image.filepath.replace(os.sep, "/")), "file": _file(image)}
    detail, side = image.get(DETAIL_KEY, "normal"), image.get(SIDE_KEY)
    if detail in DETAIL and detail != "normal":        # receipts of builds before the choice existed stay right
        picture["detail"] = detail
    if side in SIDES:
        picture["side"] = side
    if known:                              # one that is linked from another .blend may have the name of another
        if not _same(known["file"], picture["file"]):
            issues.append(source.refusal("image_name_twice", image.name, "two pictures have this name, one of them linked from "
                                         "another .blend: rename one"))
        elif any(known.get(key) != picture.get(key) for key in ("colourSpace", "detail", "side")):
            issues.append(source.refusal("image_name_twice", image.name, "two pictures have this name, one of them linked from "
                                         "another .blend, and their detail, side or colour space differ: choose the same for "
                                         "both or rename one"))
        return image.name
    value.textures[image.name] = picture
    if image.packed_file:
        issues.append(source.refusal("image_packed", image.name, "unpack the image and link its file"))
    if detail not in DETAIL:
        issues.append(source.refusal("picture_detail", image.name, "choose it with v.set_picture_detail(name, detail)"))
    if side is not None and side not in SIDES:
        issues.append(source.refusal("picture_size", image.name, "choose it with v.set_picture_size(name, side)"))
    return image.name


def _coverage(group, inputs):
    """The app's fixed test: equality passes, and there is no translucent range."""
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
    inputs.location, discard.location, coverage.location = (-660, 0), (-460, -200), (-260, -200)
    return coverage.outputs[0]


def _leaves_group(group):
    """Photo x vertex colour x 1.25 as the app draws it, without Blender's lights."""
    link, nodes = group.links.new, group.nodes
    inputs, output = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    for name, kind, default in (("Colour", "Color", (0.8, 0.8, 0.8, 1)), ("Light", "Color", (0.8, 0.8, 0.8, 1)),
                                ("Light Alpha", "Float", 1)):
        socket = group.interface.new_socket(name=name, in_out="INPUT", socket_type="NodeSocket" + kind)
        socket.default_value = default
    group.interface.new_socket(name="Surface", in_out="OUTPUT", socket_type="NodeSocketShader")
    coverage = _coverage(group, inputs)
    # No colour attribute reads as zero in all four channels: the photo stays unchanged there, as in the export.
    total = nodes.new("ShaderNodeVectorMath")
    total.operation = "DOT_PRODUCT"
    total.inputs[1].default_value = (1, 1, 1)
    alpha = nodes.new("ShaderNodeMath")
    alpha.operation = "ADD"
    unpainted = nodes.new("ShaderNodeMath")
    unpainted.operation = "LESS_THAN"
    unpainted.inputs[1].default_value = 0.5 / 255
    light = nodes.new("ShaderNodeMixRGB")
    light.inputs[2].default_value = (LEAF_NEUTRAL / 255,) * 3 + (1,)
    lit = nodes.new("ShaderNodeMixRGB")
    lit.blend_type = "MULTIPLY"
    lit.inputs[0].default_value = 1
    emission, clear, surface = (nodes.new(kind) for kind in
                                ("ShaderNodeEmission", "ShaderNodeBsdfTransparent", "ShaderNodeMixShader"))
    emission.inputs["Strength"].default_value = LEAF_GAIN
    link(inputs.outputs["Light"], total.inputs[0])
    link(total.outputs["Value"], alpha.inputs[0])
    link(inputs.outputs["Light Alpha"], alpha.inputs[1])
    link(alpha.outputs[0], unpainted.inputs[0])
    link(unpainted.outputs[0], light.inputs[0])
    link(inputs.outputs["Light"], light.inputs[1])
    link(inputs.outputs["Colour"], lit.inputs[1])
    link(light.outputs[0], lit.inputs[2])
    link(lit.outputs[0], emission.inputs["Color"])
    link(coverage, surface.inputs[0])
    link(clear.outputs[0], surface.inputs[1])
    link(emission.outputs[0], surface.inputs[2])
    link(surface.outputs[0], output.inputs["Surface"])
    for column, node in enumerate((total, alpha, unpainted, light, lit, emission, surface, output)):
        node.location = (-460 + 200 * column, 200)
    clear.location = (540, 0)
    return group


def _preview_group(entry):
    name = entry["preview"]
    group = bpy.data.node_groups.get(name)
    if group:
        return group
    if entry["key"] == BILLBOARD:
        return _leaves_group(bpy.data.node_groups.new(name, "ShaderNodeTree"))
    group = bpy.data.node_groups.new(name, "ShaderNodeTree")
    inputs = group.nodes.new("NodeGroupInput")
    output = group.nodes.new("NodeGroupOutput")
    bsdf = group.nodes.new("ShaderNodeBsdfPrincipled")
    colour = group.interface.new_socket(name="Colour", in_out="INPUT", socket_type="NodeSocketColor")
    colour.default_value = (0.8, 0.8, 0.8, 1)
    rough = group.interface.new_socket(name="Roughness", in_out="INPUT", socket_type="NodeSocketFloat")
    rough.min_value, rough.max_value, rough.default_value = 0, 1, 1
    group.interface.new_socket(name="Surface", in_out="OUTPUT", socket_type="NodeSocketShader")
    base = inputs.outputs["Colour"]
    if entry["key"] == BAKED:
        shadow = group.interface.new_socket(name="Shadow", in_out="INPUT", socket_type="NodeSocketColor")
        shadow.default_value = (1, 1, 1, 1)
        multiply = group.nodes.new("ShaderNodeMixRGB")
        multiply.blend_type = "MULTIPLY"
        multiply.inputs[0].default_value = 1
        group.links.new(base, multiply.inputs[1])
        group.links.new(inputs.outputs["Shadow"], multiply.inputs[2])
        base = multiply.outputs[0]
        inputs.location, multiply.location, output.location = (-500, 0), (-250, 0), (320, 0)
    group.links.new(base, bsdf.inputs["Base Color"])
    group.links.new(inputs.outputs["Roughness"], bsdf.inputs["Roughness"])
    if entry["key"] == FOLIAGE:
        group.links.new(_coverage(group, inputs), bsdf.inputs["Alpha"])
        output.location = (320, 0)
    group.links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    return group


def _white_leaves(mat):
    """The objects whose faces of this material are pure white in Color, as Map Selected Walls painted them before
    0.7.0. On Fixed Leaves that is a quarter brighter than the photo."""
    found = []
    for obj in _objects("VLJ_Scenery"):
        slots = [i for i, slot in enumerate(obj.material_slots) if slot.material == mat]
        light = obj.data.color_attributes.get("Color") if slots and obj.type == "MESH" else None
        if light and light.domain == "CORNER":
            faces = np.isin(_array(obj.data.polygons, "material_index", dtype=np.int32), slots)
            corners = np.repeat(faces, _array(obj.data.polygons, "loop_total", dtype=np.int32))
            if corners.any() and np.all(_array(light.data, "color", 4)[corners] == 1):
                found.append(obj.name)
    return found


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
    detected = existing_mask(mat) if key in CUTOUTS else None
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
    if key in CUTOUTS:
        mat.use_backface_culling = False
        mat.use_transparency_overlap = True
        mat.surface_render_method = "DITHERED"
    params = {} if params is None else params
    if "Colour" in preview.inputs:
        flat = (*STAND_IN[key], 1) if key in STAND_IN else [v / 1e6 for v in params.get("colour", [800000] * 3 + [1000000])]
        preview.inputs["Colour"].default_value = flat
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
        if key in (REPEAT, BAKED):
            if slot == "photo":
                node.extension = "REPEAT"
            else:
                node.extension = "EXTEND"
                node.location.y = preview.location.y - 340
                uv = tree.nodes.get("Veloji Shadow UV")
                if not uv or uv.type != "UVMAP":
                    uv = tree.nodes.new("ShaderNodeUVMap")
                    uv.name = "Veloji Shadow UV"
                    uv.uv_map = SHADOW_UV
                    uv.location = (node.location.x - 250, node.location.y)
                tree.links.new(uv.outputs["UV"], node.inputs["Vector"])
        if key in CUTOUTS and preview.inputs.get("Alpha"):
            if not node.image and detected:
                node.image = detected
            node.extension = "EXTEND"
            tree.links.new(node.outputs["Alpha"], preview.inputs["Alpha"])
    light = tree.nodes.get("Veloji Light")
    if key == BILLBOARD:
        if not light or light.type != "VERTEX_COLOR":
            light = tree.nodes.new("ShaderNodeVertexColor")
            light.name = "Veloji Light"
            light.location = (preview.location.x - 350, preview.location.y - 340)
        light.layer_name = "Color"
        tree.links.new(light.outputs["Color"], preview.inputs["Light"])
        tree.links.new(light.outputs["Alpha"], preview.inputs["Light Alpha"])
    elif light and light.type == "VERTEX_COLOR":
        tree.nodes.remove(light)
    painted = tree.nodes.get("Veloji Colour")
    if key in PAINTED:
        if not preview.inputs["Colour"].links:      # an author's own link stays
            painted = painted or tree.nodes.new("ShaderNodeVertexColor")
            painted.name, painted.layer_name = "Veloji Colour", "Color"
            painted.location = (preview.location.x - 350, preview.location.y)
            tree.links.new(painted.outputs["Color"], preview.inputs["Colour"])
    elif painted and painted.type == "VERTEX_COLOR":
        tree.nodes.remove(painted)
    output = next((n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    if output is None:
        output = tree.nodes.new("ShaderNodeOutputMaterial")
    if preview.outputs.get("Surface"):
        tree.links.new(preview.outputs["Surface"], output.inputs["Surface"])
    mat["veloji_material"] = key
    mat["veloji_params"] = params
    result = {"ok": True, "material": mat.name, "key": key}
    white = _white_leaves(mat) if key == BILLBOARD else None
    if white:
        result["notices"] = [{"code": "leaves_white", "message":
                              f"Color is white on these leaves of {some(white)}: a quarter brighter than the photo. "
                              "Map Selected Walls painted them before 0.7.0. If you did not paint them, set Color to "
                              "0.8 or to zero in all four channels there."}]
    return result


def _material(mat, value, issues):
    if mat is None:
        return ""
    if mat.name not in value.materials:
        _unknown(mat, {"material", "params"}, issues)
        key = _key(mat, "material", None)
        textures = {}
        if mat.node_tree:
            if key in CUTOUTS:
                from velojimaps.visual.gzipstrict import load_catalogue
                cap = load_catalogue()[key]["textures"]["photo"]["maxSize"]
                photos = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.label == "veloji:photo"]
                if len(photos) > 1:
                    issues.append(source.refusal("material_param", mat.name, "keep one veloji:photo node"))
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.label.startswith("veloji:") and node.image:
                    slot = node.label[7:]
                    if key in (REPEAT, BAKED):
                        if slot in textures:
                            issues.append(source.refusal("material_param", mat.name, f"keep one veloji:{slot} node"))
                        if node.image.colorspace_settings.name != "sRGB" or node.image.source != "FILE":
                            issues.append(source.refusal("texture_colour", node.image.name, "link a static sRGB file"))
                    if key in CUTOUTS and slot == "photo":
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


def _fix_leaves(slot):
    """The app turns a leaf toward the rider by its UV1 offset. Zeros keep it as modelled, whatever other UV maps the
    mesh has. Colour is required: corners nobody painted, all four channels zero, leave the photo unchanged."""
    count = len(slot["corners"])
    slot.pop("uv2", None)
    slot["uv1"] = np.zeros((count, 2), dtype=np.float32)
    colours = slot.get("colours")
    if colours is None:
        colours = np.zeros((count, 4), dtype=np.uint8)
    colours[~colours.any(axis=1)] = LEAF_NEUTRAL
    colours[:, 3] = 255
    slot["colours"] = colours


def shadow_uv_problem(mesh, index):
    """What the faces of material slot `index` lack to show baked shadows, or None."""
    if len(mesh.uv_layers) < 2:
        return "add unique UV1 for baked shadows"
    uv = _array(mesh.uv_layers[1].uv, "vector", 2)
    used = np.repeat(_array(mesh.polygons, "material_index", dtype=np.int32) == index,
                     _array(mesh.polygons, "loop_total", dtype=np.int32))
    return None if np.all((uv[used] >= 0) & (uv[used] <= 1)) else "keep UV1 within 0..1"


def read_mesh(obj, value, issues, payload=False, *, tangents=True):
    _unknown(obj, {"name", "group", "ground", "draw_mm", "need_mm", "shadow_cast", "lod_from_mm"}, issues)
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
        elif value.materials[name]["key"] in CUTOUTS and not mesh.uv_layers:
            issues.append(source.refusal("material_param", obj.name, "add a UV map for the cutout photo (UV0)"))
        elif value.materials[name]["key"] in (REPEAT, BAKED):
            if not mesh.uv_layers:
                issues.append(source.refusal("material_param", obj.name, "add UV0 for the repeating photo"))
            elif value.materials[name]["key"] == BAKED:
                problem = shadow_uv_problem(mesh, index)
                if problem:
                    issues.append(source.refusal("material_param", obj.name, problem))
        selection = indices == index
        slot = {"material": name, "faceSizes": sizes[selection]}
        if payload:
            mask = np.repeat(selection, sizes)
            slot.update(positions=positions, **{key: arr[mask] for key, arr in rows.items()})
            if material is not None and value.materials[name]["key"] == BILLBOARD:
                _fix_leaves(slot)
        slots.append(slot)
    row = {"name": _key(obj, "name", obj.name), "object": obj.name, "group": _key(obj, "group", obj.name),
           "ground": _key(obj, "ground", False), "matrix": np.array(evaluated.matrix_world, dtype=np.float64),
           "needMm": _key(obj, "need_mm", []), "drawMm": _key(obj, "draw_mm", None), "slots": slots}
    # Preserve the fingerprint of projects authored before manual LODs.
    if "veloji_lod_from_mm" in obj:
        row["lodFromMm"] = _key(obj, "lod_from_mm", 0)
    return row


def set_mesh_lod(base, alternate, from_m, apply):
    """Review or assign an existing mesh without changing either object's geometry or visibility."""
    from velojimaps import limits
    from velojimaps_visual import VisualError

    if (type(apply) is not bool or type(from_m) not in (int, float)
            or not 0 <= from_m <= limits.LENGTH_MAX_MM / 1000):
        return source.refusal("invalid_argument", "mesh LOD", "pass a distance in metres and a boolean apply")
    mm = round(from_m * 1000)
    if abs(mm - from_m * 1000) > 1e-6:
        return source.refusal("index_lod_order", "mesh LOD", "use whole millimetres, or zero to clear")
    objects = {o.name: o for o in _objects("VLJ_Scenery") if o.type == "MESH"}
    if (not isinstance(base, str) or not isinstance(alternate, str)
            or base == alternate or base not in objects or alternate not in objects):
        return source.refusal("invalid_argument", "mesh LOD", "name two different meshes in VLJ_Scenery")
    near, far = objects[base], objects[alternate]
    if (bpy.context.scene.get("veloji_quest_archive") is not None
            or any(not obj.is_editable or obj.mode != "OBJECT" for obj in (near, far))):
        return source.refusal("invalid_argument", alternate, "use editable meshes in Object Mode outside an archive")
    group = near.get("veloji_group", base)
    if near.get("veloji_lod_from_mm", 0) or not isinstance(group, str) or not group:
        return source.refusal("index_lod_order", base, "choose a base mesh with a valid group")
    previous = far.get("veloji_group", alternate)
    linked = far.get("veloji_lod_from_mm", 0)
    if (linked and previous != group) or (not linked and not mm):
        return source.refusal("index_lod_order", alternate, "use the matching base to edit or detach a level")
    if previous != group and any(o != far and o.get("veloji_group", o.name) == previous for o in objects.values()):
        return source.refusal("index_lod_order", alternate, "choose a separate alternate outside other mesh groups")
    if not mm and any(o != far and o.get("veloji_group", o.name) == alternate for o in objects.values()):
        return source.refusal("id_duplicate", alternate, "give the alternate a unique object name before detaching")

    members = [o for o in objects.values() if o != far and o.get("veloji_group", o.name) == group]
    if mm:
        if any(o.get("veloji_lod_from_mm", 0) == mm for o in members):
            return source.refusal("index_lod_order", alternate, "use a distinct distance for each alternate")
        names = [o.get("veloji_name", o.name) for o in members]
        if far.get("veloji_name", alternate) in names:
            return source.refusal("id_duplicate", alternate, "give the alternate a unique veloji_name")
        value, issues = source.Scenery(0, False), []
        rows = [read_mesh(obj, value, issues) for obj in members + [far]]
        for issue in issues:
            if "error" in issue:
                return issue
        rows[-1].update(group=group, lodFromMm=mm)
        try:
            source.check_mesh_lods(rows)
        except VisualError as exc:
            return source.refusal(exc.code, alternate, exc.detail)

    if apply:
        if mm:
            near["veloji_group"] = far["veloji_group"] = group
            far["veloji_lod_from_mm"] = mm
        else:
            del far["veloji_lod_from_mm"]
            if "veloji_group" in far:
                del far["veloji_group"]
    return dict(applied=apply, base=base, alternate=alternate, group=group, fromMm=mm,
                baseObjects=[o.name for o in members if not o.get("veloji_lod_from_mm", 0)],
                effect="Replace the full group at this distance." if mm else "Export as a separate ordinary mesh.")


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
        photos = {m["textures"]["photo"] for m in value.materials.values() if m["key"] in CUTOUTS}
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
