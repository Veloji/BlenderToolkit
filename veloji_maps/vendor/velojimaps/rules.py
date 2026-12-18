"""The one rule table (spec/route_rules.json) applied to a finished version of a map with only a route, and the
reference writer's one build path.

check_version(files, previous=None, table=None) gives the issues of a finished version, {relative path: bytes} of its
manifest.json and blobs, as the store's check would (off line it is a preview of it, R55): first the reader in writer
mode, with every capability this writer knows (an open route is the table's to refuse); a refusal there is one issue
with the reader's code. Then every row of the table whose check is "table", in the table's order. There is no
audience: one rule set for every author (R114). `previous`: the manifests (bytes or parsed) of the map's earlier
versions, for the row object_type_changed. `table`: a parsed table in place of spec/route_rules.json (tests delete
rows from it). An issue is {"code", "on", "check", "severity", "actor", "message", "fix"}, the row's texts; the first
issue is the version's refusal code.

build(snapshot, map_id=None, revision=None) is the reference writer's one build path (the add-on's build_start() and
mapc.py build call it; a writer that follows the format description needs none of it, R162): it compiles a source
snapshot under the reader's limits and then applies check_version. Without a map id it uses the draft id
00000000000000000000000000, without a revision 1: the one kind of draft, which every reader loads (R145; the upload
writes the real numbers, manifest.reissue). A refused version gives no files; an open route gives its compiled files
in memory with its issue route_open_not_supported, and its callers write no folder.
"""

import json
import re
from pathlib import Path

from velojimaps import compiler, distance, reader, safefs, vrp

TABLE_PATH = Path(__file__).resolve().parent.parent / "spec" / "route_rules.json"
DRAFT_MAP_ID = "00000000000000000000000000"
TABLE_MAX_BYTES = 1024 * 1024
CAPABILITIES = vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY}


def load_table(path=TABLE_PATH):
    tree = json.loads(safefs.read_bounded(Path(path), TABLE_MAX_BYTES))
    if tree.get("format") != "veloji.routeRules" or tree.get("version") != 1:
        raise ValueError("not a veloji.routeRules table of version 1")
    return tree


def issue(row, code=None):
    return {"code": code or row["code"], "on": row["on"], "check": row["check"], "severity": row["severity"],
            "actor": row["actor"], "message": row["message"], "fix": row["fix"]}


def _reader_issue(rules, code):
    row = rules.get(code)
    if row is None:
        return {"code": code, "on": "manifest", "check": "reader", "severity": "error", "actor": "claude",
                "message": f"The version breaks the reader's rule {code}.", "fix": "Write the version as the format gives it."}
    return issue(row, code)


def _texts(manifest):
    """Every name and description of the version: the map's, then each object's."""
    out = list(manifest.get("name", {}).values()) + list(manifest.get("description", {}).values())
    for obj in manifest.get("objects", []):
        out += list(obj.get("name", {}).values())
    return out


def _whole_words(words):
    """A matcher of any of `words` as a whole word, ignoring ASCII case: the characters before and after it (if any)
    are not ASCII letters or digits (ROUTE_PROFILE.md 7)."""
    alternatives = "|".join(re.escape(word) for word in words)
    return re.compile(r"(?:.*[^0-9A-Za-z])?(?:" + alternatives + r")(?:[^0-9A-Za-z].*)?", re.IGNORECASE | re.ASCII | re.DOTALL)


def _earlier_types(previous):
    types = {}
    for item in previous or ():
        tree = json.loads(item) if isinstance(item, (bytes, str)) else item
        for obj in tree.get("objects", []):
            types.setdefault(obj["id"], obj["type"])
    return types


def _gates(profile):
    return [value for obj in profile.objects if obj.type_key == "core.segment" for value in obj.props]


def _start(profile):
    return next(obj.props[0] for obj in profile.objects if obj.type_key == "core.start")


def _breaks(row, manifest, profile, previous):
    """Whether the version breaks the table's row (a row this module does not know is not applied)."""
    code = row["code"]
    closed = bool(profile.closed_loop)
    length = profile.length_mm
    if code == "start_grid_room":
        return not closed and _start(profile) < row["minMm"]
    if code == "route_open_not_supported":
        return closed != row["closedLoop"]
    if code == "route_too_many_points":
        return profile.point_count > row["max"]
    if code == "route_too_long":
        return length > row["maxMm"]
    if code == "route_too_short":
        return length < row["minMm"]
    if code == "route_width_range":
        widths = [w for side in profile.widths for w in side] if profile.widths else [profile.ride_half_width_mm]
        return any(not row["minMm"] <= w <= row["maxMm"] for w in widths)
    if code == "gate_spacing":
        dist = profile.dist_mm
        widths = list(zip(*profile.widths)) if profile.widths else None
        rows = compiler._grid_rows(_start(profile), length, closed, dist, widths, profile.ride_half_width_mm,
                                   profile.steering["gapMm"])
        gates = _gates(profile)
        for k, gate in enumerate(gates):
            if any(compiler._apart(gate, r, length, closed) < row["minMm"] for r in rows):
                return True
            if any(compiler._apart(gate, other, length, closed) < row["minMm"] for other in gates[:k]):
                return True
        return False
    if code == "dist_model_mismatch":
        points = list(zip(profile.east, profile.north, profile.up))
        return distance.dist_mm(points, closed) != (list(profile.dist_mm), length)
    if code == "steering_not_default":
        # ruling E19: the same auto-steering for every map; a reader checks only the ranges (steering_out_of_range)
        return dict(profile.steering) != row["steering"]
    if code == "road_look":
        look = manifest["routes"][0].get("road", {}).get("look", {})
        return look != row["look"]
    if code == "frame_scale":
        return "frame" in manifest and manifest["frame"].get("horizontalScalePpb") != row["horizontalScalePpb"]
    if code == "credit_text":
        return any(entry.get("text") != row["texts"].get(entry.get("key")) for entry in manifest.get("attribution", []))
    if code == "name_reserved":
        matcher = _whole_words(row["words"])
        return any(matcher.fullmatch(text) for text in _texts(manifest))
    if code == "object_type_changed":
        earlier = _earlier_types(previous)
        return any(obj["id"] in earlier and earlier[obj["id"]] != obj["type"] for obj in manifest.get("objects", []))
    return False


def check_version(files, previous=None, table=None):
    rules = {row["code"]: row for row in (table or load_table())["rules"]}
    read = reader.read_pack_files(files, None, capabilities=CAPABILITIES, writer=True)
    if read.outcome.result != "load":
        return [_reader_issue(rules, read.outcome.code)]
    manifest = json.loads(files["manifest.json"])
    return [issue(row) for row in rules.values()
            if row["check"] == "table" and _breaks(row, manifest, read.profile, previous)]


def outcome(issues):
    """The intake member of a fixture: {"result": "accepted"} or {"result": "refused", "code": the first issue's}."""
    errors = [i for i in issues if i["severity"] == "error"]
    return {"result": "refused", "code": errors[0]["code"]} if errors else {"result": "accepted"}


class BuildResult:
    __slots__ = ("files", "issues", "map_id", "revision", "pin", "failed")

    def __init__(self, files, issues, map_id, revision, pin=None, failed=False):
        self.files = files            # {relative path: bytes}: the version, or {} when refused
        self.issues = issues          # the table's issues, or the compiler's for a source it refuses
        self.map_id = map_id
        self.revision = revision
        self.pin = pin
        self.failed = failed          # the compiler itself failed (internal_error), not the source

    @property
    def ok(self):
        return not any(i["severity"] == "error" for i in self.issues)


def _compiler_issue(rules, found):
    out = found.to_json()
    row = rules.get(found.code)
    out.update({"check": "compiler", "actor": row["actor"] if row else "claude"})
    if row:
        out.update({"message": row["message"], "fix": row["fix"]})
    return out


def build(snapshot, map_id=None, revision=None, table=None, previous=None):
    table = table or load_table()
    rules = {row["code"]: row for row in table["rules"]}
    map_id = DRAFT_MAP_ID if map_id is None else map_id
    revision = 1 if revision is None else revision
    compiled = compiler.compile_snapshot(snapshot, map_id=map_id, revision=revision, staff=True, allow_open_route=True)
    if not compiled.ok:
        return BuildResult({}, [_compiler_issue(rules, i) for i in compiled.issues], map_id, revision,
                           failed=compiled.failed)
    issues = check_version(compiled.files, previous, table)
    errors = [i["code"] for i in issues if i["severity"] == "error"]
    keep = not errors or "route_open_not_supported" in errors
    return BuildResult(dict(compiled.files) if keep else {}, issues, map_id, revision, compiled.pin)
