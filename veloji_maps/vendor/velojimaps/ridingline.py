"""The line a rider follows: the curve the game draws through the route's points, smoothed so that no kink turns the
rider's view, and ride widths that change over ramps.

A rider who presses against the edge of the road gets exactly the line's direction in every frame, at the ride width's
distance from it. So a kink in the line and a step in the width both reach the rider as a jolt.

- marks(points, closed): a place every 2 m along the curve, for the check of kinks (analysis.py).
- smooth(points): a loop's points on the smoothed line, and how far each moved. A Gaussian of 3 m along the line, by
  true distance, so the spacing of the points does not matter and the seam of the loop is a place like any other. No
  point moves more than 0.5 m: a bend too tight for that (a street corner, a hairpin) gets a smaller share of the
  smoothing, and the share changes by 4 % a metre around it, so the limit itself makes no new kink. Such a bend keeps
  its jolt, and the check reports it.
- ramped(values, ways) and paint(...): widths that change by at most 4 cm a metre, the narrower always winning.

The same result on every platform and Python version, as the shaper needs: the curve is computed in integers; the
weights come from decimal; floats meet only +, -, *, /, math.sqrt and round(), in a fixed order; the results are
integers. Offsets are taken from the point itself, so neither the place on Earth nor the first point changes a result.
"""

import bisect
import functools
import itertools
import math
from decimal import Decimal, localcontext

from velojimaps import utm
from velojimaps.limits import RIDE_WIDTH_RAMP_MM_PER_M, SHAPE_LINE_SHIFT_MAX_MM, SHAPE_LINE_SIGMA_MM

MARK_MM = 2_000                    # the pieces the kink check compares
_CUT_MM = 1_500                    # the curve between two points is smoothed in cuts of at most this
_WEIGHT_MM = 10                    # the weights' table has a row every 10 mm
_BITS = 10                         # a place between two points is a whole number of 1/1024 parts
_ONE = 1 << _BITS                  # and places on the curve are whole numbers of 1/1024 mm


def _curves(points, closed):
    """The curve from each point to the next as whole coefficients, east and north: the Catmull-Rom spline of the
    distance model (distance.py), whose tangent at a point is half the way from the point before to the one after."""
    n = len(points)

    def point(k):
        if closed:
            return points[k % n]
        if k < 0:                                      # beyond an open end: the tangent there is the first piece's
            return tuple(2 * a - b for a, b in zip(points[0], points[1]))
        if k == n:
            return tuple(2 * a - b for a, b in zip(points[-1], points[-2]))
        return points[k]

    def coefficients(before, a, b, after):
        return after - before + 3 * (a - b), 2 * before - 5 * a + 4 * b - after, b - before, 2 * a

    around = [point(k) for k in range(-1, n + 2 if closed else n + 1)]
    return [(coefficients(before[0], a[0], b[0], after[0]), coefficients(before[1], a[1], b[1], after[1]))
            for before, a, b, after in zip(around, around[1:], around[2:], around[3:])]


def _place(curve, part):
    """East and north (1/1024 mm) at `part` 1/1024 of the way along a curve's parameter."""
    (a, b, c, d), (e, f, g, h) = curve
    return ((((a * part + (b << _BITS)) * part + (c << 2 * _BITS)) * part + (d << 3 * _BITS)) >> 2 * _BITS + 1,
            (((e * part + (f << _BITS)) * part + (g << 2 * _BITS)) * part + (h << 3 * _BITS)) >> 2 * _BITS + 1)


def _apart(p, q):
    de, dn = q[0] - p[0], q[1] - p[1]
    return math.isqrt(de * de + dn * dn)


def _cuts(points, curves, step):
    """The curve cut at every point and at most every `step` mm in between: (piece, part, place) of each cut."""
    out = []
    n = len(points)
    for i, curve in enumerate(curves):
        here = points[i]
        out.append((i, 0, (here[0] << _BITS, here[1] << _BITS)))
        count = -(-_apart(here, points[(i + 1) % n]) // step)
        for k in range(1, count):
            part = _ONE * k // count
            out.append((i, part, _place(curve, part)))
    return out


def marks(points, closed):
    """[(place, index)] about every 2 m along the curve: the place in 1/1024 mm, and the index of the nearest point.
    On a loop the pieces go round evenly, the last ending at the first mark; an open line ends with a mark."""
    curves = _curves(points, closed)
    cuts = _cuts(points, curves, MARK_MM)
    last = len(curves) - 1
    cuts.append((last, _ONE, _place(curves[last], _ONE)))
    run = [0]
    run.extend(itertools.accumulate(_apart(a, b) for (_, _, a), (_, _, b) in zip(cuts, cuts[1:])))
    count = max(1, (run[-1] // _ONE + MARK_MM // 2) // MARK_MM)
    out = []
    k = 0
    for j in range(count if closed else count + 1):
        at = run[-1] * j // count
        while k < len(cuts) - 2 and run[k + 1] <= at:
            k += 1
        i, part, _ = cuts[k]
        end = cuts[k + 1][1] or _ONE                   # the next cut may be the next piece's first
        part += (end - part) * (at - run[k]) // max(1, run[k + 1] - run[k])
        out.append((_place(curves[i], part), (i + (part >= _ONE // 2)) % len(points)))
    return out


@functools.lru_cache(maxsize=1)
def _weights():
    """The Gaussian every 10 mm up to 4 sigma, computed in decimal, then correctly rounded."""
    with localcontext(utm.decimal_context()):
        double = 2 * Decimal(SHAPE_LINE_SIGMA_MM) ** 2
        return [float((-(Decimal(k * _WEIGHT_MM) ** 2) / double).exp())
                for k in range(4 * SHAPE_LINE_SIGMA_MM // _WEIGHT_MM + 1)]


def _mean_offsets(cuts, gaps, centres):
    """From each cut of `centres` to the Gaussian mean of the loop around it, in mm: every cut weighs by its distance
    along the curve and by the length it stands for. The innermost loop runs half a million times on the longest route."""
    n = len(cuts)
    weights = _weights()
    row, half = _WEIGHT_MM * _ONE, _WEIGHT_MM * _ONE // 2
    end = row * len(weights) - half
    before = gaps[-1:] + gaps[:-1]
    stands_for = [a + b for a, b in zip(before, gaps)]
    easts, norths = [cut[2][0] for cut in cuts], [cut[2][1] for cut in cuts]
    out = []
    for centre in centres:
        east, north = easts[centre], norths[centre]
        total = weights[0] * stands_for[centre]
        de = dn = 0.0
        for step, steps in ((1, gaps), (-1, before)):
            k, away = centre, steps[centre]
            while away < end:
                k += step
                if k == n or k == -n:                  # round the loop's seam; back from 0 is -1, the last cut
                    k = 0
                weight = weights[(away + half) // row] * stands_for[k]
                total += weight
                de += weight * (easts[k] - east)
                dn += weight * (norths[k] - north)
                away += steps[k]
        out.append((de / total / _ONE, dn / total / _ONE))
    return out


def smooth(points):
    """(the points of a loop on its smoothed line, how far each moved in mm); points and results (east, north, up) in
    whole mm. The heights stay."""
    cuts = _cuts(points, _curves(points, True), _CUT_MM)
    gaps = [_apart(a[2], b[2]) for a, b in zip(cuts, cuts[1:] + cuts[:1])]
    ways = [0] * len(points)
    for (i, _, _), gap in zip(cuts, gaps):
        ways[i] += gap
    offsets = _mean_offsets(cuts, gaps, [k for k, (_, part, _) in enumerate(cuts) if part == 0])
    shares = []
    for de, dn in offsets:
        size = round(math.sqrt(de * de + dn * dn))
        shares.append(min(1000, 1000 * SHAPE_LINE_SHIFT_MAX_MM // max(1, size)))
    shares = ramped(shares, [way // _ONE for way in ways])
    out, shifts = [], []
    for point, (de, dn), share in zip(points, offsets, shares):
        de, dn = round(de * share / 1000), round(dn * share / 1000)
        out.append((point[0] + de, point[1] + dn) + tuple(point[2:]))
        shifts.append(round(math.sqrt(de * de + dn * dn)))
    return out, shifts


def ways_between(dist, length, closed):
    """The way from each point to the next, from the distances of the points; on a loop also from the last to the
    first."""
    return [b - a for a, b in zip(dist, dist[1:])] + ([length - dist[-1]] if closed else [])


def _rise(way):
    return RIDE_WIDTH_RAMP_MM_PER_M * way // 1000


def ramped(values, ways):
    """The highest values that nowhere pass the given ones and change by at most 40 a metre (4 cm of width). ways: as
    ways_between; as many as values on a loop, one fewer on an open line."""
    out = list(values)
    n = len(out)
    laps = 2 if len(ways) == n else 1
    for k in range(1, laps * n):
        out[k % n] = min(out[k % n], out[(k - 1) % n] + _rise(ways[(k - 1) % n]))
    for k in range(laps * n - 2, -1, -1):
        out[k % n] = min(out[k % n], out[(k + 1) % n] + _rise(ways[k % n]))
    return out


def paint(widths, dist, length, closed, start, end, width):
    """Set one side's widths (mm, changed in place) to `width` on the points from `start` up to `end` (mm along the
    route; past the seam of a loop when end < start), with ramps of 4 cm a metre at both ends. The narrower width
    wins: a narrower stretch is narrow over all of its length and ramps outside it, a wider one ramps inside it. A
    ramp ends where it meets the width that is there, so nothing beyond it changes. Returns the longest ramp's length
    in mm, 0 without one, and the greatest width inside, which a wider stretch too short for its ramps leaves below
    `width`; None when no point lies inside."""
    n = len(widths)
    ways = ways_between(dist, length, closed)
    first, last = bisect.bisect_left(dist, start), bisect.bisect_left(dist, end)
    inside = list(range(first, last)) if start <= end else list(range(first, n)) + list(range(last))
    if not inside:
        return 0, None
    for k in inside:
        widths[k] = width
    if len(inside) == n:
        return 0, width

    def ramp(source, places, back):
        """From the width at `source` over the places after it; back: they come before it on the route."""
        value, way = widths[source], 0
        for count, k in enumerate(places):
            step = ways[k] if back else ways[k - 1]
            value += _rise(step)
            way += step
            if value >= widths[k]:
                return way if count else 0
            widths[k] = value
        return way

    if closed:
        after = [(inside[-1] + k) % n for k in range(1, n - len(inside) + 1)]
        before = after[::-1]
    else:
        before, after = list(range(inside[0] - 1, -1, -1)), list(range(inside[-1] + 1, n))
    first = ramp(before[0], inside, False) if before else 0
    second = ramp(after[0], inside[::-1], True) if after else 0
    if first and second:                       # the second ramp cuts off what the first climbed beyond it
        first = min(first, ((dist[after[0]] - dist[before[0]]) % length or length) - second)
    longest = max(first, second, ramp(inside[-1], after, False), ramp(inside[0], before, True))
    return longest, max(widths[k] for k in inside)
