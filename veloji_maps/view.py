"""The preview (S2.12): the float32 view of the route, the markers' places and VLJ_Generated (a ride-zone ribbon,
segment bands, km marks), so the author sees the map in Blender's window. Nothing here is ever read by a build; the
INT point attributes stay the truth. show(at_m) and show_overview() move the window's 3D view only.
"""

import math

GENERATED = "VLJ_Generated"
KM_MM = 1_000_000


def f32_view(mm):
    """The view of an INT millimetre value: float32(mm / 1000.0) (Blender stores positions as float32)."""
    import struct
    return struct.unpack("<f", struct.pack("<f", mm / 1000.0))[0]


def distances(arrays, closed):
    from velojimaps import distance
    points = list(zip(arrays["veloji_east_mm"], arrays["veloji_north_mm"], arrays["veloji_up_mm"]))
    return distance.dist_mm(points, closed)


def point_at(arrays, closed, at_mm, dist=None):
    """Position (m), heading (degrees from north, clockwise) and widths (mm) at a distance, linear between points."""
    import bisect
    dist, length = dist or distances(arrays, closed)
    east, north, up = arrays["veloji_east_mm"], arrays["veloji_north_mm"], arrays["veloji_up_mm"]
    n = len(east)
    at = at_mm % length if closed else max(0, min(at_mm, length))
    i = max(0, bisect.bisect_right(dist, at) - 1)
    j = (i + 1) % n if closed else min(i + 1, n - 1)
    end = length if (closed and j == 0) else dist[j]
    span = max(1, end - dist[i])
    t = 0.0 if i == j else (at - dist[i]) / span
    pos = [(a[i] + (a[j] - a[i]) * t) / 1000.0 for a in (east, north, up)]
    heading = math.degrees(math.atan2(east[j] - east[i], north[j] - north[i])) % 360.0
    out = {"atM": round(at / 1000.0, 3), "eastM": round(pos[0], 3), "northM": round(pos[1], 3),
           "upM": round(pos[2], 3), "headingDeg": round(heading, 1)}
    if "veloji_left_mm" in arrays:
        out["leftM"] = arrays["veloji_left_mm"][i] / 1000.0
        out["rightM"] = arrays["veloji_right_mm"][i] / 1000.0
    return out


def write_view(curves, arrays):
    flat = []
    for e, n, u in zip(arrays["veloji_east_mm"], arrays["veloji_north_mm"], arrays["veloji_up_mm"]):
        flat += (e / 1000.0, n / 1000.0, u / 1000.0)
    curves.attributes["position"].data.foreach_set("vector", flat)


def _clear_generated(root):
    import bpy
    col = bpy.data.collections.get(GENERATED)
    if col is None:
        col = bpy.data.collections.new(GENERATED)
        root.children.link(col)
    for obj in list(col.objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if data is not None and data.users == 0:
            bpy.data.meshes.remove(data)
    return col


def _strip(name, arrays, closed, lo, hi, halfs, lift):
    """A flat mesh strip along points lo..hi (indices), offset left and right by halfs(i) in mm."""
    import bpy
    east, north, up = arrays["veloji_east_mm"], arrays["veloji_north_mm"], arrays["veloji_up_mm"]
    n = len(east)
    idx = list(range(lo, hi + 1)) if lo <= hi else list(range(lo, n)) + list(range(0, hi + 1))
    verts, faces = [], []
    for k, i in enumerate(idx):
        a, b = (i - 1) % n if (closed or i > 0) else i, (i + 1) % n if (closed or i < n - 1) else i
        de, dn = east[b] - east[a], north[b] - north[a]
        norm = math.hypot(de, dn) or 1.0
        le, ln = -dn / norm, de / norm                      # the left normal
        left, right = halfs(i)
        z = up[i] / 1000.0 + lift
        verts.append(((east[i] + le * left) / 1000.0, (north[i] + ln * left) / 1000.0, z))
        verts.append(((east[i] - le * right) / 1000.0, (north[i] - ln * right) / 1000.0, z))
        if k:
            faces.append((2 * k - 2, 2 * k - 1, 2 * k + 1, 2 * k))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    return bpy.data.objects.new(name, mesh)


def draw(root, curves, doc):
    """Write the view, place the markers and fill VLJ_Generated again."""
    import bpy
    arrays = doc["VLJ_Route"]["points"]
    closed = bool(doc["VLJ_Route"]["cyclic"])
    props = doc["VLJ_Route"]["properties"]
    write_view(curves, arrays)
    dist, length = distances(arrays, closed)
    markers = bpy.data.collections.get("VLJ_Markers")
    for obj in list(markers.objects) if markers else []:
        at = obj.get("veloji_at_mm", obj.get("veloji_from_mm", 0))
        p = point_at(arrays, closed, at, (dist, length))
        obj.location = (p["eastM"], p["northM"], p["upM"])
    col = _clear_generated(root)
    half = props["veloji_half_width_mm"]
    if "veloji_left_mm" in arrays:
        halfs = lambda i: (arrays["veloji_left_mm"][i], arrays["veloji_right_mm"][i])  # noqa: E731
    else:
        halfs = lambda i: (half, half)  # noqa: E731
    n = len(dist)
    col.objects.link(_strip("VLJ_Ribbon", arrays, closed, 0, n - 1, halfs, 0.02))
    import bisect
    for k, marker in enumerate(m for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "segment"):
        p = marker["properties"]
        lo = max(0, bisect.bisect_left(dist, p["veloji_from_mm"]))
        hi = max(0, bisect.bisect_right(dist, p["veloji_to_mm"]) - 1)
        col.objects.link(_strip(f"VLJ_Band_{k + 1}", arrays, closed, min(lo, n - 1), hi, halfs, 0.05))
    for km in range(1, length // KM_MM + 1):
        if km * KM_MM >= length:
            break
        p = point_at(arrays, closed, km * KM_MM, (dist, length))
        mark = bpy.data.objects.new(f"VLJ_Km_{km}", None)
        mark.empty_display_type = "SINGLE_ARROW"
        mark.empty_display_size = 5.0
        mark.location = (p["eastM"], p["northM"], p["upM"])
        col.objects.link(mark)
    return {"generated": len(col.objects), "lengthMm": length}


def _views():
    import bpy
    out = []
    wm = getattr(bpy.context, "window_manager", None)
    for window in (wm.windows if wm else []):
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                out += [space.region_3d for space in area.spaces if space.type == "VIEW_3D" and space.region_3d]
    return out


def frame(center_m, radius_m):
    """Point every 3D view at a place; False without a window (background mode)."""
    import bpy
    if bpy.app.background:
        return False
    views = _views()
    for r3d in views:
        r3d.view_location = center_m
        r3d.view_distance = max(20.0, radius_m)
    return bool(views)
