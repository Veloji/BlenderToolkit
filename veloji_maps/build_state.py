"""Local comparison with the last completed export, independent of upload identity and cache eviction."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from velojimaps import buildrec, hashing, limits, mapdoc, pin, safefs

_RECEIPT = "last-build.json"


def _digest(value):
    def array(data):
        import numpy as np
        if not isinstance(data, np.ndarray):
            raise TypeError("unknown geometry field")
        return [data.dtype.str, data.shape, hashlib.sha256(np.ascontiguousarray(data)).hexdigest()]

    return hashing.sha256_hex(json.dumps(value, sort_keys=True, default=array, allow_nan=False).encode())


def _mesh_key(obj):
    from velojimaps_visual import mesh

    def slot_key(slot):
        # Blender's float normals can vary across processes. Compare their export precision.
        # Tangents and signs are derived from these same positions, corners, normals and UVs.
        fields = {k: v for k, v in slot.items() if k not in ("tangents", "signs")}
        fields["normals"] = mesh.octahedral(slot["normals"])
        return _digest(fields)

    return _digest(dict(obj, slots=[slot_key(slot) for slot in obj["slots"]]))


def scenery_digest(value, *, checked=False):
    """Use the worker's verified bytes at build time. Rehash each distinct link on live comparison."""
    import bpy
    from . import scene_visual

    root = Path(bpy.data.filepath).parent
    links = {}

    def link(path, verified):
        if path is None:
            return None
        if path not in links:
            if checked and verified:
                digest = verified
            else:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
            links[path] = (os.path.relpath(path, root).replace(os.sep, "/"), digest)
        return links[path]

    textures = {}
    for name, info in value.textures.items():
        image = bpy.data.images[name]
        source = link(info["path"], info.get("sourceHash"))
        if source is None or image.is_dirty:
            # The encoder consumes Blender pixels when there is no clean relative file.
            source = [image.filepath, _digest(scene_visual.image_pixels(image, release=False))]
        textures[name] = [source, *scene_visual.interpretation(image), image.is_dirty]
        textures[name] += [info[key] for key in ("detail", "side") if key in info]
    blocks = [dict(block, levels=[dict(level, path=link(level["path"], level["sha256"]))
                                  for level in block["levels"]]) for block in value.blocks]

    meshes = [_mesh_key(obj) for obj in value.meshes] if checked else value.meshes
    return _digest(dict(vars(value), blocks=blocks, meshes=meshes, textures=textures))


def remember(folder, scenery):
    """Publish a small atomic receipt beside build/, including on successful checked reuse."""
    folder = Path(folder)
    project = folder.parent.parent
    record = buildrec.read(folder)
    receipt = {"version": 1, "mapId": record["mapId"], "revision": record["revision"],
               "scenery": scenery, "proof": _digest([record, scenery])}
    tmp = tempfile.NamedTemporaryFile(dir=project, delete=False)
    try:
        with tmp:
            tmp.write(json.dumps(receipt).encode())
        os.replace(tmp.name, project / _RECEIPT)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _last(project):
    """(the receipt of the last completed export, its folder)."""
    data = json.loads(safefs.read_in_folder(project, _RECEIPT, 1024))
    if data["version"] != 1 or not pin.is_writer_map_id(data["mapId"]) or not pin.is_revision(data["revision"]):
        raise ValueError(_RECEIPT)
    return data, project / "build" / f"{data['mapId']}@{data['revision']}"


def last_folder(project):
    """The folder of the last completed export, or None."""
    try:
        return _last(project)[1]
    except (OSError, ValueError, TypeError, KeyError, safefs.UnsafePath, safefs.TooLarge):
        return None


def changed(doc):
    """Return None if either the build or the live inputs cannot be compared reliably."""
    import bpy
    from . import scene_visual

    if not bpy.data.filepath:
        return None
    project = Path(bpy.data.filepath).with_suffix(".veloji")
    try:
        data, folder = _last(project)
        map_id, revision, scenery = data["mapId"], data["revision"], data["scenery"]
        if scenery is not None and not hashing.is_hex64(scenery):
            return None
        record = buildrec.read(folder)
        if (record["mapId"] != map_id or record["revision"] != revision
                or data["proof"] != _digest([record, scenery])):
            return None
        manifest = safefs.read_in_folder(folder, "manifest.json", limits.MANIFEST_MAX_BYTES)
        if hashing.manifest_sha256(manifest) != record["manifestSha256"]:
            return None
    except (OSError, ValueError, TypeError, KeyError, safefs.UnsafePath, safefs.TooLarge):
        return None

    # mapdoc omits map ID and based-on metadata, so linking a verified upload is not an edit.
    files = mapdoc.to_source(doc)
    if any(hashing.blob_id(files[name]) != digest for name, digest in record["source"].items()):
        return True
    if not scene_visual.has_visual():
        return scenery is not None
    if scenery is None:
        return True
    # Unflushed Edit Mode geometry can still expose the previous object-mode data.
    col = bpy.data.collections.get("VLJ_Scenery")
    if col and any(obj.mode == "EDIT" for obj in col.all_objects):
        return None
    try:
        value, issues = scene_visual.read(doc, payload=True, mesh_key=_mesh_key)
        if any("error" in issue or issue.get("severity") == "error" for issue in issues):
            return True
        return scenery_digest(value) != scenery
    except FileNotFoundError:
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, IndexError, ReferenceError):
        return None
