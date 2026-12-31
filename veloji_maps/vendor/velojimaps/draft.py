"""The draft build (stage S2, S2.23; R119, R145, R162): the one build path the add-on's build_start() and mapc.py build
call, and the checker's check of a finished version.

DRAFT_MAP_ID: a build without numbers is a draft, map id 00000000000000000000000000 and revision 1, a version every
    reader loads. It reaches no rider: the store refuses its manifest (manifest_pin) until the upload command has
    written it again with the reserved numbers, by velojimaps.manifest.reissue, the one function that writes a
    manifest again. Nothing here patches bytes.
build(files, map_id=None, revision=None): a source held in memory ({name: bytes}) into a version by rules.build, the
    reference writer's one build path under the one rule table for every author; the manifest and parts are
    rules.build's, untouched. Returns {"ok", "files", "mapId", "revision", "manifestSha256", "gameplayHash",
    "routeId", "issues", "warnings"}.
check(files): the one rule table's issues of a version (rules.check_version; a draft loads as it is) and the comfort
    warnings of its route (analysis.analyse: steep, sharp turn, kink, step in the ride width, U-turn, overlap, spike).
new_shaping_id(): a new random lowercase ULID, only for the GPX shaper's start id when no map id is given; never a map
    id of the store.
"""

import json
import secrets
import time

from velojimaps import analysis, canonjson, hashing, rules, source, vrp

DRAFT_MAP_ID = rules.DRAFT_MAP_ID
CROCKFORD_LOWER = "0123456789abcdefghjkmnpqrstvwxyz"


def _route_part(files):
    try:
        profile = json.loads(files["manifest.json"])["routes"][0]["profile"]
        hexd = hashing.parse_blob_id(profile)
        return files[hashing.blob_path(hexd)] if hexd else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def plain(value):
    """A warning as plain JSON values: analysis writes its decimal figures as canonjson.Raw text."""
    if isinstance(value, canonjson.Raw):
        return value.text
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def warnings_of(files):
    """The comfort warnings of a version's route, as plain values (none when its route part does not load)."""
    part = _route_part(files)
    if part is None:
        return []
    read = vrp.read(part, rules.CAPABILITIES)
    if read.outcome.result != "load":
        return []
    p = read.profile
    widths = None if p.widths is None else list(zip(*p.widths))
    return plain(analysis.analyse(list(zip(p.east, p.north, p.up)), p.closed_loop, widths).issues)


def build(files, map_id=None, revision=None):
    result = rules.build(source.MemorySnapshot(files), map_id=map_id, revision=revision)
    out = {"ok": result.ok, "files": dict(result.files), "mapId": result.map_id, "revision": result.revision,
           "manifestSha256": None, "gameplayHash": None, "routeId": None, "issues": list(result.issues),
           "warnings": warnings_of(result.files) if result.files else []}
    if result.pin is not None and result.files:
        out.update(manifestSha256=result.pin.manifest_sha256, gameplayHash=result.pin.gameplay_hash,
                   routeId=result.pin.route_id)
    return out


def check(files):
    return {"issues": rules.check_version(files), "warnings": warnings_of(files)}


def new_shaping_id():
    """48 bits of milliseconds and 80 random bits from the operating system's generator, as a lowercase ULID."""
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(CROCKFORD_LOWER[(value >> (5 * i)) & 31] for i in range(25, -1, -1))
