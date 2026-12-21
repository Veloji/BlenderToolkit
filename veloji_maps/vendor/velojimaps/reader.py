"""The pack reader: what the game's C++ client and server must decide for a pack, in the order of FIXTURES.md 1.1.

read_pack()   the client order (steps 1-12): manifest, blobs, route profile, against a pin; as a reader (the C++
              client's outcome, applying x-onInvalid fallbacks) or as a writer (every schema failure is an error, text
              rules are errors, map ids must be lowercase ULIDs: what a compiler may write; inside an object of a
              type@typeVersion it does not know, only id, type and typeVersion are checked).
read_server() the server order (steps 1-7): the pin, the list of server blobs, the route profile.

The first failing step decides. Bounds: the manifest is read only up to 1 MiB + 1 byte and the profile up to 4 MiB +
1 byte; blob files are opened only under names made of validated hex digits, inside the pack folder, and never
through a symbolic link or a Windows junction (such a file reads as missing).
"""

import re
from pathlib import Path

from velojimaps import codes, hashing, pin as pins, safefs, textrules, vrp
from velojimaps.codes import Refusal, refuse_corrupt, refuse_update
from velojimaps.limits import (ATTRIBUTION_MAX, ATTRIBUTION_TEXT_MAX, BLOBS_MAX, CAPABILITIES_MAX,
                               CAPABILITY_MAX_CHARS, DESCRIPTION_MAX_CHARS, DESCRIPTION_SCHEMA_MAX_LENGTH, LAYERS_MAX,
                               LOCALE_MAX_CHARS, LOCALES_MAX, MANIFEST_MAX_BYTES, MAX_SAFE_INTEGER, NAME_MAX_CHARS,
                               NAME_SCHEMA_MAX_LENGTH, OBJECTS_MAX, PLATFORMS_MAX, PROFILE_MAX_BYTES, ROUTES_SCHEMA_MAX)
from velojimaps.manifest import read_manifest_json

CAPABILITY = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)*@[1-9][0-9]{0,8}")
LOCALE = re.compile(r"[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?(-([a-z0-9]{5,8}|[0-9][a-z0-9]{3}))*")
TYPE = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)+")
ROUTE_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
FORMAT = re.compile(r"[a-z][a-z0-9]*@[1-9][0-9]{0,8}")
WORD16 = re.compile(r"[a-z][a-z0-9]{0,15}")
PRIORITY = re.compile(r"[a-z][a-zA-Z0-9]{0,15}")
PRESET = re.compile(r"[a-z][a-zA-Z0-9.]*@[1-9][0-9]{0,8}")
ATTRIBUTION_KEY = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z0-9]+)*@[1-9][0-9]{0,8}")
FRAME_KIND = re.compile(r"[a-z][a-z0-9]{0,15}")
DATUM = re.compile(r"[A-Za-z0-9._-]{1,32}")

REQUIRED = ("format", "packFormat", "mapId", "revision", "defaultLocale", "name", "capabilitiesRequired", "routes",
            "objects", "layers", "blobs")
TOP_KEYS = frozenset(REQUIRED + ("sourceFormat", "minReader", "description", "frame", "environment", "attribution",
                                 "render", "provenance"))
FRAME_KEYS = frozenset({"kind", "epsg", "originEastingMm", "originNorthingMm", "originLatNanoDeg", "originLonNanoDeg",
                        "horizontalScalePpb", "originHeightMm", "heightDatum"})
ROUTE_KEYS = frozenset({"routeId", "profile", "road"})
OBJECT_KEYS = frozenset({"id", "type", "typeVersion", "routeId", "name"})
BLOB_KEYS = frozenset({"sha256", "size", "rawSize", "format", "codec", "profile", "platforms", "priority"})
ATTRIBUTION_KEYS = frozenset({"key", "text", "appliesTo"})
KNOWN_OBJECTS = {("core.start", 1), ("core.segment", 1)}
KNOWN_TYPE_KEYS = frozenset({"core.start", "core.segment"})
KNOWN_SERVER_FORMATS = {("vrp@1", "none")}
KNOWN_CLIENT_CODECS = frozenset({"none"})
PLATFORM = "android"                       # the platform word of the Step 1 build (D19)


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_locale(text):
    """manifest.schema.json $defs.locale: the BCP 47 pattern, at most 35 characters (D13)."""
    return len(text) <= LOCALE_MAX_CHARS and LOCALE.fullmatch(text) is not None


def _pointer(*parts):
    out = []
    for part in parts:
        text = str(part).replace("~", "~0").replace("/", "~1")
        out.append("/" + text)
    return "".join(out)


class PackResult:
    __slots__ = ("outcome", "manifest", "profile", "gameplay_hash", "detail")

    def __init__(self, outcome, manifest=None, profile=None, gameplay_hash=None, detail=""):
        self.outcome = outcome
        self.manifest = manifest
        self.profile = profile
        self.gameplay_hash = gameplay_hash
        self.detail = detail


class _Manifest:
    """What step 7 learned: the route, the needed blob, the known objects, the frame (if known and valid)."""

    def __init__(self):
        self.route_id = None
        self.profile_hex = None
        self.profile_size = None
        self.objects = []          # (id, type, typeVersion, routeId) of known gameplay objects
        self.frame = None          # vrp.Frame or None
        self.blobs = []


def _folder_fetch(pack_dir):
    """Files of a pack folder. A file that is a link, or lies under a folder that is one, reads as missing: the
    reader never follows a link out of the pack (safefs.read_in_folder, tools review T-S6)."""
    pack_dir = Path(pack_dir)

    def fetch(relpath, limit):
        return safefs.read_in_folder(pack_dir, relpath, limit)
    return fetch


def _memory_fetch(files):
    def fetch(relpath, limit):
        if relpath not in files:
            raise FileNotFoundError(relpath)
        data = files[relpath]
        if len(data) > limit:
            raise safefs.TooLarge(limit)
        return data
    return fetch


def read_pack(pack_dir, pin=None, capabilities=vrp.CLIENT_CAPABILITIES, writer=False, client_formats=frozenset()):
    """The client's outcome for a pack folder. pin: a pins.Pin, or None to skip the steps that compare with it.
    client_formats: the client blob formats this reader knows (a v1 build knows none; the corpus's clientFormats)."""
    return _read_pack(_folder_fetch(pack_dir), pin, capabilities, writer, client_formats)


def read_pack_files(files, pin=None, capabilities=vrp.CLIENT_CAPABILITIES, writer=False,
                    client_formats=frozenset()):
    """The same for a pack held in memory as {relative path: bytes} (the compiler checks its own output)."""
    return _read_pack(_memory_fetch(files), pin, capabilities, writer, client_formats)


def _read_pack(fetch, pin, capabilities, writer, client_formats):
    skipped = set()
    try:
        info, gameplay, profile = _client(fetch, pin, frozenset(capabilities), writer, skipped,
                                          frozenset(client_formats))
    except Refusal as refusal:
        return PackResult(refusal.outcome, detail=refusal.detail)
    return PackResult(codes.load(skipped), info, profile, gameplay)


def _client(fetch, pin, capabilities, writer, skipped, client_formats):
    # 1-5. Size, hash against the pin, encoding and syntax, format and packFormat, integers and canonical bytes.
    try:
        raw = fetch("manifest.json", MANIFEST_MAX_BYTES)
    except safefs.TooLarge:
        refuse_corrupt("json_size")
    except OSError:
        # FIXTURES.md 1: a missing manifest is hash_manifest (the pinned bytes are not there).
        refuse_corrupt("hash_manifest", "manifest.json missing")
    m = read_manifest_json(raw, pin.manifest_sha256 if pin is not None else None)
    # 6. Capabilities.
    _capabilities(m, capabilities)
    # 7. Known fields.
    info = _known_fields(m, pin, writer, skipped)
    # 8. Blobs.
    profile_bytes = _blobs(fetch, info, skipped, writer, client_formats)
    # 9. The route profile.
    result = vrp.read(profile_bytes, capabilities)
    if result.outcome.result != codes.LOAD:
        raise Refusal(result.outcome, result.detail)
    skipped.update(result.outcome.skipped)
    # 10. gameplayHash.
    if pin is not None and result.gameplay_hash != pin.gameplay_hash:
        refuse_corrupt("hash_gameplay", "client")
    # 11. The manifest's objects and frame against the profile's.
    _join(info, result.profile)
    return info, result.gameplay_hash, result.profile


def _capabilities(m, capabilities):
    """FIXTURES.md 1.1 step 6: an array of tokens with D19's grammar (at most 64 characters), then the subset.
    Sorting, uniqueness, the 256 limit and the api. namespace are step 7 (_capability_list), so newer content is
    reported as newer even when its list has another defect (fixture future/capabilities-unsorted-with-unknown)."""
    caps = m.get("capabilitiesRequired")
    if not isinstance(caps, list):
        refuse_corrupt("schema", "capabilitiesRequired")
    for token in caps:
        if not isinstance(token, str) or len(token) > CAPABILITY_MAX_CHARS or not CAPABILITY.fullmatch(token):
            refuse_corrupt("schema", "capability token")
    if not set(caps) <= capabilities:
        refuse_update("capability")


def _capability_list(caps):
    """Step 7's rules for capabilitiesRequired (manifest.schema.json): at most 256, sorted in byte order, unique, no
    api. token (D8 reserves api. for the app-to-backend protocol; such a token is not a content capability, so it
    already failed the subset in step 6 unless a reader claims it)."""
    if len(caps) > CAPABILITIES_MAX:
        refuse_corrupt("schema", "capabilitiesRequired: more than 256")
    if any(token.startswith("api.") for token in caps):
        refuse_corrupt("schema", "api. token in a manifest")
    encoded = [t.encode() for t in caps]
    if encoded != sorted(set(encoded)):
        refuse_corrupt("schema", "capabilitiesRequired not sorted and unique")


class _Fields:
    """Step 7 helpers: corrupt for meta and gameplay fields; fallback (reader) or schema (writer) for cosmetic ones."""

    def __init__(self, writer, skipped):
        self.writer = writer
        self.skipped = skipped

    def unknown(self, obj, known, *path):
        for key in obj:
            if key not in known:
                self.skipped.add("field:" + _pointer(*path, key))

    def fallback(self, name):
        if self.writer:
            refuse_corrupt("schema", f"cosmetic field {name}")
        self.skipped.add("fallback:" + name)

    def unknown_value(self, name):
        self.skipped.add("fallback:" + name)

    def text_entry(self, pointer):
        """An invalid entry of a {lang: text} map, or one beyond 32: skipped (reader), schema (writer)."""
        if self.writer:
            refuse_corrupt("schema", pointer)
        self.skipped.add("text:" + pointer)


def _localized(f, value, path, max_chars, max_length, default_locale, required_default):
    """A {lang: text} map. Reader: invalid entries and entries beyond 32 are skipped (text:), texts that need
    sanitising are listed (text:); writer: any of these is an error."""
    if not isinstance(value, dict) or not value:
        refuse_corrupt("schema", "localized text")
    valid = []
    for key in sorted(value, key=str.encode):
        text = value[key]
        pointer = _pointer(*path, key)
        if (not _is_locale(key) or not isinstance(text, str) or not 1 <= len(text) <= max_length):
            f.text_entry(pointer)
            continue
        valid.append(key)
    # The schema asks for an entry keyed defaultLocale; an invalid one is skipped like any other (skipEntry).
    if required_default and default_locale not in value:
        refuse_corrupt("schema", "no entry for defaultLocale")
    if len(valid) > LOCALES_MAX:
        keep = ([default_locale] if default_locale in valid else [])
        keep += [k for k in valid if k != default_locale][:LOCALES_MAX - len(keep)]
        for key in valid:
            if key not in keep:
                f.text_entry(_pointer(*path, key))
        valid = keep
    for key in valid:
        pointer = _pointer(*path, key)
        if f.writer:
            if textrules.writer_text_problem(value[key], max_chars):
                refuse_corrupt("text_rules", pointer)
        elif textrules.reader_needs_sanitising(value[key], max_chars):
            f.skipped.add("text:" + pointer)            # shown with the strip table removed, then cut (D5)


def _known_fields(m, pin, writer, skipped):
    f = _Fields(writer, skipped)
    info = _Manifest()
    # FIXTURES.md 1.1 step 7: routes first, so a pack with more routes than this reader rides is reported as newer
    # content before any other field is checked (a correct multi-route pack lists core.multiroute@1 and stopped at
    # step 6).
    routes = m.get("routes")
    if not isinstance(routes, list) or not 1 <= len(routes) <= ROUTES_SCHEMA_MAX:
        refuse_corrupt("schema", "routes")
    if len(routes) > 1:
        refuse_update("route_count")
    for key in REQUIRED:
        if key not in m:
            refuse_corrupt("schema", f"missing {key}")
    f.unknown(m, TOP_KEYS)
    _capability_list(m["capabilitiesRequired"])

    map_id = m["mapId"]
    if not isinstance(map_id, str):
        refuse_corrupt("schema", "mapId")
    if not (pins.is_writer_map_id(map_id) if writer else pins.is_reader_map_id(map_id)):
        refuse_corrupt("id_format", "mapId")
    if not pins.is_revision(m["revision"]):
        refuse_corrupt("schema", "revision")
    default_locale = m["defaultLocale"]
    if not isinstance(default_locale, str) or not _is_locale(default_locale):
        refuse_corrupt("schema", "defaultLocale")
    _localized(f, m["name"], ("name",), NAME_MAX_CHARS, NAME_SCHEMA_MAX_LENGTH, default_locale, True)
    if "description" in m:
        # A description that is not a {lang: text} map is corrupt (x-onInvalid skipEntry covers its entries only).
        _localized(f, m["description"], ("description",), DESCRIPTION_MAX_CHARS, DESCRIPTION_SCHEMA_MAX_LENGTH,
                   default_locale, False)

    route = routes[0]
    if not isinstance(route, dict) or "routeId" not in route or "profile" not in route:
        refuse_corrupt("schema", "route")
    if not isinstance(route["routeId"], str) or not ROUTE_ID.fullmatch(route["routeId"]):
        refuse_corrupt("schema", "routeId")
    profile_hex = hashing.parse_blob_id(route["profile"])
    if profile_hex is None:
        refuse_corrupt("hash_format", "routes[0].profile")
    f.unknown(route, ROUTE_KEYS, "routes", 0)
    _road(f, route)
    info.route_id = route["routeId"]
    info.profile_hex = profile_hex

    if "environment" in m:
        env = m["environment"]
        # Like frame, look and render: the unknown members of a known object are listed whether or not its known
        # members are valid (FIXTURES.md 1.2; the first review found environment was the one exception).
        if isinstance(env, dict):
            f.unknown(env, {"preset"}, "environment")
        if not isinstance(env, dict) or ("preset" in env and (not isinstance(env["preset"], str)
                                                                or not PRESET.fullmatch(env["preset"]))):
            f.fallback("environment")
        elif "preset" in env and env["preset"] != "env.day@1":
            f.unknown_value("environment")

    if "frame" in m:
        info.frame = _frame(f, m["frame"])
    else:
        f.unknown_value("frame")     # missing: the route rides with no geographic position (FIXTURES future/no-frame)

    _objects(f, m["objects"], default_locale, info)
    layers = m["layers"]
    if not isinstance(layers, list) or len(layers) > LAYERS_MAX or not all(isinstance(x, dict) for x in layers):
        refuse_corrupt("schema", "layers")
    for index in range(len(layers)):
        skipped.add(f"layer:{index}")
    _blob_list(f, m["blobs"], info)
    if "attribution" in m:
        _attribution(f, m["attribution"])
    if "render" in m:
        _render(f, m["render"])
    if "provenance" in m and isinstance(m["provenance"], dict):
        prov = m["provenance"]
        f.unknown(prov, {"compiler", "source", "derivedFrom"}, "provenance")
        for key, known in (("compiler", {"name", "version"}), ("derivedFrom", {"mapId", "revision"})):
            if isinstance(prov.get(key), dict):
                f.unknown(prov[key], known, "provenance", key)

    # The pin names this revision and one of its routes.
    if pin is not None:
        if map_id != pin.map_id or m["revision"] != pin.revision or pin.route_id != info.route_id:
            refuse_corrupt("pin_mismatch", "mapId, revision or routeId")
    return info


def _road(f, route):
    if "road" not in route:
        return
    road = route["road"]
    if not isinstance(road, dict):
        # DOORS.md D8: road has no fallback (only road.look has), so a road that is not an object is corrupt
        # (fixture traps/json/road-not-an-object).
        refuse_corrupt("schema", "road")
    f.unknown(road, {"look"}, "routes", 0, "road")
    if "look" not in road:
        return
    look = road["look"]
    if not isinstance(look, dict):
        f.fallback("look")
        return
    f.unknown(look, {"master", "sideInsetMm", "depthMm"}, "routes", 0, "road", "look")
    invalid = ("master" in look and (not isinstance(look["master"], str) or not PRESET.fullmatch(look["master"])))
    invalid |= "sideInsetMm" in look and not (_int(look["sideInsetMm"]) and 0 <= look["sideInsetMm"] <= 20_000)
    invalid |= "depthMm" in look and not (_int(look["depthMm"]) and 100 <= look["depthMm"] <= 20_000)
    if invalid:
        f.fallback("look")
    elif "master" in look and look["master"] != "road.slab@1":
        f.unknown_value("look")


def _frame(f, frame):
    if not isinstance(frame, dict) or not isinstance(frame.get("kind"), str) or not FRAME_KIND.fullmatch(frame["kind"]):
        f.fallback("frame")
        return None
    if frame["kind"] != "utm":
        f.unknown_value("frame")       # another kind: its fields are not walked
        return None
    f.unknown(frame, FRAME_KEYS, "frame")
    ranges = (("epsg", 1, 999_999), ("originEastingMm", -MAX_SAFE_INTEGER, MAX_SAFE_INTEGER),
              ("originNorthingMm", -MAX_SAFE_INTEGER, MAX_SAFE_INTEGER),
              ("originLatNanoDeg", -90 * 10 ** 9, 90 * 10 ** 9), ("originLonNanoDeg", -180 * 10 ** 9, 180 * 10 ** 9),
              ("horizontalScalePpb", 500_000_000, 2_000_000_000), ("originHeightMm", -2 ** 31, 2 ** 31 - 1))
    valid = all(_int(frame.get(k)) and lo <= frame[k] <= hi for k, lo, hi in ranges)
    valid = valid and (32601 <= frame["epsg"] <= 32660 or 32701 <= frame["epsg"] <= 32760)
    valid = valid and isinstance(frame.get("heightDatum"), str) and DATUM.fullmatch(frame["heightDatum"]) is not None
    if not valid:
        f.fallback("frame")
        return None
    return vrp.Frame(frame["epsg"], frame["originEastingMm"], frame["originNorthingMm"], frame["originLatNanoDeg"],
                     frame["originLonNanoDeg"], frame["horizontalScalePpb"], frame["originHeightMm"],
                     frame["heightDatum"])


def _objects(f, objects, default_locale, info):
    if not isinstance(objects, list) or len(objects) > OBJECTS_MAX:
        refuse_corrupt("schema", "objects")
    ids = []
    for index, obj in enumerate(objects):
        if not isinstance(obj, dict) or "id" not in obj or "type" not in obj:
            refuse_corrupt("schema", "object")
        if not pins.is_object_id(obj["id"]):
            refuse_corrupt("id_format", "object id")
        if not isinstance(obj["type"], str) or not TYPE.fullmatch(obj["type"]):
            refuse_corrupt("schema", "object type")
        ids.append(obj["id"])
    if len(set(ids)) != len(ids):
        refuse_corrupt("id_duplicate")
    if [i.encode() for i in ids] != sorted(i.encode() for i in ids):
        refuse_corrupt("schema", "objects not sorted by id")
    for index, obj in enumerate(objects):
        kind = obj["type"]
        if kind in KNOWN_TYPE_KEYS:
            # manifest.schema.json objects: the core types require typeVersion and routeId; an object of a known
            # type key at an unknown typeVersion is skipped like any unknown type@typeVersion.
            if "typeVersion" not in obj or not (_int(obj["typeVersion"]) and 1 <= obj["typeVersion"] <= 65535):
                refuse_corrupt("schema", "typeVersion")
        elif f.writer and "typeVersion" in obj and not (_int(obj["typeVersion"]) and 1 <= obj["typeVersion"] <= 65535):
            # The writer check only: a writer writes a typeVersion from 1 to 65535, also on an object of a type the
            # reader does not know (manifest.schema.json $defs.object; the record's closing round, decision 3 on
            # review_followup_tools.md R-09). A missing typeVersion is not refused: $defs.object does not require it.
            refuse_corrupt("schema", "typeVersion of an object of a type the reader does not know")
        version = obj.get("typeVersion")
        # A reader validates an unknown type@typeVersion only for id and type (manifest.schema.json $defs.object), so
        # a typeVersion of any JSON type skips it; _int first, as a list or object cannot be looked up.
        if not _int(version) or (kind, version) not in KNOWN_OBJECTS:
            f.skipped.add(f"object:{obj['id']}")
            continue
        if not isinstance(obj.get("routeId"), str) or not ROUTE_ID.fullmatch(obj["routeId"]):
            refuse_corrupt("schema", "object routeId")
        f.unknown(obj, OBJECT_KEYS, "objects", index)
        if "name" in obj:
            _localized(f, obj["name"], ("objects", index, "name"), NAME_MAX_CHARS, NAME_SCHEMA_MAX_LENGTH,
                       default_locale, False)
        info.objects.append((obj["id"], kind, version, obj["routeId"]))


def _client_entry_valid(blob):
    """A client blob entry inside its v1 grammar (DOORS.md D8): every member but sha256 present, of its type and
    within its pattern or range (platforms sorted and unique), and rawSize = size for codec none. priority need only
    be present: an invalid one falls back."""
    if any(k not in blob for k in BLOB_KEYS):
        return False
    if not all(_int(blob[k]) and 1 <= blob[k] <= MAX_SAFE_INTEGER for k in ("size", "rawSize")):
        return False
    if not isinstance(blob["format"], str) or not FORMAT.fullmatch(blob["format"]):
        return False
    if not all(isinstance(blob[k], str) and WORD16.fullmatch(blob[k]) for k in ("codec", "profile")):
        return False
    platforms = blob["platforms"]
    if (not isinstance(platforms, list) or not 1 <= len(platforms) <= PLATFORMS_MAX
            or not all(isinstance(p, str) and WORD16.fullmatch(p) for p in platforms)
            or [p.encode() for p in platforms] != sorted(set(p.encode() for p in platforms))):
        return False
    return not (blob["codec"] == "none" and blob["rawSize"] != blob["size"])


def _blob_list(f, blobs, info):
    """Step 7 for blobs (DOORS.md D8). Every entry: an object with a sha256, else corrupt schema; a sha256 of any
    type that is not a well-formed blob id is hash_format; the list sorted by it and unique. An entry whose profile
    is "server": every member checked, else corrupt; a priority that is there but invalid falls back, and the writer
    check also refuses a priority other than join (a v1 compiler writes join on every server blob). Any other entry
    (a client blob, or a profile that is missing or malformed) outside its v1 grammar is skipped unwalked (blob:),
    never corrupt; the writer check refuses it."""
    if not isinstance(blobs, list) or not 1 <= len(blobs) <= BLOBS_MAX:
        refuse_corrupt("schema", "blobs")
    hexes = []
    entries = []
    for index, blob in enumerate(blobs):
        server = isinstance(blob, dict) and blob.get("profile") == "server"
        if not isinstance(blob, dict) or "sha256" not in blob or (server and any(k not in blob for k in BLOB_KEYS)):
            refuse_corrupt("schema", "blob")
        hexd = hashing.parse_blob_id(blob["sha256"])
        if hexd is None:
            refuse_corrupt("hash_format", "blob sha256")
        hexes.append(hexd)
        if server:
            for key in ("size", "rawSize"):
                if not (_int(blob[key]) and 1 <= blob[key] <= MAX_SAFE_INTEGER):
                    refuse_corrupt("schema", f"blob {key} range")
            if not isinstance(blob["format"], str) or not FORMAT.fullmatch(blob["format"]):
                refuse_corrupt("schema", "blob format")
            if not isinstance(blob["codec"], str) or not WORD16.fullmatch(blob["codec"]):
                refuse_corrupt("schema", "blob codec word")
            if blob["codec"] == "none" and blob["rawSize"] != blob["size"]:
                refuse_corrupt("schema", "rawSize differs from size for codec none")
            if blob["platforms"] != ["any"]:
                refuse_corrupt("schema", "a server blob is for any platform")
            if f.writer and blob["priority"] != "join":
                # manifest.schema.json priority: server blobs are always join. A reader downloads the server blob
                # its route names before the join whatever its priority says, so only the writer check refuses it.
                refuse_corrupt("schema", "a v1 compiler writes priority join on every server blob")
        elif not _client_entry_valid(blob):
            if f.writer:
                refuse_corrupt("schema", "a client blob entry outside its v1 grammar")
            f.skipped.add(f"blob:{hexd[:12]}")            # skipped whole, so not walked
            continue
        if not isinstance(blob["priority"], str) or not PRIORITY.fullmatch(blob["priority"]):
            f.fallback("priority")
        elif blob["priority"] not in ("join", "near", "rideOrder", "background"):
            f.unknown_value("priority")
        f.unknown(blob, BLOB_KEYS, "blobs", index)
        entries.append((hexd, blob))
    if hexes != sorted(set(hexes)):
        refuse_corrupt("schema", "blobs not sorted by sha256 or repeated")
    profile_blob = dict(entries).get(info.profile_hex)
    if profile_blob is None or profile_blob["profile"] != "server":
        refuse_corrupt("schema", "the route's profile is not a listed server blob")
    info.profile_size = profile_blob["size"]
    info.blobs = entries


def _attribution(f, entries):
    """Credits are a look (DOORS.md D8). Not an array, or more than 32 entries: corrupt (D23). An invalid entry is
    skipped unwalked; valid entries out of non-decreasing order of (key, appliesTo), checked over the valid entries
    only, are shown in stored order. Each is listed fallback:attribution. The writer check refuses an invalid entry
    and an order that is not strictly increasing (a writer writes each pair once)."""
    if not isinstance(entries, list) or len(entries) > ATTRIBUTION_MAX:
        refuse_corrupt("schema", "attribution")
    order = []
    for index, entry in enumerate(entries):
        valid = (isinstance(entry, dict) and all(k in entry for k in ATTRIBUTION_KEYS)
                 and isinstance(entry["key"], str) and ATTRIBUTION_KEY.fullmatch(entry["key"])
                 and isinstance(entry["text"], str) and 1 <= len(entry["text"]) <= ATTRIBUTION_TEXT_MAX
                 and isinstance(entry["appliesTo"], str) and PRIORITY.fullmatch(entry["appliesTo"]))
        if not valid:
            f.fallback("attribution")          # the entry is skipped
            continue
        f.unknown(entry, ATTRIBUTION_KEYS, "attribution", index)
        if (entry["key"] not in ("osm.odbl@1", "copernicus.glo30@1", "usda.naip@1", "usgs.3dep@1")
                or entry["appliesTo"] not in ("route", "elevation", "scenery")):
            f.unknown_value("attribution")     # shown with its own text
        # A credit's text follows D5: shown with the strip table removed, never cut (a longer one is invalid).
        if f.writer:
            if textrules.character_problem(entry["text"]):
                refuse_corrupt("text_rules", "credit text")
        elif textrules.has_strip(entry["text"]):
            f.skipped.add("text:" + _pointer("attribution", index, "text"))
        order.append((entry["key"].encode(), entry["appliesTo"].encode()))
    if f.writer and order != sorted(set(order)):
        refuse_corrupt("schema", "attribution not sorted or a pair repeated")
    if order != sorted(order):
        f.unknown_value("attribution")            # shown in stored order


def _render(f, render):
    if not isinstance(render, dict):
        f.fallback("render")
        return
    f.unknown(render, {"foveation"}, "render")
    if "foveation" not in render:
        return
    fov = render["foveation"]
    if not isinstance(fov, dict):
        f.fallback("render")
        return
    f.unknown(fov, {"level", "dynamic"}, "render", "foveation")
    invalid = "level" in fov and (not isinstance(fov["level"], str) or not PRIORITY.fullmatch(fov["level"]))
    invalid |= "dynamic" in fov and not isinstance(fov["dynamic"], bool)
    if invalid:
        f.fallback("render")
    elif "level" in fov and fov["level"] not in ("appDefault", "off", "low", "medium", "high", "highTop"):
        f.unknown_value("render")


def _usable(blob, client_formats):
    """A client blob this reader downloads: profile client, a known format and codec, for any or its platform."""
    return (blob["profile"] == "client" and blob["format"] in client_formats and blob["codec"] in KNOWN_CLIENT_CODECS
            and ("any" in blob["platforms"] or PLATFORM in blob["platforms"]))


def _blobs(fetch, info, skipped, writer, client_formats):
    """FIXTURES.md 1.1 step 8, in its order: a. every server blob's format and codec; b. every vrp@1 server blob's
    listed size; c. the blobs this reader does not download (skipped); d. the downloads. Returns the profile's
    bytes."""
    for hexd, blob in info.blobs:
        if blob["profile"] == "server" and (blob["format"], blob["codec"]) not in KNOWN_SERVER_FORMATS:
            refuse_update("blob_format", "client: server blob")
    for hexd, blob in info.blobs:
        if blob["profile"] == "server" and blob["format"] == "vrp@1" and blob["size"] > PROFILE_MAX_BYTES:
            refuse_corrupt("profile_size", "listed size")
    for hexd, blob in info.blobs:
        if blob["profile"] != "server":
            # A client blob this reader cannot use (unknown format, codec or profile, another platform) is never
            # read. A v1 build knows no client blob format, so it skips every client blob.
            if not _usable(blob, client_formats):
                skipped.add(f"blob:{hexd[:12]}")
        elif hexd != info.profile_hex:
            # A server blob no route names: never downloaded (DOORS.md D8). A v1 compiler writes one per route.
            if writer:
                refuse_corrupt("schema", "a server blob no route names")
            skipped.add(f"blob:{hexd[:12]}")
    size = info.profile_size
    try:
        data = fetch(hashing.blob_path(info.profile_hex), size)
    except safefs.TooLarge:
        refuse_corrupt("size_blob", "larger than listed")
    except OSError:
        refuse_corrupt("size_blob", "blob file missing")
    if len(data) != size:
        refuse_corrupt("size_blob", "smaller than listed")
    if hashing.sha256_hex(data) != info.profile_hex:
        refuse_corrupt("hash_blob", "client")
    for hexd, blob in info.blobs:
        if blob["profile"] != "server" and _usable(blob, client_formats) and not _client_blob_ok(fetch, hexd, blob):
            skipped.add(f"blob:{hexd[:12]}")          # its look falls back; never corrupt (DOORS.md D4)
    return data


def _client_blob_ok(fetch, hexd, blob):
    """Read a client blob (at most size + 1 bytes) and check its length and SHA-256; on a mismatch or a missing
    file, read it once more (DOORS.md D4: the cached file is deleted and downloaded again). A blob too large for this
    machine's memory is a failed download: skipped, never a crash (tools review T-M1)."""
    for _ in range(2):
        try:
            data = fetch(hashing.blob_path(hexd), blob["size"])
        except (safefs.TooLarge, OSError, MemoryError):
            continue
        if len(data) == blob["size"] and hashing.sha256_hex(data) == hexd:
            return True
    return False


def _join(info, profile):
    manifest_objects = sorted(info.objects)
    profile_objects = sorted((o.id, o.type_key, o.type_version, profile.route_id) for o in profile.objects)
    if manifest_objects != profile_objects or profile.route_id != info.route_id:
        refuse_corrupt("join_mismatch")
    if info.frame is not None and profile.frame is not None and info.frame != profile.frame:
        refuse_corrupt("frame_mismatch")


# --- Server -----------------------------------------------------------------------------------------------------

def read_server(pin_compact, server_blobs, blob_root, capabilities=vrp.CLIENT_CAPABILITIES):
    """The dedicated server's outcome: it gets the compact pin and the list of (format, codec, "sha256:<hex>") server
    blobs (DOORS.md D4), whose files are under blob_root/blobs/sha256/<2>/<64>, and never sees the manifest."""
    return _read_server(pin_compact, server_blobs, _folder_fetch(blob_root), capabilities)


def read_server_files(pin_compact, server_blobs, files, capabilities=vrp.CLIENT_CAPABILITIES):
    """The same with the blobs held in memory as {"blobs/sha256/<2>/<64>": bytes}."""
    return _read_server(pin_compact, server_blobs, _memory_fetch(files), capabilities)


def _read_server(pin_compact, server_blobs, fetch, capabilities):
    try:
        return _server(pin_compact, server_blobs, fetch, frozenset(capabilities))
    except Refusal as refusal:
        return PackResult(refusal.outcome, detail=refusal.detail)


def _server(pin_compact, server_blobs, fetch, capabilities):
    # 1. The pin parses.
    try:
        pin = pins.parse_compact(pin_compact)
    except pins.PinFormatError:
        refuse_corrupt("pin_format")
    # 2. Every listed server blob's format and codec are known (v1: vrp@1 with codec none). A format or codec that
    # is not a string is not known either (tools review T-M2: a list could not be looked up and raised TypeError).
    for fmt, codec, _ in server_blobs:
        if not (isinstance(fmt, str) and isinstance(codec, str)) or (fmt, codec) not in KNOWN_SERVER_FORMATS:
            refuse_update("blob_format", "server list")
    # 3. Each blob: at most 4 MiB downloaded, SHA-256 as listed.
    datas = []
    for _, _, digest in server_blobs:
        hexd = hashing.parse_blob_id(digest)
        if hexd is None:
            refuse_corrupt("hash_blob", "malformed blob id")
        try:
            data = fetch(hashing.blob_path(hexd), PROFILE_MAX_BYTES)
        except safefs.TooLarge:
            refuse_corrupt("profile_size", "server download")
        except OSError:
            refuse_corrupt("hash_blob", "blob file missing")
        if hashing.sha256_hex(data) != hexd:
            refuse_corrupt("hash_blob", "server")
        datas.append(data)
    if len(datas) != 1:
        refuse_corrupt("pin_mismatch", "v1 gives the server exactly one profile")   # none, or more than one
    # 4. The route profile.
    result = vrp.read(datas[0], capabilities)
    if result.outcome.result != codes.LOAD:
        raise Refusal(result.outcome, result.detail)
    # 5. The ROUTE record names the pin's route.
    if result.profile.route_id != pin.route_id:
        refuse_corrupt("pin_mismatch", "ROUTE routeId")
    # 6. gameplayHash.
    if result.gameplay_hash != pin.gameplay_hash:
        refuse_corrupt("hash_gameplay", "server")
    return PackResult(result.outcome, profile=result.profile, gameplay_hash=result.gameplay_hash)
