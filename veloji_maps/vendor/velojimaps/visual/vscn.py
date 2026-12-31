"""The reference reader of vscn@1, the scenery index (FV/VISUAL.md sections 5 to 8a), and the checks across a version.

- read_index(raw, catalogue, mode): section 5.4's checks of the index alone, in their order: index_too_large,
  index_not_canonical, index_value, index_not_canonical (the canonical bytes), index_schema / index_unknown,
  index_files (and stored_too_large, raw_too_large, file_platforms, blob_format), index_references,
  index_placement / index_rotation, index_stretch, index_lod_order, material_unknown / material_param.
  mode "checker" is the checker's and the store's: an unknown member, format, codec or material key is refused.
  mode "reader" is an app's that reads visual parts (section 8a): those are skipped and named in `skipped`
  (`index:<JSON Pointer>`, `file:<first 12 hex>`, `material:<mesh id>`), and what refers to them is left out.
- read_file(entry, stored): one listed file's bytes against its entry (size_blob, hash_blob: the same codes as a
  pack's blobs), its codec (gzipstrict) and its format's reader (vspl, vmesh, vmesh2, ktx2).
- check_version(index_raw, stored, route, catalogue): the index, then every file it lists in `files` order, then
  section 5.5's checks across them: index_route_length, stretch_order, texture_colour, texture_too_large,
  index_budget_mismatch, scenery_too_heavy. The first refusal decides.
- Route, seen_from, core_box and budget recompute section 5.3's numbers in plain Python: the same integers and the
  same binary64 operations, in the same order, as the writer (velojimaps_visual/index.py), so the two agree exactly.

Standard library only; it also runs on Python 3.12.
"""

import math

from velojimaps import canonjson, hashing, limits
from velojimaps.visual import gzipstrict, ktx2, placement, vmesh, vmesh2, vspl
from velojimaps.visual.gzipstrict import LIMITS_FILE, Refused, load_catalogue, load_limits  # noqa: F401

FORMAT = "vscn@1"
INDEX_MAX = limits.SCENERY_INDEX_RAW_MAX
FILES_MAX = limits.SCENERY_INDEX_FILES_MAX
BLOCKS_MAX = limits.SPLAT_BLOCKS_MAX
LODS_MAX = limits.SPLAT_LODS_MAX
LENGTH_MAX = limits.LENGTH_MAX_MM
PLATFORMS = {"vspl@1": ["android", "win64"], "vmesh@1": ["android", "win64"], "vmesh@2": ["android", "win64"],
             "ktx2astc@1": ["android"]}
MESH_FORMATS = ("vmesh@1", "vmesh@2")
CODECS = gzipstrict.CODECS
STREAMING_DEFAULTS = {"aheadMm": 600_000, "behindMm": 150_000, "nearMm": 40_000}
SEEN_STEP_MM = 10_000
MEMBERS = {
    "": ("budget", "files", "format", "hiddenRoadMm", "meshes", "routeLengthMm", "shownMm", "sky", "splatBlocks",
         "streaming"),
    "file": ("codec", "format", "platforms", "rawSize", "sha256", "size"),
    "block": ("core", "id", "lods", "needMm", "placement"),
    "lod": ("files", "splats", "untilMm"),
    "mesh": ("collision", "drawMm", "files", "id", "lods", "material", "needMm", "placement"),
    "mesh_lod": ("files", "fromMm"),
    "material": ("fallback", "key", "params", "textures"),
    "sky": ("file", "yawMdeg"),
    "hidden": ("fromMm", "meshes", "toMm"),
    "streaming": ("aheadMm", "behindMm", "nearMm"),
    "budget": ("residentSplatsMax", "splats", "startBytes", "textureBytes", "totalBytes", "vertices"),
    "core": ("maxUm", "minUm"),
}


class Index:
    """A read index: `document` (as read, with the skipped members, files and references taken out in reader mode),
    `skipped` (sorted), and `listed` (entry by name of every file it keeps)."""

    def __init__(self, document, skipped, listed):
        self.document = document
        self.skipped = skipped
        self.listed = listed


def _mesh_files(mesh):
    yield from mesh["files"]
    for level in mesh.get("lods", []):
        yield from level["files"]


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _pointer(parts):
    return "index:" + "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _schema(why):
    return Refused("index_schema", why)


class _Reader:
    def __init__(self, catalogue, mode):
        if mode not in ("checker", "reader"):
            raise ValueError("mode is checker or reader")
        self.catalogue = catalogue
        self.mode = mode
        self.skipped = []

    # check 5: members, types, shapes

    def members(self, obj, kind, path, required):
        if not isinstance(obj, dict):
            raise _schema(f"{_pointer(path)} is an object")
        known = MEMBERS[kind]
        for key in sorted(obj):
            if key not in known:
                if self.mode == "checker":
                    raise Refused("index_unknown", _pointer(path + [key]))
                self.skipped.append(_pointer(path + [key]))
                del obj[key]
        for key in required:
            if key not in obj:
                raise _schema(f"{_pointer(path)} has no {key}")

    def int_in(self, value, low, high, what):
        if not _is_int(value) or not low <= value <= high:
            raise _schema(f"{what}: an integer from {low} to {high}")

    def stretches(self, value, what):
        if not isinstance(value, list) or not all(
                isinstance(s, list) and len(s) == 2 and all(_is_int(v) for v in s) for s in value):
            raise _schema(f"{what}: a list of [fromMm, toMm]")

    def ids(self, items, what):
        names = []
        for item in items:
            name = item.get("id")
            if not isinstance(name, str) or not 1 <= len(name) <= 64 or not all(0x20 <= ord(c) <= 0x7E for c in name):
                raise _schema(f"{what}: an id of 1 to 64 printable ASCII characters")
            names.append(name)
        if names != sorted(names) or len(set(names)) != len(names):
            raise _schema(f"{what}: ids sorted and unique")

    def place(self, value, what):
        if not isinstance(value, dict) or sorted(value) != sorted(placement.MEMBERS):
            raise _schema(f"{what}: placement is {', '.join(placement.MEMBERS)}")
        rot = value["rotE9"]
        if not all(_is_int(value[k]) for k in ("eastUm", "northUm", "scalePpb", "upUm")) or not (
                isinstance(rot, list) and len(rot) == 4 and all(_is_int(v) for v in rot)):
            raise _schema(f"{what}: placement holds integers")

    def names(self, value, what):
        if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
            raise _schema(f"{what}: one name or more")

    def shape(self, doc):
        self.members(doc, "", [], ("files", "format", "routeLengthMm"))
        if doc["format"] != FORMAT:
            raise _schema("format is vscn@1")
        self.int_in(doc["routeLengthMm"], 1, LENGTH_MAX, "routeLengthMm")
        if not isinstance(doc["files"], list) or not all(isinstance(f, dict) for f in doc["files"]):
            raise _schema("files is a list of objects")
        if "streaming" in doc:
            self.members(doc["streaming"], "streaming", ["streaming"], MEMBERS["streaming"])
            for key in MEMBERS["streaming"]:
                self.int_in(doc["streaming"][key], 0, LENGTH_MAX, f"streaming.{key}")
        if "shownMm" in doc:
            self.stretches(doc["shownMm"], "shownMm")
        blocks = doc.get("splatBlocks", [])
        if not isinstance(blocks, list) or len(blocks) > BLOCKS_MAX:
            raise _schema("splatBlocks: at most 1,024")
        for i, b in enumerate(blocks):
            path = ["splatBlocks", i]
            self.members(b, "block", path, ("core", "id", "lods", "placement"))
            self.place(b["placement"], _pointer(path))
            self.members(b["core"], "core", path + ["core"], MEMBERS["core"])
            core = b["core"]
            if not all(isinstance(core[k], list) and len(core[k]) == 3 and all(_is_int(v) for v in core[k])
                       for k in ("maxUm", "minUm")) or any(lo > hi for lo, hi in zip(core["minUm"], core["maxUm"])):
                raise _schema(f"{_pointer(path)}: core is three integers min <= max")
            if not isinstance(b["lods"], list) or not 1 <= len(b["lods"]) <= LODS_MAX:
                raise _schema(f"{_pointer(path)}: 1 to 4 detail levels")
            for j, lod in enumerate(b["lods"]):
                self.members(lod, "lod", path + ["lods", j], MEMBERS["lod"])
                self.names(lod["files"], f"{_pointer(path)} lod {j}")
                if not _is_int(lod["splats"]) or lod["splats"] < 0 or not _is_int(lod["untilMm"]):
                    raise _schema(f"{_pointer(path)} lod {j}: splats and untilMm are integers")
            if "needMm" in b:
                self.stretches(b["needMm"], f"{_pointer(path)}/needMm")
        if isinstance(blocks, list):
            self.ids(blocks, "splatBlocks")
        meshes = doc.get("meshes", [])
        if not isinstance(meshes, list) or len(meshes) > FILES_MAX:
            raise _schema("meshes: at most 4,096")
        for i, m in enumerate(meshes):
            path = ["meshes", i]
            self.members(m, "mesh", path, ("files", "id", "material", "placement"))
            self.names(m["files"], _pointer(path))
            if "lods" in m:
                if not isinstance(m["lods"], list) or not 1 <= len(m["lods"]) <= 3:
                    raise _schema(f"{_pointer(path)}: 1 to 3 alternate meshes")
                for j, level in enumerate(m["lods"]):
                    at = path + ["lods", j]
                    self.members(level, "mesh_lod", at, MEMBERS["mesh_lod"])
                    self.names(level["files"], _pointer(at))
                    if not _is_int(level["fromMm"]):
                        raise _schema(f"{_pointer(at)}/fromMm: integer")
            self.place(m["placement"], _pointer(path))
            self.members(m["material"], "material", path + ["material"], MEMBERS["material"])
            mat = m["material"]
            textures = mat["textures"]
            if not (isinstance(mat["key"], str) and isinstance(mat["fallback"], str) and isinstance(mat["params"], dict)
                    and isinstance(textures, dict) and all(isinstance(v, str) for v in textures.values())):
                raise _schema(f"{_pointer(path)}: material")
            if "needMm" in m:
                self.stretches(m["needMm"], f"{_pointer(path)}/needMm")
            if "drawMm" in m:
                self.int_in(m["drawMm"], 1, LENGTH_MAX, f"{_pointer(path)}/drawMm")
            if "collision" in m and m["collision"] is not False:
                raise _schema(f"{_pointer(path)}: collision is false")
        self.ids(meshes, "meshes")
        if "sky" in doc:
            self.members(doc["sky"], "sky", ["sky"], MEMBERS["sky"])
            if not isinstance(doc["sky"]["file"], str):
                raise _schema("sky.file")
            self.int_in(doc["sky"]["yawMdeg"], 0, 359_999, "sky.yawMdeg")
        if "hiddenRoadMm" in doc:
            if not isinstance(doc["hiddenRoadMm"], list):
                raise _schema("hiddenRoadMm is a list")
            for i, h in enumerate(doc["hiddenRoadMm"]):
                self.members(h, "hidden", ["hiddenRoadMm", i], MEMBERS["hidden"])
                self.names(h["meshes"], f"hiddenRoadMm/{i}")
                if h["meshes"] != sorted(set(h["meshes"])) or not (_is_int(h["fromMm"]) and _is_int(h["toMm"])):
                    raise _schema(f"hiddenRoadMm/{i}: sorted mesh ids, integer stretch")
        if "budget" in doc:
            self.members(doc["budget"], "budget", ["budget"], MEMBERS["budget"])
            for key in MEMBERS["budget"]:
                self.int_in(doc["budget"][key], 0, limits.MAX_SAFE_INTEGER, f"budget.{key}")

    # check 6: the file list

    def files(self, doc):
        entries = doc["files"]
        if len(entries) > FILES_MAX:
            raise Refused("index_files", f"{len(entries)} files, at most 4,096")
        names = []
        kept = []
        for i, f in enumerate(entries):
            for key in sorted(f):
                if key not in MEMBERS["file"]:
                    if self.mode == "checker":
                        raise Refused("index_unknown", _pointer(["files", i, key]))
                    self.skipped.append(_pointer(["files", i, key]))
                    del f[key]
            if sorted(f) != sorted(MEMBERS["file"]) or not (
                    isinstance(f["codec"], str) and isinstance(f["format"], str) and isinstance(f["platforms"], list)
                    and _is_int(f["rawSize"]) and _is_int(f["size"]) and isinstance(f["sha256"], str)):
                raise Refused("index_files", f"files/{i}: its six members")
            if hashing.parse_blob_id(f["sha256"]) is None or f["format"] == FORMAT or f["size"] < 1 or f["rawSize"] < 1:
                raise Refused("index_files", f"files/{i}: a blob id, a format other than vscn@1, sizes of 1 or more")
            if f["codec"] == "none" and f["size"] != f["rawSize"]:
                raise Refused("index_files", f"files/{i}: codec none with size and rawSize different")
            names.append(f["sha256"])
        if names != sorted(names) or len(set(names)) != len(names):
            raise Refused("index_files", "files sorted by sha256, each once")
        for f in entries:
            gzipstrict.check_caps(f["size"], f["rawSize"])
            if f["format"] not in PLATFORMS or f["codec"] not in CODECS:
                if self.mode == "checker":
                    raise Refused("blob_format", f"{f['sha256']}: {f['format']} {f['codec']}")
                self.skipped.append("file:" + f["sha256"][7:19])
                continue
            if f["platforms"] != PLATFORMS[f["format"]]:
                raise Refused("file_platforms", f"{f['sha256']}: platforms {f['platforms']}")
            kept.append(f)
        return {f["sha256"]: f for f in kept}, set(names)

    # check 7: references

    def references(self, doc, listed, all_names):
        used = set()

        def ref(name, what, *formats):
            if name not in all_names:
                raise Refused("index_references", f"{what} names {name}, which is not listed")
            used.add(name)
            if name in listed and listed[name]["format"] not in formats:
                raise Refused("index_references", f"{what} names a {listed[name]['format']} file, not {' or '.join(formats)}")
            return name in listed

        for b in doc.get("splatBlocks", []):
            kept_lods = []
            for lod in b["lods"]:
                ok = [ref(n, f"block {b['id']}", "vspl@1") for n in lod["files"]]
                if all(ok):
                    kept_lods.append(lod)
            b["lods"] = kept_lods
        for m in doc.get("meshes", []):
            base_count = len(m["files"])
            m["files"] = [n for n in m["files"] if ref(n, f"mesh {m['id']}", *MESH_FORMATS)]
            if "lods" in m:
                kept = []
                previous = 0
                for level in m["lods"]:
                    start = level["fromMm"]
                    if not previous < start <= LENGTH_MAX or start >= m.get("drawMm", LENGTH_MAX + 1):
                        raise Refused("index_lod_order", f"mesh {m['id']}")
                    previous = start
                    # Visit all references, even after an unsupported part in reader mode.
                    ok = [ref(n, f"mesh {m['id']}", *MESH_FORMATS) for n in level["files"]]
                    if len(m["files"]) == base_count and all(ok):
                        kept.append(level)
                if kept:
                    m["lods"] = kept
                else:
                    del m["lods"]
            m["material"]["textures"] = {slot: n for slot, n in m["material"]["textures"].items()
                                         if ref(n, f"mesh {m['id']}", "ktx2astc@1")}
        if "sky" in doc and not ref(doc["sky"]["file"], "the sky", "ktx2astc@1"):
            del doc["sky"]
        if used != all_names:
            raise Refused("index_references", f"{len(all_names - used)} listed files no part names")
        mesh_ids = {m["id"] for m in doc.get("meshes", [])}
        for h in doc.get("hiddenRoadMm", []):
            if any(n not in mesh_ids for n in h["meshes"]):
                raise Refused("index_references", "hiddenRoadMm names a mesh the index does not hold")

    # checks 8 to 11

    def values(self, doc):
        for kind in ("splatBlocks", "meshes"):
            for item in doc.get(kind, []):
                code = placement.check(item["placement"])
                if code:
                    raise Refused(code, f"{kind} {item['id']}")
        lap = doc["routeLengthMm"]

        def stretch(s, what):
            if not (0 <= s[0] <= lap and 0 <= s[1] <= lap) or s[0] == s[1]:
                raise Refused("index_stretch", f"{what}: {s}")

        for s in doc.get("shownMm", []):
            stretch(s, "shownMm")
        for kind in ("splatBlocks", "meshes"):
            for item in doc.get(kind, []):
                for s in item.get("needMm", []):
                    stretch(s, f"{kind} {item['id']}")
        for h in doc.get("hiddenRoadMm", []):
            stretch([h["fromMm"], h["toMm"]], "hiddenRoadMm")
        for b in doc.get("splatBlocks", []):
            until = [lod["untilMm"] for lod in b["lods"]]
            if until and (until[0] < 1 or any(u2 <= u1 for u1, u2 in zip(until, until[1:]))):
                raise Refused("index_lod_order", f"block {b['id']}")
        for m in doc.get("meshes", []):
            self.material(m)

    def material(self, m):
        mat = m["material"]
        entry = self.catalogue.get(mat["key"])
        if entry is None:
            if self.mode == "checker":
                raise Refused("material_unknown", f"mesh {m['id']}: {mat['key']}")
            self.skipped.append(f"material:{m['id']}")
            return
        if self.mode == "reader":
            return
        if mat["fallback"] != entry["fallback"]:
            raise Refused("material_unknown", f"mesh {m['id']}: the fallback of {mat['key']} is {entry['fallback']}")
        for name, value in mat["params"].items():
            spec = entry["params"].get(name)
            if spec is None:
                raise Refused("material_param", f"mesh {m['id']}: no parameter {name}")
            values = value if spec["type"] == "rgbaE6" else [value]
            if (spec["type"] == "rgbaE6" and (not isinstance(value, list) or len(value) != 4)) or not all(
                    _is_int(v) and spec["min"] <= v <= spec["max"] for v in values):
                raise Refused("material_param", f"mesh {m['id']}: {name}")
        for slot in mat["textures"]:
            if slot not in entry["textures"]:
                raise Refused("material_param", f"mesh {m['id']}: no slot {slot}")
        for slot, spec in entry["textures"].items():
            if spec["required"] and slot not in mat["textures"]:
                raise Refused("material_param", f"mesh {m['id']}: slot {slot} is required")


def read_index(raw, catalogue=None, mode="checker"):
    """Section 5.4's checks of one index's raw bytes (see the module docstring)."""
    raw = bytes(raw)
    if len(raw) > INDEX_MAX:
        raise Refused("index_too_large", f"{len(raw)} bytes")
    if any(b > 0x7E or (b < 0x20 and b not in (0x09, 0x0A, 0x0D)) for b in raw):
        raise Refused("index_not_canonical", "not printable ASCII")
    try:
        tree = canonjson.loads(raw, 16, keys_ascii_unique_case=True, reject_null=False, reject_nul=False)
    except canonjson.JsonProblem as problem:
        raise Refused("index_not_canonical", problem.kind) from None
    stack = [tree]
    while stack:
        value = stack.pop()
        if value is None:
            raise Refused("index_value", "null")
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    try:
        doc = canonjson.integers_only(tree)
    except ValueError:
        raise Refused("index_value", "a number that is not a safe integer") from None
    if canonjson.dumps(doc) != raw:
        raise Refused("index_not_canonical", "the bytes are not the canonical form")
    reader = _Reader(load_catalogue() if catalogue is None else catalogue, mode)
    reader.shape(doc)
    listed, all_names = reader.files(doc)
    reader.references(doc, listed, all_names)
    reader.values(doc)
    return Index(doc, sorted(reader.skipped), listed)


# --- one listed file ---

def read_file(entry, stored, cap=None, unpack=vmesh2.unpack):
    """A listed file's bytes checked against its entry, decoded and read by its format's reader. unpack: another reader
    of vmesh@2 with the same bytes and codes, for a caller that has a faster one."""
    if len(stored) != entry["size"]:
        raise Refused("size_blob", f"{entry['sha256']}: {len(stored)} bytes, not {entry['size']}")
    if hashing.blob_id(stored) != entry["sha256"]:
        raise Refused("hash_blob", f"{entry['sha256']}: the bytes are not the file")
    raw = gzipstrict.decode(stored, entry["codec"], entry["rawSize"])
    if entry["format"] == "vspl@1":
        return vspl.read(raw, cap)
    if entry["format"] in MESH_FORMATS:
        return vmesh.read(unpack(raw) if entry["format"] == "vmesh@2" else raw)
    return ktx2.read(raw)


# --- section 5.3's numbers ---

class Route:
    """The route part's length and points (east, north, stored distance, mm); on a loop the last point joins the
    first at the length."""

    def __init__(self, length_mm, east_mm, north_mm, dist_mm, closed=True):
        self.length_mm = int(length_mm)
        self.closed = bool(closed)
        east, north, dist = [int(v) for v in east_mm], [int(v) for v in north_mm], [int(v) for v in dist_mm]
        if not (len(east) == len(north) == len(dist) >= 2) or dist[0] != 0 or dist != sorted(set(dist)):
            raise ValueError("points with increasing stored distances from 0")
        if closed:
            east, north, dist = east + [east[0]], north + [north[0]], dist + [self.length_mm]
        self.east, self.north, self.dist = east, north, dist

    def point_at(self, at):
        """(east, north) in mm, binary64, of one route position."""
        lo, hi = 0, len(self.dist) - 2
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.dist[mid] <= at:
                lo = mid
            else:
                hi = mid - 1
        k = lo
        d0 = float(self.dist[k])
        frac = (float(at) - d0) / (float(self.dist[k + 1]) - d0)
        east = float(self.east[k]) + (float(self.east[k + 1]) - float(self.east[k])) * frac
        north = float(self.north[k]) + (float(self.north[k + 1]) - float(self.north[k])) * frac
        return east, north


def seen_from(route, own, near_mm):
    """The stretches [from, to] from which the stretches `own` are seen within near_mm (FV/VISUAL.md 5.3)."""
    lap = route.length_mm
    half = SEEN_STEP_MM // 2
    samples = list(range(0, lap, SEEN_STEP_MM))
    points = [route.point_at(d) for d in samples]

    def is_own(d):
        for start, end in own:
            end2 = end + lap if end < start else end
            if start - half <= d <= end2 + half or start - half <= d + lap <= end2 + half:
                return True
        return False

    near2 = float(near_mm) * float(near_mm)
    cell = max(float(near_mm), 1.0)
    grid = {}
    for d, p in zip(samples, points):
        if is_own(d):
            grid.setdefault((math.floor(p[0] / cell), math.floor(p[1] / cell)), []).append(p)
    seen = []
    for d, (e, n) in zip(samples, points):
        ce, cn = math.floor(e / cell), math.floor(n / cell)
        near = False
        for de in (-1, 0, 1):
            for dn in (-1, 0, 1):
                for oe, on in grid.get((ce + de, cn + dn), ()):
                    dx, dy = e - oe, n - on
                    if dx * dx + dy * dy <= near2:
                        near = True
                        break
                if near:
                    break
            if near:
                break
        if not near:
            continue
        if seen and d - seen[-1][1] <= SEEN_STEP_MM + half:
            seen[-1][1] = d
        else:
            seen.append([d, d])
    return seen


def _wanted_ranges(stretches, ahead, behind, lap, step, count):
    """The sample numbers i (d = i x step) at which one of the stretches meets the window, as merged ranges."""
    ranges = []
    for start, end in stretches:
        end2 = end + lap if end < start else end
        for k in (0, -lap, lap):
            lo, hi = start + k - ahead, end2 + k + behind
            first = max(0, -(-lo // step))
            last = min(count - 1, hi // step)
            if first <= last:
                ranges.append((first, last))
    ranges.sort()
    merged = []
    for lo, hi in ranges:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


def core_box(finest):
    """A block's core box from the Splats of its finest level (all its parts, in file order)."""
    finest = tuple(finest)
    low, high = [], []
    for a in range(3):
        column = []
        for s in finest:
            column.extend(s.positions[a::3])
        column.sort()
        m = len(column)
        low.append(round(column[2 * m // 100] * 1_000_000))
        high.append(round(column[98 * m // 100] * 1_000_000))
    return {"maxUm": high, "minUm": low}


def budget(doc, files, route, step_mm=None):
    """Section 5.3's budget of an index document, from its files read (Splats, Mesh, Texture by name)."""
    lap = route.length_mm
    step = load_limits()["residentSampleStepMm"] if step_mm is None else step_mm
    window = dict(STREAMING_DEFAULTS)
    window.update(doc.get("streaming", {}))
    listed = {f["sha256"]: f for f in doc["files"]}
    count = len(range(0, lap, step))
    diff = [0] * (count + 1)
    start = set()
    for b in doc.get("splatBlocks", []):
        total = sum(lod["splats"] for lod in b["lods"])
        names = [n for lod in b["lods"] for n in lod["files"]]
        need = b.get("needMm")
        if not need:
            diff[0] += total
            diff[count] -= total
            start.update(names)
            continue
        spans = need + seen_from(route, need, window["nearMm"])
        ranges = _wanted_ranges(spans, window["aheadMm"], window["behindMm"], lap, step, count)
        for lo, hi in ranges:
            diff[lo] += total
            diff[hi + 1] -= total
        if ranges and ranges[0][0] == 0:
            start.update(names)
    peak = 0
    running = 0
    for i in range(count):
        running += diff[i]
        peak = max(peak, running)
    for m in doc.get("meshes", []):
        start.update(_mesh_files(m))
        start.update(m["material"]["textures"].values())
    if "sky" in doc:
        start.add(doc["sky"]["file"])
    return {"residentSplatsMax": peak,
            "splats": sum(lod["splats"] for b in doc.get("splatBlocks", []) for lod in b["lods"]),
            "startBytes": sum(listed[n]["size"] for n in start),
            "textureBytes": sum(f["rawSize"] for f in doc["files"] if f["format"] == "ktx2astc@1"),
            "totalBytes": sum(f["size"] for f in doc["files"]),
            "vertices": sum(files[f["sha256"]].vertices for f in doc["files"] if f["format"] in MESH_FORMATS)}


# --- a version ---

def check_version(index_raw, stored, route, catalogue=None, mode="checker", resident_cap=None, unpack=vmesh2.unpack):
    """The index and every file it lists, then section 5.5's checks across them (see the module docstring).
    stored: the stored bytes of each listed file, by name. Returns (Index, the files read by name)."""
    cat = load_catalogue() if catalogue is None else catalogue
    index = read_index(index_raw, cat, mode)
    return _check_files(index, stored.get, route, cat, mode, resident_cap, unpack=unpack)


def _summary(entry, decoded, finest):
    """Retain only what the cross-file checks and counts use."""
    from types import SimpleNamespace
    if entry["format"] == "vspl@1":
        return SimpleNamespace(count=decoded.count, positions=decoded.positions if finest else None)
    if entry["format"] in MESH_FORMATS:
        return SimpleNamespace(vertices=decoded.vertices, triangles=len(decoded.indices) // 3)
    return SimpleNamespace(width=decoded.width, height=decoded.height, srgb=decoded.srgb,
                           texture_levels=len(decoded.levels))


def _mesh_requirements(doc, cat):
    """Keep the union of checks for parts shared by meshes with different material keys."""
    checks = {"mat.baked@1": vmesh.check_shadow_uv, "mat.billboard@1": vmesh.check_billboard}
    required = {}
    for mesh in doc.get("meshes", []):
        key = mesh["material"]["key"]
        if key in checks and key in cat:
            for name in _mesh_files(mesh):
                required.setdefault(name, {})[key] = checks[key]
    return required


def _check_files(index, fetch, route, cat, mode, resident_cap, counts_only=False, unpack=vmesh2.unpack):
    doc = index.document
    finest = [b["lods"][0]["files"] for b in doc.get("splatBlocks", [])] if counts_only else []
    multipart = {name for parts in finest if len(parts) > 1 for name in parts}
    single = {parts[0] for parts in finest if len(parts) == 1}
    cores = {}
    files = {}
    # Check every referenced LOD before a streaming validation drops the UV buffers.
    required = _mesh_requirements(doc, cat)
    for name in sorted(index.listed):
        stored = fetch(name)
        if stored is None:
            raise Refused("hash_blob", f"{name} is not there")
        entry = index.listed[name]
        decoded = read_file(entry, stored, unpack=unpack)
        for validate in required.get(name, {}).values():
            validate(decoded, name)
        # A complete finest level needs only its quantiles. Preserve coordinates
        # if the same file participates in a level spanning multiple files.
        if name in single:
            cores[name] = core_box([decoded])
        files[name] = _summary(entry, decoded, name in multipart) if counts_only else decoded
        del decoded, stored
    lap = route.length_mm
    if doc["routeLengthMm"] != lap:
        raise Refused("index_route_length", f"routeLengthMm {doc['routeLengthMm']}, the route part's {lap}")
    if not route.closed:
        spans = list(doc.get("shownMm", [])) + [[h["fromMm"], h["toMm"]] for h in doc.get("hiddenRoadMm", [])]
        for kind in ("splatBlocks", "meshes"):
            for item in doc.get(kind, []):
                spans += item.get("needMm", [])
        if any(s[0] > s[1] for s in spans):
            raise Refused("stretch_order", "a stretch across the start of an open route")
    for m in doc.get("meshes", []):
        entry = cat.get(m["material"]["key"])
        if entry is None:
            continue
        for slot, name in m["material"]["textures"].items():
            spec = entry["textures"].get(slot)
            t = files[name]
            if spec is None:
                continue
            if t.srgb != (spec["colour"] == "srgb"):
                raise Refused("texture_colour", f"mesh {m['id']}: slot {slot} takes {spec['colour']}")
            if max(t.width, t.height) > spec["maxSize"]:
                raise Refused("texture_too_large", f"mesh {m['id']}: slot {slot} takes at most {spec['maxSize']}")
    if "sky" in doc and not files[doc["sky"]["file"]].srgb:
        raise Refused("texture_colour", "the sky is SRGB")
    if mode == "checker":
        for b in doc.get("splatBlocks", []):
            for lod in b["lods"]:
                if lod["splats"] != sum(files[n].count for n in lod["files"]):
                    raise Refused("index_budget_mismatch", f"block {b['id']}: splats")
            parts = b["lods"][0]["files"]
            box = cores[parts[0]] if counts_only and len(parts) == 1 else core_box([files[n] for n in parts])
            if b["core"] != box:
                raise Refused("index_budget_mismatch", f"block {b['id']}: core")
    numbers = budget(doc, files, route)
    if mode == "checker" and "budget" in doc and doc["budget"] != numbers:
        raise Refused("index_budget_mismatch", "budget")
    cap = load_limits()["residentSplatsMax"] if resident_cap is None else resident_cap
    if numbers["residentSplatsMax"] > cap:
        raise Refused("scenery_too_heavy", f"{numbers['residentSplatsMax']} splats resident at one place")
    return index, files



# --- a version's scenery layer (FV/VISUAL.md 1.5, 5.1 and 8a; the corpus's python and intake columns, S3.4.4) ---

def _blob(files, name):
    hexd = hashing.parse_blob_id(name)
    return None if hexd is None else files.get(f"blobs/sha256/{hexd[:2]}/{hexd}")


def _route_of(files, writer):
    from velojimaps import reader, vrp
    read = reader.read_pack_files(files, None, capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY},
                                  writer=writer)
    if read.outcome.result != "load":
        raise Refused(read.outcome.code or read.outcome.result, "the route part")
    p = read.profile
    return Route(p.length_mm, p.east, p.north, p.dist_mm, p.closed_loop)


def _index_bytes(files, entry, mode, platform):
    """The raw index of the layer's blob entry, after section 1.5's steps 1 to 3 (the entry, the download, the
    codec); the first failing step decides."""
    if entry.get("format") != FORMAT or entry.get("codec") not in CODECS:
        raise Refused("blob_format", f"the index blob is {entry.get('format')} {entry.get('codec')}")
    platforms = entry.get("platforms")
    if (platforms != ["android", "win64"]) if mode == "checker" else (platform not in (platforms or ())):
        raise Refused("file_platforms", f"the index blob's platforms {platforms}")
    size, raw_size = entry.get("size"), entry.get("rawSize")
    if not (_is_int(size) and _is_int(raw_size)) or size < 1 or raw_size < 1:
        raise Refused("index_files", "the index blob's sizes")
    if size > gzipstrict.STORED_MAX:
        raise Refused("stored_too_large", f"the index blob: {size} bytes stored")
    if raw_size > INDEX_MAX:
        raise Refused("index_too_large", f"the index blob: rawSize {raw_size}")
    stored = _blob(files, entry["sha256"])
    if stored is None:
        raise Refused("hash_blob", "the index blob is not there")
    if len(stored) != size:
        raise Refused("size_blob", f"the index blob: {len(stored)} bytes, not {size}")
    if hashing.blob_id(stored) != entry["sha256"]:
        raise Refused("hash_blob", "the index blob's bytes are not its name")
    return gzipstrict.decode(stored, entry["codec"], raw_size)


def read_scenery(files, mode="checker", catalogue=None, platform="android", resident_cap=None, *, counts_only=False,
                 unpack=vmesh2.unpack):
    """The scenery layer of a version held as {relative path: bytes} (manifest.json and blobs/sha256/<2>/<64>).

    mode "checker" (the checker's and the store's): the manifest's scenery layer names a listed blob (else
    index_not_listed); its entry, bytes and codec (section 1.5, the index's own raw cap: index_too_large); then
    check_version on the index and every file it lists, with the route part's length and points. Raises Refused with
    the first code; returns (Index, the files read by name), or None for a version without a scenery layer.

    mode "reader" (an app that reads visual parts on `platform`, section 8a): never raises for the scenery; returns
    the sorted items it leaves out: `layer:0` when the layer names no listed blob; `blob:<12 hex>` and `layer:0` when
    the index blob cannot be used (an unknown format, another platform, its sizes, bytes or codec, a refused index,
    a route length that is not the route part's); else the index's own skipped items (`index:`, `file:`,
    `material:`) and `file:<12 hex>` for every listed file its reader refuses (a look never blocks a ride)."""
    import json
    cat = load_catalogue() if catalogue is None else catalogue
    manifest = json.loads(files["manifest.json"])
    layers = manifest.get("layers") or []
    if not layers:
        return None if mode == "checker" else []
    name = layers[0].get("index")
    entries = {b.get("sha256"): b for b in manifest.get("blobs", []) if isinstance(b, dict)}
    entry = entries.get(name)
    if entry is None or entry.get("profile") != "client":
        if mode == "checker":
            raise Refused("index_not_listed", "the scenery layer names no listed client blob")
        return ["layer:0"]
    whole = ["blob:" + name[7:19], "layer:0"]
    if mode == "checker":
        raw = _index_bytes(files, entry, mode, platform)
        index = read_index(raw, cat, "checker")
        return _check_files(index, lambda name: _blob(files, name), _route_of(files, True), cat,
                            "checker", resident_cap, counts_only, unpack)
    try:
        raw = _index_bytes(files, entry, mode, platform)
        index = read_index(raw, cat, "reader")
        route = _route_of(files, False)
    except Refused:
        return whole
    if index.document["routeLengthMm"] != route.length_mm:
        return whole
    skipped = list(index.skipped)
    required = _mesh_requirements(index.document, cat)
    for listed, e in sorted(index.listed.items()):
        data = _blob(files, listed)
        try:
            if data is None:
                raise Refused("hash_blob", "not there")
            decoded = read_file(e, data, unpack=unpack)
            for validate in required.get(listed, {}).values():
                validate(decoded, listed)
            del decoded
        except Refused:
            skipped.append("file:" + listed[7:19])
    return sorted(set(skipped))


def app_outcome(files, pin=None, platform="android"):
    """The outcome {result, code?, skipped?} of an app that reads visual parts: the pack reader's (which leaves every
    layer and every client blob it does not read out), with the scenery layer read by read_scenery's reader mode in
    place of its layer:0 and the index's blob: items."""
    import json
    from velojimaps import reader, vrp
    base = reader.read_pack_files(files, pin, capabilities=vrp.CLIENT_CAPABILITIES)
    if base.outcome.result != "load":
        return base.outcome.to_json()
    manifest = json.loads(files["manifest.json"])
    layers = manifest.get("layers") or []
    skipped = set(base.outcome.skipped)
    if layers:
        name = layers[0].get("index")
        skipped.discard("layer:0")
        if isinstance(name, str):
            skipped.discard("blob:" + name[7:19])
        skipped.update(read_scenery(files, "reader", platform=platform))
    out = {"result": "load"}
    if skipped:
        out["skipped"] = sorted(skipped)
    return out
