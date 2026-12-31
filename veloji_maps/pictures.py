"""How finely each picture is stored: the creator's choice for one, and a plan for those that can be lighter."""
import hashlib
import math
import os
import re

import bpy
import numpy as np

from . import scene_visual as sv

SHARP = 17             # texels a degree from which a photo in 8x8 blocks holds what a rider can see of it
SOFT = 9               # below SHARP a rider may notice, and below this the blocks themselves show
FLAT = .2              # a photo with more of its area than this lying flat is taken for ground
BESIDE_M = 50          # and one with a lawn or a verge this near to the ride, however small a part of it that is
LAWN_M2 = 1            # from this size on
BANK_M = 4             # what lies flat higher over the road than this is a roof
LEAFY = .1             # a picture with more of its pixels than this green shows leaves, if only in one corner
WORTH = 50_000         # bytes that a lighter picture must save
FAR_M = 1e5            # no map reaches this far: a corner beyond it is broken
PAGE = 12
GROUND, SMALL, CLOSE, WATER, STRICT, CHOSEN, LARGE, LINKED, PACKED = (
    "grass, leaves or ground", "too small to matter", "seen too closely", "water in its alpha", "paint, shadows or sky",
    "already chosen", "too large to build, so choose its side", "linked from another .blend, so mark it there",
    "packed into the .blend, so unpack it")
LIES, GREENS = "a part that lies flat", "its green"
# A name that has one of the first anywhere, or a word that begins with one of the second, or is one of the third, is taken
# for something growing. Ground is known by lying flat: a wall may be called Ground Floor or North Street.
GREEN = re.compile(
    r"grass|lawn|turf|meadow|hedge|lea[fv]|foliage|(?<!s)tree|stree(?!t)|bush|shrub|plant|flower|blossom|moss|clover|canop"
    r"|undergrowth|vegetation|terrain|wheat|barley|heather|lavender|nettle|bracken|scrub|clump|tuft|tussock|twig|needle"
    r"|sapling|topiary|frond|bramble|thicket|copse|olive|almond|vineyard|grapevine|orchard|forest|woodland|cypress|spruce"
    r"|willow|beech|poplar|maple|chestnut|cedar|juniper|eucalypt|bamboo|agave|cactus|oleander|bougainvillea|fescue|sedge"
    r"|gorse|privet|boxwood|buxus|hornbeam|hawthorn|blackthorn|larch|acacia|sycamore|rhododendron|azalea|creeper|wisteria"
    r"|jasmine|rosemary|laurel|pasture|greenery|ground ?cover|conifer|evergreen|thuja|maize|pampas|(living|green) ?wall"
    r"|embankment|hydrangea|magnolia|thistle"
    r"|(?<![a-z])(ivy|vine|fern|reed|straw|hay|weed|crops|pine|palm|oak|birch|field|verge|branch|bough|soil)"
    r"|(?<![a-z])(blade|crown|grove|elm|fir|fig|woods|yew|ash|holly|corn|alder|hazel|aspen|linden|rush)(es|s)?(?![a-z])")


def _grows(name):
    """Whether a name, also one written in one word like TallGrass, is of something growing."""
    return GREEN.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()) is not None


def _failure(code, fix):
    return {"ok": False, "error": code, "fix": fix}


def _path(image):
    return bpy.path.abspath(image.filepath, library=image.library) if image.source == "FILE" else ""


def _file_bytes(name):
    image = bpy.data.images.get(name)
    path = _path(image) if image is not None else ""
    return os.path.getsize(path) if os.path.isfile(path) else None


def _links():
    """{an image's name: every image of the same file, by name}, also of a copy of the file. The export stores a content
    once, however often it is linked: a mark on one alone would add a second version of it."""
    files, sizes = {}, {}
    for image in bpy.data.images:
        path = _path(image)
        files.setdefault(os.path.normcase(os.path.realpath(path)) if path else image, []).append(image)
    for path in files:
        if isinstance(path, str) and os.path.isfile(path):
            sizes.setdefault(os.path.getsize(path), []).append(path)
    for paths in sizes.values():
        contents = {}
        for path in paths if len(paths) > 1 else ():
            with open(path, "rb") as file:
                first = contents.setdefault(hashlib.file_digest(file, "sha256").digest(), path)
            if first != path:
                files[first] += files.pop(path)
    return {_key(image): sorted(links, key=lambda link: link.name) for links in files.values() for image in links}


def _key(image):
    return image.name, image.library


def _uses():
    """(the image, its owner's name, material key, slot) wherever the export reads one."""
    for mat in bpy.data.materials:
        if mat.get("veloji_material") and mat.node_tree:
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image and node.label.startswith("veloji:"):
                    yield node.image, mat.name, mat["veloji_material"], node.label[7:]
    world = bpy.context.scene.world
    for node in world.node_tree.nodes if world and world.node_tree else ():
        if node.type == "TEX_ENVIRONMENT" and node.image and node.label == "veloji:sky":
            yield node.image, world.name, None, "sky"


def _image(name):
    """The image of this file, before one of the same name that is linked from another .blend."""
    return (bpy.data.images.get((name, None)) or bpy.data.images.get(name)) if isinstance(name, str) else None


UNKNOWN = "image_unknown", "name an image of this file, as Blender lists it"


def _choose(links, detail, side, changed=(sv.DETAIL_KEY, "normal")):
    """Mark every link to one file: (its uses, the links, None) or a failure where the choices do not fit a file. An
    explicit "normal" is stored as nothing is, and tells the plan to leave the picture alone. None forgets the choice.
    changed: the key that a linked copy must have already, and what it is without a mark."""
    from velojimaps_visual import VisualError, texture

    image, (key, plain) = links[0], changed
    wanted = {sv.DETAIL_KEY: detail, sv.SIDE_KEY: side}[key] or plain
    own = [link for link in links if link.is_editable]
    away = next((link for link in links if not link.is_editable and (not own or link.get(key, plain) != wanted)), None)
    if away:                                     # Blender would forget the mark, and the build store both versions
        kit = os.path.basename(away.library.filepath if away.library else away.filepath)
        return None, None, _failure("image_linked", f"the same picture is linked from {kit}: open that .blend, mark it there, "
                                                    "save it and load this file again" + ", then repeat this call" * bool(own))
    uses = [(owner, slot, sv.picture_block(key, slot, detail or "normal")) for used, owner, key, slot in _uses() if used in links]
    held = image.has_data
    size = sv.stored_size(image.size, side)
    if not held and image.source == "FILE" and not image.is_dirty:
        image.buffers_free()                     # a plan marks hundreds, and Blender would keep each of them whole
    for _, slot, block in uses:
        try:
            texture.check_size(*size, block, slot != "sky")
        except VisualError as error:
            return None, None, _failure(error.code, f"{size[0]} x {size[1]} pixels are too many for {detail or 'normal'}: choose a "
                                                    "lighter detail or a smaller side")
    for link in own:
        for key, value in ((sv.DETAIL_KEY, detail), (sv.SIDE_KEY, side)):
            if value is not None:
                link[key] = value
            elif key in link:
                del link[key]
    return uses, [link.name for link in own], None


def set_detail(name, choice):
    image = _image(name)
    if image is None:
        return _failure(*UNKNOWN)
    if choice is not None and choice not in sv.DETAIL:
        return _failure("invalid_argument", "choose fine, normal or light, or None to take the choice back")
    was = image.get(sv.DETAIL_KEY, "normal")
    uses, links, failure = _choose(_links()[_key(image)], choice, image.get(sv.SIDE_KEY))
    if failure:
        return failure
    result = {"picture": image.name, "was": was, "detail": choice or "normal",
              "uses": [{"material": owner, "slot": slot, "blocks": f"{block}x{block}"} for owner, slot, block in uses]}
    if len(links) > 1:
        result["links"] = links
    if choice == "light" and any(block < sv.DETAIL["light"] for _, _, block in uses):
        result["notice"] = "leaves, road and concrete paint, baked shadows and the sky never get coarser than normal"
    return result


def set_size(name, side):
    image = _image(name)
    if image is None:
        return _failure(*UNKNOWN)
    if side is not None and (type(side) is not int or side not in sv.SIDES):
        return _failure("invalid_argument", "choose 256, 512, 1024, 2048 or 4096 pixels, or None for the whole picture")
    was = image.get(sv.SIDE_KEY)
    _, links, failure = _choose(_links()[_key(image)], image.get(sv.DETAIL_KEY), side, (sv.SIDE_KEY, None))
    if failure:
        return failure
    result = {"picture": image.name, "was": was, "side": side, "pixels": "{} x {}".format(*sv.stored_size(image.size, side))}
    if len(links) > 1:
        result["links"] = links
    if side and max(image.size) <= side:
        result["notice"] = "the picture is no larger than that"
    return result


def _look(image):
    """(its size, the share of its pixels that are green as leaves are). Blender reads the whole file to tell them, and
    need not keep it."""
    probe = image.copy() if image.source == "FILE" and not image.is_dirty else image
    try:
        if probe is not image and probe.alpha_mode == "STRAIGHT":
            probe.alpha_mode = "CHANNEL_PACKED"  # Blender reads 16-bit colours as black where the alpha is 0
        size = tuple(probe.size)
        if not all(size) or probe.channels < 3 or probe is image and max(size) > 4096:
            return size, 0
        if probe is not image:
            probe.scale(min(size[0], 128), min(size[1], 128))
        pixels = np.empty(len(probe.pixels), np.float32)
        probe.pixels.foreach_get(pixels)
        colours = pixels.reshape(-1, probe.channels)[:, :3]
        if probe.is_float and probe.colorspace_settings.name == "sRGB":
            colours = sv.linear_to_srgb(colours)
        red, green, blue = colours.T
        return size, float(np.mean((green >= red) & (green > 1.2 * blue) & (green > .06)))
    finally:
        if probe is not image:
            bpy.data.images.remove(probe)


class _Photo:
    """One photo file on the exported meshes, and where its triangles are."""

    def __init__(self, links):
        self.image, self.links = links[0], links
        self.names = {name for link in links for name in (link.name, os.path.splitext(os.path.basename(_path(link)))[0])}
        self.masks = False           # a ground photo's alpha is its water
        self.kept = None             # why it is not proposed
        self.sign = None             # a name that says that it shows something growing
        self.green = 0               # the share of its pixels that are green as leaves are
        self.because = None          # what tells it, where that may be wrong: a name, its green, a part of it
        self.side = None             # the largest side it needs. None: all of it
        self.meshes = []             # (the triangles' corners in metres, their place in the picture 0..1)

    def row(self):
        row = {"picture": self.image.name, "pixels": "{} x {}".format(*self.size), "mb": round(self.bytes / 1e6, 2),
               "savesMb": round(self.saves / 1e6, 2), "nearestM": round(self.nearest, 1),
               "texelsPerDegree": round(self.sharp), "detail": "light"}
        if self.side:
            row["side"] = self.side
        if self.sharp < SHARP:
            row["mayShow"] = True
        return row


def _on_meshes():
    """(object, material, image) of every photo on an exported mesh whose detail is the creator's to choose."""
    for obj in sv._objects("VLJ_Scenery"):
        for slot in obj.material_slots if obj.type == "MESH" else ():
            mat = slot.material
            if mat and mat.get("veloji_material") in sv.PHOTOS and mat.node_tree:
                for node in mat.node_tree.nodes:
                    if node.type == "TEX_IMAGE" and node.label == "veloji:photo" and node.image:
                        yield obj, mat, node.image


def _measure(photos):
    """Read the triangles of the photos that may still be proposed, as the export reads them. photos: by image."""
    from velojimaps_visual import mesh, source

    wanted = {}
    for obj, mat, image in _on_meshes():
        if not photos[_key(image)].kept:
            wanted.setdefault(obj.name, {})[mat.name] = photos[_key(image)]
    for name, materials in wanted.items():
        row = sv.read_mesh(bpy.data.objects[name], source.Scenery(0, False), [], payload=True, tangents=False)
        matrix = row["matrix"]
        turn = -1 if np.linalg.det(matrix[:3, :3]) < 0 else 1      # the export turns a mirrored mesh's faces
        for slot in row["slots"]:
            photo = materials.get(slot["material"])
            if photo and "uv0" in slot:
                corners = slot["corners"]
                triangles = mesh._triangles(slot["positions"], corners, slot["faceSizes"])[:, ::turn]
                at = slot["positions"][corners[triangles]] @ matrix[:3, :3].T + matrix[:3, 3]
                photo.meshes.append((at, slot["uv0"][triangles]))
            if photo and not ("uv0" in slot and (np.abs(at) < FAR_M).all()):
                photo.kept = CLOSE         # nobody knows: validate() or the build names the face that cannot be read


def _flat(at):
    """(the area of each triangle, whether it lies flat, facing up). The app does not draw what a photo's faces hide."""
    normals = np.cross(at[:, 1] - at[:, 0], at[:, 2] - at[:, 0]) / 2
    area = np.linalg.norm(normals, axis=1)
    return area, normals[:, 2] > .7 * np.maximum(area, 1e-9)


def _ground(meshes, parts, places):
    """(what part of the triangles lies flat, of what a rider sees of them; whether some of it is a lawn or a verge beside
    the ride)."""
    from velojimaps_visual import density

    whole = flat = beside = 0
    for (at, _), (which, share, away) in zip(meshes, parts):
        area, lies = _flat(at)
        lies, sizes = lies[which], area[which] * share
        seen = sizes / np.maximum(away, 1) ** 2
        whole, flat = whole + seen.sum(), flat + seen[lies].sum()
        near = lies & (away <= BESIDE_M)
        near = np.bincount(which[near], sizes[near], len(at))          # the area of each triangle that is this near
        found = np.flatnonzero(near)
        for start in range(0, len(found), density.FEW):
            if beside >= LAWN_M2:
                break
            rows = found[start:start + density.FEW]
            middles = at[rows].mean(1)
            road = places[((middles[:, None, :2] - places[None, :, :2]) ** 2).sum(2).argmin(1), 2] - density.EYE_M
            beside += near[rows][middles[:, 2] <= road + BANK_M].sum()
    return flat / max(whole, 1e-9), beside >= LAWN_M2


def _judge(photo, places, least):
    """Why the photo stays as it is, or None. because: only where it could be lighter if that were wrong."""
    from velojimaps_visual import density

    if not photo.meshes:
        return SMALL
    areas = [(area.sum(), area[lies].sum()) for area, lies in (_flat(at) for at, _ in photo.meshes)]
    whole, flat = np.sum(areas, 0)
    if flat > .6 * whole:
        return GROUND                    # settled without the distances, which take the time
    parts = [density.distances(at, places) for at, _ in photo.meshes]
    seen, beside = _ground(photo.meshes, parts, places)
    why = _sharpness(photo, parts, places, least)
    if photo.sign or flat > FLAT * whole or seen > FLAT or beside:
        photo.because = (photo.sign or LIES) if why is None else None    # most of it stands: it may be a house with its roof
        return GROUND
    if why is None and photo.green > LEAFY:
        photo.because = GREENS
        return GROUND
    if why is None and photo.masks and sv.image_pixels(photo.image)[:, :, 3].any():
        return WATER
    return why


def _sharpness(photo, parts, places, least):
    """Why the photo cannot be lighter for a rider's eyes, or None. It learns its texels per degree and its distance."""
    from velojimaps_visual import density

    columns = zip(*(density.texels_per_degree(at, uv * np.array(photo.size), places, part)
                    for (at, uv), part in zip(photo.meshes, parts)))
    values, seen, away = map(np.concatenate, columns)
    if not len(values):
        return SMALL
    # Of the photo's area and of what the rider sees of it: a near wall counts, however many far ones share its photo.
    photo.sharp = min(density.low_end(values, seen), density.low_end(values, seen * np.maximum(away, 1) ** 2))
    photo.nearest = float(away.min())
    if photo.sharp < least:
        return CLOSE
    # Each halving leaves half the texels a degree. What is left must still be sharp.
    halvings = int(math.log2(max(photo.sharp / SHARP, 1)))
    if halvings:
        largest = max(photo.size)
        photo.side = next(side for side in sv.SIDES if side >= largest / 2 ** halvings)
        photo.side = photo.side if photo.side < largest else None
    left = np.prod(sv.stored_size(photo.size, photo.side)) / np.prod(photo.size)
    photo.saves = photo.bytes * (1 - left * (sv.DETAIL["normal"] / sv.DETAIL["light"]) ** 2)
    return None if photo.saves >= WORTH else SMALL


def _left_out(photos):
    """The pictures that only their creator can settle: those that a sign alone keeps out, and those that need a step."""
    rows = []
    for photo in photos:
        if photo.because or photo.kept in (LARGE, LINKED, PACKED):
            rows.append({"picture": photo.image.name, "why": photo.kept})
            if photo.because and photo.because != photo.image.name:
                rows[-1]["because"] = photo.because
    return rows


def _enough(photos, build, target):
    """Those that bring a build down to the target, what shows least first. All of them where they cannot."""
    taken = 0
    for count, photo in enumerate(photos):
        if build - taken / 1e6 <= target:
            return photos[:count]
        taken += photo.saves
    return photos


def plan(target_mb, apply, offset):
    from velojimaps.visual import ktx2
    from velojimaps_visual import density, texture
    from . import build_state, scene, size_report

    if type(apply) is not bool or type(offset) is not int or offset < 0:
        return _failure("invalid_argument", "pass a boolean apply and an offset of 0 or more")
    if target_mb is not None and (type(target_mb) not in (int, float) or not 0 < target_mb < 1e6):
        return _failure("invalid_argument", "pass target_mb as the megabytes the whole map may have, for example 500")
    if scene.root() is None or scene.route_object() is None:
        return _failure("no_map", "import or open a map first")
    if target_mb is not None:
        build = size_report.last_total()
        if build is None:
            return _failure("no_build", "build first with v.build_project(path): the plan goes from what the build weighs")
        if not size_report.last_is_known():
            return _failure("build_outdated", "build once with this version of the add-on first: the last build is from an "
                            "older one, and the next is smaller by itself")
        if build_state.changed(scene.read()) is not False:
            return _failure("build_outdated", "build again first: the scene has changed since the build that the plan goes from")
    bpy.context.view_layer.update()
    links, photos, files = _links(), {}, []
    for obj, mat, image in _on_meshes():
        if _key(image) not in photos:
            files.append(_Photo(links[_key(image)]))
            photos.update((_key(link), files[-1]) for link in links[_key(image)])
        photo = photos[_key(image)]
        photo.masks |= mat["veloji_material"] == "mat.ground@1"
        photo.names |= {mat.name, obj.name}
        if obj.get("veloji_ground", False):
            photo.kept = GROUND
    strict = {_key(image) for image, _, key, slot in _uses() if key not in sv.PHOTOS or slot != "photo"}
    stored = size_report.stored_pictures(_file_bytes)
    for photo in files:
        if any(key in link for link in photo.links for key in (sv.DETAIL_KEY, sv.SIDE_KEY)):
            photo.kept = CHOSEN
        elif any(_key(link) in strict for link in photo.links):
            photo.kept = STRICT
        elif not photo.kept:
            photo.sign = min((name for name in photo.names if _grows(name)), default=None)
            if not all(link.is_editable for link in photo.links):
                photo.kept = LINKED
            elif any(link.packed_file for link in photo.links):
                photo.kept = PACKED
            if photo.sign and photo.kept:
                photo.kept, photo.because = GROUND, photo.sign           # not measured as it is
        if photo.kept:
            continue
        photo.size, photo.green = _look(photo.image)
        if max(photo.size) > texture.SIDE_MAX:
            photo.kept = LARGE
            continue
        photo.bytes = next((stored[link.name] for link in photo.links if link.name in stored), None) or (sum(
            ktx2.astc_length(w, h, sv.DETAIL["normal"]) for w, h in texture.level_sizes(*photo.size)) if all(photo.size) else 0)
        if photo.bytes < WORTH:
            photo.kept = SMALL
    _measure(photos)
    doc = scene.read()["VLJ_Route"]
    half = doc["properties"]["veloji_half_width_mm"]
    sides = [np.array(doc["points"].get(key) or [half] * len(doc["points"][scene.INT_KEYS[0]])) / 1000 for key in scene.WIDTH_KEYS]
    places = density.eyes(np.stack([doc["points"][key] for key in scene.INT_KEYS], 1) / 1000, doc["cyclic"], sides)
    for photo in files:
        if not photo.kept:
            photo.kept = _judge(photo, places, SHARP if target_mb is None else SOFT)
            photo.meshes = []                              # a large map's triangles need not stay all at once
        if photo.sign and photo.kept != LARGE:
            photo.kept = GROUND
    chosen = [photo for photo in files if not photo.kept]
    if target_mb is None:
        chosen.sort(key=lambda photo: (-photo.saves, photo.image.name))
    else:
        chosen = _enough(sorted(chosen, key=lambda photo: (-photo.sharp, photo.image.name)), build, target_mb)
    kept = {}
    for photo in files:
        if photo.kept:
            kept[photo.kept] = kept.get(photo.kept, 0) + 1
    applied = apply and bool(chosen)
    if applied:
        for photo in chosen:
            _choose(photo.links, "light", photo.side)
        chosen.sort(key=lambda photo: photo.sharp)         # there is no next page: they are marked now
        offset = 0
    page = [photo.row() for photo in chosen[offset:offset + PAGE]]
    more = not applied and offset + len(page) < len(chosen)
    saves = sum(photo.saves for photo in chosen) / 1e6
    result = {"applied": applied, "suggested": len(chosen), "savesMb": round(saves, 2),
              "mayShow": sum(photo.sharp < SHARP for photo in chosen), "pictures": page,
              "next": offset + len(page) if more else None, "kept": kept}
    left_out = _left_out(files)
    if left_out:
        result["leftOut"] = left_out[:PAGE]
        if len(left_out) > PAGE:
            result["leftOutOmitted"] = len(left_out) - PAGE
    effect = []
    if target_mb is not None:
        result.update(buildMb=build, targetMb=round(target_mb, 2), reachesMb=round(build - saves, 2))
        if build - saves > target_mb:
            effect.append("These pictures do not reach the target: v.size_report() names the largest things.")
            if any(photo.because for photo in files):
                effect.append("Those in leftOut with grass, leaves or ground were left out for a name, their green or a "
                              "part that lies flat. Where one shows neither plants nor ground, mark it with "
                              "v.set_picture_detail(name, 'light').")
    if applied:
        effect.append("All of them are marked, and the first rows show most. Build again and look at them on the headset. "
                      "v.set_picture_size(name, None) and v.set_picture_detail(name, 'normal') take one back, and the "
                      "plan leaves it alone from then on.")
    elif chosen:
        effect.append("Nothing is changed. Read all rows: leaves and grass are known only by their names and their green. "
                      "Leave one out with v.set_picture_detail(name, 'normal'). Then call it again with apply=True to mark "
                      "the rest.")
    if effect:
        result["effect"] = " ".join(effect)
    return result
