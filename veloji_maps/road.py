"""The riding line and the ride widths of the open map (api.smooth_route and api.fit_ride_widths).

A rider pressed against the edge of the road is held at the ride width from the line and turned as the line turns. So a
kink in the line jolts the view, and a ride width that is not the asphalt's is an edge the rider cannot see.
"""

import bisect
import hashlib
import math

import bpy
import numpy as np

from velojimaps import analysis, mapdoc, ridingline
from velojimaps.limits import CREATOR_RIDE_WIDTH_MAX_MM, CREATOR_RIDE_WIDTH_MIN_MM, RIDE_WIDTH_RAMP_MM_PER_M

from . import scene, view
from . import scene_visual as sv

ROAD = "mat.road@1"
PLACES = 12                        # the places a result lists
LIMIT_M = CREATOR_RIDE_WIDTH_MAX_MM / 1000
MARGIN_MAX_M = 5.0
JOINT_M = 0.01                     # the cut is this wide to each side: meshes that meet are joined to a hair
HOLE_M = 0.30                      # a gap in the mesh narrower than this is no edge
LEVEL_M = 1.0                      # asphalt farther than this above or below the line is another road
OFF_ROAD_M = 1.0                   # a line farther than this from any asphalt is off the road
FLAT = 0.7                         # the sides of a slab and kerbs are steeper than 45 degrees
USUAL_M = 100.0                    # the usual width of a place: the median this far before and after it
WIDER_M = 0.5                      # asphalt this much wider than usual is a side road or a car park
UNUSED_M = 0.5
OUTSIDE_M = 0.05
LONGER_MM, LONGER_PART = 1000, 1000   # MapService keeps a segment's leaderboard while its length changes by less than
                                   # a metre or a thousandth (Segments/SegmentShape.cs). It leaves the widths out
SAME_MM, RAMP_MM = 10, 50          # widths this close are one width; a ramp grows by more than this
STEEP = .8                         # and at this share of the steepest rate at least: a road that widens is slower
SMOOTHED = "veloji_smoothed_sha256"
NAME_THEM = "Select the road's own meshes, or name them with objects=[...]"


def _failure(code, fix):
    return {"ok": False, "error": code, "fix": fix}


def _points(arrays):
    return list(zip(*(arrays[key] for key in scene.INT_KEYS)))


# Smoothing the line

def mark_smoothed(route):
    """Remember this line as smoothed. Smoothing it again would only take its corners farther from the drawn road."""
    route["properties"][SMOOTHED] = _line_sha256(route["points"])


def is_smoothed(route):
    return route["properties"].get(SMOOTHED) == _line_sha256(route["points"])


def _line_sha256(arrays):
    """The same for the line on the map wherever it starts, whichever way it is ridden and however high it lies."""
    places = np.array([arrays[key] for key in scene.INT_KEYS[:2]], dtype="<i4").T
    return hashlib.sha256(places[np.lexsort(places.T[::-1])].tobytes()).hexdigest()


def _new_leaderboards(doc, before, after):
    """How many timed segments get longer or shorter by more than the service allows."""
    moved, count = _mover(before, after), 0
    for marker in doc["VLJ_Markers"]:
        props = marker["properties"]
        if props["veloji_type"] == "segment":
            start, end = props["veloji_from_mm"], props["veloji_to_mm"]
            old, new = (end - start) % before[1], (moved(end) - moved(start)) % after[1]
            count += abs(new - old) > max(LONGER_MM, old / LONGER_PART)
    return count


def smooth_route(doc, apply):
    """The result of the call; with apply also the doc and the distances kept on the scenery are those of the smoothed
    line."""
    route = doc["VLJ_Route"]
    arrays = route["points"]
    if not route["cyclic"]:
        return _failure("route_open_not_supported", "close the route into a loop first")
    points = _points(arrays)
    before = view.distances(arrays, True)
    kinks, _ = analysis.kinks(points, True)
    smoothed, shifts = (points, [0]) if is_smoothed(route) else ridingline.smooth(points)
    after = view.distances(dict(arrays, **_arrays(smoothed)), True)
    left, _ = analysis.kinks(smoothed, True)
    long, long_left = (sum(pieces for _, _, pieces in found) for found in (kinks, left))
    if long_left >= long:                          # nothing moves for nothing
        apply, left, long_left, shifts, count = False, kinks, long, [0], 0
        notices = [{"code": "corners_stay", "message": "smoothing takes none of these kinks away and the line stays as "
                    "it is: move its points there onto a rounder curve in Edit Mode, then call v.sync_route()"}
                   if kinks else {"code": "line_is_smooth", "message": "the line has no kinks and stays as it is"}]
    else:
        count, notices = _new_leaderboards(doc, before, after), []
        if count:
            notices.append({"code": "segments_changed", "message": f"{count} timed segment{'s' * (count > 1)} will be "
                            "shorter or longer by more than 1 m. That starts a new leaderboard once this version is "
                            "published. The publication review names the segments"})
        if _road_objects(route["properties"], None)[0]:
            notices.append({"code": "compare_road", "message": "the drawn road stays where it is: once the line is "
                            "smoothed, compare them with v.fit_ride_widths()"})
    out = {"applied": bool(apply), "kinksBefore": len(kinks), "kinksAfter": len(left),
           "kinksLengthM": {"before": long * ridingline.MARK_MM // 1000, "after": long_left * ridingline.MARK_MM // 1000},
           "kinksLeft": [{"atM": round((after if apply else before)[0][k] / 1000), "degrees": tenths / 10}
                         for k, tenths, _ in sorted(left)[:PLACES]],
           "largestShiftM": max(shifts) / 1000, "p99ShiftM": sorted(shifts)[len(shifts) * 99 // 100] / 1000,
           "segmentsChanged": count, "notices": notices}
    if apply:
        arrays.update(_arrays(smoothed))
        route["properties"]["veloji_route_sha256"] = mapdoc.route_sha256(arrays)
        mark_smoothed(route)
        _keep_places(doc, _mover(before, after))
    return out


def _arrays(points):
    return {key: [p[c] for p in points] for c, key in enumerate(scene.INT_KEYS)}


def _mover(before, after):
    """A distance along the route, counted on the moved line: the same millimetres after the same point."""
    (dist, length), (new_dist, new_length) = before, after

    def moved(at):
        if at >= length:
            return new_length
        k = bisect.bisect_right(dist, at) - 1
        end = new_dist[k + 1] if k + 1 < len(new_dist) else new_length
        return new_dist[k] + min(at - dist[k], max(0, end - new_dist[k] - 1))

    return moved


def _keep_places(doc, moved):
    def ranges(owner, key):
        if owner.get(key):
            owner[key] = [[moved(a), moved(b)] for a, b in scene.plain(owner[key])]

    for marker in doc["VLJ_Markers"]:
        props = marker["properties"]
        for key in ("veloji_at_mm", "veloji_from_mm", "veloji_to_mm"):
            if key in props:
                props[key] = moved(props[key])
    ranges(doc["VLJ_Route"]["properties"], "veloji_hidden_road_mm")
    ranges(doc["VLJ_Map"].get("veloji_scenery", {}), "shownMm")
    for name in scene.VISUAL:
        for obj in sv._objects(name):
            ranges(obj, "veloji_need_mm")


# The widths of the drawn road

def _road_objects(props, names):
    """([(object, the slots whose faces are road, None for all)], guessed): the named meshes; else those with the road
    material; else, where the app's own road is hidden, the ground that covers it. That is a guess: a road is often
    drawn on a wider ribbon of ground."""
    meshes = [o for o in sv._objects("VLJ_Scenery") if o.type == "MESH"]
    if names is not None:
        return [(o, None) for o in meshes if o.name in names], False
    meshes = [o for o in meshes if not o.get("veloji_lod_from_mm", 0)]
    slots = [(o, [k for k, s in enumerate(o.material_slots) if s.material and s.material.get("veloji_material") == ROAD])
             for o in meshes]
    painted = [(o, own) for o, own in slots if own]
    if painted or not props.get("veloji_hidden_road_mm"):
        return painted, False
    return [(o, None) for o in meshes if o.get("veloji_ground", False)], True


def _triangles(objects):
    """The corners (triangles, 3, xyz) in metres of the faces a rider can ride on."""
    out = []
    graph = bpy.context.evaluated_depsgraph_get()
    for obj, slots in objects:
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.data
        mesh.calc_loop_triangles()
        corners = sv._array(mesh.loop_triangles, "vertices", 3, np.int32)
        if slots is not None:
            corners = corners[np.isin(sv._array(mesh.loop_triangles, "material_index", dtype=np.int32), slots)]
        matrix = np.array(evaluated.matrix_world, dtype=np.float64)
        places = sv._array(mesh.vertices, "co", 3) @ matrix[:3, :3].T + matrix[:3, 3]
        out.append(places[corners])
    corners = np.concatenate(out)
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    return corners[np.abs(normal[:, 2]) > FLAT * np.linalg.norm(normal, axis=1)]


def _least(corners):
    """The least of each triangle's three corners, leaving nan out: numpy's own min is slow along so short an axis."""
    return np.fmin(np.fmin(corners[:, 0], corners[:, 1]), corners[:, 2])


def _most(corners):
    return np.fmax(np.fmax(corners[:, 0], corners[:, 1]), corners[:, 2])


def _across(corners, place, ahead):
    """(left, right): how far the asphalt goes to each side of `place`, square to the way ahead, in metres; None where
    there is none under the line."""
    along = (corners[:, :, 0] - place[0]) * ahead[0] + (corners[:, :, 1] - place[1]) * ahead[1]
    # Two meshes that meet on a line without width would leave a crack there: their corners differ by micrometres
    cut = (_least(along) <= JOINT_M) & (_most(along) >= -JOINT_M)
    if not cut.any():
        return None
    along, corners = along[cut], corners[cut]
    side = (corners[:, :, 1] - place[1]) * ahead[0] - (corners[:, :, 0] - place[0]) * ahead[1]
    up = corners[:, :, 2] - place[2]
    way, across, climb = (np.roll(values, -1, axis=1) - values for values in (along, side, up))
    # The part of each edge inside the cut, from `enter` to `leave` of its way; nan where it has none
    level = np.abs(way) < 1e-9
    steps = np.where(level, 1.0, way)
    one, other = (-JOINT_M - along) / steps, (JOINT_M - along) / steps
    enter = np.where(level, 0.0, np.maximum(np.minimum(one, other), 0.0))
    leave = np.where(level, 1.0, np.minimum(np.maximum(one, other), 1.0))
    outside = (enter > leave) | (level & (np.abs(along) > JOINT_M))
    enter[outside] = leave[outside] = np.nan
    ends = np.concatenate([side + part * across for part in (enter, leave)], axis=1)
    ups = np.concatenate([up + part * climb for part in (enter, leave)], axis=1)
    low = np.fmin(_least(ends[:, :3]), _least(ends[:, 3:]))
    high = np.fmax(_most(ends[:, :3]), _most(ends[:, 3:]))
    nearest = np.argmin(np.where(np.isnan(ends), np.inf, np.abs(ends)), axis=1)
    keep = np.abs(ups[np.arange(len(ups)), nearest]) <= LEVEL_M        # nan, for a corner alone, is left out
    if not keep.any():
        return None
    order = np.argsort(low[keep])
    low, high = low[keep][order], np.maximum.accumulate(high[keep][order])
    first = np.flatnonzero(np.concatenate(([True], low[1:] - high[:-1] >= HOLE_M)))
    low, high = low[first], high[np.concatenate((first[1:] - 1, [len(high) - 1]))]
    away = np.maximum(np.maximum(low, -high), 0)
    best = int(np.argmin(away))
    return (float(high[best]), float(-low[best])) if away[best] <= OFF_ROAD_M else None


def _asphalt(arrays, closed, corners):
    """(points, left and right) in metres; nan where the line is off the road."""
    points = np.array(_points(arrays), dtype=np.float64) / 1000
    count = len(points)
    index = np.arange(count)
    after = (index + 1) % count if closed else np.minimum(index + 1, count - 1)
    before = (index - 1) % count if closed else np.maximum(index - 1, 0)
    ahead = points[after, :2] - points[before, :2]
    turns = np.linalg.norm(ahead, axis=1) < .001                # there and back on the same road: the way on from here
    ahead[turns] = points[after[turns], :2] - points[turns, :2]
    ahead /= np.maximum(np.linalg.norm(ahead, axis=1), 1e-9)[:, None]
    out = np.full((count, 2), np.nan)
    reach = LIMIT_M + MARGIN_MAX_M

    def fill(corners, first, last, sizes):
        """The points first to last - 1 from the triangles near them, near ever shorter stretches."""
        low, high = points[first:last].min(axis=0) - reach, points[first:last].max(axis=0) + reach
        for axis in (0, 1):
            corners = corners[(_most(corners[:, :, axis]) >= low[axis]) & (_least(corners[:, :, axis]) <= high[axis])]
        if sizes:
            for start in range(first, last, sizes[0]):
                fill(corners, start, min(last, start + sizes[0]), sizes[1:])
            return
        for k in range(first, last):
            found = _across(corners, points[k], ahead[k])
            if found is not None:
                out[k] = found

    fill(corners, 0, count, (512, 64, 8))
    return out


def _usual(asphalt, dist, length, closed):
    """The asphalt without side roads and car parks: where it is much wider than the median of its surroundings, that
    median."""
    on = np.flatnonzero(~np.isnan(asphalt[:, 0]))
    at, widths = np.array(dist)[on] / 1000, asphalt[on]
    laps = (-1, 0, 1) if closed else (0,)
    around = np.concatenate([at + lap * length / 1000 for lap in laps])
    widths = np.concatenate([widths] * len(laps))
    out = asphalt.copy()
    for k, low, high in zip(on, np.searchsorted(around, at - USUAL_M), np.searchsorted(around, at + USUAL_M)):
        usual = np.median(widths[low:high], axis=0)
        out[k] = np.where(asphalt[k] > usual + WIDER_M, usual, asphalt[k])
    return out


def _runs(flags, closed):
    """(first, last) index of every run of true flags; one across a loop's seam has first > last."""
    on = [int(k) for k in np.flatnonzero(flags)]
    runs = []
    for k in on:
        if runs and runs[-1][1] == k - 1:
            runs[-1][1] = k
        else:
            runs.append([k, k])
    if closed and len(runs) > 1 and runs[0][0] == 0 and runs[-1][1] == len(flags) - 1:
        runs[0][0] = runs.pop()[0]
    return runs


def _metres(dist, first, last):
    return {"fromM": round(dist[first] / 1000), "toM": round(dist[last] / 1000)}


def _places(excess, limit, dist, closed):
    """The stretches where excess (points, left and right, metres) is above limit: the largest in route order, and how
    many are left out."""
    found = []
    for side, name in enumerate(("left", "right")):
        for first, last in _runs(excess[:, side] > limit, closed):
            own = excess[first:last + 1, side] if first <= last else \
                np.concatenate((excess[first:, side], excess[:last + 1, side]))
            found.append(dict(_metres(dist, first, last), side=name, m=round(float(own.max()), 2)))
    found.sort(key=lambda p: -p["m"])
    return sorted(found[:PLACES], key=lambda p: p["fromM"]), max(0, len(found) - PLACES)


def _sides(values):
    left, right = np.nanmedian(values, axis=0)
    return {"left": round(float(left), 2), "right": round(float(right), 2)}


def fit_ride_widths(doc, objects, margin_m, apply):
    """The ride widths against the drawn road; with apply also the doc has the widths that fit it."""
    route = doc["VLJ_Route"]
    arrays, props, closed = route["points"], route["properties"], bool(route["cyclic"])
    if (type(margin_m) not in (int, float) or not 0 <= margin_m <= MARGIN_MAX_M
            or (objects is not None and (not isinstance(objects, (list, tuple)) or not objects
                                         or not all(isinstance(name, str) for name in objects)))):
        return _failure("invalid_argument", f"pass a list of mesh names and a margin of 0 to {MARGIN_MAX_M:.0f} m")
    bpy.context.view_layer.update()
    road, guessed = _road_objects(props, objects)
    if objects is not None and len(road) < len(set(objects)):
        return _failure("object_not_found", "name mesh objects in VLJ_Scenery")
    if not road:
        return _failure("road_not_found", "no mesh has mat.road@1. " + NAME_THEM + ". A map without a road mesh needs "
                        "no fit: the app draws its road from the ride widths")
    if guessed and apply:
        return _failure("road_guessed", "no mesh has mat.road@1, and the ground under the road may be wider. " + NAME_THEM)
    asphalt = _asphalt(arrays, closed, _triangles(road))
    if np.isnan(asphalt).all():
        return _failure("road_not_found", "these meshes have no face under the line. " + NAME_THEM)
    if np.nanmedian(asphalt, axis=0).max() >= LIMIT_M:
        return _failure("road_has_no_edge", "these meshes go on beside the road. " + NAME_THEM)
    dist, length = view.distances(arrays, closed)
    asphalt = _usual(asphalt, dist, length, closed)
    now = [arrays.get(key) or [props["veloji_half_width_mm"]] * len(dist) for key in scene.WIDTH_KEYS]
    ride = np.array(now, dtype=np.float64).T / 1000
    off = np.isnan(asphalt[:, 0])
    gaps = [_metres(dist, first, last) for first, last in _runs(off, closed)]
    out = {"applied": False, "objects": [o.name for o, _ in road][:PLACES], "asphaltM": _sides(asphalt),
           "rideM": _sides(ride), "offRoad": gaps[:PLACES]}
    if len(gaps) > PLACES:
        out["offRoadOmitted"] = len(gaps) - PLACES

    def compare(ride):
        for name, excess, limit in (("outside", ride - asphalt, OUTSIDE_M), ("unused", asphalt - ride, UNUSED_M)):
            out[name], omitted = _places(excess, limit, dist, closed)
            out.pop(name + "Omitted", None)
            if omitted:
                out[name + "Omitted"] = omitted

    compare(ride)
    notices = []
    if guessed:
        notices.append({"code": "road_guessed", "message": "no mesh has mat.road@1, so this is the ground under the "
                        "road, which may be wider. " + NAME_THEM})
    near, omitted = _places(CREATOR_RIDE_WIDTH_MIN_MM / 1000 - asphalt, OUTSIDE_M, dist, closed)
    if near:
        out["nearEdge"] = near
        notices.append({"code": "line_near_edge", "message": "the line runs less than 1 m from the edge of the asphalt "
                        "in nearEdge, and a ride width is at least 1 m, so the ride edge stays outside there: move the "
                        "line's points towards the middle of the road in Edit Mode, call v.sync_route() and fit again. "
                        "Where the asphalt is narrower than 2 m, widen its mesh instead"})
        if omitted:
            out["nearEdgeOmitted"] = omitted
    if notices:
        out["notices"] = notices
    if not apply:
        return out
    fitted = []
    for side, old in enumerate(now):
        wanted = [old[k] if off[k] else min(CREATOR_RIDE_WIDTH_MAX_MM, max(
            CREATOR_RIDE_WIDTH_MIN_MM, math.floor((asphalt[k, side] - margin_m) * 1000))) for k in range(len(dist))]
        fitted.append(ridingline.ramped(wanted, ridingline.ways_between(dist, length, closed)))
    changed = sum(1 for old, new in zip(zip(*now), zip(*fitted)) if old != new)
    compare(np.array(fitted).T / 1000)
    out.update(applied=changed > 0, pointsChanged=changed, fittedM=_sides(np.array(fitted).T / 1000))
    if changed:
        arrays.update(zip(scene.WIDTH_KEYS, fitted))
        props.update(veloji_widths_mode=True, veloji_route_sha256=mapdoc.route_sha256(arrays))
    return out


# Painting them by hand

def ramps_left(widths, dist, length, start, end, width):
    """(from, to) in mm of the road that stays narrower than `width` beside the stretch start to end just painted, where
    that is the ramp of an earlier width: it widens from the stretch on, as steeply as a ramp, until it is as wide, or as
    wide as the road beside it. None beside a road that is hardly narrower, is narrower anyway or widens by itself."""
    count = len(widths)
    first, last = bisect.bisect_left(dist, start), bisect.bisect_left(dist, end) - 1

    def narrow(k, step):
        begin = found = None
        for _ in range(count):
            k = (k + step) % count
            if widths[k] >= width - SAME_MM:
                return None if begin is None or width - widths[begin] <= RAMP_MM else found
            if found is None:
                begin = k
            elif widths[k] - widths[found] < STEEP * RIDE_WIDTH_RAMP_MM_PER_M * ((dist[k] - dist[found]) * step % length) / 1000:
                return found if widths[found] > widths[begin] + RAMP_MM else None
            found = k
        return None

    before, after = narrow(first, -1), narrow(last % count, 1)
    if before is None and after is None:
        return None
    return dist[first % count if before is None else before], dist[last % count if after is None else after]
