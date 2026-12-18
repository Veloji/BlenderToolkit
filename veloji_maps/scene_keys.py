"""Reading the map's few scene keys that status() and hello() need (spec/blender_scene.md). Reads only keys that start
with `veloji_` (O28). scene.py, S2.12, holds every write."""

MAP_COLLECTION = "VLJ_Map"


def _map():
    import bpy
    return bpy.data.collections.get(MAP_COLLECTION)


def has_map():
    return _map() is not None


def no_pictures():
    col = _map()
    return bool(col.get("veloji_no_pictures", False)) if col is not None else False


def scene_id():
    col = _map()
    value = col.get("veloji_scene_id") if col is not None else None
    return value if isinstance(value, str) and value else None


def map_id():
    col = _map()
    value = col.get("veloji_map_id") if col is not None else None
    return value if isinstance(value, str) and value else None
