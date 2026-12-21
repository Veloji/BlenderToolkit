"""Build the placement and vspl@1 files of a linked PLY block."""
import hashlib
from pathlib import Path

import numpy as np

from velojimaps.visual import placement
from velojimaps_visual import VisualError, source, splat


# File positions in the plugin frame are (ply.z, ply.x, -ply.y).
# The runtime swaps the first two axes into the map frame before applying the placement.
PLY_TO_MAP_AXES = np.array(((1., 0., 0.), (0., 0., 1.), (0., -1., 0.)))


def block_placement(block):
    world = np.asarray(block["matrix"], dtype=np.float64)
    if not source.is_similarity(block["frame"]) or not source.is_similarity(world):
        raise VisualError("matrix_not_similarity", block["name"])
    basis = world[:3, :3] @ PLY_TO_MAP_AXES.T
    scale = np.linalg.norm(basis, axis=0).mean()
    # Blender stores its matrix entries in single precision. Recover the closest rotation.
    left, _, right = np.linalg.svd(basis)
    place = placement.from_map_basis(world[:3, 3], left @ right, float(scale))
    code = placement.check(place)
    if code:
        raise VisualError(code, block["name"])
    return place


def level_files(level, name, cap_cm=None, cache=None):
    path = level["path"]
    if path is None:
        raise VisualError("splat_file_missing", name)

    def convert():
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            raise VisualError("splat_file_missing", name) from exc
        if hashlib.sha256(data).hexdigest() != level["sha256"]:
            raise VisualError("splat_file_hash", name)
        rows = splat.read_ply(data)
        if len(rows) != level["splats"]:
            raise VisualError("splat_file_count", name)
        return splat.level_files(rows, cap_cm)

    if cache is None:
        return convert()
    from velojimaps_visual.cache import splat_key
    # A cached recipe never substitutes for checking which source file the author supplied.
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(splat.PLY_HEADER_MAX)
            stream.seek(0)
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise VisualError("splat_file_missing", name) from exc
    if sha != level["sha256"]:
        raise VisualError("splat_file_hash", name)
    count = splat.ply_header(header)[0]
    if count != level["splats"]:
        raise VisualError("splat_file_count", name)
    pieces = (count + splat.SPLATS_PER_FILE_MAX - 1) // splat.SPLATS_PER_FILE_MAX
    cap = splat.scale_cap_cm() if cap_cm is None else cap_cm
    recipes = [splat_key(sha, i, pieces, cap) for i in range(pieces)]
    return cache.parts(recipes, "vspl@1", convert)


def build_block(block, cap_cm=None, *, cache=None):
    """The three ordered levels hold raw vspl files. Hash and convert the same PLY bytes."""
    place = block_placement(block)
    levels = [level_files(level, block["name"], cap_cm, cache) for level in block["levels"]]
    return {"id": block["name"], "placement": place, "needMm": block["needMm"], "levels": levels}
