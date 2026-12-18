"""The distance model ue-catmullrom-gl5@1 (ROUTE_PROFILE.md section 3.6, DOORS.md D10). FROZEN.

The compiler computes distMm, the normative distance along the route at every point, as the cumulative length of the
spline UE builds through the points, and nothing else ever computes it. Changing anything in this file, including the
order of floating-point operations, is a new distance model value, never an improvement of this one. The conformance
vectors (the hexagon of section 6 and the curvy loop of the fixture corpus) catch a change.

The model, operation by operation (IEEE-754 binary64 unless stated; Python floats are binary64 on every platform this
runs on, with no fused multiply-add and no extended precision, and math.sqrt is correctly rounded):

  P[i]   = (east_mm / 1000.0, north_mm / 1000.0, up_mm / 1000.0)      metres, the doubles the game's point table holds
  T[i]   = (P[i+1] - P[i-1]) / 2 per component; closed loops wrap; open ends T[0] = P[1] - P[0],
           T[N-1] = P[N-1] - P[N-2]                                     (Catmull-Rom auto tangents, tension 0)
  for the segment from point i to point j = i + 1 (j = 0 after the last point of a loop):
    C1 = ((P[i] - P[j]) * 2 + T[i] + T[j]) * 3                          left to right, per component
    C2 = (P[j] - P[i]) * 6 - T[i] * 4 - T[j] * 2
    for (x, w) in SAMPLES, in the order listed:
      D     = (C1 * x + C2) * x + T[i]                                  per component
      s    += sqrt(D.x * D.x + D.y * D.y + D.z * D.z) * w               s starts at 0.0
    length = s * 0.5
  cum[0] = 0.0; cum[k + 1] = cum[k] + length of segment k               summed in double, in point order
  distMm[k] = round_half_even(cum[k] * 1000.0); closed: L = round_half_even(cum[N] * 1000.0); open: L = distMm[N-1]

SAMPLES holds the five sample positions x and weights w of ROUTE_PROFILE.md 3.6, as exact binary64 values: x is
alpha = (1 + a) * 0.5 in binary64, exact (no rounding), for UE 5.8's float Gauss-Legendre abscissa a; w is UE's float
weight (Engine/Private/Components/SplineComponent.cpp:874-881). UE itself rounds 1 + a to float, which changes row 4
(0x1.e7fb680000000p-1 instead of 0x1.e7fb670000000p-1); the model does not (ROUTE_PROFILE.md 3.6, "Why these sample
positions"). With the exact positions the rule integrates constant and linear functions exactly, so an interval is
never shorter than its chord by more than 3 |e2| ((a + b) / 2 - c), e2 = -2.0041688914851712e-10 (the proof is in
3.6), which is why the reader's chord rule of ROUTE_PROFILE.md 4.4 allows 2 mm. The computation is in metres, the
unit the game's point table holds. The conformance vectors (valid/hexagon-loop, valid/curvy-loop, point 240:
2,405,265, and valid/curvy-loop-2) freeze every choice.
"""

import math

# UE 5.8's float Gauss-Legendre abscissae a and weights, as the exact binary64 values of those float32s (for reference
# and the tests; the model uses SAMPLES).
GAUSS_LEGENDRE = (
    (float.fromhex("0x0.0p+0"), float.fromhex("0x1.2345680000000p-1")),              # 0.0f, 0.5688889f
    (float.fromhex("-0x1.13b2400000000p-1"), float.fromhex("0x1.ea1da20000000p-2")),  # -0.5384693f, 0.47862867f
    (float.fromhex("0x1.13b2400000000p-1"), float.fromhex("0x1.ea1da20000000p-2")),   # 0.5384693f, 0.47862867f
    (float.fromhex("-0x1.cff6ce0000000p-1"), float.fromhex("0x1.e539ec0000000p-3")),  # -0.90617985f, 0.23692688f
    (float.fromhex("0x1.cff6ce0000000p-1"), float.fromhex("0x1.e539ec0000000p-3")),   # 0.90617985f, 0.23692688f
)

# The model's sample positions x[k] = (1 + a) / 2 (exact) and weights w[k], in this order (ROUTE_PROFILE.md 3.6).
SAMPLES = (
    (float.fromhex("0x1.0000000000000p-1"), float.fromhex("0x1.2345680000000p-1")),
    (float.fromhex("0x1.d89b800000000p-3"), float.fromhex("0x1.ea1da20000000p-2")),
    (float.fromhex("0x1.89d9200000000p-1"), float.fromhex("0x1.ea1da20000000p-2")),
    (float.fromhex("0x1.8049900000000p-5"), float.fromhex("0x1.e539ec0000000p-3")),
    (float.fromhex("0x1.e7fb670000000p-1"), float.fromhex("0x1.e539ec0000000p-3")),
)

MODEL = "ue-catmullrom-gl5@1"


def segment_lengths(points_mm, closed):
    """The length in metres of every spline segment through integer-mm points (N segments closed, N-1 open)."""
    n = len(points_mm)
    p = [(e / 1000.0, nn / 1000.0, u / 1000.0) for e, nn, u in points_mm]
    tangents = []
    for i in range(n):
        if closed:
            a, b = p[(i + 1) % n], p[i - 1]
            tangents.append(((a[0] - b[0]) / 2, (a[1] - b[1]) / 2, (a[2] - b[2]) / 2))
        elif i == 0:
            tangents.append((p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]))
        elif i == n - 1:
            tangents.append((p[i][0] - p[i - 1][0], p[i][1] - p[i - 1][1], p[i][2] - p[i - 1][2]))
        else:
            a, b = p[i + 1], p[i - 1]
            tangents.append(((a[0] - b[0]) / 2, (a[1] - b[1]) / 2, (a[2] - b[2]) / 2))
    lengths = []
    for i in range(n if closed else n - 1):
        j = (i + 1) % n
        p0, p1, t0, t1 = p[i], p[j], tangents[i], tangents[j]
        c1 = tuple(((p0[k] - p1[k]) * 2 + t0[k] + t1[k]) * 3 for k in range(3))
        c2 = tuple((p1[k] - p0[k]) * 6 - t0[k] * 4 - t1[k] * 2 for k in range(3))
        s = 0.0
        for x, weight in SAMPLES:
            dx = (c1[0] * x + c2[0]) * x + t0[0]
            dy = (c1[1] * x + c2[1]) * x + t0[1]
            dz = (c1[2] * x + c2[2]) * x + t0[2]
            s += math.sqrt(dx * dx + dy * dy + dz * dz) * weight
        lengths.append(s * 0.5)
    return lengths


def dist_mm(points_mm, closed):
    """(distMm per point, L) under ue-catmullrom-gl5@1 for integer-mm points (east, north, up)."""
    if len(points_mm) < 2:
        raise ValueError("a route needs at least two points")
    lengths = segment_lengths(points_mm, closed)
    cumulative = 0.0
    dist = [0]
    for length in lengths[:len(points_mm) - 1]:
        cumulative += length
        dist.append(round(cumulative * 1000.0))
    if closed:
        cumulative += lengths[-1]
        return dist, round(cumulative * 1000.0)
    return dist, dist[-1]


def spline_distance_at(spline_cm, dist, length, spline_length_cm, d_mm):
    """The forward map of section 3.6 at a whole-millimetre distance: the spline distance (cm, as double) of the
    normative distance d (mm), from the per-point spline distances S[i] (cm, the game's float values as doubles)."""
    n = len(dist)
    for i in range(n):
        hi_dist = dist[i + 1] if i + 1 < n else length
        hi_spline = spline_cm[i + 1] if i + 1 < n else spline_length_cm
        if dist[i] <= d_mm < hi_dist or (i == n - 1 and d_mm == hi_dist):
            if hi_spline == spline_cm[i]:
                return spline_cm[i]
            return spline_cm[i] + (hi_spline - spline_cm[i]) * float(d_mm - dist[i]) / float(hi_dist - dist[i])
    raise ValueError("distance outside the route")
