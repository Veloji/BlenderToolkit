"""The index writer: a map's visual files and their parts to the scenery index vscn@1 (FV/VISUAL.md sections 5 to 7).

- visual_file: one visual file's stored bytes by the 3 % rule, its name (the SHA-256 of the stored bytes) and its entry
  {codec, format, platforms, rawSize, sha256, size}, with R97's platforms for its format; the file caps.
- Route: what the index needs of the route part: its length L and its points (east, north) with their stored
  distances; point_at interpolates on the points in binary64 (on a loop the last point joins the first at L).
- seen_from: the route positions, sampled every 10 m, from which a block's own stretches are seen: a sample is the
  block's own when its position lies within a stretch widened by 5 m at each end (a stretch with from > to crosses the
  lap line); a sample is near when its point lies within nearMm, horizontally, of an own sample's point
  (dx x dx + dy x dy <= near x near in binary64); near samples are joined into stretches while the next one is at most
  15 m on. A stretch of one sample is a point stretch [d, d]: it meets the window like any other. (FV/VISUAL.md 5.3's
  [draft for S3]; ABSplatScenery::FindWhereSeenFrom without its "one sample is everywhere" quirk.)
- build: the index document in canonical JSON with its budget, after the writer's refusals (the codes a checker gives
  for the same index), and every file it lists. Nothing here knows who the author is (R114).
"""

import json
import os

import numpy as np

from velojimaps import canonjson, hashing, limits
from velojimaps.visual import placement as placement_rules
from velojimaps_visual import VisualError, gz, mesh, splat, texture, unpack2

PLATFORMS = {"vspl@1": ["android", "win64"], "vmesh@1": ["android", "win64"], "vmesh@2": ["android", "win64"],
             "ktx2astc@1": ["android"], "vscn@1": ["android", "win64"]}
MESH_FORMATS = ("vmesh@1", "vmesh@2")
SPEC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "spec")
CATALOGUE_FILE = os.path.join(SPEC, "materials.catalogue.json")
LIMITS_FILE = os.path.join(SPEC, "visual_limits.json")
STREAMING_DEFAULTS = {"aheadMm": 600_000, "behindMm": 150_000, "nearMm": 40_000}
SEEN_STEP_MM = 10_000
LENGTH_MAX_MM = limits.LENGTH_MAX_MM
SRGB_FORMATS = {158, 166, 172}


def _read_json(path, limit=1024 * 1024):
    with open(path, "rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path} is too large")
    return json.loads(data.decode("ascii"))


def visual_limits(path=LIMITS_FILE):
    return _read_json(path)["limits"]


def catalogue(path=CATALOGUE_FILE):
    """The material catalogue, by key."""
    return {m["key"]: m for m in _read_json(path)["materials"]}


# --- files ---

class VisualFile:
    """One visual file: its format, raw and stored bytes, codec, name and index entry."""

    __slots__ = ("format", "raw", "codec", "stored", "sha256", "entry")

    def __init__(self, fmt, raw, *, compress_splats=False):
        if fmt not in PLATFORMS:
            raise ValueError(f"no visual format {fmt}")
        raw = bytes(raw)
        if len(raw) > limits.VISUAL_FILE_RAW_MAX:
            raise VisualError("raw_too_large", f"{len(raw)} bytes raw, over 32 MiB")
        self.format = fmt
        self.raw = raw
        # Streamed levels have a 50 ms decode budget on Quest. The corpus
        # still exercises compressed splats that existing readers support.
        if fmt == "vspl@1" and not compress_splats:
            self.codec, self.stored = "none", raw
        else:
            self.codec, self.stored = gz.stored(raw)
        if len(self.stored) > limits.VISUAL_FILE_STORED_MAX:
            raise VisualError("stored_too_large", f"{len(self.stored)} bytes stored, over 16 MiB")
        self.sha256 = hashing.blob_id(self.stored)
        self.entry = {"codec": self.codec, "format": fmt, "platforms": list(PLATFORMS[fmt]), "rawSize": len(raw),
                      "sha256": self.sha256, "size": len(self.stored)}


def visual_file(fmt, raw):
    return VisualFile(fmt, raw)


# --- the route ---

class Route:
    """The route part's length and points, for the index (routeLengthMm and the "seen from" samples)."""

    def __init__(self, length_mm, east_mm, north_mm, dist_mm, closed=True):
        self.length_mm = int(length_mm)
        self.closed = bool(closed)
        east = [int(v) for v in east_mm]
        north = [int(v) for v in north_mm]
        dist = [int(v) for v in dist_mm]
        if not (len(east) == len(north) == len(dist) >= 2) or dist[0] != 0 or dist != sorted(set(dist)):
            raise ValueError("points with increasing stored distances from 0")
        if closed:
            east, north, dist = east + [east[0]], north + [north[0]], dist + [self.length_mm]
        self.east = np.array(east, np.float64)
        self.north = np.array(north, np.float64)
        self.dist = np.array(dist, np.int64)

    def point_at(self, at_mm):
        """(east, north) in mm, binary64, of route positions: e_k + (e_k+1 - e_k) x ((at - d_k) / (d_k+1 - d_k))."""
        at = np.asarray(at_mm, np.int64)
        k = np.clip(np.searchsorted(self.dist, at, side="right") - 1, 0, len(self.dist) - 2)
        d0 = self.dist[k].astype(np.float64)
        frac = (at.astype(np.float64) - d0) / (self.dist[k + 1].astype(np.float64) - d0)
        east = self.east[k] + (self.east[k + 1] - self.east[k]) * frac
        north = self.north[k] + (self.north[k + 1] - self.north[k]) * frac
        return east, north


def seen_from(route, own, near_mm):
    """The stretches [from, to] (mm) from which the stretches `own` are seen within near_mm (module docstring)."""
    lap = route.length_mm
    at = np.arange(0, lap, SEEN_STEP_MM, dtype=np.int64)
    half = SEEN_STEP_MM // 2
    mine = np.zeros(len(at), bool)
    for start, end in own:
        end2 = end + lap if end < start else end
        mine |= (at >= start - half) & (at <= end2 + half)
        mine |= (at + lap >= start - half) & (at + lap <= end2 + half)
    east, north = route.point_at(at)
    own_e, own_n = east[mine], north[mine]
    near2 = float(near_mm) * float(near_mm)
    near = np.zeros(len(at), bool)
    for lo in range(0, len(at), 2048):
        dx = east[lo:lo + 2048, None] - own_e[None, :]
        dy = north[lo:lo + 2048, None] - own_n[None, :]
        near[lo:lo + 2048] = ((dx * dx + dy * dy) <= near2).any(1)
    seen = []
    for d in at[near].tolist():
        if seen and d - seen[-1][1] <= SEEN_STEP_MM + half:
            seen[-1][1] = d
        else:
            seen.append([d, d])
    return seen


def _wanted(stretches, d, ahead, behind, lap):
    """For each rider position d: does one of the stretches meet the window [d - behind, d + ahead] on this lap, the
    one before or the one after (ABSplatScenery::IsBlockWanted)."""
    hit = np.zeros(len(d), bool)
    for start, end in stretches:
        end2 = end + lap if end < start else end
        for k in (0, -lap, lap):
            hit |= (start + k <= d + ahead) & (end2 + k >= d - behind)
    return hit


def core_box(files):
    """The core box of a block from the files of its finest level (FV/VISUAL.md 5.3): per axis the values at
    floor(2 M / 100) and floor(98 M / 100) of the M sorted positions, in micrometres, rounded half to even."""
    pos = np.concatenate([splat.file_positions(f.raw) for f in files]).astype(np.float64)
    m = len(pos)
    low, high = [], []
    for axis in range(3):
        column = np.sort(pos[:, axis])
        low.append(int(np.rint(column[2 * m // 100] * 1e6)))
        high.append(int(np.rint(column[98 * m // 100] * 1e6)))
    return {"maxUm": high, "minUm": low}


# --- the writer's checks ---

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _check_id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not all(0x20 <= ord(c) <= 0x7E for c in value):
        raise VisualError("index_schema", f"an id of 1 to 64 printable ASCII characters, not {value!r}")


def _check_stretches(stretches, lap, what):
    if not isinstance(stretches, (list, tuple)):
        raise VisualError("index_schema", f"{what}: a list of [fromMm, toMm]")
    out = []
    for s in stretches:
        if not isinstance(s, (list, tuple)) or len(s) != 2 or not all(_is_int(v) for v in s):
            raise VisualError("index_schema", f"{what}: a stretch is two integers")
        if not (0 <= s[0] <= lap and 0 <= s[1] <= lap) or s[0] == s[1]:
            raise VisualError("index_stretch", f"{what}: {list(s)} within [0, {lap}] with from != to")
        out.append([s[0], s[1]])
    return out


def _check_placement(place, what):
    code = placement_rules.check(place)
    if code:
        raise VisualError(code, what)
    return dict(place)


def _files_of(files, what, *formats):
    if not isinstance(files, (list, tuple)) or not files:
        raise VisualError("index_schema", f"{what}: one file or more")
    for f in files:
        if not isinstance(f, VisualFile) or f.format not in formats:
            raise VisualError("index_references", f"{what}: a {' or '.join(formats)} file")
    return list(files)


def _material(material, cat, what):
    """The material object of the index and the texture files it names (section 7.3's checks)."""
    from velojimaps_visual.source import material_fields

    entry = material_fields(material, cat, what)
    key = material["key"]
    params = dict(material.get("params") or {})
    textures = {}
    named = []
    given = material.get("textures") or {}
    for slot, f in given.items():
        spec = entry["textures"].get(slot)
        if not isinstance(f, VisualFile) or f.format != "ktx2astc@1":
            raise VisualError("index_references", f"{what}: slot {slot} names a ktx2astc@1 file")
        textures[slot] = f.sha256
        named.append((slot, spec, f))
    for slot, spec, f in named:
        width, height, vk = texture.file_size(f.raw)
        if (vk in SRGB_FORMATS) != (spec["colour"] == "srgb"):
            raise VisualError("texture_colour", f"{what}: slot {slot} takes {spec['colour']}")
        if max(width, height) > spec["maxSize"]:
            raise VisualError("texture_too_large", f"{what}: slot {slot} takes at most {spec['maxSize']}")
    return {"fallback": entry["fallback"], "key": key, "params": params, "textures": textures}, [f for _, _, f in named]


def _length(value, low, what):
    if not _is_int(value) or not low <= value <= LENGTH_MAX_MM:
        raise VisualError("index_schema", f"{what}: an integer from {low} to {LENGTH_MAX_MM}")
    return value


class Built:
    """The written index: .file (its VisualFile), .document, and .files (every file it lists, by name)."""

    def __init__(self, file, document, files):
        self.file = file
        self.document = document
        self.files = files


def build(route, blocks=(), meshes=(), sky=None, hidden_road=(), streaming=None, shown=None, materials=None,
          resident_cap=None, sample_step_mm=None):
    """The scenery index of a map's visual parts (see the module docstring)."""
    lap = _length(route.length_mm, 1, "routeLengthMm")
    found = visual_limits()
    cap = found["residentSplatsMax"] if resident_cap is None else resident_cap
    step = found["residentSampleStepMm"] if sample_step_mm is None else sample_step_mm
    cat = catalogue() if materials is None else materials
    listed = {}

    def keep(f):
        listed.setdefault(f.sha256, f)
        return f.sha256

    if len(blocks) > limits.SPLAT_BLOCKS_MAX or len(meshes) > limits.SCENERY_INDEX_FILES_MAX:
        raise VisualError("index_schema", "at most 1,024 splat blocks and 4,096 meshes")
    window = dict(STREAMING_DEFAULTS)
    doc = {"format": "vscn@1", "routeLengthMm": lap}
    if streaming is not None:
        if sorted(streaming) != sorted(STREAMING_DEFAULTS):
            raise VisualError("index_schema", "streaming is {aheadMm, behindMm, nearMm}")
        for k in STREAMING_DEFAULTS:
            _length(streaming[k], 0, f"streaming.{k}")
        window.update(streaming)
        doc["streaming"] = {k: streaming[k] for k in sorted(streaming)}
    if shown is not None:
        doc["shownMm"] = _check_stretches(shown, lap, "shownMm")

    written_blocks = []
    spans = []
    for b in sorted(blocks, key=lambda x: x.get("id", "")):
        _check_id(b.get("id"))
        lods = b.get("lods")
        if not isinstance(lods, (list, tuple)) or not 1 <= len(lods) <= limits.SPLAT_LODS_MAX:
            raise VisualError("index_schema", f"block {b['id']}: 1 to 4 detail levels")
        until = [lod.get("untilMm") for lod in lods]
        if not all(_is_int(u) for u in until):
            raise VisualError("index_schema", f"block {b['id']}: untilMm integers")
        if until[0] < 1 or any(u2 <= u1 for u1, u2 in zip(until, until[1:])):
            raise VisualError("index_lod_order", f"block {b['id']}: untilMm at least 1 and increasing")
        written = {"core": None, "id": b["id"], "lods": [], "placement": _check_placement(b.get("placement"),
                                                                                         f"block {b['id']}")}
        total = 0
        for lod in lods:
            files = _files_of(lod.get("files"), f"block {b['id']}", "vspl@1")
            count = sum(splat.file_count(f.raw) for f in files)
            total += count
            written["lods"].append({"files": [keep(f) for f in files], "splats": count,
                                    "untilMm": _length(lod["untilMm"], 1, "untilMm")})
        written["core"] = core_box(_files_of(lods[0]["files"], f"block {b['id']}", "vspl@1"))
        need = None
        if "needMm" in b and b["needMm"]:
            need = _check_stretches(b["needMm"], lap, f"block {b['id']}")
            written["needMm"] = need
        written_blocks.append(written)
        spans.append((total, None if need is None else need + seen_from(route, need, window["nearMm"]),
                      [h for lod in written["lods"] for h in lod["files"]]))
    if len({b["id"] for b in written_blocks}) != len(written_blocks):
        raise VisualError("index_schema", "block ids are unique")

    written_meshes = []
    start_files = set()
    for m in sorted(meshes, key=lambda x: x.get("id", "")):
        _check_id(m.get("id"))
        what = f"mesh {m['id']}"
        files = _files_of(m.get("files"), what, *MESH_FORMATS)
        written = {"files": [keep(f) for f in files], "id": m["id"],
                   "placement": _check_placement(m.get("placement"), what)}
        if "drawMm" in m:
            written["drawMm"] = _length(m["drawMm"], 1, f"{what}: drawMm")
        if "lods" in m:
            levels = m["lods"]
            if not isinstance(levels, (list, tuple)) or not 1 <= len(levels) <= 3:
                raise VisualError("index_schema", f"{what}: 1 to 3 alternate meshes")
            written["lods"] = []
            previous = 0
            for level in levels:
                if not isinstance(level, dict) or set(level) != {"fromMm", "files"} or not _is_int(level["fromMm"]):
                    raise VisualError("index_schema", f"{what}: each alternate needs integer fromMm and files")
                start = level["fromMm"]
                if not previous < start <= LENGTH_MAX_MM or start >= written.get("drawMm", LENGTH_MAX_MM + 1):
                    raise VisualError("index_lod_order", f"{what}: increasing positive fromMm below drawMm")
                parts = _files_of(level["files"], what, *MESH_FORMATS)
                written["lods"].append({"fromMm": start, "files": [keep(f) for f in parts]})
                files.extend(parts)  # Material checks and startup bytes cover every resident part.
                previous = start
        material, named = _material(m.get("material") or {}, cat, what)
        if material["key"] in ("mat.baked@1", "mat.billboard@1"):
            from velojimaps.visual import vmesh
            from velojimaps.visual.gzipstrict import Refused
            check = vmesh.check_shadow_uv if material["key"] == "mat.baked@1" else vmesh.check_billboard
            for part in files:
                try:
                    raw = part.raw
                    check(vmesh.read(unpack2.unpack(raw) if part.format == "vmesh@2" else raw), what)
                except Refused as exc:
                    raise VisualError(exc.code, exc.detail) from exc
        written["material"] = material
        for f in named:
            keep(f)
        start_files.update(f.sha256 for f in files)
        start_files.update(f.sha256 for f in named)
        if m.get("needMm"):
            written["needMm"] = _check_stretches(m["needMm"], lap, what)
        if m.get("collision", False) is not False:
            raise VisualError("index_schema", f"{what}: collision is false")
        written_meshes.append(written)
    ids = [m["id"] for m in written_meshes]
    if len(set(ids)) != len(ids):
        raise VisualError("index_schema", "mesh ids are unique")

    if sky is not None:
        f = sky.get("file")
        if not isinstance(f, VisualFile) or f.format != "ktx2astc@1":
            raise VisualError("index_references", "the sky is a ktx2astc@1 file")
        yaw = sky.get("yawMdeg", 0)
        if not _is_int(yaw) or not 0 <= yaw <= 359_999:
            raise VisualError("index_schema", "sky.yawMdeg from 0 to 359,999")
        if texture.file_size(f.raw)[2] not in SRGB_FORMATS:
            raise VisualError("texture_colour", "the sky is SRGB")
        doc["sky"] = {"file": keep(f), "yawMdeg": yaw}
        start_files.add(f.sha256)

    if hidden_road:
        stretches = []
        for h in hidden_road:
            [stretch] = _check_stretches([[h.get("fromMm"), h.get("toMm")]], lap, "hiddenRoadMm")
            names = sorted(set(h.get("meshes") or []))
            if not names or any(n not in ids for n in names):
                raise VisualError("index_references", "hiddenRoadMm names meshes of this index")
            stretches.append({"fromMm": stretch[0], "meshes": names, "toMm": stretch[1]})
        doc["hiddenRoadMm"] = stretches

    if len(listed) > limits.SCENERY_INDEX_FILES_MAX:
        raise VisualError("index_files", f"{len(listed)} files, at most 4,096")
    doc["files"] = [listed[h].entry for h in sorted(listed)]
    if written_blocks:
        doc["splatBlocks"] = written_blocks
    if written_meshes:
        doc["meshes"] = written_meshes

    d = np.arange(0, lap, step, dtype=np.int64)
    resident = np.zeros(len(d), np.int64)
    for total, stretches, hashes in spans:
        resident += total * (np.ones(len(d), bool) if stretches is None else
                             _wanted(stretches, d, window["aheadMm"], window["behindMm"], lap))
        if stretches is None or _wanted(stretches, np.zeros(1, np.int64), window["aheadMm"], window["behindMm"],
                                        lap)[0]:
            start_files.update(hashes)
    peak = int(resident.max()) if len(resident) else 0
    if peak > cap:
        raise VisualError("scenery_too_heavy", f"{peak} splats resident at one place, over {cap}")
    doc["budget"] = {
        "residentSplatsMax": peak,
        "splats": sum(lod["splats"] for b in written_blocks for lod in b["lods"]),
        "startBytes": sum(listed[h].entry["size"] for h in start_files),
        "textureBytes": sum(f.entry["rawSize"] for f in listed.values() if f.format == "ktx2astc@1"),
        "totalBytes": sum(f.entry["size"] for f in listed.values()),
        "vertices": sum(mesh.file_vertices(f.raw) for f in listed.values() if f.format in MESH_FORMATS),
    }
    raw = canonjson.dumps(doc)
    if len(raw) > limits.SCENERY_INDEX_RAW_MAX:
        raise VisualError("index_too_large", f"{len(raw)} bytes, over 1 MiB")
    return Built(VisualFile("vscn@1", raw), doc, dict(listed))

