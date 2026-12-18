"""The route profile blob vrp@1 (ROUTE_PROFILE.md): writer and reader.

The reader decides only with integer comparisons and runs the passes of section 4.2 in order; the first failing step
decides. P0 size, P1 header, P2 structure and newer content (only update_required codes, apart from the walk), P3
layout and values (only corrupt codes). It never raises on input: read() always returns a ReadResult.

Bounds: the input is at most 4 MiB (checked first); every count is checked against the payload length before any
array is read, so memory stays proportional to the file; every loop is linear in the file size.
"""

import re
import struct

from velojimaps import codes
from velojimaps.limits import (FRAME_EASTING_MAX_MM, FRAME_EASTING_MIN_MM, FRAME_NORTHING_MAX_MM,
                               FRAME_NORTHING_MIN_MM, HEIGHT_DATUM_MAX_CHARS, HORIZONTAL_MAX_MM, LENGTH_MAX_MM,
                               NAME_BYTES_MAX, NAME_BYTES_MIN, NAME_LOCALE_MAX, NAME_LOCALE_MIN, PAVEMENT_MAX_MM,
                               PAVEMENT_MIN_MM, POINT_SPACING_MIN_MM, POINTS_MAX, POINTS_MIN_CLOSED, POINTS_MIN_OPEN,
                               PROFILE_MAX_BYTES, PROFILE_OBJECTS_MAX, RIDE_HALF_WIDTH_MAX_MM, RIDE_HALF_WIDTH_MIN_MM,
                               RIDE_WIDTH_MAX_MM, RIDE_WIDTH_MIN_MM, ROUTE_ID_MAX_CHARS, SCALE_MAX_PPB, SCALE_MIN_PPB,
                               SEGMENTS_MAX, STEERING_RANGES, TYPE_KEY_MAX_CHARS, UP_MAX_MM)
from velojimaps.records import (FILE_HEADER, FRAME, MAGIC, NAME, OBJECT, POINTS, RECORD_HEADER, RIDE_WIDTHS, ROUTE,
                                STEERING, Record, gameplay_hash, segment_geometry_hash)

FORMAT = "vrp@1"
OPEN_ROUTE_CAPABILITY = "vrp.openroute@1"
CLIENT_CAPABILITIES = frozenset({"core.segment@1", "core.start@1", "vrp@1"})   # the Step 1 build (D19)

# Known record types at version 1 and their role (flags bit 0) in v1 (section 3.3).
KNOWN_ROLES = {FRAME: 0, ROUTE: 1, POINTS: 1, RIDE_WIDTHS: 1, STEERING: 1, OBJECT: 1, NAME: 0}
KNOWN_VERSION = 1
SINGLETONS = {FRAME: (0, 1), ROUTE: (1, 1), POINTS: (1, 1), RIDE_WIDTHS: (0, 1), STEERING: (1, 1), NAME: (0, 1)}

# Known object types and the size of their props (section 3.9).
OBJECT_PROPS = {(b"core.start", 1): 4, (b"core.segment", 1): 8}
START, SEGMENT = "core.start", "core.segment"

TYPE_KEY = re.compile(rb"[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)+")
OBJECT_ID = re.compile(rb"[0-7][0-9A-HJKMNP-TV-Z]{25}")
ROUTE_ID_BYTES = re.compile(rb"[a-z][a-z0-9-]*")
DATUM = re.compile(rb"[A-Za-z0-9._-]+")
LOCALE = re.compile(rb"[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}|[0-9]{3}))?(?:-(?:[a-z0-9]{5,8}|[0-9][a-z0-9]{3}))*")

STEERING_NAMES = tuple(name for name, _, _ in STEERING_RANGES)
DEFAULT_STEERING = {"gapMm": 500, "lookAheadTimeMs": 1500, "lookAheadMinMm": 5000, "returnRateMilliDegPerM": 20000,
                    "returnMaxAngleMilliDeg": 20000, "referenceBehindMm": 1000, "referenceAheadMm": 3000,
                    "referenceAheadTimeMs": 400}

_FRAME_FIXED = struct.Struct("<IIqqqqqi")   # epsg, reserved, easting, northing, lat, lon, scale, height: 52 bytes
_ROUTE_FIXED = struct.Struct("<HBBIIII")    # routeIndex, closedLoop, hasRideWidths, N, L, halfWidth, pavement: 20
_ARRAY_HEAD = struct.Struct("<HHI")         # routeIndex, reserved, N
_STEERING = struct.Struct("<HH8i")
_OBJECT_HEAD = struct.Struct("<HHB")        # routeIndex, typeVersion, typeKeyLength at offset 26


class Frame:
    __slots__ = ("epsg", "easting_mm", "northing_mm", "lat_nanodeg", "lon_nanodeg", "scale_ppb", "height_mm",
                 "datum")

    def __init__(self, epsg, easting_mm, northing_mm, lat_nanodeg, lon_nanodeg, scale_ppb, height_mm, datum):
        self.epsg = epsg
        self.easting_mm = easting_mm
        self.northing_mm = northing_mm
        self.lat_nanodeg = lat_nanodeg
        self.lon_nanodeg = lon_nanodeg
        self.scale_ppb = scale_ppb
        self.height_mm = height_mm
        self.datum = datum

    def as_tuple(self):
        return (self.epsg, self.easting_mm, self.northing_mm, self.lat_nanodeg, self.lon_nanodeg, self.scale_ppb,
                self.height_mm, self.datum)

    def __eq__(self, other):
        return isinstance(other, Frame) and self.as_tuple() == other.as_tuple()

    def __repr__(self):
        return f"Frame{self.as_tuple()!r}"


class Obj:
    """A profile object: its id, type key and version, and its props (ints for known types, raw bytes otherwise)."""

    __slots__ = ("id", "type_key", "type_version", "props")

    def __init__(self, id, type_key, type_version, props):
        self.id = id
        self.type_key = type_key
        self.type_version = type_version
        self.props = props

    def __repr__(self):
        return f"Obj({self.id!r}, {self.type_key!r}, {self.type_version}, {self.props!r})"


class Profile:
    """The content of one route's profile, in the profile's own units (mm, ms, millidegrees)."""

    def __init__(self, route_id, closed_loop, east, north, up, dist_mm, length_mm, widths, ride_half_width_mm,
                 pavement_mm, steering, objects, frame=None, name=None):
        self.route_id = route_id
        self.closed_loop = closed_loop
        self.east, self.north, self.up = east, north, up
        self.dist_mm = dist_mm
        self.length_mm = length_mm
        self.widths = widths                    # None, or (left list, right list)
        self.ride_half_width_mm = ride_half_width_mm
        self.pavement_mm = pavement_mm
        self.steering = steering                # dict in STEERING_NAMES
        self.objects = objects                  # list of Obj
        self.frame = frame                      # Frame or None
        self.name = name                        # (locale str, UTF-8 bytes) or None

    @property
    def point_count(self):
        return len(self.east)


# --- Writer -----------------------------------------------------------------------------------------------------

def _align(value, to):
    return (value + to - 1) // to * to


def _ints(fmt_char, values):
    return struct.pack(f"<{len(values)}{fmt_char}", *values)


def frame_payload(frame):
    datum = frame.datum.encode("ascii")
    return (_FRAME_FIXED.pack(frame.epsg, 0, frame.easting_mm, frame.northing_mm, frame.lat_nanodeg,
                              frame.lon_nanodeg, frame.scale_ppb, frame.height_mm)
            + struct.pack("<B", len(datum)) + datum)


def object_payload(obj):
    key = obj.type_key.encode("ascii")
    head = obj.id.encode("ascii") + _OBJECT_HEAD.pack(0, obj.type_version, len(key)) + key
    head += b"\x00" * (_align(len(head), 4) - len(head))
    props = obj.props if isinstance(obj.props, (bytes, bytearray)) else _ints("i", list(obj.props))
    return head + bytes(props)


def profile_records(profile, sort_objects=True):
    """The records of a profile in canonical order (sorted by type; objects by id)."""
    n = profile.point_count
    route_id = profile.route_id.encode("ascii")
    out = []
    if profile.frame is not None:
        out.append(Record(FRAME, 1, 0, frame_payload(profile.frame)))
    out.append(Record(ROUTE, 1, 1, _ROUTE_FIXED.pack(0, 1 if profile.closed_loop else 0,
                                                     1 if profile.widths is not None else 0, n, profile.length_mm,
                                                     profile.ride_half_width_mm, profile.pavement_mm)
                      + struct.pack("<B", len(route_id)) + route_id))
    out.append(Record(POINTS, 1, 1, _ARRAY_HEAD.pack(0, 0, n) + _ints("i", profile.east) + _ints("i", profile.north)
                      + _ints("i", profile.up) + _ints("i", profile.dist_mm)))
    if profile.widths is not None:
        left, right = profile.widths
        out.append(Record(RIDE_WIDTHS, 1, 1, _ARRAY_HEAD.pack(0, 0, n) + _ints("i", left) + _ints("i", right)))
    out.append(Record(STEERING, 1, 1, _STEERING.pack(0, 0, *(profile.steering[k] for k in STEERING_NAMES))))
    objects = sorted(profile.objects, key=lambda o: o.id.encode("ascii")) if sort_objects else profile.objects
    for obj in objects:
        out.append(Record(OBJECT, 1, 1, object_payload(obj)))
    if profile.name is not None:
        locale = profile.name[0].encode("ascii")
        text = bytes(profile.name[1])
        out.append(Record(NAME, 1, 0, struct.pack("<B", len(locale)) + locale + struct.pack("<H", len(text)) + text))
    return out


def assemble(records, format_major=1, format_minor=0, header_extra=b"", header_size=None, record_count=None,
             header_flags=0, file_size=None):
    """A profile file from records. The keyword arguments exist so the fixture generator can write broken files;
    with their defaults the result is canonical: zero reserved fields, zero padding, exact sizes."""
    body = bytearray()
    size_of_header = 32 + len(header_extra) if header_size is None else header_size
    for record in records:
        body += RECORD_HEADER.pack(record.type, record.version, record.flags, record.reserved16,
                                   len(record.payload), record.reserved32)
        body += record.payload
        start_of_record = size_of_header + len(body)
        padding = record.padding if record.padding else b"\x00" * (_align(start_of_record, 8) - start_of_record)
        body += padding
    total = size_of_header + len(body)
    header = FILE_HEADER.pack(MAGIC, format_major, format_minor, size_of_header,
                              len(records) if record_count is None else record_count, header_flags,
                              total if file_size is None else file_size)
    data = header + header_extra
    if len(data) < size_of_header:
        data += b"\x00" * (size_of_header - len(data))
    return bytes(data[:size_of_header] if header_size is not None and header_size < len(data) else data) + bytes(body)


def encode(profile, format_minor=0, header_extra=b""):
    return assemble(profile_records(profile), format_minor=format_minor, header_extra=header_extra)


# --- Reader -----------------------------------------------------------------------------------------------------

class ReadResult:
    __slots__ = ("outcome", "profile", "records", "gameplay_hash", "segment_hashes", "detail")

    def __init__(self, outcome, profile=None, records=(), gameplay_hash=None, segment_hashes=None, detail=""):
        self.outcome = outcome
        self.profile = profile
        self.records = records
        self.gameplay_hash = gameplay_hash
        self.segment_hashes = segment_hashes or {}
        self.detail = detail


class _Fail(Exception):
    def __init__(self, outcome, detail=""):
        super().__init__(detail)
        self.outcome = outcome
        self.detail = detail


def _corrupt(code, detail=""):
    raise _Fail(codes.corrupt(code), detail)


def _update(code, detail=""):
    raise _Fail(codes.update_required(code), detail)


def read(data, capabilities=CLIENT_CAPABILITIES):
    """Read a profile. capabilities: the reader's content capabilities (only vrp.openroute@1 matters here)."""
    try:
        return _read(bytes(data), frozenset(capabilities))
    except _Fail as failure:
        return ReadResult(failure.outcome, detail=failure.detail)


def _read(data, capabilities):
    # P0. Size, before anything is read.
    if len(data) > PROFILE_MAX_BYTES:
        _corrupt("profile_size")
    # P1. Header.
    if len(data) < 32 or data[:8] != MAGIC:
        _corrupt("profile_header", "magic")
    _, major, _minor, header_size, record_count, header_flags, file_size = FILE_HEADER.unpack_from(data, 0)
    if major != 1:
        _update("profile_format")
    if header_size % 8 or not 32 <= header_size <= len(data):
        _corrupt("profile_header", "headerSize")
    if file_size != len(data) or file_size % 8:
        _corrupt("profile_header", "fileSize")
    if header_flags != 0:
        _corrupt("profile_header", "headerFlags")

    # P2 a. Walk the records.
    records = []
    offset = header_size
    while offset < len(data):
        if offset + RECORD_HEADER.size > len(data):
            _corrupt("profile_bounds", "record header past the end")
        rtype, version, flags, res16, length, res32 = RECORD_HEADER.unpack_from(data, offset)
        start = offset + RECORD_HEADER.size
        end = start + length
        padded = _align(end, 8)
        if padded > len(data):
            _corrupt("profile_bounds", "payload past the end")
        records.append(Record(rtype, version, flags, data[start:end], offset, res16, res32, data[end:padded]))
        offset = padded
    if len(records) != record_count:
        _corrupt("profile_bounds", "recordCount")

    # P2 b. Newer content, record by record in file order.
    skipped = set()
    live = []
    for record in records:
        payload = record.payload
        if record.type not in KNOWN_ROLES:
            if record.flags & 1:
                _update("record_gameplay_unknown")
            skipped.add(record)
            continue
        if record.version != KNOWN_VERSION or record.flags & 0xFFFE:
            if record.flags & 1:
                _update("record_version")
            skipped.add(record)
            continue
        live.append(record)
        if record.type in (ROUTE, POINTS, RIDE_WIDTHS, STEERING) and len(payload) >= 2:
            if struct.unpack_from("<H", payload, 0)[0] != 0:
                _update("route_count", "routeIndex of ROUTE, POINTS, RIDE_WIDTHS or STEERING")
        if record.type == OBJECT and len(payload) >= 28 and struct.unpack_from("<H", payload, 26)[0] != 0:
            _update("route_count", "OBJECT routeIndex")
        if (record.type == ROUTE and len(payload) >= 3 and payload[2] == 0
                and OPEN_ROUTE_CAPABILITY not in capabilities):
            _update("route_open")
        if record.type == OBJECT and len(payload) >= 31:
            key_length = payload[30]
            if len(payload) >= 31 + key_length:
                key = payload[31:31 + key_length]
                type_version = struct.unpack_from("<H", payload, 28)[0]
                # ROUTE_PROFILE.md 4.2 P2 b.5: newer content only when the whole typeKey is in the payload, its length
                # is 1-64, it matches the grammar of 3.9, typeVersion is at least 1 and the pair is unknown. Anything
                # else is never written (3.9), so it goes on to P3, where _layout refuses it (profile_value).
                if (1 <= key_length <= TYPE_KEY_MAX_CHARS and TYPE_KEY.fullmatch(key) and type_version >= 1
                        and (key, type_version) not in OBJECT_PROPS):
                    _update("object_type")
    # P2 c. One ROUTE record per profile.
    if sum(1 for r in live if r.type == ROUTE) > 1:
        _update("route_count", "a second ROUTE record")

    # P3. Layout and values; only corrupt from here on.
    parsed = _layout(live)
    _roles(live)
    _order(records, live)
    _padding_and_reserved(records, live, parsed)
    profile, name_skipped = _values(live, parsed, capabilities)
    if name_skipped:
        skipped.add(name_skipped)

    segment_hashes = {}
    for record in live:
        if record.type == OBJECT and parsed[id(record)]["type_key"] == SEGMENT:
            segment_hashes[parsed[id(record)]["id"]] = segment_geometry_hash(live, record)
    outcome = codes.load(f"record:0x{r.type:04x}" for r in skipped)
    return ReadResult(outcome, profile, records, gameplay_hash(records), segment_hashes)


def _layout(live):
    """Payload lengths against each layout (profile_bounds); returns the decoded fields per record."""
    parsed = {}
    for record in live:
        p = record.payload
        n = len(p)
        if record.type == FRAME:
            if n < 53 or n != 53 + p[52]:
                _corrupt("profile_bounds", "FRAME length")
            fields = _FRAME_FIXED.unpack_from(p, 0)
            parsed[id(record)] = {"fixed": fields, "datum": p[53:]}
        elif record.type == ROUTE:
            if n < 21 or n != 21 + p[20]:
                _corrupt("profile_bounds", "ROUTE length")
            parsed[id(record)] = {"fixed": _ROUTE_FIXED.unpack_from(p, 0), "route_id": p[21:]}
        elif record.type in (POINTS, RIDE_WIDTHS):
            if n < 8:
                _corrupt("profile_bounds", "array header")
            _, reserved, count = _ARRAY_HEAD.unpack_from(p, 0)
            columns = 4 if record.type == POINTS else 2
            if n != 8 + 4 * columns * count:      # checked before any array is read
                _corrupt("profile_bounds", "array length")
            arrays = [list(struct.unpack_from(f"<{count}i", p, 8 + 4 * count * c)) for c in range(columns)]
            parsed[id(record)] = {"reserved": reserved, "count": count, "arrays": arrays}
        elif record.type == STEERING:
            if n != _STEERING.size:
                _corrupt("profile_bounds", "STEERING length")
            values = _STEERING.unpack_from(p, 0)
            parsed[id(record)] = {"reserved": values[1], "values": dict(zip(STEERING_NAMES, values[2:]))}
        elif record.type == OBJECT:
            if n < 31:
                _corrupt("profile_bounds", "OBJECT header")
            key_length = p[30]
            if n < 31 + key_length:
                _corrupt("profile_bounds", "OBJECT typeKey")
            key = p[31:31 + key_length]
            type_version = struct.unpack_from("<H", p, 28)[0]
            if not 1 <= key_length <= TYPE_KEY_MAX_CHARS or not TYPE_KEY.fullmatch(key) or type_version < 1:
                _corrupt("profile_value", "OBJECT typeKey or typeVersion")
            props_size = OBJECT_PROPS[(key, type_version)]   # anything else was refused in P2
            props_at = _align(31 + key_length, 4)
            if n != props_at + props_size:
                _corrupt("profile_bounds", "OBJECT props length")
            parsed[id(record)] = {"id_bytes": p[:26], "id": p[:26].decode("latin-1"),
                                  "type_key": key.decode("ascii"), "type_version": type_version,
                                  "align": p[31 + key_length:props_at],
                                  "props": struct.unpack_from(f"<{props_size // 4}i", p, props_at)}
        elif record.type == NAME:
            if n < 1 or n < 1 + p[0] + 2:
                _corrupt("profile_bounds", "NAME header")
            locale_length = p[0]
            name_length = struct.unpack_from("<H", p, 1 + locale_length)[0]
            if n != 3 + locale_length + name_length:
                _corrupt("profile_bounds", "NAME length")
            parsed[id(record)] = {"locale": p[1:1 + locale_length], "name": p[3 + locale_length:]}
    return parsed


def _roles(live):
    for record in live:
        if (record.flags & 1) != KNOWN_ROLES[record.type]:
            _corrupt("profile_role")


def _order(records, live):
    # ROUTE_PROFILE.md 3.2 and 4.2 P3: every record, skipped or not, is in order of type, then version (both
    # non-decreasing); the counts of 3.3 and the order of object ids hold over the records read.
    previous = (-1, -1)
    for record in records:
        if (record.type, record.version) < previous:
            _corrupt("profile_order", "records not sorted by type and version")
        previous = (record.type, record.version)
    counts = {}
    for record in live:
        counts[record.type] = counts.get(record.type, 0) + 1
    for rtype, (low, high) in SINGLETONS.items():
        if not low <= counts.get(rtype, 0) <= high:
            _corrupt("profile_order", "record multiplicity")
    previous_id = None
    for record in live:
        if record.type == OBJECT:
            object_id = record.payload[:26]
            if previous_id is not None and object_id <= previous_id:
                _corrupt("profile_order", "object ids not strictly increasing")
            previous_id = object_id


def _padding_and_reserved(records, live, parsed):
    # ROUTE_PROFILE.md 4.2 P3 and 4.3: the padding and the record header's reserved fields of every record, skipped or
    # not; OBJECT alignment bytes and the reserved fields inside payloads of the records read.
    for record in records:
        if any(record.padding):
            _corrupt("profile_padding")
    for record in live:
        if record.type == OBJECT and any(parsed[id(record)]["align"]):
            _corrupt("profile_padding", "OBJECT alignment bytes")
    for record in records:
        if record.reserved16 or record.reserved32:
            _corrupt("profile_reserved", "record header")
    for record in live:
        fields = parsed[id(record)]
        if record.type == FRAME and fields["fixed"][1] != 0:
            _corrupt("profile_reserved", "FRAME")
        if record.type in (POINTS, RIDE_WIDTHS, STEERING) and fields["reserved"] != 0:
            _corrupt("profile_reserved")


def _values(live, parsed, capabilities):
    """Section 4.4, in its order: ranges first, then the squared distances, then the objects, then FRAME."""
    by_type = {}
    for record in live:
        by_type.setdefault(record.type, []).append(record)
    route = parsed[id(by_type[ROUTE][0])]
    _, closed, has_widths, n, length, half_width, pavement = route["fixed"]
    route_id = route["route_id"]
    points = parsed[id(by_type[POINTS][0])]
    widths_record = by_type.get(RIDE_WIDTHS)
    steering = parsed[id(by_type[STEERING][0])]["values"]
    objects = [parsed[id(r)] for r in by_type.get(OBJECT, [])]

    # 1. Ranges.
    if closed not in (0, 1) or has_widths not in (0, 1):
        _corrupt("profile_value", "closedLoop or hasRideWidths")
    if not (POINTS_MIN_CLOSED if closed else POINTS_MIN_OPEN) <= n <= POINTS_MAX:
        _corrupt("profile_value", "point count")
    if length > LENGTH_MAX_MM:
        _corrupt("profile_value", "length")
    if not RIDE_HALF_WIDTH_MIN_MM <= half_width <= RIDE_HALF_WIDTH_MAX_MM:
        _corrupt("profile_value", "rideHalfWidthMm")
    if not PAVEMENT_MIN_MM <= pavement <= PAVEMENT_MAX_MM:
        _corrupt("profile_value", "pavementMm")
    if not 1 <= len(route_id) <= ROUTE_ID_MAX_CHARS or not ROUTE_ID_BYTES.fullmatch(route_id):
        _corrupt("profile_value", "routeId")
    if points["count"] != n:
        _corrupt("profile_value", "POINTS count")
    east, north, up, dist = points["arrays"]
    if any(abs(v) > HORIZONTAL_MAX_MM for v in east) or any(abs(v) > HORIZONTAL_MAX_MM for v in north):
        _corrupt("profile_value", "east or north")
    if any(abs(v) > UP_MAX_MM for v in up):
        _corrupt("profile_value", "up")
    if (widths_record is not None) != bool(has_widths):
        _corrupt("profile_value", "RIDE_WIDTHS presence")
    widths = None
    if widths_record is not None:
        w = parsed[id(widths_record[0])]
        if w["count"] != n:
            _corrupt("profile_value", "RIDE_WIDTHS count")
        left, right = w["arrays"]
        if any(not RIDE_WIDTH_MIN_MM <= v <= RIDE_WIDTH_MAX_MM for v in left + right):
            _corrupt("profile_value", "ride width")
        widths = (left, right)
    for name, low, high in STEERING_RANGES:
        if not low <= steering[name] <= high:
            _corrupt("profile_value", "steering")
    for obj in objects:
        if not OBJECT_ID.fullmatch(obj["id_bytes"]):
            _corrupt("profile_value", "object id")
        props = obj["props"]
        if obj["type_key"] == START:
            (at,) = props
            if not (0 <= at < length if closed else 0 <= at <= length):
                _corrupt("profile_value", "start position")
        else:
            start, finish = props
            if closed:
                if not (0 <= start < length and 0 <= finish < length and start != finish):
                    _corrupt("profile_value", "segment position on a loop")
            elif not 0 <= start < finish <= length:
                _corrupt("profile_value", "segment position on an open route")
    if any(d > length for d in dist):
        _corrupt("profile_value", "distMm beyond the length")

    # 2. Spacing and distances, with every intermediate value within 64 bits by the ranges above. The chord rule
    # allows 2 mm: the millimetre rounding of both ends (at most 1 mm) and the model's own shortfall (at most 0.09 mm
    # within D23's limits, ROUTE_PROFILE.md 3.6), so no compiled route can fail it.
    min_square = POINT_SPACING_MIN_MM * POINT_SPACING_MIN_MM
    if dist[0] != 0:
        _corrupt("profile_value", "distMm[0]")
    for i in range(n - 1):
        de, dn, du = east[i + 1] - east[i], north[i + 1] - north[i], up[i + 1] - up[i]
        chord = de * de + dn * dn + du * du
        step = dist[i + 1] - dist[i]
        if chord < min_square:
            _corrupt("profile_value", "points closer than 10 mm")
        if step <= 0:
            _corrupt("profile_value", "distMm not increasing")
        if (step + 2) * (step + 2) < chord:
            _corrupt("profile_value", "distMm step shorter than its chord")
    if closed:
        de, dn, du = east[0] - east[-1], north[0] - north[-1], up[0] - up[-1]
        chord = de * de + dn * dn + du * du
        step = length - dist[-1]
        if chord < min_square:
            _corrupt("profile_value", "loop closes on a point closer than 10 mm")
        if step <= 0:
            _corrupt("profile_value", "loop length not beyond the last point")
        if (step + 2) * (step + 2) < chord:
            _corrupt("profile_value", "closing interval shorter than its chord")
    elif length != dist[-1]:
        _corrupt("profile_value", "open route length")

    # 3. Objects.
    if len(objects) > PROFILE_OBJECTS_MAX:
        _corrupt("profile_value", "too many objects")
    if sum(1 for o in objects if o["type_key"] == START) != 1:
        _corrupt("profile_value", "exactly one start")
    if sum(1 for o in objects if o["type_key"] == SEGMENT) > SEGMENTS_MAX:
        _corrupt("profile_value", "more than 64 segments")

    # 4. FRAME.
    frame = None
    if FRAME in by_type:
        f = parsed[id(by_type[FRAME][0])]
        epsg, _, easting, northing, lat, lon, scale, height = f["fixed"]
        datum = f["datum"]
        if not (32601 <= epsg <= 32660 or 32701 <= epsg <= 32760):
            _corrupt("profile_value", "epsg")
        if not FRAME_EASTING_MIN_MM <= easting <= FRAME_EASTING_MAX_MM:
            _corrupt("profile_value", "originEastingMm")
        if not FRAME_NORTHING_MIN_MM <= northing <= FRAME_NORTHING_MAX_MM:
            _corrupt("profile_value", "originNorthingMm")
        if not SCALE_MIN_PPB <= scale <= SCALE_MAX_PPB:
            _corrupt("profile_value", "horizontalScalePpb")
        if not 1 <= len(datum) <= HEIGHT_DATUM_MAX_CHARS or not DATUM.fullmatch(datum):
            _corrupt("profile_value", "heightDatum")
        frame = Frame(epsg, easting, northing, lat, lon, scale, height, datum.decode("ascii"))

    # NAME: cosmetic. Its lengths and locale are checked like any field; a name that is not UTF-8 skips the record.
    name = None
    name_skipped = None
    if NAME in by_type:
        record = by_type[NAME][0]
        fields = parsed[id(record)]
        locale, text = fields["locale"], fields["name"]
        if not NAME_LOCALE_MIN <= len(locale) <= NAME_LOCALE_MAX or not LOCALE.fullmatch(locale):
            _corrupt("profile_value", "NAME locale")
        if not NAME_BYTES_MIN <= len(text) <= NAME_BYTES_MAX:
            _corrupt("profile_value", "NAME length")
        try:
            text.decode("utf-8")
            name = (locale.decode("ascii"), bytes(text))
        except UnicodeDecodeError:
            name_skipped = record

    profile = Profile(route_id.decode("ascii"), bool(closed), east, north, up, dist, length, widths, half_width,
                      pavement, steering,
                      [Obj(o["id"], o["type_key"], o["type_version"], tuple(o["props"])) for o in objects],
                      frame, name)
    return profile, name_skipped


def dump(result):
    """A JSON-ready description of a read, for people (mapc dump / inspect). Never hashed, never loaded."""
    out = {"outcome": result.outcome.to_json()}
    if result.records:
        out["records"] = [{"type": f"0x{r.type:04x}", "version": r.version, "flags": r.flags,
                           "payloadLength": len(r.payload)} for r in result.records]
    p = result.profile
    if p is not None:
        out["gameplayHash"] = result.gameplay_hash
        out["route"] = {"routeId": p.route_id, "closedLoop": p.closed_loop, "pointCount": p.point_count,
                        "lengthMm": p.length_mm, "rideHalfWidthMm": p.ride_half_width_mm,
                        "pavementMm": p.pavement_mm, "hasRideWidths": p.widths is not None}
        out["steering"] = dict(p.steering)
        out["objects"] = [{"id": o.id, "type": f"{o.type_key}@{o.type_version}", "props": list(o.props),
                           **({"segmentGeometryHash": result.segment_hashes[o.id]}
                              if o.id in result.segment_hashes else {})} for o in p.objects]
        if p.frame is not None:
            f = p.frame
            out["frame"] = {"epsg": f.epsg, "originEastingMm": f.easting_mm, "originNorthingMm": f.northing_mm,
                            "originLatNanoDeg": f.lat_nanodeg, "originLonNanoDeg": f.lon_nanodeg,
                            "horizontalScalePpb": f.scale_ppb, "originHeightMm": f.height_mm,
                            "heightDatum": f.datum}
        if p.name is not None:
            out["name"] = {"locale": p.name[0], "text": p.name[1].decode("utf-8")}
        out["points"] = [[p.east[i], p.north[i], p.up[i], p.dist_mm[i]] + (
            [p.widths[0][i], p.widths[1][i]] if p.widths else []) for i in range(p.point_count)]
    return out
