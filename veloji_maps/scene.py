"""The scene layer (S2.12): copies a velojimaps.mapdoc doc into the scene conventions (spec/blender_scene.md) and back.

write(doc) makes the VLJ_Map tree: the map's keys, the collection and Curves object VLJ_Route with the INT point
attributes (the truth) and the float32 view, the markers, and the preview (view.py). It keeps the scene's
veloji_scene_id and veloji_no_pictures, and sets the scene id when it is absent. read() gives the doc back from the INT
attributes and the keys only; it reads only keys that start with veloji_ and ignores every other key (O28).
sync_route() makes the truth follow the view after a person edited the curve (the conventions' sync_route rule).
"""

import uuid

MAP, ROUTE, MARKERS = "VLJ_Map", "VLJ_Route", "VLJ_Markers"
VISUAL = ("VLJ_Scenery", "VLJ_Splats")
MAP_KEYS = ("veloji_schema", "veloji_map_id", "veloji_based_on", "veloji_source_format", "veloji_default_locale",
            "veloji_name", "veloji_description", "veloji_frame", "veloji_environment", "veloji_render",
            "veloji_credits", "veloji_derived_from", "veloji_kept_json", "veloji_scenery")
SCENE_KEYS = ("veloji_scene_id", "veloji_no_pictures")
ROUTE_KEYS = ("veloji_widths_mode", "veloji_half_width_mm", "veloji_pavement_mm", "veloji_look",
              "veloji_distance_model", "veloji_route_sha256", "veloji_smoothed_sha256", "veloji_hidden_road_mm")
MARKER_KEYS = ("veloji_type", "veloji_id", "veloji_at_mm", "veloji_name", "veloji_from_mm", "veloji_to_mm")
INT_KEYS = ("veloji_east_mm", "veloji_north_mm", "veloji_up_mm")
WIDTH_KEYS = ("veloji_left_mm", "veloji_right_mm")


def plain(value):
    """An ID property value as plain JSON values."""
    if hasattr(value, "to_dict"):
        return {k: plain(v) for k, v in value.to_dict().items()}
    if hasattr(value, "to_list"):
        return [plain(v) for v in value.to_list()]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def root():
    import bpy
    return bpy.data.collections.get(MAP)


def route_object():
    import bpy
    obj = bpy.data.objects.get(ROUTE)
    return obj if obj is not None and obj.type == "CURVES" else None


def _remove(col):
    import bpy
    for child in list(col.children):
        if child.name not in VISUAL:
            _remove(child)
    for obj in list(col.objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if data is not None and data.users == 0:
            for store in (bpy.data.hair_curves, bpy.data.meshes):
                if data.name in store and store[data.name] == data:
                    store.remove(data)
                    break
    bpy.data.collections.remove(col)


def write(doc):
    import bpy

    from . import view
    old = root()
    kept = {k: old[k] for k in SCENE_KEYS if old is not None and k in old}
    visual = [c for c in (old.children if old is not None else []) if c.name in VISUAL]
    for col in visual:
        old.children.unlink(col)
    if old is not None:
        _remove(old)
    top = bpy.data.collections.new(MAP)
    bpy.context.scene.collection.children.link(top)
    for col in visual:
        top.children.link(col)
    for key, value in doc["VLJ_Map"].items():
        if key in MAP_KEYS:
            top[key] = value
    for key, value in kept.items():
        top[key] = value
    if not isinstance(top.get("veloji_scene_id"), str) or len(top["veloji_scene_id"]) != 32:
        top["veloji_scene_id"] = uuid.uuid4().hex
    holder = bpy.data.collections.new(ROUTE)
    top.children.link(holder)
    arrays = doc["VLJ_Route"]["points"]
    n = len(arrays["veloji_east_mm"])
    curves = bpy.data.hair_curves.new(ROUTE)
    curves.add_curves([n])
    curves.set_types(type="POLY")
    for key in INT_KEYS + (WIDTH_KEYS if WIDTH_KEYS[0] in arrays else ()):
        curves.attributes.new(key, "INT", "POINT").data.foreach_set("value", arrays[key])
    cyclic = curves.attributes.get("cyclic") or curves.attributes.new("cyclic", "BOOLEAN", "CURVE")
    cyclic.data[0].value = bool(doc["VLJ_Route"]["cyclic"])
    obj = bpy.data.objects.new(ROUTE, curves)
    holder.objects.link(obj)
    for key, value in doc["VLJ_Route"]["properties"].items():
        if key in ROUTE_KEYS:
            obj[key] = value
    markers = bpy.data.collections.new(MARKERS)
    top.children.link(markers)
    for marker in doc["VLJ_Markers"]:
        empty = bpy.data.objects.new(marker["name"], None)
        empty.empty_display_type = "CONE" if marker["name"] == "VLJ_Start" else "CUBE"
        empty.empty_display_size = 3.0
        for key, value in marker["properties"].items():
            empty[key] = value
        markers.objects.link(empty)
    return view.draw(top, curves, doc)


def write_map_only(keys):
    """A new map with its keys and no route yet (new_map)."""
    import bpy
    top = bpy.data.collections.new(MAP)
    bpy.context.scene.collection.children.link(top)
    for key, value in keys.items():
        if key in MAP_KEYS:
            top[key] = value
    top["veloji_scene_id"] = uuid.uuid4().hex
    return top


def arrays_of(obj):
    curves = obj.data
    n = len(curves.points)
    out = {}
    for key in INT_KEYS + WIDTH_KEYS:
        attr = curves.attributes.get(key)
        if attr is not None and attr.data_type == "INT" and attr.domain == "POINT":
            values = [0] * n
            attr.data.foreach_get("value", values)
            out[key] = values
    return out


def read():
    """The doc from the INT attributes and the keys (no scene id, no view)."""
    top, obj = root(), route_object()
    if top is None or obj is None:
        raise LookupError("no map in this file")
    vmap = {k: plain(top[k]) for k in MAP_KEYS if k in top.keys()}
    props = {k: plain(obj[k]) for k in ROUTE_KEYS if k in obj.keys()}
    cyclic = obj.data.attributes.get("cyclic")
    markers = []
    holder = top.children.get(MARKERS)
    for empty in sorted(holder.objects if holder else [], key=lambda o: (o.name != "VLJ_Start", _marker_order(o.name))):
        markers.append({"name": empty.name, "properties": {k: plain(empty[k]) for k in MARKER_KEYS if k in empty.keys()}})
    return {"format": "veloji.blenderScene", "version": 2, "VLJ_Map": vmap,
            "VLJ_Route": {"properties": props, "points": arrays_of(obj),
                          "cyclic": bool(cyclic.data[0].value) if cyclic is not None else False},
            "VLJ_Markers": markers}


def _marker_order(name):
    tail = name.rsplit("_", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def unknown_keys():
    """veloji_ keys the conventions do not name (validate warns keys.unknown)."""
    top, obj = root(), route_object()
    out = [f"VLJ_Map.{k}" for k in (top.keys() if top else []) if k.startswith("veloji_")
           and k not in MAP_KEYS + SCENE_KEYS]
    out += [f"VLJ_Route.{k}" for k in (obj.keys() if obj else []) if k.startswith("veloji_") and k not in ROUTE_KEYS]
    return sorted(out)


def visual_objects():
    import bpy
    count = 0
    for name in VISUAL:
        col = bpy.data.collections.get(name)
        if col is not None:
            count += len(col.all_objects)
    return count


def has_visual():
    import bpy
    if visual_objects():
        return True
    route = route_object()
    if route and route.get("veloji_hidden_road_mm"):
        return True
    world = bpy.context.scene.world
    return bool(world and world.node_tree and any(node.label == "veloji:sky" for node in world.node_tree.nodes))


def linked_path(link):
    import bpy
    import os
    from pathlib import Path, PureWindowsPath

    if not isinstance(link, str):
        return None
    relative = link.removeprefix("//")
    if (not relative or relative.startswith("/") or "\\" in relative or PureWindowsPath(relative).drive
            or not bpy.data.filepath):
        return None
    return Path(os.path.normpath(Path(bpy.data.filepath).parent / relative))



def visual_preflight():
    """Reject misplaced objects and broken small links before launching the full worker check."""
    import bpy
    import hashlib

    remaining = 1024 * 1024
    for collection_name, fix in (("VLJ_Scenery", "use a mesh in VLJ_Scenery"),
                                 ("VLJ_Splats", "use a splat block in VLJ_Splats")):
        collection = bpy.data.collections.get(collection_name)
        if collection is None:
            continue
        for obj in collection.all_objects:
            if collection_name == "VLJ_Scenery" and obj.type == "MESH":
                continue
            if collection_name == "VLJ_Splats" and obj.name == "VLJ_SplatFrame":
                continue
            if collection_name != "VLJ_Splats" or obj.get("veloji_type") != "splat_block":
                return {"ok": False, "error": "visual_parts_not_supported_yet", "fix": fix, "where": obj.name}
            for key in ("fine", "coarse", "far"):
                link = plain(obj.get("veloji_" + key))
                if not isinstance(link, dict):
                    continue
                path = linked_path(link.get("file"))
                if path is None or not path.is_file() or path.stat().st_size > remaining:
                    continue
                with path.open("rb") as stream:
                    data = stream.read(remaining + 1)
                if len(data) > remaining:
                    continue
                remaining -= len(data)
                if hashlib.sha256(data).hexdigest() != link.get("sha256"):
                    return {"ok": False, "error": "splat_file_hash", "where": obj.name,
                            "fix": "check the linked PLY and update its recorded SHA-256"}
    return None


def set_key(where, key, value):
    """Write one known key (edits); where is "map" or "route"."""
    target = root() if where == "map" else route_object()
    if value is None:
        if key in target.keys():
            del target[key]
    else:
        target[key] = value


def sync_route(mode=None):
    """The truth follows the view: an INT value is kept where float32(int / 1000.0) equals the stored view, else the
    view rounded to mm. A reversal (the INT arrays, reversed, hash to veloji_route_sha256) is applied only with
    mode="reversed": the widths swap sides and the markers' distances turn with the route."""
    from velojimaps import mapdoc

    from . import view
    obj = route_object()
    if obj is None:
        return {"ok": False, "error": "no_map", "fix": "import or open a map first"}
    curves = obj.data
    n = len(curves.points)
    flat = [0.0] * (3 * n)
    curves.attributes["position"].data.foreach_get("vector", flat)
    old = arrays_of(obj)
    new = {}
    for axis, key in enumerate(INT_KEYS):
        values = old.get(key, [0] * n)
        new[key] = [v if view.f32_view(v) == flat[3 * i + axis] else round(flat[3 * i + axis] * 1000)
                    for i, v in enumerate(values)]
    for key in WIDTH_KEYS:
        if key in old:
            new[key] = old[key]
    stored = obj.get("veloji_route_sha256")
    reversed_arrays = {k: list(reversed(v)) for k, v in new.items()}
    if stored and mapdoc.route_sha256(reversed_arrays) == stored and mapdoc.route_sha256(new) != stored:
        if mode != "reversed":
            return {"ok": False, "error": "route_reversed",
                    "fix": "the route's direction was switched: call sync_route(mode='reversed') to keep it"}
        doc = read()
        _, length = view.distances(doc["VLJ_Route"]["points"], doc["VLJ_Route"]["cyclic"])
        if "veloji_left_mm" in new:
            new["veloji_left_mm"], new["veloji_right_mm"] = new["veloji_right_mm"], new["veloji_left_mm"]
            for key in WIDTH_KEYS:
                curves.attributes[key].data.foreach_set("value", new[key])
        for empty in root().children[MARKERS].objects:
            if "veloji_at_mm" in empty.keys():
                empty["veloji_at_mm"] = (length - empty["veloji_at_mm"]) % length
            if "veloji_from_mm" in empty.keys():
                a, b = empty["veloji_from_mm"], empty["veloji_to_mm"]
                empty["veloji_from_mm"], empty["veloji_to_mm"] = (length - b) % length, (length - a) % length
        changed = n
    else:
        changed = sum(1 for i in range(n) if any(new[k][i] != old.get(k, [None] * n)[i] for k in INT_KEYS))
        for key in INT_KEYS:
            attr = curves.attributes.get(key) or curves.attributes.new(key, "INT", "POINT")
            attr.data.foreach_set("value", new[key])
    obj["veloji_route_sha256"] = mapdoc.route_sha256(new)
    doc = read()
    view.draw(root(), curves, doc)
    return {"ok": True, "pointsChanged": changed, "points": n, "reversed": mode == "reversed" and changed == n}
