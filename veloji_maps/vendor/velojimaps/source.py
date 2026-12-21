"""Reading and validating a map source (map.source.schema.json, route.points.schema.json, DOORS.md D16).

A source folder holds map.json and the points file it names; nothing else in it is read (a build.json there is
ignored: build settings come only from the caller, see parse_build). Validation runs in phases and
stops after the first phase that found an error, so a source from a newer tool is reported as newer before its new
fields are reported as unknown:

  A  map.json bytes and JSON              source_json_syntax, source_json_duplicate_key
  B  sourceFormat                         schema, source_format_newer
  C  fields the compiler computes         field_not_authorable
  D  unknown fields (except in extras)    unknown_field
  E  types, ranges, patterns, decimals    schema, decimals_exceeded, distance_model_unknown, object_type_unknown
  F  staff-only fields                    staff_only_field
  G  the points file                      path_invalid, file_missing, source_json_*, unknown_field, schema,
                                          points_columns, points_row_length, decimals_exceeded
  H  meaning (in compiler.py)             route_open_not_supported, points_*, route_*, start_grid_room,
                                          gate_spacing, object_type_changed, name_rules, name_reserved, schema

Issues never quote text from the source (M16): they carry a JSON Pointer in which a member name is written only when
it is one of the names the source schemas define (or a locale key of language, script and region only); any other
key is written "*<member index>", its position in its object. The points file is called "points" in issues, never by
the name the source gives it.
"""

import re

from velojimaps import canonjson, numtext, safefs
from velojimaps.canonjson import Num
from velojimaps.limits import (LOCALE_MAX_CHARS, SOURCE_FILE_MAX_BYTES, SOURCE_MAP_MAX_BYTES, SOURCE_MAX_DEPTH,
                               SOURCE_MAX_DIR_DEPTH, SOURCE_MAX_FILES)

SOURCE_FORMAT = (1, 0)                       # the newest sourceFormat this compiler reads
SOURCE_FORMAT_GRAMMAR = re.compile(r"([1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
LOCALE = re.compile(r"[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?(-([a-z0-9]{5,8}|[0-9][a-z0-9]{3}))*")
OBJECT_ID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
ROUTE_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
DATUM = re.compile(r"[A-Za-z0-9._-]{1,32}")
SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
TOOL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
WRITER_MAP_ID = re.compile(r"[0-7][0-9a-hjkmnp-tv-z]{25}")
SOURCE_FILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}(\.[a-z0-9]{1,8})?(/[a-z0-9][a-z0-9_-]{0,62}(\.[a-z0-9]{1,8})?){0,3}")
DEVICE_STEM = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])")
SHORT_LOCALE = re.compile(r"[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?")
POINTS_FILE = "points"                        # the points file's name in issues (its real name is author text)
MAX_REPORTED_ISSUES = 100

NOT_AUTHORABLE = ("mapId", "revision", "packFormat", "minReader", "capabilitiesRequired", "blobs", "layers")
KNOWN_OBJECTS = {("core.start", 1), ("core.segment", 1)}
DISTANCE_MODELS = ("ue-catmullrom-gl5@1",)
ENV_PRESETS = ("env.day@1",)
LOOK_MASTERS = ("road.slab@1",)
FOVEATION_LEVELS = ("appDefault", "off", "low", "medium", "high", "highTop")
ATTRIBUTION_KEYS = ("osm.odbl@1", "copernicus.glo30@1", "usda.naip@1", "usgs.3dep@1")
APPLIES_TO = ("route", "elevation", "scenery")
POINT_COLUMNS = (["eastM", "northM", "upM"], ["eastM", "northM", "upM", "rideLeftM", "rideRightM"])
# Steering: source name, profile name, decimals of the unit change, schema maximum in source units x 1000
STEERING_FIELDS = (("gapM", "gapMm", 10_000), ("lookAheadTimeS", "lookAheadTimeMs", 60_000),
                   ("lookAheadMinM", "lookAheadMinMm", 1_000_000),
                   ("returnRateDegPerM", "returnRateMilliDegPerM", 1_000_000),
                   ("returnMaxAngleDeg", "returnMaxAngleMilliDeg", 90_000),
                   ("referenceBehindM", "referenceBehindMm", 1_000_000),
                   ("referenceAheadM", "referenceAheadMm", 1_000_000),
                   ("referenceAheadTimeS", "referenceAheadTimeMs", 60_000))

EXTRAS = "extras"
LOCALIZED = "localized"
DISPATCH = "dispatch"
_STRETCH = {"fromDistM": None, "toDistM": None, "leftM": None, "rightM": None}
ROUTE_SHAPE = {
    "routeId": None, "points": {"file": None}, "closedLoop": None, "distanceModel": None,
    "road": {"rideHalfWidthM": None, "pavementM": None, "rideWidths": [_STRETCH],
             "look": {"master": None, "sideInsetM": None, "depthM": None}},
    "steering": {name: None for name, _, _ in STEERING_FIELDS}, "extras": EXTRAS,
}
OBJECT_SHAPE = {"id": None, "type": None, "typeVersion": None, "routeId": None, "props": DISPATCH, "extras": EXTRAS}
PROPS_SHAPES = {("core.start", 1): {"atDistM": None},
                ("core.segment", 1): {"name": LOCALIZED, "fromDistM": None, "toDistM": None}}
_TOOL = {"name": None, "version": None}
MAP_SHAPE = {
    "sourceFormat": None, "defaultLocale": None, "name": LOCALIZED, "description": LOCALIZED,
    "frame": {"kind": None, "epsg": None, "origin": {"latDeg": None, "lonDeg": None, "heightM": None},
              "heightDatum": None, "horizontalScale": None},
    "routes": [ROUTE_SHAPE], "objects": [OBJECT_SHAPE], "environment": {"preset": None},
    "render": {"foveation": {"level": None, "dynamic": None}},
    "attribution": [{"key": None, "appliesTo": None}],
    "provenance": {"generator": _TOOL,
                   "shapedFrom": {"kind": None, "sha256": None, "shaper": _TOOL, "spacingM": None,
                                  "elevationSmoothingM": None, "trimmedM": None},
                   "derivedFrom": {"mapId": None, "revision": None}},
    "extras": EXTRAS,
}
POINTS_SHAPE = {"format": None, "version": None, "columns": None, "rows": None, "extras": EXTRAS}
BUILD_KEYS = ("staff", "allowOpenRoute", "mapId", "revision", "sourceSnapshot", "compiler")


def _member_names(shape, out):
    if isinstance(shape, dict):
        for key, sub in shape.items():
            out.add(key)
            _member_names(sub, out)
    elif isinstance(shape, list):
        for sub in shape:
            _member_names(sub, out)
    return out


# Every member name the source schemas define: the only keys an issue's pointer may spell out.
KNOWN_NAMES = frozenset(_member_names([MAP_SHAPE, POINTS_SHAPE, list(PROPS_SHAPES.values())], set(NOT_AUTHORABLE)))


class Issue:
    """A compiler issue: a code, a JSON Pointer, the file, a fixed English detail, and the numbers of its message
    (params, integers only). params is written only when there are some, so every fixture's issues keep their bytes."""

    __slots__ = ("code", "at", "file", "detail", "severity", "params")

    def __init__(self, code, at, file="map.json", detail="", severity="error", params=None):
        self.code = code
        self.at = at
        self.file = file
        self.detail = detail
        self.severity = severity
        self.params = dict(params or {})

    def to_json(self):
        out = {"code": self.code, "at": self.at, "file": self.file, "severity": self.severity}
        if self.detail:
            out["detail"] = self.detail
        if self.params:
            out["params"] = dict(self.params)
        return out

    def __repr__(self):
        return f"Issue({self.code!r}, {self.at!r}, {self.file!r}, {self.detail!r})"


class Refused(Exception):
    def __init__(self, issues):
        super().__init__(", ".join(f"{i.code} at {i.at}" for i in issues))
        self.issues = issues


def pointer(parent, key, index=None, locale=False):
    """A JSON Pointer one level below `parent` (M16: never text from the file). A key is written out only when it is
    a member name the schemas define, or, for a locale key, a tag of language, script and region without variants
    (variants can spell words); any other key becomes "*<index>", its position in its object."""
    if isinstance(key, int):
        return f"{parent}/{key}"
    if key in KNOWN_NAMES or (locale and SHORT_LOCALE.fullmatch(key)):
        return f"{parent}/{key}"
    return f"{parent}/*{index if index is not None else '?'}"


class Collector:
    def __init__(self, file="map.json"):
        self.file = file
        self.issues = []

    def add(self, code, at, detail=""):
        self.issues.append(Issue(code, at, self.file, detail))

    def stop_if_any(self):
        if self.issues:
            raise Refused(self.issues)


# --- Phase A: bytes and JSON ------------------------------------------------------------------------------------

def parse_json(raw, file, max_values=None):
    try:
        return canonjson.loads(raw, SOURCE_MAX_DEPTH, keys_ascii_unique_case=False, reject_null=False,
                               reject_nul=False, max_values=max_values)
    except canonjson.JsonProblem as problem:
        code = "source_json_duplicate_key" if problem.kind == "duplicate_key" else "source_json_syntax"
        detail = {"depth": f"nested deeper than {SOURCE_MAX_DEPTH}", "size": "too many values"}.get(problem.kind, "")
        raise Refused([Issue(code, "", file, detail)]) from None


# --- Phase D: unknown fields ------------------------------------------------------------------------------------

def unknown_fields(value, shape, at, out, skip_top=()):
    if isinstance(shape, dict) and isinstance(value, dict):
        for index, (key, item) in enumerate(value.items()):
            if key in skip_top:
                continue
            if key not in shape:
                out.add("unknown_field", pointer(at, key, index))
                continue
            sub = shape[key]
            if sub is EXTRAS or sub is LOCALIZED or sub is None:
                continue
            if sub is DISPATCH:
                kind = (value.get("type"), value.get("typeVersion"))
                version = canonjson.safe_integer(kind[1]) if isinstance(kind[1], Num) else None
                props_shape = PROPS_SHAPES.get((kind[0], version)) if isinstance(kind[0], str) else None
                if props_shape is not None:
                    unknown_fields(item, props_shape, pointer(at, key, index), out)
                continue
            unknown_fields(item, sub, pointer(at, key, index), out)
    elif isinstance(shape, list) and isinstance(value, list):
        for i, item in enumerate(value):
            unknown_fields(item, shape[0], f"{at}/{i}", out)


# --- Phase E helpers ----------------------------------------------------------------------------------------------

class Checker:
    """Typed accessors that record a schema issue and return None on failure."""

    def __init__(self, out):
        self.out = out

    def obj(self, value, at, required=()):
        if not isinstance(value, dict):
            self.out.add("schema", at, "expected an object")
            return None
        missing = [k for k in required if k not in value]
        if missing:
            self.out.add("schema", at, "missing " + ", ".join(missing))
        return value

    def array(self, value, at, low=0, high=None):
        if not isinstance(value, list):
            self.out.add("schema", at, "expected an array")
            return None
        if len(value) < low or (high is not None and len(value) > high):
            self.out.add("schema", at, "number of items")
            return None
        return value

    def string(self, value, at, pattern=None, choices=None, max_length=None):
        if not isinstance(value, str):
            self.out.add("schema", at, "expected a string")
            return None
        if pattern is not None and not pattern.fullmatch(value):
            self.out.add("schema", at, "pattern")
            return None
        if choices is not None and value not in choices:
            self.out.add("schema", at, "not an allowed value")
            return None
        if max_length is not None and not 1 <= len(value) <= max_length:
            self.out.add("schema", at, "length")
            return None
        return value

    def boolean(self, value, at):
        if not isinstance(value, bool):
            self.out.add("schema", at, "expected a boolean")
            return None
        return value

    def integer(self, value, at, low, high):
        number = canonjson.safe_integer(value) if isinstance(value, Num) else None
        if number is None or not low <= number <= high:
            self.out.add("schema", at, "expected an integer in range")
            return None
        return number

    def scaled(self, value, at, decimals, low=None, high=None):
        """A number with at most `decimals` places as an int in 10**-decimals units, within [low, high]."""
        try:
            number = numtext.scaled(value, decimals)
        except numtext.TooManyDecimals:
            self.out.add("decimals_exceeded", at)
            return None
        except (numtext.NotANumber, numtext.OutOfRange):
            self.out.add("schema", at, "expected a number")
            return None
        if (low is not None and number < low) or (high is not None and number > high):
            self.out.add("schema", at, "out of range")
            return None
        return number

    def localized(self, value, at, max_bytes_len):
        if not isinstance(value, dict) or not 1 <= len(value) <= 32:
            self.out.add("schema", at, "expected 1 to 32 locale entries")
            return None
        result = {}
        for index, (key, text) in enumerate(value.items()):
            if not LOCALE.fullmatch(key) or len(key) > LOCALE_MAX_CHARS:     # $defs.locale: maxLength 35
                self.out.add("schema", pointer(at, key, index, locale=True), "locale key")
                continue
            if not isinstance(text, str) or not 1 <= len(text) <= max_bytes_len:
                self.out.add("schema", pointer(at, key, index, locale=True), "text")
                continue
            result[key] = text
        return result


def check_file_name(name):
    """Whether a points file name is a valid sourceFileName (never a path or URL)."""
    if not isinstance(name, str) or not SOURCE_FILE_NAME.fullmatch(name):
        return False
    for segment in name.split("/"):
        if DEVICE_STEM.fullmatch(segment.split(".", 1)[0]):
            return False
    return True


# --- The validated source ---------------------------------------------------------------------------------------

class Source:
    """A source after phases A to G: every value in the profile's or manifest's integer units."""

    def __init__(self):
        self.source_format = None
        self.default_locale = None
        self.name = {}
        self.description = None
        self.frame = None                  # dict: epsg, lat_nanodeg, lon_nanodeg, height_mm, datum, scale_ppb
        self.route = None                  # dict, below
        self.objects = []                  # dicts: id, type, version, route_id, at | from, to, name, index
        self.environment = "env.day@1"
        self.render = None                 # dict: level, dynamic
        self.attribution = []              # (key, appliesTo)
        self.derived_from = None
        self.points = None                 # list of (east, north, up) mm
        self.point_widths = None           # list of (left, right) mm, or None
        self.points_file = None


class FolderSnapshot:
    """A source snapshot on disk: only regular files under the folder, listed without following links."""

    def __init__(self, folder):
        self.folder = folder
        self._names = None

    def names(self):
        if self._names is None:
            self._names = safefs.list_snapshot(self.folder, SOURCE_MAX_FILES, SOURCE_MAX_DIR_DEPTH)
        return self._names

    def read(self, name, limit):
        if name not in self.names():
            raise FileNotFoundError(name)
        return safefs.read_bounded(self.folder.joinpath(*name.split("/")), limit, inside=self.folder)


class MemorySnapshot:
    """A source snapshot held in memory as {name: bytes} (the fixture generator's sources)."""

    def __init__(self, files):
        self.files = dict(files)

    def names(self):
        if len(self.files) > SOURCE_MAX_FILES:
            raise safefs.TooLarge(SOURCE_MAX_FILES, "entries")
        return sorted(self.files)

    def read(self, name, limit):
        if name not in self.names():
            raise FileNotFoundError(name)
        if len(self.files[name]) > limit:
            raise safefs.TooLarge(limit)
        return self.files[name]


def parse_build(raw):
    """Build settings from a file the caller names, never from the snapshot being compiled (an uploaded build.json
    must not turn a creator build into a staff build): {"staff", "allowOpenRoute", "mapId", "revision",
    "sourceSnapshot", "compiler": {"name", "version"}}, every key optional. ValueError when malformed: the file is
    the caller's input, not the source's."""
    try:
        tree = canonjson.loads(raw, 8, keys_ascii_unique_case=False, reject_null=False, reject_nul=False)
    except canonjson.JsonProblem:
        raise ValueError("build settings: not valid JSON") from None
    if not isinstance(tree, dict) or any(k not in BUILD_KEYS for k in tree):
        raise ValueError("build settings: not an object of known settings")
    out = {}
    for key, value in tree.items():
        if key in ("staff", "allowOpenRoute"):
            ok = isinstance(value, bool)
        elif key == "revision":
            value = canonjson.safe_integer(value) if isinstance(value, Num) else None
            ok = value is not None
        elif key in ("mapId", "sourceSnapshot"):
            ok = isinstance(value, str)
        else:  # compiler: {"name", "version"}
            ok = (isinstance(value, dict) and sorted(value) == ["name", "version"]
                  and all(isinstance(v, str) and TOOL_NAME.fullmatch(v) for v in value.values()))
        if not ok:
            raise ValueError(f"build settings: {key} has the wrong type")
        out[key] = value
    return out


def load(snapshot, staff):
    """Phases A to G. Returns a Source or raises Refused with the issues of the first phase that failed."""
    try:
        snapshot.names()
    except safefs.TooLarge:
        raise Refused([Issue("schema", "", "", f"more than {SOURCE_MAX_FILES} files in the source")]) from None
    try:
        raw = snapshot.read("map.json", SOURCE_MAP_MAX_BYTES)
    except safefs.TooLarge:
        raise Refused([Issue("schema", "", "map.json", "map.json larger than 1 MiB")]) from None
    except (OSError, safefs.UnsafePath):
        raise Refused([Issue("file_missing", "", "map.json")]) from None
    tree = parse_json(raw, "map.json")                                        # A

    out = Collector()
    if not isinstance(tree, dict):                                            # B
        out.add("schema", "", "expected an object")
        out.stop_if_any()
    fmt = tree.get("sourceFormat")
    match = SOURCE_FORMAT_GRAMMAR.fullmatch(fmt) if isinstance(fmt, str) else None
    if match is None:
        out.add("schema", "/sourceFormat" if "sourceFormat" in tree else "", "sourceFormat")
    elif (int(match.group(1)), int(match.group(2))) > SOURCE_FORMAT:
        out.add("source_format_newer", "/sourceFormat")
    out.stop_if_any()

    for key in NOT_AUTHORABLE:                                                # C
        if key in tree:
            out.add("field_not_authorable", f"/{key}")
    out.stop_if_any()

    unknown_fields(tree, MAP_SHAPE, "", out)                                  # D
    out.stop_if_any()

    src = Source()                                                            # E
    src.source_format = fmt
    _values(tree, src, Checker(out))
    out.stop_if_any()

    if not staff:                                                             # F
        if "description" in tree:                       # creators may not write one (OPEN.md Q7, ROUTE_PROFILE.md 7)
            out.add("staff_only_field", "/description")
        if "render" in tree:
            out.add("staff_only_field", "/render")
        for i, route in enumerate(tree["routes"]):
            if "steering" in route:
                out.add("staff_only_field", f"/routes/{i}/steering")
    out.stop_if_any()

    _points(snapshot, src, staff)                                             # G
    return src


def _values(tree, src, c):
    c.obj(tree, "", ("sourceFormat", "defaultLocale", "name", "frame", "routes", "objects"))
    if c.out.issues:
        return
    src.default_locale = c.string(tree["defaultLocale"], "/defaultLocale", LOCALE)
    if src.default_locale is not None and len(src.default_locale) > LOCALE_MAX_CHARS:
        # $defs.locale: at most 35 characters, which the profile's NAME record holds (ROUTE_PROFILE.md 3.10, D13).
        c.out.add("schema", "/defaultLocale", f"longer than {LOCALE_MAX_CHARS} characters")
        src.default_locale = None
    src.name = c.localized(tree["name"], "/name", 128) or {}
    if src.default_locale is not None and isinstance(tree["name"], dict) and src.default_locale not in tree["name"]:
        c.out.add("schema", "/name", "no entry for defaultLocale")
    if "description" in tree:
        src.description = c.localized(tree["description"], "/description", 1000)

    frame = c.obj(tree["frame"], "/frame", ("kind", "epsg", "origin", "heightDatum", "horizontalScale"))
    if frame is not None and all(k in frame for k in ("kind", "epsg", "origin", "heightDatum", "horizontalScale")):
        c.string(frame["kind"], "/frame/kind", choices=("utm",))
        epsg = c.integer(frame["epsg"], "/frame/epsg", 32601, 32760)
        if epsg is not None and 32660 < epsg < 32701:
            c.out.add("schema", "/frame/epsg", "not a WGS 84 / UTM zone")
            epsg = None
        origin = c.obj(frame["origin"], "/frame/origin", ("latDeg", "lonDeg", "heightM"))
        lat = lon = height = None
        if origin is not None and all(k in origin for k in ("latDeg", "lonDeg", "heightM")):
            lat = c.scaled(origin["latDeg"], "/frame/origin/latDeg", 9, -80 * 10 ** 9, 84 * 10 ** 9)
            lon = c.scaled(origin["lonDeg"], "/frame/origin/lonDeg", 9, -180 * 10 ** 9, 180 * 10 ** 9)
            height = c.scaled(origin["heightM"], "/frame/origin/heightM", 3, -500_000, 9_000_000)
        datum = c.string(frame["heightDatum"], "/frame/heightDatum", DATUM)
        scale = c.scaled(frame["horizontalScale"], "/frame/horizontalScale", 9, 5 * 10 ** 8, 2 * 10 ** 9)
        src.frame = {"epsg": epsg, "lat_nanodeg": lat, "lon_nanodeg": lon, "height_mm": height, "datum": datum,
                     "scale_ppb": scale}

    routes = c.array(tree["routes"], "/routes", 1, 1)
    if routes:
        src.route = _route(routes[0], "/routes/0", c)

    objects = c.array(tree["objects"], "/objects", 1, 1024)
    route_ids = {src.route["route_id"]} if src.route else set()
    for i, item in enumerate(objects or []):
        obj = _object(item, f"/objects/{i}", c, route_ids)
        if obj is not None:
            obj["index"] = i
            src.objects.append(obj)

    if "environment" in tree:
        env = c.obj(tree["environment"], "/environment")
        if env is not None and "preset" in env:
            src.environment = c.string(env["preset"], "/environment/preset", choices=ENV_PRESETS)
    if "render" in tree:
        render = c.obj(tree["render"], "/render")
        if render is not None:
            src.render = {}
            if "foveation" in render:
                fov = c.obj(render["foveation"], "/render/foveation")
                if fov is not None:
                    src.render = {"level": c.string(fov["level"], "/render/foveation/level",
                                                    choices=FOVEATION_LEVELS) if "level" in fov else "appDefault",
                                  "dynamic": c.boolean(fov["dynamic"], "/render/foveation/dynamic")
                                  if "dynamic" in fov else False}
    if "attribution" in tree:
        entries = c.array(tree["attribution"], "/attribution", 0, 32)
        seen = set()
        for i, entry in enumerate(entries or []):
            at = f"/attribution/{i}"
            entry = c.obj(entry, at, ("key", "appliesTo"))
            if entry is None or "key" not in entry or "appliesTo" not in entry:
                continue
            key = c.string(entry["key"], at + "/key", choices=ATTRIBUTION_KEYS)
            applies = c.string(entry["appliesTo"], at + "/appliesTo", choices=APPLIES_TO)
            if key and applies:
                if (key, applies) in seen:
                    c.out.add("schema", at, "duplicate attribution")
                seen.add((key, applies))
                src.attribution.append((key, applies))
    if "provenance" in tree:
        _provenance(tree["provenance"], src, c)
    if "extras" in tree:
        c.obj(tree["extras"], "/extras")


def _route(route, at, c):
    route = c.obj(route, at, ("routeId", "points", "closedLoop"))
    if route is None or any(k not in route for k in ("routeId", "points", "closedLoop")):
        return None
    out = {"route_id": c.string(route["routeId"], at + "/routeId", ROUTE_ID)}
    if out["route_id"] is not None and out["route_id"] != "main":
        c.out.add("schema", at + "/routeId", "sourceFormat 1.0 has one route, main")
    points = c.obj(route["points"], at + "/points", ("file",))
    out["points_file"] = None
    if points is not None and "file" in points:
        if isinstance(points["file"], str):
            out["points_file"] = points["file"]          # its grammar is checked in phase G (path_invalid)
        else:
            c.out.add("schema", at + "/points/file", "expected a string")
    out["closed"] = c.boolean(route["closedLoop"], at + "/closedLoop")
    if "distanceModel" in route:
        model = route["distanceModel"]
        if not isinstance(model, str):
            c.out.add("schema", at + "/distanceModel", "expected a string")
        elif model not in DISTANCE_MODELS:
            c.out.add("distance_model_unknown", at + "/distanceModel")
    out.update(half_width_mm=3600, pavement_mm=2400, stretches=[], look=("road.slab@1", 6000, 4000), steering=None)
    if "road" in route:
        road = c.obj(route["road"], at + "/road")
        if road is not None:
            if "rideHalfWidthM" in road:
                out["half_width_mm"] = c.scaled(road["rideHalfWidthM"], at + "/road/rideHalfWidthM", 3, 500, 20_000)
            if "pavementM" in road:
                out["pavement_mm"] = c.scaled(road["pavementM"], at + "/road/pavementM", 3, 0, 20_000)
            if "rideWidths" in road:
                for i, stretch in enumerate(c.array(road["rideWidths"], at + "/road/rideWidths", 0, 1000) or []):
                    sat = f"{at}/road/rideWidths/{i}"
                    stretch = c.obj(stretch, sat, ("fromDistM", "toDistM", "leftM", "rightM"))
                    if stretch is None or any(k not in stretch for k in ("fromDistM", "toDistM", "leftM", "rightM")):
                        continue
                    out["stretches"].append((c.scaled(stretch["fromDistM"], sat + "/fromDistM", 3, 0),
                                             c.scaled(stretch["toDistM"], sat + "/toDistM", 3, 0),
                                             c.scaled(stretch["leftM"], sat + "/leftM", 3, 1000, 20_000),
                                             c.scaled(stretch["rightM"], sat + "/rightM", 3, 1000, 20_000), sat))
            if "look" in road:
                look = c.obj(road["look"], at + "/road/look")
                if look is not None:
                    master = c.string(look["master"], at + "/road/look/master", choices=LOOK_MASTERS) \
                        if "master" in look else "road.slab@1"
                    inset = c.scaled(look["sideInsetM"], at + "/road/look/sideInsetM", 3, 0, 20_000) \
                        if "sideInsetM" in look else 6000
                    depth = c.scaled(look["depthM"], at + "/road/look/depthM", 3, 100, 20_000) \
                        if "depthM" in look else 4000
                    out["look"] = (master, inset, depth)
    if "steering" in route:
        steering = c.obj(route["steering"], at + "/steering")
        if steering is not None:
            values = {}
            for source_name, profile_name, high in STEERING_FIELDS:
                if source_name in steering:
                    values[profile_name] = c.scaled(steering[source_name], f"{at}/steering/{source_name}", 3, 0, high)
            out["steering"] = values
    if "extras" in route:
        c.obj(route["extras"], at + "/extras")
    return out


def _object(item, at, c, route_ids):
    item = c.obj(item, at, ("id", "type", "typeVersion", "routeId", "props"))
    if item is None or any(k not in item for k in ("id", "type", "typeVersion", "routeId", "props")):
        return None
    out = {"id": c.string(item["id"], at + "/id", OBJECT_ID)}
    kind = item["type"]
    version = canonjson.safe_integer(item["typeVersion"]) if isinstance(item["typeVersion"], Num) else None
    if not isinstance(kind, str):
        c.out.add("schema", at + "/type", "expected a string")
        return None
    if version is None:
        c.out.add("schema", at + "/typeVersion", "expected an integer")
        return None
    if (kind, version) not in KNOWN_OBJECTS:
        c.out.add("object_type_unknown", at + "/type")
        return None
    out["type"], out["version"] = kind, version
    route_id = c.string(item["routeId"], at + "/routeId", ROUTE_ID)
    if route_id is not None and route_id not in route_ids:
        c.out.add("schema", at + "/routeId", "names no route")
    out["route_id"] = route_id
    props = c.obj(item["props"], at + "/props")
    if props is None:
        return None
    if kind == "core.start":
        if "atDistM" not in props:
            c.out.add("schema", at + "/props", "missing atDistM")
            return None
        out["at"] = c.scaled(props["atDistM"], at + "/props/atDistM", 3, 0)
    else:
        missing = [k for k in ("name", "fromDistM", "toDistM") if k not in props]
        if missing:
            c.out.add("schema", at + "/props", "missing " + ", ".join(missing))
            return None
        out["name"] = c.localized(props["name"], at + "/props/name", 128)
        out["from"] = c.scaled(props["fromDistM"], at + "/props/fromDistM", 3, 0)
        out["to"] = c.scaled(props["toDistM"], at + "/props/toDistM", 3, 0)
    if "extras" in item:
        c.obj(item["extras"], at + "/extras")
    return out


def _provenance(value, src, c):
    prov = c.obj(value, "/provenance")
    if prov is None:
        return
    if "generator" in prov:
        gen = c.obj(prov["generator"], "/provenance/generator", ("name", "version"))
        if gen is not None:
            for k in ("name", "version"):
                if k in gen:
                    c.string(gen[k], f"/provenance/generator/{k}", TOOL_NAME)
    if "shapedFrom" in prov:
        shaped = c.obj(prov["shapedFrom"], "/provenance/shapedFrom", ("kind", "sha256", "shaper"))
        if shaped is not None:
            if "kind" in shaped:
                c.string(shaped["kind"], "/provenance/shapedFrom/kind", choices=("gpx",))
            if "sha256" in shaped:
                c.string(shaped["sha256"], "/provenance/shapedFrom/sha256", SHA256)
            if "shaper" in shaped:
                shaper = c.obj(shaped["shaper"], "/provenance/shapedFrom/shaper", ("name", "version"))
                if shaper is not None:
                    for k in ("name", "version"):
                        if k in shaper:
                            c.string(shaper[k], f"/provenance/shapedFrom/shaper/{k}", TOOL_NAME)
            for key, high in (("spacingM", 50_000), ("elevationSmoothingM", 1_000_000), ("trimmedM", 10_000_000)):
                if key in shaped:
                    c.scaled(shaped[key], f"/provenance/shapedFrom/{key}", 3, 500 if key == "spacingM" else 0, high)
    if "derivedFrom" in prov:
        derived = c.obj(prov["derivedFrom"], "/provenance/derivedFrom", ("mapId", "revision"))
        if derived is not None and "mapId" in derived and "revision" in derived:
            map_id = c.string(derived["mapId"], "/provenance/derivedFrom/mapId", WRITER_MAP_ID)
            revision = c.integer(derived["revision"], "/provenance/derivedFrom/revision", 1, 2 ** 31 - 1)
            if map_id is not None and revision is not None:
                src.derived_from = {"mapId": map_id, "revision": revision}


def _points(snapshot, src, staff):
    """Phase G: the points file named by the route, resolved only against the snapshot's own file list."""
    out = Collector()
    name = src.route["points_file"]
    at = "/routes/0/points/file"
    if not check_file_name(name):
        out.add("path_invalid", at)
        out.stop_if_any()
    if name not in snapshot.names():
        out.add("file_missing", at)
        out.stop_if_any()
    try:
        raw = snapshot.read(name, SOURCE_FILE_MAX_BYTES)
    except safefs.TooLarge:
        raise Refused([Issue("schema", "", POINTS_FILE, "points file larger than 32 MiB")]) from None
    except (OSError, safefs.UnsafePath):
        raise Refused([Issue("file_missing", "/routes/0/points/file")]) from None
    src.points_file = POINTS_FILE
    tree = parse_json(raw, POINTS_FILE, max_values=700_000)
    out = Collector(POINTS_FILE)
    c = Checker(out)
    if not isinstance(tree, dict):
        out.add("schema", "", "expected an object")
        out.stop_if_any()
    unknown_fields(tree, POINTS_SHAPE, "", out)
    out.stop_if_any()
    c.obj(tree, "", ("format", "version", "columns", "rows"))
    out.stop_if_any()
    c.string(tree["format"], "/format", choices=("veloji.routePoints",))
    c.integer(tree["version"], "/version", 1, 1)
    if "extras" in tree:
        c.obj(tree["extras"], "/extras")
    out.stop_if_any()
    columns = tree["columns"]
    if not isinstance(columns, list):
        out.add("schema", "/columns", "expected an array")
        out.stop_if_any()
    if columns not in POINT_COLUMNS:
        out.add("points_columns", "/columns")
        out.stop_if_any()
    rows = c.array(tree["rows"], "/rows", 2, 100_000)
    out.stop_if_any()
    width = len(columns)
    points, widths = [], [] if width == 5 else None
    # Creators: 1.0-20.0 m per side (validation policy); staff: the reader's 1 mm-50 m.
    low_width, high_width = (1, 50_000) if staff else (1000, 20_000)
    for i, row in enumerate(rows):
        rat = f"/rows/{i}"
        if not isinstance(row, list):
            out.add("schema", rat, "expected an array")
            continue
        if len(row) != width:
            out.add("points_row_length", rat)
            continue
        e = c.scaled(row[0], rat + "/0", 3, -500_000_000, 500_000_000)
        n = c.scaled(row[1], rat + "/1", 3, -500_000_000, 500_000_000)
        u = c.scaled(row[2], rat + "/2", 3, -10_000_000, 10_000_000)
        points.append((e, n, u))
        if widths is not None:
            widths.append((c.scaled(row[3], rat + "/3", 3, low_width, high_width),
                           c.scaled(row[4], rat + "/4", 3, low_width, high_width)))
        if len(out.issues) > 100:
            break
    out.stop_if_any()
    src.points = points
    src.point_widths = widths
