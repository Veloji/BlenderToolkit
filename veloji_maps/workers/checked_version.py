"""Reuse the previous checked version only for identical sources and exact output bytes."""
import hashlib
import json
from pathlib import Path

from .. import jobs


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _field(value):
    import numpy as np
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        data = np.ascontiguousarray(value)
        return [data.dtype.str, list(data.shape), _digest(data)]
    raise TypeError("unsupported scenery field")


def fingerprint(scene, meshes, route, based, sources):
    """Called after the live PLY hashes have been checked against their declarations."""
    import bpy
    import velojimaps
    from velojimaps.visual import gzipstrict
    from velojimaps_visual import __version__, texture
    from .. import api, scene_visual

    for name, settings in scene.textures.items():
        image = bpy.data.images[name]
        if image.is_dirty or not settings["path"]:
            return None
        if "sourceHash" not in settings:
            with settings["path"].open("rb") as stream:
                settings["sourceHash"] = hashlib.file_digest(stream, "sha256").hexdigest()
        settings["interpretation"] = scene_visual.interpretation(image)
    # Compare the mesh bytes actually emitted. Blender can produce slightly different
    # floating-point normals for the same packed normal in two fresh processes.
    def entries(row):
        return dict(row, files=[part.entry for part in row["files"]])

    groups = []
    for row in meshes:
        group = entries(row)
        if "lods" in row:
            group["lods"] = [entries(level) for level in row["lods"]]
        groups.append(group)
    evaluated = dict(vars(scene), meshes=groups)
    # Receipt version 2 covers streamed splat levels stored without gzip.
    key = [2, api.ADDON_VERSION, bpy.app.version_string, velojimaps.__version__, __version__,
           _digest(gzipstrict.LIMITS_FILE.read_bytes()), _digest(gzipstrict.CATALOGUE_FILE.read_bytes()),
           texture.platform_word(), _digest(Path(texture.PIN_FILE).read_bytes()),
           _digest(route["manifest.json"]), based, {k: _digest(v) for k, v in sources.items()}, evaluated]
    return _digest(json.dumps(key, sort_keys=True, default=_field).encode("utf-8"))


def _version(folder, check_parts):
    from velojimaps import buildrec, hashing, safefs
    from velojimaps.visual.check import BuildFiles

    files = BuildFiles(folder)
    proof = hashlib.sha256(files["manifest.json"])
    proof.update(hashlib.sha256(safefs.read_in_folder(folder, buildrec.FILE, buildrec.MAX_BYTES)).digest())
    for name in files:
        if name == "manifest.json":
            continue
        digest = Path(name).name
        if not hashing.is_hex64(digest) or hashing.blob_path(digest) != name:
            return None
        if check_parts and _digest(files[name]) != digest:
            return None
        proof.update(bytes.fromhex(digest))
    return proof.hexdigest()


def _record(job_folder, folder):
    # Keep the receipt with this installation's jobs. An imported map cannot supply one.
    return str(job_folder.parent / ("checked-" + _digest(str(folder).encode("utf-8")) + ".json"))


def reuse(job_folder, folder, key, cache):
    from velojimaps import safefs
    if not key:
        return None
    last = jobs.read_json(_record(job_folder, folder))
    if not last or last.get("sources") != key:
        return None
    try:
        if not all(cache.lookup(k) for k in last["recipes"]):
            return None
        if last["checked"] and _version(folder, check_parts=True) == last["checked"]:
            return last["result"]
    except (KeyError, OSError, safefs.UnsafePath, safefs.TooLarge):
        pass
    return None


def remember(job_folder, folder, key, cache, result):
    # The strict folder check just verified every named blob. Read their digests again on reuse.
    if key:
        proof = _version(folder, check_parts=False)
        if proof:
            jobs.write_json(_record(job_folder, folder),
                            {"sources": key, "checked": proof, "recipes": sorted(cache.used), "result": result})
