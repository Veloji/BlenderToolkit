"""Shaping a GPX file into a format v1 source (design_trackA 6.4, and its amendment 1 on the start gate): read the GPX
safely, clean it, decide the loop, choose the frame, fill the heights, resample and smooth, turn the loop to the start
gate the creator chose, refuse a loop shorter than 400 m, and write map.json and route.json.

Same bytes on every platform and Python version (design 6.4 step 7): numbers are parsed from their text to integers
(nanodegrees, millimetres); points are projected by tmfloat; floats meet only +, -, *, /, math.sqrt and round(), in a
fixed order; the smoothing weights are computed in decimal; everything written is an integer first, then exact text.

Step 1, reading:

The GPX is untrusted XML from the internet. It is read with xml.parsers.expat. Python's documentation ("XML
vulnerabilities") says expat 2.4.1 and newer resists the billion laughs and quadratic blowup attacks, external
entities have not been expanded by default since Python 3.7.1, and expat 2.6.0 and newer resists the quadratic runtime
of large tokens. This module does not rely on any of that:
- before expat sees a byte: at most 10 MiB; after an optional UTF-8 byte-order mark and white space the file starts
  with `<?xml` or `<gpx` (the upload's own rule, design 6.1; the mark and the white space are not passed on); an XML
  declaration may name only UTF-8 or US-ASCII, and the parser is created for UTF-8, so the file never chooses another
  decoder;
- every document type declaration stops the parse at its start (gpx_doctype), so no entity, element, attribute list
  or notation is ever declared, nothing is ever fetched, and parameter entity parsing is off as well;
- the whole file is parsed in one Parse(data, True) call, so expat never re-parses an unfinished token;
- a start tag with more than 64 attributes is found in the bytes before expat sees them (expat builds a tag's whole
  attribute table before the start handler runs);
- while parsing: at most 32 levels of elements, 64 attributes of at most 4,096 characters on one element, 1,000
  distinct element names and 1,000 distinct attribute names (expat keeps every name it meets until the parse ends),
  200,000 points; anything else that is not well-formed UTF-8 XML with a gpx root is gpx_not_xml.

Only the attributes lat and lon and the first ele child of each point are read. Names, descriptions, times and
extensions are never read, so no text of the file can reach a source or a report (M16). Numbers are xsd:decimal text
(no exponent, no NaN, no infinity, at most 32 characters) converted exactly to nanodegrees and millimetres; anything
else is None, and the cleaning step drops such points.
"""

import bisect
import math
import re
from decimal import ROUND_FLOOR, Decimal, localcontext
from xml.parsers import expat

from velojimaps import canonjson, distance, hashing, numtext, pin, ridingline, safefs, tmfloat, utm
from velojimaps.canonjson import Raw
from velojimaps.limits import (CREATOR_LENGTH_MAX_MM, CREATOR_LENGTH_MIN_MM, CREATOR_POINTS_MAX, FRAME_EASTING_MAX_MM,
                               FRAME_EASTING_MIN_MM, FRAME_NORTHING_MAX_MM, FRAME_NORTHING_MIN_MM, GPX_ELE_MAX_MM,
                               GPX_ELE_MIN_MM,
                               GPX_ELEVATION_GAP_MAX_MM, GPX_ELEVATION_MISSING_MAX_PERCENT, GPX_EXTENT_LAT_MAX_NDEG,
                               GPX_EXTENT_LON_MAX_NDEG, GPX_LOOP_CLOSE_MM, GPX_MAX_ATTRIBUTE_CHARS, GPX_MAX_ATTRIBUTES,
                               GPX_MAX_BYTES, GPX_MAX_DEPTH, GPX_MAX_NAMES, GPX_MAX_POINTS, GPX_MIN_POINTS,
                               GPX_NUMBER_MAX_CHARS,
                               GPX_SAME_POINT_MM, POINT_SPACING_MIN_MM, SHAPE_PRIVACY_MAX_MM, SHAPE_SMOOTHING_SIGMA_MM,
                               SHAPE_SPACING_MAX_MM, SHAPE_SPACING_MIN_MM, SHAPE_SPACING_STEP_MM, SHAPE_TURN_DEGREES)

SHAPER_NAME = "veloji-gpx-shaper"
SHAPER_VERSION = "1.4.0"            # 1.4.0: the line smoothed over 3 m, not its heights alone.
                                    # 1.3.0 (A11): the line resampled from a place of its own, the start gate its
                                    # nearest point. 1.2.0 (wave 4): the owner's road look. 1.1.0 (step A10): the
                                    # start gate where the creator puts it, the turned loop, 400 m

_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
_DECLARATION = re.compile(rb"<\?xml[ \t\r\n]+version[ \t\r\n]*=[ \t\r\n]*([\"'])1\.[0-9]{1,4}\1"
                          rb"(?:[ \t\r\n]+encoding[ \t\r\n]*=[ \t\r\n]*([\"'])([A-Za-z][A-Za-z0-9._-]{0,39})\2)?"
                          rb"(?:[ \t\r\n]+standalone[ \t\r\n]*=[ \t\r\n]*([\"'])(?:yes|no)\4)?[ \t\r\n]*\?>")
_ENCODINGS = (b"utf-8", b"utf8", b"us-ascii", b"ascii")
# A start tag with more than GPX_MAX_ATTRIBUTES attributes: expat builds a tag's whole attribute table before the start
# handler can count it (a 10 MiB tag holds 1.3 million), so the bytes are searched first. The pattern is XML's own
# grammar of a start tag (names hold no white space, `=`, `<`, `>`, `/` or quotes; a value holds no `<` and no quote
# of its kind), so every tag expat would accept with that many attributes matches; it runs in linear time.
_TOO_MANY_ATTRIBUTES = re.compile(rb"<[^\s=<>/!?\"']+(?:[ \t\r\n]+[^\s=<>/\"']+[ \t\r\n]*=[ \t\r\n]*"
                                  rb"(?:\"[^\"<]*\"|'[^'<]*')){%d}" % (GPX_MAX_ATTRIBUTES + 1))
_SPACE = b" \t\r\n"
_TEXT_SPACE = " \t\r\n"
_DECLARATION_MAX_BYTES = 256
# Every handler of a declaration that only a document type declaration can hold.
_DTD_HANDLERS = ("StartDoctypeDeclHandler", "EntityDeclHandler", "UnparsedEntityDeclHandler", "NotationDeclHandler",
                 "ElementDeclHandler", "AttlistDeclHandler", "ExternalEntityRefHandler", "SkippedEntityHandler")


class Refused(Exception):
    """The GPX cannot be shaped: a code of the issue catalogue (design 6.5) and the numbers of its message."""

    def __init__(self, code, **params):
        super().__init__(code)
        self.code = code
        self.params = params


class _Doctype(Exception):
    pass


class _NotGpx(Exception):
    pass


def round_div(numerator, denominator):
    """numerator / denominator rounded half-even to an integer (denominator > 0)."""
    quotient, rest = divmod(numerator, denominator)
    twice = 2 * rest
    if twice > denominator or (twice == denominator and quotient % 2):
        quotient += 1
    return quotient


def number(text, decimals):
    """The value of a GPX number times 10**decimals, rounded half-even, or None when the text is not a plain decimal
    of at most 32 characters (white space around it is allowed, as xsd:decimal allows)."""
    if text is None:
        return None
    text = text.strip(_TEXT_SPACE)
    if len(text) > GPX_NUMBER_MAX_CHARS or not _DECIMAL.fullmatch(text):
        return None
    negative = text.startswith("-")
    whole, _, fraction = text.lstrip("+-").partition(".")
    digits = int((whole or "0") + fraction)
    shift = decimals - len(fraction)
    value = digits * 10 ** shift if shift >= 0 else round_div(digits, 10 ** (-shift))
    return -value if negative else value


def check_prolog(data):
    """The checks before expat sees a byte: the size, the first bytes and the declared encoding (gpx_not_xml).
    Returns the bytes expat parses: without the byte-order mark and the white space before the first `<`, which the
    upload's rule allows and XML does not allow before a declaration."""
    if len(data) > GPX_MAX_BYTES:
        raise Refused("gpx_not_xml")
    body = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    body = body.lstrip(_SPACE)
    if body.startswith(b"<?xml"):
        end = body.find(b"?>", 0, _DECLARATION_MAX_BYTES)
        match = _DECLARATION.fullmatch(body[:end + 2]) if end >= 0 else None
        if match is None or (match.group(3) is not None and match.group(3).lower() not in _ENCODINGS):
            raise Refused("gpx_not_xml")
    elif not body.startswith(b"<gpx"):
        raise Refused("gpx_not_xml")
    if _TOO_MANY_ATTRIBUTES.search(body):
        raise Refused("gpx_not_xml")
    return body


class GpxPoints:
    """What a GPX holds for the shaper: kind ("trk", "rte" or None), the points as (lat nanodegrees, lon
    nanodegrees, ele millimetres), each value None when it is not a usable number, and how many points were read."""

    __slots__ = ("kind", "points", "count")

    def __init__(self, kind, points, count):
        self.kind = kind
        self.points = points
        self.count = count


class _Reader:
    """expat handlers that keep only the points of the first trk (all its trkseg) and of the first rte."""

    def __init__(self):
        self.stack = []
        self.tracks = 0
        self.routes = 0
        self.track_points = []
        self.route_points = []
        self.count = 0
        self.point = None              # [lat, lon, ele, depth, list it goes to]
        self.ele = None                # the text parts of the point's first ele while it is read
        self.ele_length = 0
        self.ele_depth = 0
        self.ele_seen = False
        # expat keeps every element type and attribute name it has met for the whole parse: at most 1,000 of each.
        self.element_names = set()
        self.attribute_names = set()

    def start(self, name, attributes):
        depth = len(self.stack) + 1
        if depth > GPX_MAX_DEPTH or len(attributes) > GPX_MAX_ATTRIBUTES:
            raise _NotGpx()
        self.element_names.add(name)
        for key, value in attributes.items():
            if len(value) > GPX_MAX_ATTRIBUTE_CHARS:
                raise _NotGpx()
            self.attribute_names.add(key)
        if len(self.element_names) > GPX_MAX_NAMES or len(self.attribute_names) > GPX_MAX_NAMES:
            raise _NotGpx()
        local = name.rpartition(":")[2]
        if depth == 1 and local != "gpx":
            raise _NotGpx()
        self.stack.append(local)
        if depth == 2:
            if local == "trk":
                self.tracks += 1
            elif local == "rte":
                self.routes += 1
        target = None
        if (depth == 4 and local == "trkpt" and self.tracks == 1 and self.stack[1] == "trk"
                and self.stack[2] == "trkseg"):
            target = self.track_points
        elif depth == 3 and local == "rtept" and self.routes == 1 and self.stack[1] == "rte":
            target = self.route_points
        if target is not None:
            self.count += 1
            if self.count > GPX_MAX_POINTS:
                raise _NotGpx()
            self.point = [number(attributes.get("lat"), 9), number(attributes.get("lon"), 9), None, depth, target]
            self.ele_seen = False
        elif self.point is not None and local == "ele" and depth == self.point[3] + 1 and not self.ele_seen:
            self.ele = []
            self.ele_length = 0
            self.ele_depth = depth
            self.ele_seen = True

    def end(self, name):
        depth = len(self.stack)
        self.stack.pop()
        if self.ele is not None and depth == self.ele_depth:
            if self.ele_length <= GPX_NUMBER_MAX_CHARS + 64:
                self.point[2] = number("".join(self.ele), 3)
            self.ele = None
        elif self.point is not None and depth == self.point[3]:
            lat, lon, ele, _, target = self.point
            target.append((lat, lon, ele))
            self.point = None

    def text(self, data):
        if self.ele is not None:
            self.ele_length += len(data)
            if self.ele_length <= GPX_NUMBER_MAX_CHARS + 64:     # longer is no number: never kept
                self.ele.append(data)


def _refuse_declaration(*_):
    raise _Doctype()


def read_gpx(data):
    """The points of a GPX file (bytes), or Refused with gpx_not_xml or gpx_doctype."""
    body = check_prolog(data)
    reader = _Reader()
    parser = expat.ParserCreate(encoding="UTF-8")
    parser.buffer_text = True
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.UseForeignDTD(False)
    for handler in _DTD_HANDLERS:
        setattr(parser, handler, _refuse_declaration)
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.CharacterDataHandler = reader.text
    try:
        parser.Parse(body, True)
    except _Doctype:
        raise Refused("gpx_doctype") from None
    except (_NotGpx, expat.ExpatError):
        raise Refused("gpx_not_xml") from None
    if reader.tracks:
        return GpxPoints("trk", reader.track_points, reader.count)
    if reader.routes:
        return GpxPoints("rte", reader.route_points, reader.count)
    return GpxPoints(None, [], reader.count)


# --- Steps 2 to 7: from the points to a source -------------------------------------------------------------------

NDEG = 10 ** 9
LAT_MIN_NDEG, LAT_MAX_NDEG = -80 * NDEG, 84 * NDEG
LON_MIN_NDEG, LON_MAX_NDEG = -180 * NDEG, 180 * NDEG
ORIGIN_STEP_NDEG = 1_000_000                       # the origin is rounded to 0.001 degree (design 6.4 step 4)
POINTS_FILE = "route.json"
DEFAULT_SPACING_MM = 2000
DEFAULT_PRIVACY_MM = 300_000
SMOOTHING_SIGMA_M = SHAPE_SMOOTHING_SIGMA_MM // 1000
# The road of every creator Route: the default ride zone and pavement, and the owner's road look (wave 4's LEAD_NOTES
# section 3 item 6, the owner's queue row 118): his three maps' levels save RoadThickness (100, 600) cm, so a creator's
# Route gets their slab, a side inset of 1 m and a depth of 6 m (format v1: routes[].road.look in metres; the compiler
# writes them into the manifest in millimetres). map-service's finalize accepts exactly this look in a shaped source.
ROAD_LOOK_MASTER, ROAD_SIDE_INSET_MM, ROAD_DEPTH_MM = "road.slab@1", 1000, 6000
ROAD = {"rideHalfWidthM": Raw("3.6"), "pavementM": Raw("2.4"),
        "look": {"master": ROAD_LOOK_MASTER, "sideInsetM": Raw(numtext.to_text(ROAD_SIDE_INSET_MM, 3)),
                 "depthM": Raw(numtext.to_text(ROAD_DEPTH_MM, 3))}}
_SAME_POINT_SQ_M = (GPX_SAME_POINT_MM * GPX_SAME_POINT_MM) / 1_000_000   # (5 cm)^2 in square metres
_OVERLAP_SLACK_M = 10.0                             # how far beyond twice the ends' distance an overlap is looked for
_COS_TURN = float(utm.sin_cos(SHAPE_TURN_DEGREES, 360)[1])               # cos 20 degrees, correctly rounded
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def decimal_text(value, decimals):
    """An integer in units of 10**-decimals as exact JSON number text, no trailing zeros."""
    return Raw(numtext.to_text(value, decimals))


def make_issue(code, severity, file, at="", **params):
    """An issue of the shaper or the checks: codes, a JSON Pointer and numbers only, never text from a file (M16)."""
    return {"at": at, "code": code, "file": file, "params": params, "severity": severity}


def start_id(map_id):
    """The start gate's object id (DOORS.md D2): an uppercase ULID made of the first 128 bits of SHA-256 over
    "veloji-gpx-shaper/start/<mapId>". The map id is random (D1), so this id is too, and every shape of one map gives
    its start the same id (update_map with gpx keeps the start, design 4.13)."""
    value = int(hashing.sha256_hex(f"{SHAPER_NAME}/start/{map_id}".encode("ascii"))[:32], 16)
    return "".join(_CROCKFORD[(value >> (5 * k)) & 31] for k in range(25, -1, -1))


def _box(values, wrap):
    """(span, centre) of integers, the centre rounded half-even to 0.001 degree. wrap: longitudes, which take the
    shorter way round (a route across 180 degrees); the centre is then normalised to -180..180."""
    low, high = min(values), max(values)
    if wrap and high - low > 180 * NDEG:
        shifted = [v + 360 * NDEG if v < 0 else v for v in values]
        low2, high2 = min(shifted), max(shifted)
        if high2 - low2 < high - low:
            low, high = low2, high2
    centre = round_div(low + high, 2 * ORIGIN_STEP_NDEG) * ORIGIN_STEP_NDEG
    if centre > 180 * NDEG:
        centre -= 360 * NDEG
    return high - low, centre


def _zone(lat_ndeg, lon_ndeg):
    zone = min(60, (lon_ndeg + 180 * NDEG) // (6 * NDEG) + 1)
    return (32600 if lat_ndeg >= 0 else 32700) + zone


def _length(p, q):
    dx, dy = q[3] - p[3], q[4] - p[4]
    return math.sqrt(dx * dx + dy * dy)


def _drop_close(points):
    """Points closer than 5 cm (horizontal) to the previous kept one are dropped."""
    kept = [points[0]]
    for point in points[1:]:
        last = kept[-1]
        dx, dy = point[3] - last[3], point[4] - last[4]
        if dx * dx + dy * dy >= _SAME_POINT_SQ_M:
            kept.append(point)
    return kept


def _cumulative(points):
    out = [0.0]
    for k in range(1, len(points)):
        out.append(out[-1] + _length(points[k - 1], points[k]))
    return out


def _between(p, q, frac):
    """A point on the segment p..q: lat and lon (shorter way round) and ele as integers, east and north as floats."""
    dlon = q[1] - p[1]
    if dlon > 180 * NDEG:
        dlon -= 360 * NDEG
    elif dlon < -180 * NDEG:
        dlon += 360 * NDEG
    lon = p[1] + round(dlon * frac)
    if lon > 180 * NDEG:
        lon -= 360 * NDEG
    elif lon < -180 * NDEG:
        lon += 360 * NDEG
    ele = None if p[2] is None or q[2] is None else p[2] + round((q[2] - p[2]) * frac)
    return (p[0] + round((q[0] - p[0]) * frac), lon, ele, p[3] + (q[3] - p[3]) * frac, p[4] + (q[4] - p[4]) * frac)


def _cut(points, along, low, high):
    """The part of the track from `low` to `high` metres along it, with interpolated end points."""
    i = bisect.bisect_right(along, low) - 1
    j = bisect.bisect_left(along, high)
    first = _between(points[i], points[i + 1], (low - along[i]) / (along[i + 1] - along[i]))
    last = _between(points[j - 1], points[j], (high - along[j - 1]) / (along[j] - along[j - 1]))
    return _drop_close([first] + points[i + 1:j] + [last])


def _cut_overlap(track):
    """The loop of a recording that goes on past where it began (the rider stops the recorder after crossing the start
    again) ends in a stretch over its own beginning, and its closing segment doubles back over that stretch: a U-turn
    and a point exactly where the recording began, which a moved start must not show (amendment 1 section 2.4; review
    G2). Such a track is cut at its place nearest to its first point, when that place lies in its last stretch (at most
    twice the ends' distance plus 10 m before the end, and in the second half of the track) and is at most half as far
    from the first point as the end is. The cut is a point on the track between two of its points; the closing segment
    then joins that place to the first point. A loop whose end comes back towards its start is not changed."""
    gap = _length(track[-1], track[0])
    if gap * 1000 < GPX_SAME_POINT_MM or len(track) < 4:
        return track
    along = _cumulative(track)
    total = along[-1]
    low = max(total / 2, total - (2 * gap + _OVERLAP_SLACK_M))
    first = track[0]
    best = None                                    # (squared distance, segment, fraction)
    k = len(track) - 2
    while k >= 0 and along[k + 1] > low:
        p, q = track[k], track[k + 1]
        dx, dy = q[3] - p[3], q[4] - p[4]
        span = dx * dx + dy * dy
        # only the part of the segment in the last stretch: a segment that starts before it is looked at from where
        # the stretch begins
        least = 0.0 if along[k] >= low else (low - along[k]) / (along[k + 1] - along[k])
        frac = least if span == 0 else min(1.0, max(least, ((first[3] - p[3]) * dx + (first[4] - p[4]) * dy) / span))
        ex, ey = p[3] + dx * frac - first[3], p[4] + dy * frac - first[4]
        near = ex * ex + ey * ey
        if best is None or near < best[0]:
            best = (near, k, frac)
        k -= 1
    if best is None or 4 * best[0] > gap * gap:
        return track
    _, k, frac = best
    if frac >= 1.0:
        return track[:k + 2]
    if frac <= 0.0:
        return track[:k + 1]
    return _drop_close(track[:k + 1] + [_between(track[k], track[k + 1], frac)])


def _fill_heights(points, along, length):
    """Heights in metres for every point of a loop (floats), and the length without heights, in mm.
    A gap runs from the last point with a height before it to the first after it, around the loop; it is filled
    along the distance. Refused gpx_elevation_missing when a gap is longer than 500 m, or when the length without
    heights is more than 20 % of the route. The length without heights is the part of the route nearer to a point
    without a height than to one with a height: a gap less half of its first and of its last segment (so one missing
    point among points 5 m apart counts 5 m, not the 10 m from height to height; A9 review S3)."""
    n = len(points)
    known = [k for k in range(n) if points[k][2] is not None]
    if not known:
        raise Refused("gpx_elevation_missing", p=decimal_text(100, 0))
    heights = [None if p[2] is None else p[2] / 1000 for p in points]

    def segment(k):
        return (along[k + 1] if k + 1 < n else length) - along[k]

    gaps = []
    for index, a in enumerate(known):
        b = known[(index + 1) % len(known)]
        if (b - a) % n == 1:
            continue
        span = length if b == a else (along[b] - along[a]) % length
        gaps.append((a, b, span, span - (segment(a) + segment((b - 1) % n)) / 2))
    length_mm = round(length * 1000)
    total_mm = 0
    longest_mm = 0
    for _, _, span, missing in gaps:
        total_mm += round(missing * 1000)
        longest_mm = max(longest_mm, round(span * 1000))
    if longest_mm > GPX_ELEVATION_GAP_MAX_MM or total_mm * 100 > GPX_ELEVATION_MISSING_MAX_PERCENT * length_mm:
        raise Refused("gpx_elevation_missing", p=decimal_text(min(100, round_div(100 * total_mm, length_mm)), 0))
    for a, b, span, _ in gaps:
        start, end = heights[a], heights[b]
        k = (a + 1) % n
        while k != b:
            heights[k] = start + (end - start) * (((along[k] - along[a]) % length) / span)
            k = (k + 1) % n
    return heights, total_mm


def _corner_candidates(east, north):
    """Indices of the closed polyline (its first point repeated at the end) where it turns by more than 20 degrees."""
    out = []
    for i in range(1, len(east) - 1):
        ux, uy = east[i] - east[i - 1], north[i] - north[i - 1]
        vx, vy = east[i + 1] - east[i], north[i + 1] - north[i]
        if ux * vx + uy * vy < _COS_TURN * math.sqrt(ux * ux + uy * uy) * math.sqrt(vx * vx + vy * vy):
            out.append(i)
    return out


def _spans(along, candidates, spacing):
    """RouteConverter's --keep-shape corners at this spacing, and the number of points of each span between them."""
    quarter = spacing / 4
    total = along[-1]
    corners = [0]
    for i in candidates:
        if along[i] - along[corners[-1]] > quarter and total - along[i] > quarter:
            corners.append(i)
    corners.append(len(along) - 1)
    counts = [max(1, round((along[e] - along[b]) / spacing)) for b, e in zip(corners[:-1], corners[1:])]
    return corners, counts


def _resample(east, north, height, along, corners, counts):
    """Evenly spaced points between the corners, by linear interpolation along the horizontal distance; with each
    point, its distance along the polyline (where it lies on the track)."""
    out_e, out_n, out_h, out_t = [], [], [], []
    j = 0
    for (b, e), count in zip(zip(corners[:-1], corners[1:]), counts):
        step = (along[e] - along[b]) / count
        j = b
        for k in range(count):
            t = along[b] + k * step
            while j < e - 1 and along[j + 1] <= t:
                j += 1
            frac = (t - along[j]) / (along[j + 1] - along[j])
            out_e.append(east[j] + (east[j + 1] - east[j]) * frac)
            out_n.append(north[j] + (north[j + 1] - north[j]) * frac)
            out_h.append(height[j] + (height[j + 1] - height[j]) * frac)
            out_t.append(t)
    return out_e, out_n, out_h, out_t


def gaussian_weights(spacing_mm):
    """The smoothing kernel over samples `spacing_mm` apart: sigma = 10 m / spacing, cut at 4 sigma (as scipy's
    gaussian_filter1d, which GPXtoRoute.py uses), normalised; computed in decimal, then correctly rounded."""
    with localcontext(utm.decimal_context()):
        sigma = Decimal(SHAPE_SMOOTHING_SIGMA_MM) / Decimal(spacing_mm)
        radius = int((4 * sigma + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR))
        raw = [(-(Decimal(k * k)) / (2 * sigma * sigma)).exp() for k in range(-radius, radius + 1)]
        total = Decimal(0)
        for value in raw:
            total += value
        return radius, [float(value / total) for value in raw]


def _smooth(height, spacing_mm):
    radius, weights = gaussian_weights(spacing_mm)
    n = len(height)
    out = []
    for i in range(n):
        acc = 0.0
        for k in range(-radius, radius + 1):
            acc += weights[k + radius] * height[(i + k) % n]
        out.append(acc)
    return out


def _shaped_points(track, along, length, heights, spacing_mm, origin_east, origin_north):
    """Steps 5 and 6 of design 6.4 from the track's first point: resample every `spacing` (raised in 0.5 m steps to
    fit 20,000 points; RouteConverter's --keep-shape corners kept), smooth the heights over 10 m (M17; no terrain fill,
    O37), whole millimetres from the frame's origin, smooth the line over 3 m (ridingline.smooth), points closer than
    10 mm (3D) to the one before dropped, also at the closing. The corners are kept first, so that no point ends more
    than 0.5 m from the track. Returns (points, where each lies along the track in metres, the spacing in mm, how far
    the smoothing moved the line at most in mm)."""
    east = [p[3] for p in track] + [track[0][3]]
    north = [p[4] for p in track] + [track[0][4]]
    height = heights + [heights[0]]
    polyline = along + [length]
    candidates = _corner_candidates(east, north)
    spacing = spacing_mm
    while True:
        corners, counts = _spans(polyline, candidates, spacing / 1000)
        total = 0
        for count in counts:
            total += count
        if total <= CREATOR_POINTS_MAX:
            break
        spacing += SHAPE_SPACING_STEP_MM
        if spacing > SHAPE_SPACING_MAX_MM:
            raise Refused("route_too_many_points")
    xs, ys, zs, ts = _resample(east, north, height, polyline, corners, counts)
    zs = _smooth(zs, spacing)
    line, shifts = ridingline.smooth([(round(x * 1000) - origin_east, round(y * 1000) - origin_north, round(z * 1000))
                                      for x, y, z in zip(xs, ys, zs)])
    points, positions = [], []
    for point, t in zip(line, ts):
        if points:
            last = points[-1]
            de, dn, du = point[0] - last[0], point[1] - last[1], point[2] - last[2]
            if de * de + dn * dn + du * du < POINT_SPACING_MIN_MM * POINT_SPACING_MIN_MM:
                continue
        points.append(point)
        positions.append(t)
    while len(points) > 3:
        de, dn, du = (points[-1][k] - points[0][k] for k in range(3))
        if de * de + dn * dn + du * du >= POINT_SPACING_MIN_MM * POINT_SPACING_MIN_MM:
            break
        points.pop()
        positions.pop()
    if len(points) < 3:
        raise Refused("gpx_too_few_points")
    return points, positions, spacing, max(shifts)


def anchor_of(track):
    """Where the resampling begins (shaper 1.3.0): the most northern point of the cleaned track (the most eastern of
    equals), a place that depends only on the line, never on where the recording or the start gate is."""
    return max(range(len(track)), key=lambda k: (track[k][4], track[k][3]))


def nearest(places, length, at):
    """The index of the point of a loop whose place along it (places, ascending from 0; length the loop's) is nearest
    to `at`, the earlier of two equally near; the loop's first point is also at `length`."""
    k = bisect.bisect_right(places, at) - 1
    after = places[k + 1] if k + 1 < len(places) else length
    if at - places[k] <= after - at:
        return k
    return (k + 1) % len(places)


def turned_to(points, k):
    """The loop's points turned so that point k is the first (amendment 1 section 2.4): the same closed line, the same
    points, only another first point. A closed loop's spline does not depend on where its list begins."""
    return points[k:] + points[:k]


# update_map with gpx (step A11, chain 4a's NOTES section 9 item 1): what a new GPX keeps of the Route it replaces. The
# segments' distances belong to the old line, so they go (map-service lists their ids); everything else is the shape's.
KEPT_ROAD = ("rideHalfWidthM", "pavementM", "rideWidths")
BASE_MAX_BYTES = 1024 * 1024


def exact_tree(tree):
    """A parsed tree with every number as its exact text (Raw), so it is written back exactly as it was."""
    if isinstance(tree, canonjson.Num):
        return Raw(tree.text)
    if isinstance(tree, dict):
        return {key: exact_tree(value) for key, value in tree.items()}
    if isinstance(tree, list):
        return [exact_tree(value) for value in tree]
    return tree


def read_base(data):
    """The base snapshot's map.json (bytes; map-service's own stored file, the shape job's input "base") as a tree for
    shape(keep=...), its numbers as their exact text. ValueError when it is not a creator's source: map-service gave a
    file of another kind, never the creator's fault."""
    if len(data) > BASE_MAX_BYTES:
        raise ValueError("the base map.json is larger than 1 MiB")
    try:
        # read as the compiler reads a source (source.parse_json): U+0000 in a string of extras is kept (review F1)
        tree = canonjson.loads(data, 64, keys_ascii_unique_case=False, reject_null=False, reject_nul=False)
    except canonjson.JsonProblem:
        raise ValueError("the base map.json is not JSON") from None
    if (not isinstance(tree, dict) or not isinstance(tree.get("name"), dict) or not tree["name"]
            or not all(isinstance(v, str) for v in tree["name"].values())
            or not isinstance(tree.get("defaultLocale"), str)
            or not isinstance(tree.get("routes"), list) or len(tree["routes"]) != 1
            or not isinstance(tree["routes"][0], dict) or not isinstance(tree["routes"][0].get("road", {}), dict)
            or not isinstance(tree.get("objects"), list)
            or len([o for o in tree["objects"] if isinstance(o, dict) and o.get("type") == "core.start"]) != 1):
        raise ValueError("the base map.json is not a creator's source")
    return exact_tree(tree)


def _kept(source, base):
    """The shaped source with what a new GPX keeps of its base (KEPT_ROAD, the names, the extras)."""
    source["defaultLocale"] = base["defaultLocale"]
    source["name"] = base["name"]
    base_route = base["routes"][0]
    route = dict(source["routes"][0])
    road = dict(route["road"])
    for member in KEPT_ROAD:
        if member in base_route.get("road", {}):
            road[member] = base_route["road"][member]
    route["road"] = road
    if "extras" in base_route:
        route["extras"] = base_route["extras"]
    source["routes"] = [route]
    if "extras" in base:
        source["extras"] = base["extras"]
    start = next(o for o in base["objects"] if isinstance(o, dict) and o.get("type") == "core.start")
    if "extras" in start:
        source["objects"] = [dict(source["objects"][0], extras=start["extras"])]
    return source


class ShapeResult:
    """The outcome of a shape: result "shaped", "refused" or "failed", the issues, the shaping figures and the files
    (name to bytes; empty unless shaped)."""

    def __init__(self, result, issues, shaping, files=None):
        self.result = result
        self.issues = issues
        self.shaping = shaping
        self.files = files or {}

    @property
    def ok(self):
        return self.result == "shaped"

    def report(self):
        """The shaping report: codes, pointers and numbers only, never text from the GPX (M16)."""
        return {"files": sorted(self.files), "issues": list(self.issues), "result": self.result,
                "shaping": dict(self.shaping)}


# No start distance: with a moved start it would say where the recording began on the turned loop (amendment 1).
SHAPING_KEYS = ("gpxSha256", "shaper", "track", "pointsRead", "pointsUsed", "endsApartM", "trimmedM", "privacyM",
                "spacingM", "elevationSmoothingM", "elevationFilledM", "lineShiftM", "points")


def check_arguments(map_id, name, spacing_mm, privacy_mm, min_route_length_mm=CREATOR_LENGTH_MIN_MM, start_mm=0):
    """ValueError for arguments the caller got wrong (exit 2): they are never the GPX's fault."""
    if not pin.is_writer_map_id(map_id):
        raise ValueError("the map id must be a lowercase ULID")
    if not isinstance(name, str):
        raise ValueError("the name must be text")
    canonjson.dump_string(name)                        # ValueError for a lone surrogate
    if not (isinstance(spacing_mm, int) and SHAPE_SPACING_MIN_MM <= spacing_mm <= SHAPE_SPACING_MAX_MM):
        raise ValueError("the spacing must be 0.5 to 50 m")
    if not (isinstance(privacy_mm, int) and 0 <= privacy_mm <= SHAPE_PRIVACY_MAX_MM):
        raise ValueError("the privacy distance must be 0 to 10,000 m")
    if not (isinstance(min_route_length_mm, int) and not isinstance(min_route_length_mm, bool)
            and 0 <= min_route_length_mm <= CREATOR_LENGTH_MAX_MM):
        raise ValueError("the minimum length must be 0 to 50,000 m")
    if not (isinstance(start_mm, int) and not isinstance(start_mm, bool) and 0 <= start_mm <= CREATOR_LENGTH_MAX_MM):
        raise ValueError("the start must be 0 to 50,000 m")


def shape(data, map_id, name, spacing_mm=DEFAULT_SPACING_MM, privacy_mm=DEFAULT_PRIVACY_MM,
          min_route_length_mm=CREATOR_LENGTH_MIN_MM, start_mm=0, keep=None):
    """Shape GPX bytes into a source (design 6.4). data None: the file was larger than 10 MiB (not read whole).
    min_route_length_mm: a shorter loop is refused with route_too_short (O47; the job passes job.json's
    minRouteLengthM). start_mm: where the start gate is, millimetres along the loop from its first kept point
    (amendment 1; job.json's startAtM; 0, the default, is where the recording began). keep: update_map with gpx, the
    base's map.json as read_base gives it, whose names, road settings and extras the source keeps. ValueError for bad
    arguments;
    never raises for a GPX: a refusal is an issue, a bug of this module "failed" with internal_error (only the
    exception's type is kept)."""
    check_arguments(map_id, name, spacing_mm, privacy_mm, min_route_length_mm, start_mm)
    shaping = dict.fromkeys(SHAPING_KEYS)
    shaping["shaper"] = {"name": SHAPER_NAME, "version": SHAPER_VERSION}
    shaping["privacyM"] = decimal_text(privacy_mm, 3)
    shaping["elevationSmoothingM"] = SMOOTHING_SIGMA_M
    if data is not None:
        shaping["gpxSha256"] = hashing.blob_id(data)
    try:
        if data is None:
            raise Refused("gpx_not_xml")
        return _shape(data, map_id, name, spacing_mm, privacy_mm, min_route_length_mm, start_mm, shaping, keep)
    except Refused as refused:
        return ShapeResult("refused", [make_issue(refused.code, "error", "gpx", **refused.params)], shaping)
    except Exception as error:  # noqa: BLE001 - a bug must reach the caller as a code, not a traceback (M16)
        return ShapeResult("failed", [dict(make_issue("internal_error", "error", ""), detail=type(error).__name__)],
                           shaping)


def shape_file(path, map_id, name, spacing_mm=DEFAULT_SPACING_MM, privacy_mm=DEFAULT_PRIVACY_MM,
               min_route_length_mm=CREATOR_LENGTH_MIN_MM, start_mm=0, keep=None):
    """shape() of a file, read with a bound of 10 MiB (a larger file is refused without being read whole)."""
    check_arguments(map_id, name, spacing_mm, privacy_mm, min_route_length_mm, start_mm)
    try:
        data = safefs.read_bounded(path, GPX_MAX_BYTES)
    except safefs.TooLarge:
        data = None
    return shape(data, map_id, name, spacing_mm, privacy_mm, min_route_length_mm, start_mm, keep)


def _shape(data, map_id, name, spacing_mm, privacy_mm, min_length_mm, start_mm, shaping, keep=None):
    read = read_gpx(data)
    shaping["track"] = read.kind
    shaping["pointsRead"] = read.count

    # Step 2: clean (design 6.4). Latitude -80..84, longitude -180..180, a height within -500..9000 m or none.
    usable = []
    for lat, lon, ele in read.points:
        if (lat is None or lon is None or not LAT_MIN_NDEG <= lat <= LAT_MAX_NDEG
                or not LON_MIN_NDEG <= lon <= LON_MAX_NDEG):
            continue
        if ele is not None and not GPX_ELE_MIN_MM <= ele <= GPX_ELE_MAX_MM:
            ele = None
        usable.append((lat, lon, ele))
    if len(usable) < GPX_MIN_POINTS:
        raise Refused("gpx_too_few_points")
    lat_span, lat_centre = _box([p[0] for p in usable], False)
    lon_span, lon_centre = _box([p[1] for p in usable], True)
    if lat_span > GPX_EXTENT_LAT_MAX_NDEG or lon_span > GPX_EXTENT_LON_MAX_NDEG:
        raise Refused("route_too_long")                 # such a loop is longer than 50 km at any latitude up to 84
    epsg = _zone(lat_centre, lon_centre)
    projector = tmfloat.Projector(epsg)
    track = []
    for lat, lon, ele in usable:
        east, north = projector.forward(lat, lon)
        track.append((lat, lon, ele, east, north))
    track = _drop_close(track)
    if len(track) < GPX_MIN_POINTS:
        raise Refused("gpx_too_few_points")
    shaping["pointsUsed"] = len(track)

    # Step 3: the loop (design 6.4; M15): ends within 50 m, else 300 m cut from each end and then within 50 m.
    apart_mm = round(_length(track[0], track[-1]) * 1000)
    shaping["endsApartM"] = decimal_text(apart_mm, 3)
    trimmed_mm = 0
    if apart_mm > GPX_LOOP_CLOSE_MM:
        along = _cumulative(track)
        privacy_m = privacy_mm / 1000
        if privacy_mm == 0 or along[-1] <= 2 * privacy_m:
            raise Refused("route_not_loop")
        track = _cut(track, along, privacy_m, along[-1] - privacy_m)
        if len(track) < 3 or round(_length(track[0], track[-1]) * 1000) > GPX_LOOP_CLOSE_MM:
            raise Refused("route_not_loop")
        trimmed_mm = privacy_mm
    shaping["trimmedM"] = decimal_text(trimmed_mm, 3)
    track = _cut_overlap(track)                         # a recording that went on past where it began (review G2)
    if len(track) > 1 and _length(track[-1], track[0]) * 1000 < GPX_SAME_POINT_MM:
        track = track[:-1]                              # a recorded loop that ends on its first point

    # Step 4: the frame. The origin is the centre of the kept route's box, rounded to 0.001 degree, and the zone and
    # the hemisphere are the origin's own. The first projection used the box of every point; when the cut moved the
    # centre across the equator or a zone line, the kept points are projected again in the origin's zone.
    _, origin_lat = _box([p[0] for p in track], False)
    _, origin_lon = _box([p[1] for p in track], True)
    if _zone(origin_lat, origin_lon) != epsg:
        epsg = _zone(origin_lat, origin_lon)
        projector = tmfloat.Projector(epsg)
        track = [(lat, lon, ele) + tuple(projector.forward(lat, lon)) for lat, lon, ele, _, _ in track]
    origin_east, origin_north = utm.project(origin_lat, origin_lon, epsg)
    if not (FRAME_EASTING_MIN_MM <= origin_east <= FRAME_EASTING_MAX_MM
            and FRAME_NORTHING_MIN_MM <= origin_north <= FRAME_NORTHING_MAX_MM and utm.in_zone(origin_lon, epsg)):
        raise RuntimeError("the shaper chose a frame the compiler refuses")       # a bug: failed, internal_error
    along = _cumulative(track)
    length = along[-1] + _length(track[-1], track[0])
    if round(length * 1000) > CREATOR_LENGTH_MAX_MM:
        raise Refused("route_too_long")

    # Step 7, first half: heights, filled along the distance (on the whole loop, so they do not depend on the start).
    heights, filled_mm = _fill_heights(track, along, length)
    shaping["elevationFilledM"] = decimal_text(filled_mm, 3)

    # Steps 5 and 7 (shaper 1.3.0): resampled from a place that depends only on the line, its most northern recorded
    # point, and smoothed: the line, whatever the start gate (NOTES section 9 item 3). Before 1.3.0 the loop was
    # resampled from the start gate, so its points depended on where the start was.
    anchor = anchor_of(track)
    line_track, line_heights = track[anchor:] + track[:anchor], heights[anchor:] + heights[:anchor]
    line_along = _cumulative(line_track)
    line_length = line_along[-1] + _length(line_track[-1], line_track[0])
    line, positions, spacing, shift_mm = _shaped_points(line_track, line_along, line_length, line_heights, spacing_mm,
                                                        origin_east, origin_north)
    shaping["spacingM"] = decimal_text(spacing, 3)
    shaping["lineShiftM"] = decimal_text(shift_mm, 3)

    # The default start: the point of the line nearest to the recording's first kept point (amendment 1 section 2.3;
    # at most half the points' spacing from it). Its loop is the one a preview of the default start shows: its km marks
    # count from there, and startAtM counts along it (amendment 1 section 2.2: as the default build's km marks show).
    began = line_along[(len(track) - anchor) % len(track)]
    default = turned_to(line, nearest(positions, line_length, began))
    dist, model_length = distance.dist_mm(default, True)
    if model_length > CREATOR_LENGTH_MAX_MM:
        raise Refused("route_too_long")
    # The shortest Route (O47) before the start, so that a short loop says so whatever start it was given
    if model_length < min_length_mm:
        raise Refused("route_too_short", m=decimal_text(model_length // 1000, 0))

    # Step 3, second half (amendment 1): the start gate is start_mm along that loop, anywhere on it (0 <= start < L):
    # the point of the line nearest to that place, and the loop is turned to it, so the start gate is the first point
    # and no point is added or moved (an added point between two others would bend the spline UE builds through them;
    # NOTES section 9 item 3). The place where the recording began is no point of the line, unless a point of the line
    # happens to lie there, which does not depend on where the recording began. With the default 0, or a start whose
    # nearest point is the default's, the start gate is where the recording began, and the report says so.
    if start_mm >= model_length:
        raise Refused("start_outside_route", m=decimal_text(start_mm // 1000, 0),
                      lengthM=decimal_text(model_length // 1000, 0))
    start = nearest(dist, model_length, start_mm)
    turned = start != 0
    points = turned_to(default, start)

    origin_height = round_div(points[0][2], 1000) * 1000               # whole metres: the start sits near up 0
    points = [(e, n, u - origin_height) for e, n, u in points]
    # Step 6 of design 6.4, the shortest Route (O47), once more on exactly the points written: measured as the
    # compiler measures them, so the compiler's length is this one to the millimetre (design 14 row 60). {m} is
    # rounded down (review V4S-18).
    _, written_length = distance.dist_mm(points, True)
    if written_length < min_length_mm:
        raise Refused("route_too_short", m=decimal_text(written_length // 1000, 0))
    if written_length > CREATOR_LENGTH_MAX_MM:
        raise Refused("route_too_long")
    shaping["points"] = len(points)

    issues = []
    if not turned:
        # Amendment 1 section 2.3: the creator chose no other place, so Claude tells him where the start is. For a
        # recording whose ends were cut (M15) that is the first kept point, trimmedM into the recording (review G1).
        if trimmed_mm:
            issues.append(make_issue("start_at_kept_start", "info", "map.json", "/objects/0/props/atDistM",
                                     m=decimal_text(trimmed_mm, 3)))
        else:
            issues.append(make_issue("start_at_recording_start", "info", "map.json", "/objects/0/props/atDistM"))
    if filled_mm:
        issues.append(make_issue("elevation_gaps_filled", "info", "points", "",
                                 d=decimal_text(round_div(filled_mm, 1000), 0)))
    if spacing > spacing_mm:
        issues.append(make_issue("spacing_raised", "info", "map.json", "/provenance/shapedFrom/spacingM",
                                 s=decimal_text(spacing, 3)))

    source = {
        "sourceFormat": "1.0",
        "defaultLocale": "en",
        "name": {"en": name},
        "frame": {"kind": "utm", "epsg": epsg,
                  "origin": {"latDeg": decimal_text(origin_lat, 9), "lonDeg": decimal_text(origin_lon, 9),
                             "heightM": decimal_text(origin_height, 3)},
                  "heightDatum": "unknown", "horizontalScale": 1},
        "routes": [{"routeId": "main", "points": {"file": POINTS_FILE}, "closedLoop": True,
                    "distanceModel": distance.MODEL, "road": ROAD}],
        "objects": [{"id": start_id(map_id), "type": "core.start", "typeVersion": 1, "routeId": "main",
                     "props": {"atDistM": 0}}],
        "environment": {"preset": "env.day@1"},
        "provenance": {"shapedFrom": {"kind": "gpx", "sha256": shaping["gpxSha256"],
                                      "shaper": {"name": SHAPER_NAME, "version": SHAPER_VERSION},
                                      "spacingM": decimal_text(spacing, 3),
                                      "elevationSmoothingM": SMOOTHING_SIGMA_M,
                                      "trimmedM": decimal_text(trimmed_mm, 3)}},
    }
    if keep is not None:
        source = _kept(source, keep)
    rows = [[decimal_text(e, 3), decimal_text(n, 3), decimal_text(u, 3)] for e, n, u in points]
    points_file = {"format": "veloji.routePoints", "version": 1, "columns": ["eastM", "northM", "upM"], "rows": rows}
    files = {"map.json": canonjson.dumps_pretty(source), POINTS_FILE: canonjson.dumps_pretty(points_file)}
    return ShapeResult("shaped", issues, shaping, files)
