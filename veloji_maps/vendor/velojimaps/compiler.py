"""The compiler: a map source folder to a pack folder (manifest.json and its blobs).

Determinism: the same source bytes give the same pack bytes on every platform. Numbers from the source are exact
decimal text converted to integers (numtext); distances use the frozen float model in distance.py (IEEE binary64 on
every platform, no maths library call but the correctly rounded sqrt); the origin projection uses decimal arithmetic
(utm.py); JSON is written by canonjson with keys sorted by bytes; every list is sorted explicitly; nothing depends on
the locale, the clock, the file system's order or the dict order of the source.
"""

import bisect
from pathlib import Path

from velojimaps import COMPILER_NAME, __version__, distance, hashing, pin, reader, source, textrules, utm, vrp
from velojimaps.canonjson import dumps
from velojimaps.limits import (CREATOR_LENGTH_MAX_MM, CREATOR_POINTS_MAX, DESCRIPTION_MAX_CHARS, GATE_CLEARANCE_MM,
                               LENGTH_MAX_MM, NAME_MAX_CHARS, OPEN_ROUTE_START_MIN_MM, POINT_SPACING_MIN_MM,
                               SEGMENTS_MAX)
from velojimaps.safefs import OutputDir
from velojimaps.source import Issue, Refused

# The credit text the compiler writes for each catalogue key (never author text, DOORS.md D13).
# OPEN: the specification names the keys but gives only the OpenStreetMap wording; the other two texts are drafts.
ATTRIBUTION_TEXT = {
    "copernicus.glo30@1": "Copernicus DEM GLO-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH "
                          "2014-2018, provided under COPERNICUS by the European Union and ESA",
    "osm.odbl@1": "© OpenStreetMap contributors",
    "usda.naip@1": "U.S. Department of Agriculture, National Agriculture Imagery Program (NAIP)",
    "usgs.3dep@1": "U.S. Geological Survey 3D Elevation Program",
}

# The start grid of BRouteStartComponent (class defaults, BRouteStartComponent.h:21-31): rows from 2 m behind the gate,
# 3 m apart, 1.5 m between places, 16 places, at most 100 m deep.
GRID_FIRST_ROW_MM = 2000
GRID_ROW_SPACING_MM = 3000
GRID_PLACE_SPACING_MM = 1500
GRID_PLACES = 16
GRID_MAX_DEPTH_MM = 100_000


class InternalError(Exception):
    """A compiler bug (it wrote something its own reader refuses): reported as internal_error, never raised out."""


class CompileResult:
    def __init__(self):
        self.files = {}            # pack-relative path -> bytes
        self.issues = []           # errors (the first one decides the fixture outcome)
        self.failed = False        # True when the compiler itself failed (internal_error), not the source
        self.warnings = []
        self.pin = None
        self.pin_compact = None
        self.segment_hashes = {}
        self.capabilities = []
        self.length_mm = None
        self.point_count = None

    @property
    def ok(self):
        return not self.issues

    def report(self):
        """The build report: codes, pointers and numbers only; never text from the source (M16)."""
        out = {"result": "compiled" if self.ok else "failed" if self.failed else "refused",
               "issues": [i.to_json() for i in self.issues[:source.MAX_REPORTED_ISSUES]],
               "warnings": [w.to_json() for w in self.warnings]}
        if self.ok:
            out.update({"pin": self.pin.to_json(), "pinCompact": self.pin_compact,
                        "capabilitiesRequired": list(self.capabilities),
                        "segmentGeometryHashes": dict(sorted(self.segment_hashes.items())),
                        "lengthMm": self.length_mm, "pointCount": self.point_count,
                        "files": sorted(self.files)})
        if len(self.issues) > source.MAX_REPORTED_ISSUES:
            out["issuesOmitted"] = len(self.issues) - source.MAX_REPORTED_ISSUES
        return out


def creator_length_ok(length_mm):
    return length_mm <= CREATOR_LENGTH_MAX_MM


def compile_source(src_dir, **options):
    """Compile a source folder (see compile_snapshot for the options)."""
    return compile_snapshot(source.FolderSnapshot(Path(src_dir)), **options)


def compile_files(files, **options):
    """Compile a source held in memory as {name: bytes}."""
    return compile_snapshot(source.MemorySnapshot(files), **options)


def build_options(settings):
    """compile_snapshot's keyword arguments from build settings parsed by source.parse_build (a file the caller
    names, such as a fixture's build.json; never a file of the snapshot being compiled)."""
    names = (("staff", "staff"), ("allowOpenRoute", "allow_open_route"), ("mapId", "map_id"),
             ("revision", "revision"), ("sourceSnapshot", "source_snapshot"))
    out = {name: settings[key] for key, name in names if key in settings}
    if "compiler" in settings:
        out["compiler_name"] = settings["compiler"]["name"]
        out["compiler_version"] = settings["compiler"]["version"]
    return out


def compile_snapshot(snapshot, map_id=None, revision=None, staff=False, allow_open_route=False, compiler_version=None,
                     compiler_name=None, source_snapshot=None, previous_types=None, min_route_length_mm=None):
    """Compile a source snapshot. Every build setting comes from the caller, never from the snapshot: a creator
    build with open routes refused unless told otherwise; compiler_name and compiler_version default to this
    package's; source_snapshot (sha256:<hex> of map-service's snapshot record) is written only when given;
    min_route_length_mm (O47's creator rule, design_trackA 6.4) refuses a creator build of a shorter route with
    route_too_short and is ignored in a staff build; without it no route is too short.
    map_id and revision are required (ValueError otherwise: they are the caller's input, not the source's)."""
    result = CompileResult()
    compiler_name = compiler_name or COMPILER_NAME
    compiler_version = compiler_version or __version__
    if not pin.is_writer_map_id(map_id) or not pin.is_revision(revision):
        raise ValueError("a map id (lowercase ULID) and a revision (1 to 2^31-1) are required")
    if source_snapshot is not None and hashing.parse_blob_id(source_snapshot) is None:
        raise ValueError("the source snapshot must be sha256:<64 hex>")
    for value in (compiler_name, compiler_version):
        if not isinstance(value, str) or not source.TOOL_NAME.fullmatch(value):
            raise ValueError("the compiler name and version must be tool names")
    if min_route_length_mm is not None and (not isinstance(min_route_length_mm, int)
                                            or isinstance(min_route_length_mm, bool) or min_route_length_mm < 0):
        raise ValueError("the minimum route length must be whole millimetres, 0 or more")
    try:
        src = source.load(snapshot, bool(staff))
        _build(src, result, map_id, revision, bool(staff), bool(allow_open_route), compiler_name, compiler_version,
               source_snapshot, previous_types or {}, None if staff else min_route_length_mm)
    except Refused as refused:
        result.issues = list(refused.issues)
        result.files = {}
    except Exception as error:  # noqa: BLE001 - a bug must reach the caller as a code, not a traceback (M16)
        result.issues = [Issue("internal_error", "", "", type(error).__name__)]
        result.failed = True
        result.files = {}
    return result


def with_scenery(route_files, entry, stored):
    """Attach one optional client index to a compiled route. Its own files live beside the pack's blobs."""
    from velojimaps import manifest
    tree = manifest.read_manifest_json(route_files["manifest.json"])
    name = hashing.blob_id(stored)
    if tree.get("layers") or entry.get("sha256") != name or entry.get("size") != len(stored):
        raise ValueError("expected a route-only build and the exact stored index")
    if entry.get("format") != "vscn@1" or entry.get("platforms") != ["android", "win64"]:
        raise ValueError("unexpected scenery index format or platforms")
    tree["layers"] = [{"id": "scenery", "index": name}]
    tree["blobs"].append(dict(entry, priority="near", profile="client"))
    tree["blobs"].sort(key=lambda item: item["sha256"])
    files = dict(route_files)
    files[hashing.blob_path(name[7:])] = stored
    files["manifest.json"] = manifest.write_manifest(tree)
    loaded = reader.read_pack_files(files, None, writer=True,
                                    capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY})
    skipped = set(loaded.outcome.skipped or ()) - {"fallback:frame"}
    if loaded.outcome.result != "load" or skipped != {"layer:0", "blob:" + name[7:19]}:
        raise InternalError(f"scenery manifest failed read-back: {loaded.outcome!r}")
    return files


def write_pack(result, out_dir):
    """Write a compiled pack into an empty (or new) folder; every path is checked to stay inside it."""
    if not result.ok:
        raise ValueError("nothing to write: the build was refused")
    out = OutputDir(out_dir, require_empty=True)
    for relpath in sorted(result.files):
        out.write(relpath, result.files[relpath])
    return out.root


# --- Phase H and the build ----------------------------------------------------------------------------------------

def _build(src, result, map_id, revision, staff, allow_open_route, compiler_name, compiler_version,
           source_snapshot, previous_types, min_length):
    route = src.route
    closed = route["closed"]
    points = src.points
    points_file = src.points_file
    n = len(points)
    errors = []

    def fail(code, at, file="map.json", detail="", **params):
        errors.append(Issue(code, at, file, detail, params=params))

    def stop():
        if errors:
            raise Refused(errors)

    # Open routes: only the fixture generator writes them before an app claims vrp.openroute@1 (D11, OPEN.md Q3).
    if not closed and not allow_open_route:
        fail("route_open_not_supported", "/routes/0/closedLoop")
    stop()

    # Points: a loop never repeats its first point; consecutive points at least 10 mm apart in 3D.
    if closed and points[-1] == points[0]:
        fail("points_loop_repeat", f"/rows/{n - 1}", points_file)
    stop()
    if n < (3 if closed else 2):
        fail("schema", "/rows", points_file, "too few points")
    pairs = [(i, i + 1) for i in range(n - 1)] + ([(n - 1, 0)] if closed else [])
    for i, j in pairs:
        de, dn, du = (points[j][k] - points[i][k] for k in range(3))
        if de * de + dn * dn + du * du < POINT_SPACING_MIN_MM * POINT_SPACING_MIN_MM:
            fail("points_too_close", f"/rows/{j if j else i}", points_file)
            break
    if not staff and n > CREATOR_POINTS_MAX:
        fail("route_too_many_points", "/rows", points_file)
    stop()

    dist, length = distance.dist_mm(points, closed)
    if length > LENGTH_MAX_MM or (not staff and not creator_length_ok(length)):
        fail("route_too_long", "/routes/0/points/file")
    # O47, only with the argument (min_length is None in a staff build). {m}: the length in whole metres rounded
    # down, so a 399.6 m route never reads "only 400 m long" (review V4S-18).
    if min_length is not None and length < min_length:
        fail("route_too_short", "/routes/0/points/file", m=length // 1000)
    stop()

    # Objects: exactly one start, at most 64 segments, unique ids that keep their type, positions on the route.
    starts = [o for o in src.objects if o["type"] == "core.start"]
    segments = [o for o in src.objects if o["type"] == "core.segment"]
    if len(starts) != 1:
        fail("schema", "/objects", detail="exactly one core.start")
    if len(segments) > SEGMENTS_MAX:
        fail("schema", "/objects", detail="at most 64 segments")
    seen = set()
    for obj in src.objects:
        if obj["id"] in seen:
            fail("schema", f"/objects/{obj['index']}/id", detail="duplicate id")
        seen.add(obj["id"])
        previous = previous_types.get(obj["id"])
        if previous is not None and previous != obj["type"]:
            fail("object_type_changed", f"/objects/{obj['index']}/type")
    stop()
    start = starts[0]
    at_mm = start["at"]
    sat = f"/objects/{start['index']}/props/atDistM"
    if closed:
        if not 0 <= at_mm < length:
            fail("schema", sat, detail="start outside the route")
    elif at_mm > length:
        fail("schema", sat, detail="start outside the route")
    elif at_mm < OPEN_ROUTE_START_MIN_MM:
        fail("start_grid_room", sat)
    for seg in segments:
        a, b = seg["from"], seg["to"]
        pat = f"/objects/{seg['index']}/props"
        if closed:
            if not (0 <= a < length and 0 <= b < length and a != b):
                fail("schema", pat, detail="segment outside the route")
        elif not 0 <= a < b <= length:
            fail("schema", pat, detail="segment outside the route")
    stop()

    # Widths: the points file's own, then the stretches in order; points without one get the ride half width.
    half = route["half_width_mm"]
    for lo, hi, _, _, stretch_at in route["stretches"]:
        if not closed and hi < lo:
            fail("schema", stretch_at, detail="a stretch wraps only on a loop")
    stop()
    widths = ride_widths(src, dist)

    # Gates: at least 5 m from each other and from the start grid's rows (validation policy, ROUTE_PROFILE.md 7).
    steering = dict(vrp.DEFAULT_STEERING)
    steering.update({k: v for k, v in (route["steering"] or {}).items()})
    rows = _grid_rows(at_mm, length, closed, dist, widths, half, steering["gapMm"])
    gates = []
    for seg in segments:
        gates.append((seg["from"], f"/objects/{seg['index']}/props/fromDistM"))
        gates.append((seg["to"], f"/objects/{seg['index']}/props/toDistM"))
    for k, (gate, gat) in enumerate(gates):
        near = any(_apart(gate, row, length, closed) < GATE_CLEARANCE_MM for row in rows)
        near = near or any(_apart(gate, other, length, closed) < GATE_CLEARANCE_MM for other, _ in gates[:k])
        if near:
            fail("gate_spacing", gat)
    stop()

    # Names (M12): NFC, 64 characters, no control or format characters; reserved words for creators.
    def check_names(names, at, max_chars):
        clean = {}
        position = {locale: index for index, locale in enumerate(names)}    # every entry is valid by now
        for locale in sorted(names):
            text = textrules.nfc(names[locale])
            nat = source.pointer(at, locale, position[locale], locale=True)
            if textrules.name_problem(text, max_chars):
                fail("name_rules", nat)
            elif not staff and textrules.is_reserved(text):
                fail("name_reserved", nat)
            clean[locale] = text
        return clean

    map_name = check_names(src.name, "/name", NAME_MAX_CHARS)
    description = check_names(src.description, "/description", DESCRIPTION_MAX_CHARS) if src.description else None
    segment_names = {seg["id"]: check_names(seg["name"], f"/objects/{seg['index']}/props/name", NAME_MAX_CHARS)
                     for seg in segments}
    stop()

    # The frame: the origin projected into its zone, in whole millimetres.
    f = src.frame
    try:
        easting, northing = utm.project(f["lat_nanodeg"], f["lon_nanodeg"], f["epsg"])
    except utm.ProjectionError:
        fail("schema", "/frame/origin", detail="the origin cannot be projected in this zone")
        stop()
    if not (100_000_000 <= easting <= 900_000_000 and 0 <= northing <= 10_000_000_000):
        fail("schema", "/frame/origin", detail="the origin projects outside the zone's coordinate range")
    stop()
    if not utm.in_zone(f["lon_nanodeg"], f["epsg"]):
        result.warnings.append(Issue("origin_outside_zone", "/frame/origin", severity="warning"))
    frame = vrp.Frame(f["epsg"], easting, northing, f["lat_nanodeg"], f["lon_nanodeg"], f["scale_ppb"],
                      f["height_mm"], f["datum"])

    # The profile.
    objects = [vrp.Obj(start["id"], "core.start", 1, (at_mm,))]
    objects += [vrp.Obj(seg["id"], "core.segment", 1, (seg["from"], seg["to"])) for seg in segments]
    profile = vrp.Profile(
        route_id=route["route_id"], closed_loop=closed,
        east=[p[0] for p in points], north=[p[1] for p in points], up=[p[2] for p in points],
        dist_mm=dist, length_mm=length,
        widths=None if widths is None else ([w[0] for w in widths], [w[1] for w in widths]),
        ride_half_width_mm=half, pavement_mm=route["pavement_mm"], steering=steering, objects=objects,
        frame=frame, name=(src.default_locale, map_name[src.default_locale].encode("utf-8")))
    blob = vrp.encode(profile)
    # The compiler reads its own output as a reader does (ROUTE_PROFILE.md 7). Under ue-catmullrom-gl5@1 the chord
    # rule of 4.4 cannot fail (3.6 proves the bound), so no source reaches this: a refusal is a compiler bug, and the
    # build fails with internal_error.
    read_back = vrp.read(blob, capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY})
    if read_back.outcome.result != "load":       # the compiler never writes what a reader refuses
        raise InternalError(f"compiler wrote a profile its reader refuses: {read_back.outcome!r}")
    blob_hex = hashing.sha256_hex(blob)

    capabilities = {"vrp@1", "core.start@1"}
    if segments:
        capabilities.add("core.segment@1")
    if not closed:
        capabilities.add(vrp.OPEN_ROUTE_CAPABILITY)
    capabilities = sorted(capabilities, key=str.encode)

    master, inset, depth = route["look"]
    manifest = {
        "attribution": [{"appliesTo": applies, "key": key, "text": ATTRIBUTION_TEXT[key]}
                        for key, applies in sorted(src.attribution, key=lambda e: (e[0].encode(), e[1].encode()))],
        "blobs": [{"codec": "none", "format": vrp.FORMAT, "platforms": ["any"], "priority": "join",
                   "profile": "server", "rawSize": len(blob), "sha256": "sha256:" + blob_hex, "size": len(blob)}],
        "capabilitiesRequired": capabilities,
        "defaultLocale": src.default_locale,
        "environment": {"preset": src.environment},
        "format": "veloji.pack",
        "frame": {"epsg": frame.epsg, "heightDatum": frame.datum, "horizontalScalePpb": frame.scale_ppb,
                  "kind": "utm", "originEastingMm": frame.easting_mm, "originHeightMm": frame.height_mm,
                  "originLatNanoDeg": frame.lat_nanodeg, "originLonNanoDeg": frame.lon_nanodeg,
                  "originNorthingMm": frame.northing_mm},
        "layers": [],
        "mapId": map_id,
        "minReader": 1,
        "name": map_name,
        "objects": sorted(
            [{"id": start["id"], "routeId": route["route_id"], "type": "core.start", "typeVersion": 1}] +
            [{"id": seg["id"], "name": segment_names[seg["id"]], "routeId": route["route_id"],
              "type": "core.segment", "typeVersion": 1} for seg in segments],
            key=lambda o: o["id"].encode()),
        "packFormat": "1.0",
        "provenance": {"compiler": {"name": compiler_name, "version": compiler_version}},
        "revision": revision,
        "routes": [{"profile": "sha256:" + blob_hex,
                    "road": {"look": {"depthMm": depth, "master": master, "sideInsetMm": inset}},
                    "routeId": route["route_id"]}],
        "sourceFormat": src.source_format,
    }
    if description:
        manifest["description"] = description
    if source_snapshot:
        manifest["provenance"]["source"] = source_snapshot
    if src.derived_from:
        manifest["provenance"]["derivedFrom"] = src.derived_from
    if src.render is not None:
        manifest["render"] = {"foveation": {"dynamic": src.render["dynamic"], "level": src.render["level"]}} \
            if src.render else {}
    manifest_bytes = dumps(manifest)

    result.files = {"manifest.json": manifest_bytes, hashing.blob_path(blob_hex): blob}
    result.pin = pin.Pin(map_id, revision, route["route_id"], hashing.manifest_sha256(manifest_bytes),
                         read_back.gameplay_hash)
    # The compiler never writes what the writer-mode reader refuses (an InternalError here is a compiler bug).
    check = reader.read_pack_files(result.files, result.pin, writer=True,
                                   capabilities=vrp.CLIENT_CAPABILITIES | set(capabilities))
    if check.outcome.result != "load" or set(check.outcome.skipped) - {"fallback:frame"}:
        raise InternalError(f"compiler wrote a pack its own reader does not load cleanly: {check.outcome!r}")
    result.pin_compact = pin.format_compact(result.pin)
    result.segment_hashes = dict(read_back.segment_hashes)
    result.capabilities = capabilities
    result.length_mm = length
    result.point_count = n


def apply_stretches(dist, stretches, widths):
    """Set widths[i] = [left, right] for every point whose distance lies in a stretch [from, to) (wrapping past the
    start of a loop when to < from), stretches in order, a later one winning.

    Linear in points plus stretches: dist increases strictly, so a stretch is one or two index ranges (bisect), and
    the stretches are applied last to first, each writing only points no later stretch wrote; a "next unwritten"
    table with path halving skips the rest."""
    n = len(dist)
    following = list(range(n + 1))                 # following[i]: the first unwritten index >= i (n: none)

    def first_unwritten(i):
        while following[i] != i:
            following[i] = following[following[i]]
            i = following[i]
        return i

    def paint(start, stop, value):
        i = first_unwritten(start)
        while i < stop:
            widths[i] = list(value)
            following[i] = i + 1
            i = first_unwritten(i + 1)

    for lo, hi, left, right in reversed(stretches):
        if lo <= hi:
            paint(bisect.bisect_left(dist, lo), bisect.bisect_left(dist, hi), (left, right))
        else:
            paint(bisect.bisect_left(dist, lo), n, (left, right))
            paint(0, bisect.bisect_left(dist, hi), (left, right))


def ride_widths(src, dist):
    """[left, right] mm of every point of a loaded source, its stretches applied, or None where the whole route has
    its ride half width."""
    if src.point_widths is None and not src.route["stretches"]:
        return None
    half = src.route["half_width_mm"]
    widths = [list(w) for w in src.point_widths] if src.point_widths is not None else [[half, half] for _ in src.points]
    apply_stretches(dist, [s[:4] for s in src.route["stretches"]], widths)
    return widths


def _apart(a, b, length, closed):
    d = abs(a - b)
    return min(d, length - d) if closed else d


def _grid_rows(at_mm, length, closed, dist, widths, half, gap_mm):
    """Approximate distances of the start grid's rows: 16 places, rows 3 m apart from 2 m behind the gate, as many
    places across as the ride zone allows (BRouteStartComponent::AddPlayerSpawnRow). Rows that shift back on bends
    are not modelled; the game also skips rows near gates, this check refuses them instead (policy, D16 b)."""
    if widths is None:
        left = right = half
    else:
        behind = [i for i, d in enumerate(dist) if _apart(d, at_mm, length, closed) <= GRID_MAX_DEPTH_MM]
        left = min((widths[i][0] for i in behind), default=half)
        right = min((widths[i][1] for i in behind), default=half)

    def reach(width):
        return max(width - gap_mm, width / 2)

    across = max(1, int((reach(left) + reach(right)) // GRID_PLACE_SPACING_MM))
    rows = -(-GRID_PLACES // across)
    out = []
    for k in range(rows):
        depth = GRID_FIRST_ROW_MM + GRID_ROW_SPACING_MM * k
        if depth > GRID_MAX_DEPTH_MM:
            break
        position = at_mm - depth
        if closed:
            position %= length
        elif position < 0:
            break
        out.append(position)
    return out
