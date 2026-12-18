"""Moving the start gate of a shaped Route (step A11, update_map's moveStartM; design_trackA amendment 1 section 2;
A11_CONTRACT section 2.5; chain 4a's NOTES section 9 item 4).

The input is a stored snapshot: map.json and its points file, as the shaper (or map-service's update_map with a patch)
wrote them, and a distance in whole millimetres, counted from the current start gate along the Route by the distance
model, as the 2D preview's km marks show it ("start at km 2.5" is 2,500 m). The output is the same Route with its
start gate there:

- the start gate goes to the point of the line nearest to that place (at most half the points' spacing from it), and
  the loop is turned to it: the same points, in the same order around the loop, only another first point. No point is
  added, moved or taken out, so the line on the ground stays exactly, also after any number of moves, and no point
  marks an earlier start (shaper 1.3.0 resamples every line from a place of its own, never from a start);
- every height on the ground stays: the frame's origin height becomes the new start's (whole metres, as the shaper
  does it), and every point's height is counted from it;
- every segment gate and ride width stretch stays at its place on the line: the same two points of the loop and the
  same distance after the first of them, with its new distance along the turned loop; the start gate stays at 0;
- everything else of map.json is kept as it is.

Refused (an error issue, nothing written): a distance that is not shorter than the Route (move_outside_route), and a
new start that lies strictly inside a segment's stretch (start_inside_segment, naming the segment: the gates and the
start grid would lie in the timed stretch; the person decides, A11_CONTRACT section 2.5). map-service refuses the
second before any job; this is the second line. What the compiler refuses (a gate nearer than 5 m to the start or in
its start grid) it refuses in the build after this.

The report holds no distance of the move: with the new start it would say where an earlier start was. Same bytes for
the same input on every platform: integers and the frozen distance model only (velojimaps.distance).
"""

import bisect

from velojimaps import canonjson, distance, gpxshape, numtext
from velojimaps.gpxshape import ShapeResult, decimal_text, make_issue
from velojimaps.limits import CREATOR_LENGTH_MAX_MM

MAP_JSON_MAX_BYTES = 1024 * 1024
POINTS_MAX_BYTES = 32 * 1024 * 1024
DEPTH_MAX = 64


class _Refused(Exception):
    def __init__(self, issue):
        super().__init__(issue["code"])
        self.issue = issue


class MoveResult(ShapeResult):
    """A move's outcome: result "moved", "refused" or "failed", the issues and the files (empty unless moved)."""

    @property
    def ok(self):
        return self.result == "moved"

    def report(self):
        """The move's report: codes, pointers and numbers only; no distance of the move."""
        return {"files": sorted(self.files), "issues": list(self.issues), "result": self.result}


def _mm(value):
    """A distance of map.json (exact text, at most three decimals) in whole millimetres."""
    return numtext.scaled(canonjson.Num(value.text, "." not in value.text), 3)


def check_move(move_mm):
    """ValueError for a move the caller got wrong (exit 2): whole millimetres from 0 to 50 km."""
    if not (isinstance(move_mm, int) and not isinstance(move_mm, bool) and 0 <= move_mm <= CREATOR_LENGTH_MAX_MM):
        raise ValueError("the move must be 0 to 50,000 m")


def move(map_json, points_json, move_mm):
    """The snapshot (map.json and points file bytes) with its start gate move_mm along the Route: a MoveResult whose
    result is "moved" (files: map.json and the points file under its own name), "refused" (one error issue) or
    "failed" (internal_error: a snapshot this module cannot read is never the creator's fault)."""
    check_move(move_mm)
    try:
        return _move(map_json, points_json, move_mm)
    except _Refused as refused:
        return MoveResult("refused", [refused.issue], {})
    except Exception as error:  # noqa: BLE001 - a bug or an unreadable snapshot reaches the caller as a code
        return MoveResult("failed", [dict(make_issue("internal_error", "error", ""), detail=type(error).__name__)], {})


def _move(map_json, points_json, move_mm):
    if len(map_json) > MAP_JSON_MAX_BYTES or len(points_json) > POINTS_MAX_BYTES:
        raise ValueError("a snapshot file above its cap")
    # read as the compiler reads a source (source.parse_json): U+0000 in a string of extras is the creator's (review F1)
    tree = gpxshape.exact_tree(canonjson.loads(map_json, DEPTH_MAX, keys_ascii_unique_case=False, reject_null=False,
                                               reject_nul=False))
    route = tree["routes"][0]
    if (len(tree["routes"]) != 1 or route["closedLoop"] is not True or route["distanceModel"] != distance.MODEL):
        raise ValueError("not a creator's closed loop")
    starts = [o for o in tree["objects"] if o["type"] == "core.start"]
    if len(starts) != 1 or _mm(starts[0]["props"]["atDistM"]) != 0:
        raise ValueError("not a turned loop with one start gate at 0")
    points_name = route["points"]["file"]
    points_tree = canonjson.loads(points_json, 8)
    if points_tree["columns"] != ["eastM", "northM", "upM"]:
        raise ValueError("not the shaper's points file")
    rows = [tuple(numtext.scaled(value, 3) for value in row) for row in points_tree["rows"]]
    if any(len(row) != 3 for row in rows) or len(rows) < 3:
        raise ValueError("not the shaper's points file")
    height = _mm(tree["frame"]["origin"]["heightM"])

    # distances as the compiler and the preview's km marks count them: the distance model on the points as stored
    dist, length = distance.dist_mm(rows, True)
    if move_mm >= length:
        raise _Refused(make_issue("move_outside_route", "error", "", m=decimal_text(move_mm // 1000, 0),
                                  lengthM=decimal_text(length // 1000, 0)))
    first = gpxshape.nearest(dist, length, move_mm)
    at = dist[first]
    for index, item in enumerate(tree["objects"]):
        if item["type"] != "core.segment":
            continue
        low, high = _mm(item["props"]["fromDistM"]), _mm(item["props"]["toDistM"])
        if (low < at < high) if low < high else (at > low or at < high):
            raise _Refused(make_issue("start_inside_segment", "error", "map.json", f"/objects/{index}",
                                      a=decimal_text(low, 6), b=decimal_text(high, 6)))
    if first == 0:
        return MoveResult("moved", [], {}, {"map.json": map_json, points_name: points_json})

    # the loop turned to its point `first`, every height on the ground kept, counted from the new start's whole metres
    ground = [(e, n, u + height) for e, n, u in rows]
    turned = gpxshape.turned_to(ground, first)
    new_height = gpxshape.round_div(turned[0][2], 1000) * 1000
    turned = [(e, n, u - new_height) for e, n, u in turned]
    new_dist, new_length = distance.dist_mm(turned, True)
    count = len(rows)

    def moved(value):
        """A distance along the old loop on the turned one: the same line of the loop (two points), the same millimetres
        after its first point (never beyond the line's own length), counted from the new start."""
        d = _mm(value)
        k = bisect.bisect_right(dist, d) - 1
        offset = d - dist[k]
        j = (k - first) % count
        end = new_dist[j + 1] if j + 1 < count else new_length
        out = new_dist[j] + min(offset, max(0, end - new_dist[j] - 1))
        return decimal_text(out - new_length if out >= new_length else out, 3)

    for item in tree["objects"]:
        if item["type"] == "core.segment":
            item["props"]["fromDistM"] = moved(item["props"]["fromDistM"])
            item["props"]["toDistM"] = moved(item["props"]["toDistM"])
    for stretch in route.get("road", {}).get("rideWidths", []):
        stretch["fromDistM"] = moved(stretch["fromDistM"])
        stretch["toDistM"] = moved(stretch["toDistM"])
    tree["frame"]["origin"]["heightM"] = decimal_text(new_height, 3)
    out_rows = [[decimal_text(e, 3), decimal_text(n, 3), decimal_text(u, 3)] for e, n, u in turned]
    points_out = {"format": "veloji.routePoints", "version": 1, "columns": ["eastM", "northM", "upM"], "rows": out_rows}
    return MoveResult("moved", [], {}, {"map.json": canonjson.dumps_pretty(tree),
                                         points_name: canonjson.dumps_pretty(points_out)})
