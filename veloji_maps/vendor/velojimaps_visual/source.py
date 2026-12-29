"""Authored scenery in memory. Fast checks read PLY headers; only a build reads whole PLYs."""
from dataclasses import dataclass, field
import hashlib
from pathlib import Path

import numpy as np

from velojimaps import limits
from velojimaps.visual.gzipstrict import load_catalogue
from velojimaps_visual import VisualError, splat


@dataclass
class Scenery:
    lap_mm: int
    cyclic: bool
    blocks: list = field(default_factory=list)
    meshes: list = field(default_factory=list)
    materials: dict = field(default_factory=dict)
    textures: dict = field(default_factory=dict)
    sky: dict | None = None
    settings: dict = field(default_factory=dict)
    hidden: list = field(default_factory=list)


def refusal(code, where, fix):
    return {"ok": False, "error": code, "where": where, "fix": fix}


def is_similarity(matrix, *, tolerance=1e-5):
    m = np.asarray(matrix, dtype=np.float64)
    if m.shape != (4, 4) or not np.isfinite(m).all() or not np.allclose(m[3], [0, 0, 0, 1], atol=1e-8, rtol=0):
        return False
    axes = m[:3, :3]
    scale = np.linalg.norm(axes[:, 0])
    if scale == 0:
        return False
    rotation = axes / scale
    return np.linalg.det(rotation) > 0 and np.max(np.abs(rotation.T @ rotation - np.eye(3))) < tolerance


def _intervals(stretch, lap):
    start, end = stretch
    return [(start, end)] if start < end else [(start, lap), (0, end)]


def ground_for(value, stretch):
    """The names, in file order, of ground meshes needed at any point in the hidden stretch."""
    wanted = _intervals(stretch, value.lap_mm)
    names = []
    for mesh in value.meshes:
        if mesh.get("lodFromMm", 0) or not mesh["ground"]:
            continue
        own = mesh["needMm"] or [[0, value.lap_mm]]
        if any(max(a, c) < min(b, d) for r in own for a, b in _intervals(r, value.lap_mm) for c, d in wanted):
            names.append(mesh["name"])
    return sorted(names)


def _ranges(ranges, value, where):
    issues = []
    for pair in ranges:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(type(v) is int for v in pair)
                or not all(0 <= v <= value.lap_mm for v in pair) or pair[0] == pair[1]):
            issues.append(refusal("index_stretch", where, "set two different integer distances within the route"))
        elif pair[0] > pair[1] and not value.cyclic:
            issues.append(refusal("stretch_order", where, "put the earlier distance first on an open route"))
    return issues


def _check_file(level, where, counts, hashes):
    path = level["path"]
    if path is None:
        return refusal("splat_file_missing", where, "link a PLY relative to the saved scene")
    try:
        if path not in counts:
            with Path(path).open("rb") as stream:
                header = bytearray()
                while len(header) < splat.PLY_HEADER_MAX:
                    line = stream.readline(splat.PLY_HEADER_MAX - len(header))
                    header.extend(line)
                    if not line or line == b"end_header\n":
                        break
                counts[path] = splat.ply_header(header)[0]
        if counts[path] != level.get("splats"):
            return refusal("splat_file_count", where, "update the recorded count to match the vertex count in the PLY")
        if hashes is not None:
            if path not in hashes:
                with Path(path).open("rb") as stream:
                    hashes[path] = hashlib.file_digest(stream, "sha256").hexdigest()
            if hashes[path] != level.get("sha256"):
                return refusal("splat_file_hash", where, "check the linked PLY and update its recorded SHA-256")
    except OSError:
        return refusal("splat_file_missing", where, "link a readable PLY relative to the saved scene")
    except VisualError as exc:
        return refusal(exc.code, where, exc.detail)


def material_fields(material, catalogue, where, *, require_images=True):
    """Check the shared catalogue fields before textures have been encoded."""
    key = material.get("key")
    entry = catalogue.get(key) if isinstance(key, str) else None
    if entry is None:
        raise VisualError("material_unknown", f"{where}: select a material from the catalogue")
    params = material.get("params")
    given = material.get("textures")
    params = {} if params is None else params
    given = {} if given is None else given
    if not isinstance(params, dict) or not isinstance(given, dict):
        raise VisualError("material_param", f"{where}: use a dictionary for parameters and texture slots")
    for name, value in params.items():
        spec = entry["params"].get(name)
        if spec is None:
            raise VisualError("material_param", f"{where}: {key} has no parameter {name}")
        values = value if spec["type"] == "rgbaE6" else [value]
        if spec["type"] == "rgbaE6" and (not isinstance(values, list) or len(values) != 4):
            raise VisualError("material_param", f"{where}: {name} is four integers")
        if not all(type(v) is int and spec["min"] <= v <= spec["max"] for v in values):
            raise VisualError("material_param", f"{where}: {name} must be within its catalogue range")
    for slot in given:
        if slot not in entry["textures"]:
            raise VisualError("material_param", f"{where}: {key} has no texture slot {slot}")
    for slot, spec in entry["textures"].items():
        if require_images and spec["required"] and slot not in given:
            raise VisualError("material_param", f"{where}: {key} needs its slot {slot}")
    return entry


def check_mesh_lods(objects):
    """Levels replace a full group. Every material in it needs geometry at every distance."""
    groups = {}
    for obj in objects:
        start = obj.get("lodFromMm", 0)
        if type(start) is not int or not 0 <= start <= limits.LENGTH_MAX_MM:
            raise VisualError("index_lod_order", f"{obj['name']}: set an integer mesh LOD distance in mm, zero for base")
        if start:
            group = obj["group"]
            if not isinstance(group, str) or not group or not obj["slots"]:
                raise VisualError("index_lod_order", f"{obj['name']}: provide a group and faces for this mesh LOD")
            groups.setdefault(group, {}).setdefault(start, set()).update(s["material"] for s in obj["slots"])
    if not groups:
        return
    bases = {}
    for obj in objects:
        if not obj.get("lodFromMm", 0) and obj["group"] in groups:
            draws = bases.setdefault(obj["group"], {})
            for slot in obj["slots"]:
                draws.setdefault(slot["material"], []).append(obj["drawMm"])
    for group, levels in groups.items():
        if len(levels) > 3 or not bases.get(group):
            raise VisualError("index_lod_order", f"{group}: provide base geometry and up to three alternate levels")
        for start, names in levels.items():
            if names != bases[group].keys():
                raise VisualError("material_param", f"{group}: at {start} mm use exactly the base materials")
        for draws in bases[group].values():
            if None not in draws and (any(type(d) is not int for d in draws) or max(levels) >= max(draws)):
                raise VisualError("index_lod_order", f"{group}: keep every mesh LOD below the base draw distance")


def check(value, *, check_hashes=False, file_digests=None):
    issues = []
    seen = set()
    counts = {}
    hashes = dict(file_digests or {}) if check_hashes else None
    bad_ranges = False
    for obj in [*value.blocks, *value.meshes]:
        name = obj["name"]
        if not isinstance(name, str) or not 1 <= len(name) <= 63 or not all(32 <= ord(ch) < 127 for ch in name):
            issues.append(refusal("id_format", str(name), "use a name of 1 to 63 printable ASCII characters"))
        elif name in seen:
            issues.append(refusal("id_duplicate", name, "give each mesh and splat block a unique name"))
        else:
            seen.add(name)
        ranges = _ranges(obj["needMm"], value, str(name))
        bad_ranges |= bool(ranges)
        issues.extend(ranges)
    for block in value.blocks:
        for key in ("frame", "matrix"):
            if not is_similarity(block[key]):
                issues.append(refusal("matrix_not_similarity", block["name"], "use rotation, translation and uniform positive scale"))
        for index, level in enumerate(block["levels"]):
            issue = _check_file(level, f"{block['name']} level {index + 1}", counts, hashes)
            if issue:
                issues.append(issue)
    try:
        check_mesh_lods(value.meshes)
    except VisualError as exc:
        issues.append(refusal(exc.code, "mesh LOD", exc.detail))
    for mesh in value.meshes:
        for slot in mesh["slots"]:
            sizes = np.asarray(slot["faceSizes"])
            if np.any((sizes != 3) & (sizes != 4)):
                issues.append(refusal("mesh_ngon", mesh["name"], "add a Triangulate modifier (Quad Method: Shortest Diagonal)"))
                break
    catalogue = load_catalogue()
    for name, material in value.materials.items():
        try:
            material_fields(material, catalogue, name)
        except VisualError as exc:
            issues.append(refusal(exc.code, name, exc.detail))
    for stretch in value.hidden:
        problems = _ranges([stretch], value, "hidden road")
        issues.extend(problems)
        if not problems and not bad_ranges and not ground_for(value, stretch):
            issues.append(refusal("hidden_road_no_ground", str(stretch), "mark overlapping scenery as ground or show the road"))
    return issues
