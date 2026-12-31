"""The checks of a Route's ride (design_trackA 6.5): climb, grades, comfort, kinks, steps in the ride width, U-turns,
overlap and height spikes, each bounded in time and memory, and the build report (report.json) that the compile job
writes.

The checks give warnings, never refusals; their numbers are starting values of the validation policy, which may only
tighten for new builds (DOORS.md D16 b). They run on the source's points in whole millimetres, with the stations of
the compiler's distance model (distance.dist_mm), so a km in a message is the km the game counts. Every decision is
made in integers (the only roots are math.isqrt), so the report is the same on every platform; an angle in a message
comes from tmfloat, the same bits everywhere too. Each check stops after 1,000 places (checks_capped); the U-turn and
overlap checks also stop after a fixed number of comparisons. The overlap check puts the points into a 10 m grid and
compares a point only with the later points of the 3 x 3 cells around it, never every pair. The kink check looks at
one place every 2 m of the curve the game rides (ridingline.marks), so it does not depend on the points' spacing.

The report holds codes, JSON Pointers and numbers only. The messages and fixes are map-service's catalogue (design
6.5), never text from a file (M16).
"""

import bisect
import math

from velojimaps import canonjson, compiler, distance, numtext, ridingline, tmfloat
from velojimaps.canonjson import Num, Raw

# Starting values of the validation policy (design 6.5).
STEEP_PERCENT = 15
STEEP_WINDOW_MM = 50_000
SHARP_RADIUS_MM = 8_000
KINK_TAN_E7 = 349_208                      # the tangent of 2 degrees, in ten millionths
KINK_PLACE_PIECES = 5                      # kinks within 10 m, about a second's ride, are one place
WIDTH_STEP_MM_PER_M = 100
WIDTH_STEP_MIN_MM = 300
UTURN_WINDOW_MM = 30_000
OVERLAP_GAP_MM = 4_000
OVERLAP_ALONG_MM = 50_000
OVERLAP_CELL_MM = 10_000
SPIKE_MM = 3_000
PLACES_MAX = 1_000
# Work budgets: far above what a route of 20,000 points needs (a few comparisons a point), so that only a hostile
# shape reaches them; the check then stops with checks_capped.
UTURN_COMPARISONS_MAX = 4_000_000
OVERLAP_COMPARISONS_MAX = 8_000_000
CHECKS = ("comfort_steep", "comfort_sharp_turn", "comfort_kink", "width_step", "uturn", "self_overlap",
          "elevation_spike")


def round_div(numerator, denominator):
    """numerator / denominator rounded half-even to an integer (denominator > 0)."""
    quotient, rest = divmod(numerator, denominator)
    twice = 2 * rest
    if twice > denominator or (twice == denominator and quotient % 2):
        quotient += 1
    return quotient


def decimal_text(value, decimals):
    """An integer in units of 10**-decimals as exact JSON number text, no trailing zeros."""
    return Raw(numtext.to_text(value, decimals))


def km(mm):
    """km with one decimal, half-even: the {a} and {b} of the issue texts."""
    return decimal_text(round_div(mm, 100_000), 1)


def make_issue(code, severity, file, at="", **params):
    return {"at": at, "code": code, "file": file, "params": params, "severity": severity}


class _Places:
    """Runs of neighbouring points where a check fires, at most PLACES_MAX. Each run keeps its first and last
    (unrolled) index and its best point: (key, index, data), the largest key winning, the first on a tie. Two
    _Places of one check (comfort_steep's climbs and falls) share `started`, so the check lists at most PLACES_MAX
    places in all (A9 review S8). Points up to `gap` apart are neighbours."""

    def __init__(self, started=None, gap=1):
        self.runs = []
        self.capped = False
        self.started = [0] if started is None else started
        self.gap = gap

    def add(self, index, key, data):
        """Point `index` fires (indices never go down). False once a 1,001st place would start."""
        if self.runs and index - self.runs[-1][1] <= self.gap:
            run = self.runs[-1]
            run[1] = index
            if key > run[2][0]:
                run[2] = (key, index, data)
            return True
        if self.started[0] == PLACES_MAX:
            self.capped = True
            return False
        self.started[0] += 1
        self.runs.append([index, index, (key, index, data)])
        return True

    def wrap(self, n):
        """On a loop, a run that ends at the last point and one that starts at point 0 are one place: it starts at
        the last run's first index minus n."""
        if self.capped or len(self.runs) < 2 or self.runs[0][0] + n - self.runs[-1][1] > self.gap:
            return
        last = self.runs.pop()
        first = self.runs[0]
        first[0] = last[0] - n
        if last[2][0] > first[2][0]:
            first[2] = last[2]


class Analysis:
    """The figures and warnings of one route: climb_mm, max_grade_tenths (the steepest 50 m, in tenths of a
    percent), issues (the warnings in station order, then one checks_capped per check that stopped), dist, length.
    For the pictures: max_grade_window (the stations where the steepest window begins and ends, or None),
    steep_places [(begin, end)] and uturn_places [station], the stations of the comfort_steep and uturn places. A
    station of a loop may be up to one length beyond the loop's end (it is unrolled)."""

    def __init__(self):
        self.climb_mm = 0
        self.max_grade_tenths = 0
        self.max_grade_window = None
        self.steep_places = []
        self.uturn_places = []
        self.issues = []
        self.dist = []
        self.length = 0


def _turn(u, v):
    """The turn from direction u to direction v as a complex number (real, imaginary) in whole numbers."""
    return u[0] * v[0] + u[1] * v[1], u[0] * v[1] - u[1] * v[0]


def _tenths_of_a_degree(turn):
    """How far a turn is from straight on, 0 to 1800 tenths of a degree, half-even."""
    real, imaginary = turn[0], abs(turn[1])
    if imaginary == 0:
        return 0 if real >= 0 else 1800
    if real > imaginary:
        return round(10 * tmfloat.DEGREES_PER_RADIAN * tmfloat.atan(imaginary / real))
    return round(900 - 10 * tmfloat.DEGREES_PER_RADIAN * tmfloat.atan(real / imaginary))


def kinks(points, closed):
    """([(index of the point, tenths of a degree, pieces the place is long)], capped): where the turn from one 2 m
    piece of the ridden curve to the next changes by more than 2 degrees. A rider held at the edge of the road follows
    such a change within one or two frames. The point is the one nearest to the larger turn of the two."""
    marks = ridingline.marks(points, closed)
    around = marks[:1] if closed else []
    pieces = [(q[0] - p[0], q[1] - p[1]) for (p, _), (q, _) in zip(marks, marks[1:] + around)]
    turns = [_turn(u, v) for u, v in zip(pieces, pieces[1:] + (pieces[:1] if closed else []))]
    places = _Places(gap=KINK_PLACE_PIECES)                  # its data: the mark that turns
    for k, (before, after) in enumerate(zip(turns, turns[1:] + (turns[:1] if closed else []))):
        change = _turn(before, after)
        if change[0] > 0 and abs(change[1]) * 10 ** 7 <= KINK_TAN_E7 * change[0]:
            continue
        tenths = _tenths_of_a_degree(change)
        turning = k + 1 if _tenths_of_a_degree(before) >= _tenths_of_a_degree(after) else k + 2
        if not places.add(k, tenths, turning % len(marks)):
            break
    if closed:
        places.wrap(len(turns))
    return [(marks[mark][1], tenths, last - first + 1) for first, last, (tenths, _, mark) in places.runs], places.capped


def _width_steps(widths, dist, length, closed):
    """The places where one side's width changes by more than 10 cm a metre in one direction, by 0.30 m or more in
    all: a rider held at the edge is turned aside there. Each place's data is (change, way), both in mm."""
    n = len(widths)
    segments = n if closed else n - 1

    def way(first, last):
        return dist[last % n] + length * (last // n) - dist[first % n] - length * (first // n)

    found = []
    for side in (0, 1):
        slopes = []                            # 1 or -1 where the width grows or shrinks too fast, else 0
        for k in range(segments):
            change = widths[(k + 1) % n][side] - widths[k][side]
            fast = abs(change) * 1000 > WIDTH_STEP_MM_PER_M * way(k, k + 1)
            slopes.append((change > 0) - (change < 0) if fast else 0)
        # A loop is read from a place where the slope changes, so that no step is cut at its seam
        begin = next((k for k in range(segments) if closed and slopes[k] != slopes[k - 1]), 0)
        first = begin
        for k in range(begin + 1, begin + segments + 1):
            if k < begin + segments and slopes[k % n] == slopes[first % n]:
                continue
            change = abs(widths[k % n][side] - widths[first % n][side])
            if slopes[first % n] and change >= WIDTH_STEP_MIN_MM:
                found.append((first % n, change, way(first, k)))
            first = k
    places = _Places()
    for first, change, way in sorted(found):
        if not places.add(first, change, (change, way)):
            break
    if closed:
        places.wrap(n)
    return places


def analyse(points, closed=True, widths=None):
    """Every check on points (east, north, up) in whole millimetres, as a valid source holds them. widths: (left,
    right) mm of every point, None where the whole route has one width."""
    out = Analysis()
    n = len(points)
    dist, length = distance.dist_mm(points, closed)
    out.dist, out.length = dist, length
    segments = n if closed else n - 1

    def station(k):
        """The distance of unrolled index k (on a loop k may lie outside 0..n-1)."""
        return dist[k % n] + length * (k // n)

    def point(k):
        return points[k % n]

    ways = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:] + (points[:1] if closed else []))]

    # Horizontal length of each segment (the floor of the exact root), summed over the loop unrolled twice.
    run = [0]
    for de, dn in ways * 2 if closed else ways:
        run.append(run[-1] + math.isqrt(de * de + dn * dn))

    # The climb: the sum of rises, the closing included (design 6.5).
    for k in range(segments):
        rise = point(k + 1)[2] - point(k)[2]
        if rise > 0:
            out.climb_mm += rise

    warnings = []
    capped = set()

    # comfort_steep: the window from each point to the first point at least 50 m further along.
    started = [0]
    climbs, falls = _Places(started), _Places(started)
    j = 0
    for i in range(n if closed else n - 1):
        j = max(j, i + 1)
        last = i + n if closed else n - 1
        while j < last and station(j) - station(i) < STEEP_WINDOW_MM:
            j += 1
        if station(j) - station(i) < STEEP_WINDOW_MM:
            break                              # an open route's last 50 m, or a loop shorter than 50 m
        rise = point(j)[2] - point(i)[2]
        horizontal = run[j] - run[i]
        if horizontal <= 0:
            continue
        tenths = round_div(1000 * abs(rise), horizontal)
        if tenths > out.max_grade_tenths or out.max_grade_window is None:
            out.max_grade_tenths = max(out.max_grade_tenths, tenths)
            out.max_grade_window = (station(i), station(j))
        if 100 * abs(rise) > STEEP_PERCENT * horizontal:
            (climbs if rise > 0 else falls).add(i, tenths, j)
    for places in (climbs, falls):
        if closed:
            places.wrap(n)
        for first, last, (tenths, _, _) in places.runs:
            end = last + 1                     # the end of the place's last window
            limit = last + n if closed else n - 1
            while end < limit and station(end) - station(last) < STEEP_WINDOW_MM:
                end += 1
            begin_mm, end_mm = station(first), station(end)
            out.steep_places.append((begin_mm, end_mm))
            warnings.append((begin_mm % length, make_issue(
                "comfort_steep", "warning", "points", f"/rows/{first % n}", a=km(begin_mm % length),
                b=km(end_mm % length), g=decimal_text(tenths, 1),
                d=decimal_text(round_div(end_mm - begin_mm, 1000), 0))))
        if places.capped:
            capped.add("comfort_steep")

    # comfort_sharp_turn: the circle through three neighbouring points (horizontal) has a radius below 8 m:
    # R^2 = |ab|^2 |bc|^2 |ca|^2 / (4 cross^2); a point where the route goes straight back has radius 0.
    sharp = _Places()
    for i in range(n) if closed else range(1, n - 1):
        a, b, c = point(i - 1), point(i), point(i + 1)
        abx, aby = b[0] - a[0], b[1] - a[1]
        bcx, bcy = c[0] - b[0], c[1] - b[1]
        cax, cay = a[0] - c[0], a[1] - c[1]
        cross = abx * bcy - aby * bcx
        product = (abx * abx + aby * aby) * (bcx * bcx + bcy * bcy) * (cax * cax + cay * cay)
        if cross == 0:
            if abx * bcx + aby * bcy >= 0:
                continue
            radius = 0
        elif product >= 4 * SHARP_RADIUS_MM * SHARP_RADIUS_MM * cross * cross:
            continue
        else:
            radius = math.isqrt(product // (4 * cross * cross))
        if not sharp.add(i, -radius, radius):
            break
    if closed:
        sharp.wrap(n)
    for _, _, (_, index, radius) in sharp.runs:
        warnings.append((dist[index], make_issue("comfort_sharp_turn", "warning", "points", f"/rows/{index}",
                                                 a=km(dist[index]), r=decimal_text(round_div(radius, 100), 1))))
    if sharp.capped:
        capped.add("comfort_sharp_turn")

    # comfort_kink: the change of the turn between neighbouring 2 m pieces of the curve the game rides.
    turning, turning_capped = kinks(points, closed)
    for index, tenths, _ in turning:
        warnings.append((dist[index], make_issue("comfort_kink", "warning", "points", f"/rows/{index}",
                                                 a=km(dist[index]), d=decimal_text(tenths, 1))))
    if turning_capped:
        capped.add("comfort_kink")

    # width_step: a ride width that changes too fast.
    if widths is not None:
        steps = _width_steps(widths, dist, length, closed)
        for _, _, (_, index, (change, way)) in steps.runs:
            warnings.append((dist[index], make_issue("width_step", "warning", "points", f"/rows/{index}",
                                                     a=km(dist[index]), w=decimal_text(round_div(change, 10), 2),
                                                     l=decimal_text(round_div(way, 100), 1))))
        if steps.capped:
            capped.add("width_step")

    # uturn: the direction of the segment at a point against every segment that starts up to 30 m further along:
    # more than 150 degrees apart (dot < 0 and dot^2 > cos^2(150) |u|^2 |v|^2, cos^2(150) = 3/4).
    turns = _Places()
    comparisons = 0
    for i, (ux, uy) in enumerate(ways):
        uu = ux * ux + uy * uy
        j = i + 1
        end = station(i) + UTURN_WINDOW_MM
        while j < (i + segments if closed else segments) and station(j) <= end:
            comparisons += 1
            if comparisons > UTURN_COMPARISONS_MAX:
                break
            vx, vy = ways[j % n]
            dot = ux * vx + uy * vy
            if dot < 0 and 4 * dot * dot > 3 * uu * (vx * vx + vy * vy):
                if not turns.add(i, -i, (station(i) + station(j)) // 2):
                    comparisons = UTURN_COMPARISONS_MAX + 1
                break
            j += 1
        if comparisons > UTURN_COMPARISONS_MAX:
            break
    stopped = comparisons > UTURN_COMPARISONS_MAX
    if closed and not stopped:
        turns.wrap(n)
    for first, _, (_, _, middle) in turns.runs:
        out.uturn_places.append(middle)
        warnings.append((middle % length, make_issue("uturn", "warning", "points", f"/rows/{first % n}",
                                                     a=km(middle % length))))
    if turns.capped or stopped:
        capped.add("uturn")

    # self_overlap: a 10 m grid; the later points of the 3 x 3 cells around a point that lie more than 50 m away
    # along the route (the shorter way round on a loop, so the loop's own closing never counts) and closer than 4 m.
    # A point stops at its first such partner. A place (neighbouring points with partners) reports where it starts,
    # the part it meets there, and the smallest of its gaps.
    cells = {}
    for k, p in enumerate(points):
        cells.setdefault((p[0] // OVERLAP_CELL_MM, p[1] // OVERLAP_CELL_MM), []).append(k)
    overlap = _Places()
    partners = {}
    comparisons = 0
    gap_limit = OVERLAP_GAP_MM * OVERLAP_GAP_MM
    for i, p in enumerate(points):
        cx, cy = p[0] // OVERLAP_CELL_MM, p[1] // OVERLAP_CELL_MM
        found = None
        for key in ((cx - 1, cy - 1), (cx - 1, cy), (cx - 1, cy + 1), (cx, cy - 1), (cx, cy), (cx, cy + 1),
                    (cx + 1, cy - 1), (cx + 1, cy), (cx + 1, cy + 1)):
            members = cells.get(key)
            if members is None:
                continue
            for j in members[bisect.bisect_right(members, i):]:
                comparisons += 1
                if comparisons > OVERLAP_COMPARISONS_MAX:
                    break
                along = dist[j] - dist[i]
                if closed and length - along < along:
                    along = length - along
                if along <= OVERLAP_ALONG_MM:
                    continue
                de, dn = points[j][0] - p[0], points[j][1] - p[1]
                gap_sq = de * de + dn * dn
                if gap_sq < gap_limit:
                    found = (gap_sq, j)
                    break
            if found is not None or comparisons > OVERLAP_COMPARISONS_MAX:
                break
        if comparisons > OVERLAP_COMPARISONS_MAX:
            break
        if found is not None:
            if not overlap.runs or overlap.runs[-1][1] != i - 1:
                partners[i] = found[1]
            if not overlap.add(i, -found[0], found):
                break
    for first, _, (_, _, (gap_sq, _)) in overlap.runs:
        warnings.append((dist[first], make_issue(
            "self_overlap", "warning", "points", f"/rows/{first}", a=km(dist[first]), b=km(dist[partners[first]]),
            d=decimal_text(round_div(math.isqrt(100 * gap_sq), 1000), 1))))
    if overlap.capped or comparisons > OVERLAP_COMPARISONS_MAX:
        capped.add("self_overlap")

    # elevation_spike: a height step above 3 m between neighbouring points.
    spikes = _Places()
    for k in range(segments):
        step = abs(point(k + 1)[2] - point(k)[2])
        if step > SPIKE_MM and not spikes.add(k, step, step):
            break
    if closed:
        spikes.wrap(n)
    for _, _, (step, index, _) in spikes.runs:
        warnings.append((dist[index], make_issue("elevation_spike", "warning", "points", f"/rows/{index}",
                                                 a=km(dist[index]), h=decimal_text(round_div(step, 100), 1))))
    if spikes.capped:
        capped.add("elevation_spike")

    warnings.sort(key=lambda item: (item[0], CHECKS.index(item[1]["code"])))
    out.issues = [issue for _, issue in warnings]
    out.issues += [make_issue("checks_capped", "info", "points", "", check=name) for name in CHECKS if name in capped]
    return out


# --- report.json (design 6.5) -------------------------------------------------------------------------------------

REPORT_KEYS = ("result", "figures", "shaping", "issues", "issuesOmitted", "compiler", "segmentGeometryHashes",
               "frame", "pin")
REPORT_ISSUES_MAX = 100                    # the compiler's cap (FIXTURES.md 6; design 6.5)


def exact(tree):
    """A tree from canonjson.loads with every number turned back into its exact text, so that it is written again
    byte for byte; a tree without Num comes back as it is."""
    if isinstance(tree, Num):
        return Raw(tree.text)
    if isinstance(tree, dict):
        return {key: exact(value) for key, value in tree.items()}
    if isinstance(tree, list):
        return [exact(value) for value in tree]
    return tree


def _integer(value):
    if isinstance(value, Num):
        value = canonjson.safe_integer(value)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("expected an integer")
    return value


def _by_severity(issues):
    errors = [i for i in issues if i.get("severity") == "error"]
    warnings = [i for i in issues if i.get("severity") == "warning"]
    infos = [i for i in issues if i.get("severity") not in ("error", "warning")]
    return errors, warnings, infos


def build_report(shaping=None, compile_report=None, src=None, manifest=None, moving=None):
    """report.json (design 6.5) as a tree for canonjson.dumps(allow_raw=True).

    shaping: the shape command's report, None for a compile job. compile_report: the compile command's report, None
    when the shape was refused or failed. src: the source.Source that was compiled (needed when it compiled).
    manifest: the pack's manifest (exactly when it compiled). moving: a move job's report (the move command's output;
    step A11), whose issues count as the shaper's would and which adds no shaping figures (it places no start). Trees
    may come from canonjson.loads (numbers as Num).
    ValueError when they do not fit together. Every key is always present, null where nothing applies. Issues: errors
    (the shaper's, then the compiler's), warnings (the compiler's, then the checks' in station order), infos (the
    shaper's, then checks_capped); at most 100 listed, and issuesOmitted counts the rest together with the issues
    the compiler itself left out of its report."""
    report = dict.fromkeys(REPORT_KEYS)
    shaper_issues = []
    if moving is not None:
        if shaping is not None:
            raise ValueError("a build is a shape or a move, not both")
        shaper_issues = exact(list(moving["issues"]))
        if moving["result"] != "moved":
            if compile_report is not None or src is not None or manifest is not None:
                raise ValueError("a move that was refused or failed has nothing compiled")
            if moving["result"] not in ("refused", "failed"):
                raise ValueError("not a move report")
            report["result"] = moving["result"]
            return _with_issues(report, shaper_issues, [], [])
    if shaping is not None:
        report["shaping"] = exact(shaping["shaping"])
        shaper_issues = exact(list(shaping["issues"]))
        if shaping["result"] != "shaped":
            if compile_report is not None or src is not None or manifest is not None:
                raise ValueError("a shape that was refused or failed has nothing compiled")
            if shaping["result"] not in ("refused", "failed"):
                raise ValueError("not a shaping report")
            report["result"] = shaping["result"]
            return _with_issues(report, shaper_issues, [], [])
    if compile_report is None:
        raise ValueError("the compile report is needed")
    result = compile_report["result"]
    if result not in ("compiled", "refused", "failed"):
        raise ValueError("not a compile report")
    report["result"] = result
    shaper_errors, shaper_warnings, shaper_infos = _by_severity(shaper_issues)
    compiler_issues = exact(list(compile_report["issues"]))
    compiler_warnings = exact(list(compile_report.get("warnings", [])))
    left_out = _integer(compile_report.get("issuesOmitted", 0))       # the compiler lists at most 100 itself
    if result != "compiled":
        if manifest is not None:
            raise ValueError("a refused or failed compile has no pack")
        return _with_issues(report, shaper_errors + compiler_issues, compiler_warnings + shaper_warnings,
                            shaper_infos, left_out)
    if manifest is None or src is None:
        raise ValueError("a compiled build needs its source and its pack's manifest")
    closed = src.route["closed"]
    checks = analyse(src.points, closed, compiler.ride_widths(src, distance.dist_mm(src.points, closed)[0]))
    if (checks.length != _integer(compile_report["lengthMm"])
            or len(src.points) != _integer(compile_report["pointCount"])):
        raise ValueError("the source is not the one the compile report is about")
    start = next(o for o in src.objects if o["type"] == "core.start")
    report["figures"] = {"lengthM": decimal_text(checks.length, 3), "climbM": decimal_text(checks.climb_mm, 3),
                         "maxGradePct": decimal_text(checks.max_grade_tenths, 1), "points": len(src.points),
                         "closedLoop": closed, "startAtM": decimal_text(start["at"], 3)}
    report["compiler"] = exact(manifest["provenance"]["compiler"])
    report["frame"] = exact(manifest["frame"])
    report["pin"] = exact(compile_report["pin"])
    report["segmentGeometryHashes"] = exact(compile_report["segmentGeometryHashes"])
    found_warnings = [i for i in checks.issues if i["severity"] == "warning"]
    found_infos = [i for i in checks.issues if i["severity"] != "warning"]
    return _with_issues(report, shaper_errors + compiler_issues,
                        compiler_warnings + shaper_warnings + found_warnings, shaper_infos + found_infos, left_out)


def _with_issues(report, errors, warnings, infos, left_out=0):
    issues = errors + warnings + infos
    report["issues"] = issues[:REPORT_ISSUES_MAX]
    report["issuesOmitted"] = max(0, len(issues) - REPORT_ISSUES_MAX) + left_out
    return report
