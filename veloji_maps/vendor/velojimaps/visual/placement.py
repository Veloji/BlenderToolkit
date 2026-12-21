"""Placement of a visual part in the map (FV/VISUAL.md section 6): one convention for every visual part.

The map frame is the route part's: east, north, up (right-handed), metres, the route's origin. A placement is
{"eastUm", "northUm", "upUm"} (micrometres), "rotE9" (a unit quaternion (w, x, y, z) in the map frame, times 10^9) and
"scalePpb" (a uniform scale times 10^9). A mesh's vertices are in the map frame relative to its placement:
p_map = t + s * R(q) * p. A splat file keeps the plugin's asset frame A (left-handed, as Unreal's), and the format fixes
one swap S(A) = (Y_A, X_A, Z_A): p_map = t + s * R(q) * S(p_A).

Unreal's frame is X north, Y east, Z up (FV/ROUTE_PROFILE.md section 3), so the app gives a component the location
(north, east, up) x 100 cm, the rotation (x, y, z, w) = (-q.y, -q.x, -q.z, q.w) and the scale s. rotator_to_quat and
quat_to_rotator are Unreal's own FRotator3d::Quaternion (its scalar path) and FQuat4d::Rotator
(UE_5.8 Runtime/Core/Private/Math/UnrealMath.cpp), in binary64.

fixture_files() gives the bytes of the made-up fixture visual/placement/place-1.json, which the corpus generator writes
into the game repository's Game/Tests/Fixtures/MapPacks/ (tests/test_placement_fixture.py).
"""

import json
import math

FIXTURE_PATH = "visual/placement/place-1.json"

E9 = 1_000_000_000
UM_PER_CM = 10_000
UM_PER_M = 1_000_000
HORIZONTAL_MAX_UM = 500_000_000_000      # 500 km, the route part's coordinate limit (DOORS.md D23)
UP_MAX_UM = 10_000_000_000               # 10 km
SCALE_MIN_PPB = 1_000_000                # 0.001
SCALE_MAX_PPB = 1_000_000_000_000        # 1,000
ROTATION_TOLERANCE = 4 * E9              # |the sum of the squares of rotE9 - 10^18|, the rounding of four values
MEMBERS = ("eastUm", "northUm", "rotE9", "scalePpb", "upUm")
_SINGULARITY_THRESHOLD = 0.4999995


def rotator_to_quat(pitch, yaw, roll):
    """Unreal's FRotator3d::Quaternion: degrees in, (x, y, z, w) out."""
    half = math.pi / 180.0 / 2.0
    sp, cp = math.sin(math.fmod(pitch, 360.0) * half), math.cos(math.fmod(pitch, 360.0) * half)
    sy, cy = math.sin(math.fmod(yaw, 360.0) * half), math.cos(math.fmod(yaw, 360.0) * half)
    sr, cr = math.sin(math.fmod(roll, 360.0) * half), math.cos(math.fmod(roll, 360.0) * half)
    return (cr * sp * sy - sr * cp * cy,
            -cr * sp * cy - sr * cp * sy,
            cr * cp * sy - sr * sp * cy,
            cr * cp * cy + sr * sp * sy)


def _normalize_axis(angle):
    """Unreal's FRotator3d::NormalizeAxis: into (-180, 180]."""
    angle = math.fmod(angle, 360.0)
    if angle < 0.0:
        angle += 360.0
    if angle > 180.0:
        angle -= 360.0
    return angle


def quat_to_rotator(x, y, z, w):
    """Unreal's FQuat4d::Rotator: (x, y, z, w) in, (pitch, yaw, roll) in degrees out."""
    singularity = z * x - w * y
    yaw_y = 2.0 * (w * z + x * y)
    yaw_x = 1.0 - 2.0 * (y * y + z * z)
    deg = 180.0 / math.pi
    if singularity < -_SINGULARITY_THRESHOLD:
        return (-90.0, _normalize_axis(-2.0 * math.atan2(x, w) * deg), 0.0)
    if singularity > _SINGULARITY_THRESHOLD:
        return (90.0, _normalize_axis(2.0 * math.atan2(x, w) * deg), 0.0)
    return (math.asin(2.0 * singularity) * deg,
            math.atan2(yaw_y, yaw_x) * deg,
            math.atan2(-2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y)) * deg)


def _keep_w_not_negative(rot):
    """The writer's sign: w > 0, or w = 0 and the first non-zero of x, y, z > 0 (q and -q are the same turn)."""
    first = next((v for v in rot if v), 0)
    return [-v + 0 for v in rot] if first < 0 else rot


def from_unreal(location_cm, rotator_deg, scale):
    """The placement of a component with Unreal's location (X, Y, Z) in cm, rotator (pitch, yaw, roll) in degrees and
    uniform scale. Every value is rounded to the nearest integer, ties to even."""
    x, y, z, w = rotator_to_quat(*rotator_deg)
    rot = _keep_w_not_negative([round(v * E9) for v in (w, -y, -x, -z)])
    return {"eastUm": round(location_cm[1] * UM_PER_CM), "northUm": round(location_cm[0] * UM_PER_CM),
            "rotE9": rot, "scalePpb": round(scale * E9), "upUm": round(location_cm[2] * UM_PER_CM)}


def from_map_basis(location_m, rotation, scale):
    """Encode a proper 3D rotation (row-major), map-frame metres and uniform scale."""
    a, b, c = rotation
    # Compute the largest quaternion component first, including for turns arbitrarily near 180 degrees.
    diagonals = (1 + a[0] + b[1] + c[2], 1 + a[0] - b[1] - c[2],
                 1 - a[0] + b[1] - c[2], 1 - a[0] - b[1] + c[2])
    major = max(range(4), key=diagonals.__getitem__)
    root = math.sqrt(diagonals[major])
    numerators = (
        (root * root, c[1] - b[2], a[2] - c[0], b[0] - a[1]),
        (c[1] - b[2], root * root, a[1] + b[0], a[2] + c[0]),
        (a[2] - c[0], a[1] + b[0], root * root, b[2] + c[1]),
        (b[0] - a[1], a[2] + c[0], b[2] + c[1], root * root),
    )
    rot = _keep_w_not_negative([round(float(v) / (2 * root) * E9) for v in numerators[major]])
    east, north, up = (round(float(v) * UM_PER_M) for v in location_m)
    return {"eastUm": east, "northUm": north, "upUm": up, "rotE9": rot, "scalePpb": round(scale * E9)}


def map_quat(place):
    """The placement's rotation in the map frame, (w, x, y, z), made unit."""
    rot = place["rotE9"]
    length = math.sqrt(sum(v * v for v in rot))
    return tuple(v / length for v in rot)


def unreal_quat(place):
    """The component's FQuat (x, y, z, w) the app gives: (-q.y, -q.x, -q.z, q.w)."""
    w, x, y, z = map_quat(place)
    return (-y, -x, -z, w)


def to_unreal(place):
    """The component transform the app gives: location (X north, Y east, Z up) in cm, FQuat, rotator, scale."""
    quat = unreal_quat(place)
    return {"locationCm": (place["northUm"] / UM_PER_CM, place["eastUm"] / UM_PER_CM, place["upUm"] / UM_PER_CM),
            "quat": quat, "rotatorDeg": quat_to_rotator(*quat), "scale": place["scalePpb"] / E9}


def _rotate(q, v):
    """v turned by the unit quaternion q = (w, x, y, z), as FQuat::RotateVector does (v' = q v q*)."""
    w, x, y, z = q
    tx, ty, tz = 2.0 * (y * v[2] - z * v[1]), 2.0 * (z * v[0] - x * v[2]), 2.0 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + (y * tz - z * ty), v[1] + w * ty + (z * tx - x * tz), v[2] + w * tz + (x * ty - y * tx))


def mesh_point(place, local_m):
    """The map position (east, north, up) in metres of a mesh vertex at local_m (map frame, metres)."""
    s = place["scalePpb"] / E9
    turned = _rotate(map_quat(place), local_m)
    origin = (place["eastUm"] / UM_PER_M, place["northUm"] / UM_PER_M, place["upUm"] / UM_PER_M)
    return tuple(origin[i] + s * turned[i] for i in range(3))


def splat_point(place, asset_m):
    """The map position (east, north, up) in metres of a splat at asset_m (the plugin's asset frame, metres)."""
    return mesh_point(place, (asset_m[1], asset_m[0], asset_m[2]))


def _is_int(value):
    return type(value) is int


def check(place):
    """None for a valid placement, else its code (FV/VISUAL.md section 6): index_schema, index_placement,
    index_rotation."""
    if not isinstance(place, dict) or sorted(place) != sorted(MEMBERS):
        return "index_schema"
    rot = place["rotE9"]
    if not all(_is_int(place[k]) for k in ("eastUm", "northUm", "scalePpb", "upUm")):
        return "index_schema"
    if not isinstance(rot, list) or len(rot) != 4 or not all(_is_int(v) for v in rot):
        return "index_schema"
    if (abs(place["eastUm"]) > HORIZONTAL_MAX_UM or abs(place["northUm"]) > HORIZONTAL_MAX_UM
            or abs(place["upUm"]) > UP_MAX_UM or not SCALE_MIN_PPB <= place["scalePpb"] <= SCALE_MAX_PPB):
        return "index_placement"
    if abs(sum(v * v for v in rot) - E9 * E9) > ROTATION_TOLERANCE:
        return "index_rotation"
    return None


# --- The made-up fixture (S1.6; RULINGS.md R66: made-up numbers of the same size and digits as a real transform) ---

_INPUT = {"locationCm": ["12345.67", "9876.54", "123.45"],
          "rotatorDeg": {"pitch": "0.9123", "roll": "1.5000", "yaw": "-150.2500"},
          "scale": "1.0005"}
_SPLAT_POINTS = (["1.5", "-2.25", "3"], ["-40", "12.5", "-0.75"])
_MESH_POINTS = (["2.5", "-1", "0.5"], ["100", "250", "-3"])


def _floats(texts):
    return [float(t) for t in texts]


def fixture_files():
    """{relative path: bytes} of the placement fixture, in the corpus's fixed JSON form (integers and strings)."""
    rotator = [float(_INPUT["rotatorDeg"][k]) for k in ("pitch", "yaw", "roll")]
    place = from_unreal(_floats(_INPUT["locationCm"]), rotator, float(_INPUT["scale"]))
    tree = {
        "about": "A made-up Unreal transform of the size and digits of a real one (FV/VISUAL.md section 6): the "
                 "placement it gives, the component quaternion and points the app gives back, and the transform, "
                 "which equals the input within the tolerance.",
        "expected": {
            "componentQuatE9": [round(v * E9) for v in unreal_quat(place)],
            "meshPoints": [{"localM": p, "mapUm": [round(v * UM_PER_M) for v in mesh_point(place, _floats(p))]}
                           for p in _MESH_POINTS],
            "placement": place,
            "splatPoints": [{"assetM": p, "mapUm": [round(v * UM_PER_M) for v in splat_point(place, _floats(p))]}
                            for p in _SPLAT_POINTS],
            "unreal": _INPUT,
        },
        "format": "veloji.placementFixture",
        "input": {"unreal": _INPUT},
        "tolerance": {"angleNrad": 10, "positionUm": 2},
        "version": 1,
    }
    data = (json.dumps(tree, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    return {FIXTURE_PATH: data}
