"""The build record build.json (stage S2, S2.10; spec/blender_scene.md "The build folder"): the reference writer's own
record of a build folder <mapId>@<revision>/, beside manifest.json and blobs/. The upload command reads the manifest
and the parts, never this file; a writer that follows the format description writes no build.json.

The record is canonical JSON with exactly these members, and holds no account, no token and no address:
  format "veloji.build", version 1, mapId (the build's map id: the draft id or a lowercase ULID), revision,
  manifestSha256 and gameplayHash ("sha256:<64 hex>"), routeId, library {"name": "velojimaps", "version"},
  maker {"name": "veloji_maps" | "mapc", "version"}, blender (the Blender version, or null for mapc),
  source {"map.json": "sha256:<hex>", "route.json": "sha256:<hex>"} (the exported source),
  basedOn {"mapId", "revision", "manifestSha256"} or null.
"""

from velojimaps import canonjson, hashing, pin, safefs

FILE = "build.json"
MAX_BYTES = 64 * 1024
MEMBERS = ("format", "version", "mapId", "revision", "manifestSha256", "gameplayHash", "routeId", "library", "maker",
           "blender", "source", "basedOn")
MAKERS = ("veloji_maps", "mapc")
SOURCE_FILES = ("map.json", "route.json")


class BadRecord(ValueError):
    pass


def _sha(value):
    return isinstance(value, str) and value.startswith("sha256:") and hashing.is_hex64(value[len("sha256:"):])


def _named(value, names):
    return (isinstance(value, dict) and sorted(value) == ["name", "version"] and value["name"] in names
            and isinstance(value["version"], str) and 0 < len(value["version"]) <= 64)


def _revision(value):
    return isinstance(value, int) and not isinstance(value, bool) and pin.is_revision(value)


def check(record):
    """Refuse (BadRecord) a record that is not exactly the members above with values of their kinds."""
    if not isinstance(record, dict) or sorted(record) != sorted(MEMBERS):
        raise BadRecord("build.json has exactly the members " + ", ".join(MEMBERS))
    problems = []
    if record["format"] != "veloji.build" or record["version"] != 1 or isinstance(record["version"], bool):
        problems.append("format")
    if not (isinstance(record["mapId"], str) and pin.is_writer_map_id(record["mapId"])):
        problems.append("mapId")
    if not _revision(record["revision"]):
        problems.append("revision")
    for key in ("manifestSha256", "gameplayHash"):
        if not _sha(record[key]):
            problems.append(key)
    if not (isinstance(record["routeId"], str) and 0 < len(record["routeId"]) <= 32):
        problems.append("routeId")
    if not _named(record["library"], ("velojimaps",)):
        problems.append("library")
    if not _named(record["maker"], MAKERS):
        problems.append("maker")
    if not (record["blender"] is None or (isinstance(record["blender"], str) and 0 < len(record["blender"]) <= 32)):
        problems.append("blender")
    src = record["source"]
    if not (isinstance(src, dict) and sorted(src) == sorted(SOURCE_FILES) and all(_sha(v) for v in src.values())):
        problems.append("source")
    based = record["basedOn"]
    if based is not None and not (isinstance(based, dict) and sorted(based) == ["manifestSha256", "mapId", "revision"]
                                  and isinstance(based["mapId"], str) and pin.is_writer_map_id(based["mapId"])
                                  and _revision(based["revision"]) and _sha(based["manifestSha256"])):
        problems.append("basedOn")
    if problems:
        raise BadRecord("build.json: bad " + ", ".join(problems))
    return record


def write(out, record):
    """Write build.json into an OutputDir (which never overwrites a file)."""
    out.write(FILE, canonjson.dumps(check(record), allow_raw=True))      # allow_raw: null for blender and basedOn


def read(folder):
    """The record of a build folder; BadRecord when it is missing, not canonical or not a record."""
    from pathlib import Path
    try:
        raw = safefs.read_in_folder(Path(folder), FILE, MAX_BYTES)
    except (OSError, safefs.TooLarge, safefs.UnsafePath) as problem:
        raise BadRecord(f"build.json cannot be read: {type(problem).__name__}") from None
    try:
        tree = _plain(canonjson.loads(raw, 8, reject_null=False))
    except canonjson.JsonProblem as problem:
        raise BadRecord(f"build.json is not JSON: {problem.kind}") from None
    if canonjson.dumps(tree, allow_raw=True) != raw:
        raise BadRecord("build.json is not canonical")
    return check(tree)


def _plain(tree):
    """canonjson's tree with integers in place of Num (a fraction or an exponent is no record value)."""
    if isinstance(tree, canonjson.Num):
        value = canonjson.safe_integer(tree)
        if value is None:
            raise BadRecord("build.json holds a number that is not an integer")
        return value
    if isinstance(tree, dict):
        return {k: _plain(v) for k, v in tree.items()}
    if isinstance(tree, list):
        return [_plain(v) for v in tree]
    return tree
