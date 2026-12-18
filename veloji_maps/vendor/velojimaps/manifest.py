"""The pack manifest: reading its JSON (FIXTURES.md section 1.1, steps 1 to 5) and writing it canonically.

Steps 1 to 4 hold for every manifest version (DOORS.md D5), so a later format major can never turn them into "newer
content"; step 5 (integers only, canonical bytes) runs only once packFormat major 1 is confirmed.
"""

import re

from velojimaps import canonjson
from velojimaps.codes import refuse_corrupt, refuse_update
from velojimaps.hashing import manifest_sha256
from velojimaps.limits import MANIFEST_MAX_BYTES, MANIFEST_MAX_DEPTH

PACK_FORMAT = re.compile(r"([1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
FORMAT_NAME = "veloji.pack"

_JSON_CODES = {
    "utf8": "json_utf8",
    "bom": "json_noncanonical",
    "syntax": "json_syntax",
    "depth": "json_depth",
    "duplicate_key": "json_duplicate_key",
    "case_variant_key": "json_case_variant_key",
    "key": "json_key",
    "null": "json_null",
    "nul": "json_nul",
}


def read_manifest_json(raw, expected_sha256=None):
    """The manifest's tree (ints for numbers) after steps 1-5; raises Refusal with the deciding outcome.

    expected_sha256: the pin's manifestSha256 ("sha256:<hex>"); step 2 is skipped when None."""
    # 1. Size, decided before parsing.
    if len(raw) > MANIFEST_MAX_BYTES:
        refuse_corrupt("json_size")
    # 2. The bytes are the ones the pin names.
    if expected_sha256 is not None and manifest_sha256(raw) != expected_sha256:
        refuse_corrupt("hash_manifest")
    # 3. Encoding and syntax, the same for every manifest version.
    try:
        tree = canonjson.loads(raw, MANIFEST_MAX_DEPTH)
    except canonjson.JsonProblem as problem:
        refuse_corrupt(_JSON_CODES[problem.kind], problem.detail)
    # 4. format and packFormat: same names and grammar in every version.
    if not isinstance(tree, dict) or tree.get("format") != FORMAT_NAME:
        refuse_corrupt("format")
    pack_format = tree.get("packFormat")
    match = PACK_FORMAT.fullmatch(pack_format) if isinstance(pack_format, str) else None
    if match is None:
        # FIXTURES.md 1.1 step 4: a missing or malformed packFormat is `format`.
        refuse_corrupt("format", "packFormat")
    if match.group(1) != "1":
        refuse_update("pack_format")
    # 5. Major 1: integers only, then the canonical bytes.
    try:
        tree = canonjson.integers_only(tree)
    except ValueError:
        refuse_corrupt("json_number")
    if canonjson.dumps(tree) != raw:
        refuse_corrupt("json_noncanonical")
    return tree


def write_manifest(tree):
    """The canonical bytes of a manifest tree (no trailing newline)."""
    return canonjson.dumps(tree)


class ReissueRefused(ValueError):
    """The input is no version the writer-mode reader loads (its code: the reader's)."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def reissue(files, map_id, revision, client_formats=frozenset()):
    """The manifest written again with the map id and revision a reservation gave (R119, R145): (files, pin). The one
    function that writes a manifest again, for a draft (map id 00000000000000000000000000, revision 1) and a released
    version alike. The input must load in the writer-mode reader (its manifest canonical, else json_noncanonical);
    only the manifest's mapId and revision change, written by the canonical encoder; every other file is copied byte
    for byte; the new pin keeps the gameplay hash and the route id. The result is read again in writer mode: any other
    difference is a bug of this module (RuntimeError, internal_error), and nothing is returned. ValueError for a map id
    that is not a lowercase ULID or a revision outside 1 to 2^31-1 (0 included)."""
    from velojimaps import hashing, pin as pins, reader, vrp
    if not pins.is_writer_map_id(map_id) or not pins.is_revision(revision):
        raise ValueError("a map id (lowercase ULID) and a revision (1 to 2^31-1) are required")
    capabilities = vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY}
    before = reader.read_pack_files(files, None, capabilities=capabilities, writer=True, client_formats=client_formats)
    if before.outcome.result != "load":
        raise ReissueRefused(before.outcome.code or before.outcome.result, "the version does not load")
    tree = canonjson.integers_only(canonjson.loads(files["manifest.json"], MANIFEST_MAX_DEPTH))
    tree["mapId"] = map_id
    tree["revision"] = revision
    out = dict(files)
    out["manifest.json"] = write_manifest(tree)
    after = reader.read_pack_files(out, None, capabilities=capabilities, writer=True, client_formats=client_formats)
    if after.outcome.result != "load" or after.gameplay_hash != before.gameplay_hash:
        raise RuntimeError("internal_error: the manifest written again does not load as the same version")
    changed = {k for k in out if out[k] != files.get(k)} | (set(files) - set(out))
    if changed - {"manifest.json"}:
        raise RuntimeError("internal_error: a part changed")
    old = canonjson.integers_only(canonjson.loads(files["manifest.json"], MANIFEST_MAX_DEPTH))
    new = canonjson.integers_only(canonjson.loads(out["manifest.json"], MANIFEST_MAX_DEPTH))
    if {k: v for k, v in old.items() if k not in ("mapId", "revision")} !=             {k: v for k, v in new.items() if k not in ("mapId", "revision")}:
        raise RuntimeError("internal_error: the manifest changed beyond mapId and revision")
    return out, pins.Pin(map_id, revision, after.profile.route_id, manifest_sha256(out["manifest.json"]),
                         after.gameplay_hash)
