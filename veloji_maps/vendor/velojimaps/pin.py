"""The pin and its string forms (DOORS.md D4), and the id grammars (D1, D2, D12).

pin JSON:   {"gameplayHash": "sha256:<hex>", "manifestSha256": "sha256:<hex>", "mapId", "revision", "routeId"}
mapRef:     <mapId>@<revision>, the revision in decimal without a leading zero
pinCompact: <mapRef>:<manifest hex>:<gameplay hex>;<key>=<value>[;<key>=<value>...]
            pairs sorted by key in byte order, each key once, route=<routeId> always present; keys
            [a-z][a-z0-9]{0,15}, values [A-Za-z0-9._@-]{1,64}; at most 512 characters. A parser ignores a key it does
            not know and refuses a pin without route.

Readers treat a map id as opaque ([a-z0-9][a-z0-9-]{1,63}); writers emit only lowercase ULIDs.
"""

import re

from velojimaps.limits import PIN_COMPACT_MAX_CHARS

READER_MAP_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,63}")
WRITER_MAP_ID = re.compile(r"[0-7][0-9a-hjkmnp-tv-z]{25}")
OBJECT_ID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
ROUTE_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
REVISION = re.compile(r"[1-9][0-9]{0,9}")
HEX64 = re.compile(r"[0-9a-f]{64}")
PAIR_KEY = re.compile(r"[a-z][a-z0-9]{0,15}")
PAIR_VALUE = re.compile(r"[A-Za-z0-9._@-]{1,64}")
REVISION_MAX = 2 ** 31 - 1


class PinFormatError(Exception):
    """A pin or map reference that does not follow the grammar (code pin_format)."""


def _full(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def is_reader_map_id(value):
    return _full(READER_MAP_ID, value)


def is_writer_map_id(value):
    return _full(WRITER_MAP_ID, value)


def is_object_id(value):
    return _full(OBJECT_ID, value)


def is_route_id(value):
    return _full(ROUTE_ID, value)


def is_revision(value):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= REVISION_MAX


def _parse_revision(text):
    if not _full(REVISION, text) or int(text) > REVISION_MAX:
        raise PinFormatError("revision")
    return int(text)


def format_map_ref(map_id, revision, writer=True):
    if not (is_writer_map_id(map_id) if writer else is_reader_map_id(map_id)) or not is_revision(revision):
        raise PinFormatError("map reference")
    return f"{map_id}@{revision}"


def parse_map_ref(text, writer=False):
    if not isinstance(text, str) or text.count("@") != 1:
        raise PinFormatError("map reference")
    map_id, revision = text.split("@")
    if not (is_writer_map_id(map_id) if writer else is_reader_map_id(map_id)):
        raise PinFormatError("map id")
    return map_id, _parse_revision(revision)


class Pin:
    __slots__ = ("map_id", "revision", "route_id", "manifest_sha256", "gameplay_hash", "extra")

    def __init__(self, map_id, revision, route_id, manifest_sha256, gameplay_hash, extra=None):
        self.map_id = map_id
        self.revision = revision
        self.route_id = route_id
        self.manifest_sha256 = manifest_sha256      # "sha256:<hex>"
        self.gameplay_hash = gameplay_hash          # "sha256:<hex>"
        self.extra = dict(extra or {})              # unknown ;key=value pairs, kept but never interpreted

    def __eq__(self, other):
        return isinstance(other, Pin) and self.to_json() == other.to_json() and self.extra == other.extra

    def __repr__(self):
        return f"Pin({self.to_json()!r})"

    def to_json(self):
        return {"gameplayHash": self.gameplay_hash, "manifestSha256": self.manifest_sha256, "mapId": self.map_id,
                "revision": self.revision, "routeId": self.route_id}

    @staticmethod
    def from_json(value, writer=False):
        """A pin from its JSON form; PinFormatError when a field is missing or malformed."""
        if not isinstance(value, dict):
            raise PinFormatError("pin")
        map_id = value.get("mapId")
        revision = value.get("revision")
        route_id = value.get("routeId")
        manifest = value.get("manifestSha256")
        gameplay = value.get("gameplayHash")
        if not (is_writer_map_id(map_id) if writer else is_reader_map_id(map_id)):
            raise PinFormatError("map id")
        if not is_revision(revision) or not is_route_id(route_id):
            raise PinFormatError("revision or route")
        for digest in (manifest, gameplay):
            if not isinstance(digest, str) or not digest.startswith("sha256:") or not _full(HEX64, digest[7:]):
                raise PinFormatError("hash")
        return Pin(map_id, revision, route_id, manifest, gameplay)


def format_compact(pin, writer=True):
    """The one spelling of a pin. Writers refuse map ids that are not lowercase ULIDs."""
    map_ref = format_map_ref(pin.map_id, pin.revision, writer=writer)
    hexes = []
    for digest in (pin.manifest_sha256, pin.gameplay_hash):
        if not isinstance(digest, str) or not digest.startswith("sha256:") or not _full(HEX64, digest[7:]):
            raise PinFormatError("hash")
        hexes.append(digest[7:])
    if not is_route_id(pin.route_id):
        raise PinFormatError("route")
    pairs = dict(pin.extra)
    pairs["route"] = pin.route_id
    for key, value in pairs.items():
        if not _full(PAIR_KEY, key) or not _full(PAIR_VALUE, value):
            raise PinFormatError("pair")
    text = f"{map_ref}:{hexes[0]}:{hexes[1]}" + "".join(f";{k}={pairs[k]}" for k in sorted(pairs, key=str.encode))
    if len(text) > PIN_COMPACT_MAX_CHARS:
        raise PinFormatError("too long")
    return text


def parse_compact(text, writer=False):
    """A Pin from its compact form; PinFormatError on any deviation from the grammar."""
    if not isinstance(text, str) or not text or len(text) > PIN_COMPACT_MAX_CHARS or not text.isascii():
        raise PinFormatError("not a pin")
    head, separator, tail = text.partition(";")
    if not separator:
        raise PinFormatError("no route pair")
    parts = head.split(":")
    if len(parts) != 3:
        raise PinFormatError("expected <mapRef>:<manifest hex>:<gameplay hex>")
    map_id, revision = parse_map_ref(parts[0], writer=writer)
    if not _full(HEX64, parts[1]) or not _full(HEX64, parts[2]):
        raise PinFormatError("hash")
    pairs = {}
    previous = None
    for pair in tail.split(";"):
        key, equals, value = pair.partition("=")
        if not equals or not _full(PAIR_KEY, key) or not _full(PAIR_VALUE, value):
            raise PinFormatError("pair")
        encoded = key.encode()
        if previous is not None and encoded <= previous:
            raise PinFormatError("pairs not sorted or repeated")
        previous = encoded
        pairs[key] = value
    route = pairs.pop("route", None)
    if route is None or not is_route_id(route):
        raise PinFormatError("route")
    return Pin(map_id, revision, route, "sha256:" + parts[1], "sha256:" + parts[2], pairs)
