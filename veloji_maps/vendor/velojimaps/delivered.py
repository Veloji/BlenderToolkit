"""A delivered version of a map with only a route, back into a source (stage S1, S1.18; R15).

to_source(manifest_bytes, route_part_bytes) gives the source files {"map.json", "route.json"} and the build settings
the version implies, {"mapId", "revision", "compiler": {"name", "version"}, "openRoute"[, "sourceSnapshot"]}: built
again with those settings, the source gives the same version byte for byte (tests/test_rebuild.py). What a delivered
version does not hold is lost: extras, provenance.generator and shapedFrom, stretches as drawn, which values were
defaults, names as typed before NFC, the points file's name (spec/blender_scene.md, "What a delivered version does not
hold"). A route part whose distMm the distance model does not give is refused (dist_model_mismatch): a version built
again from its points would not be the same. The reference writer never writes provenance.source; a delivered
version that has one keeps it as the setting sourceSnapshot.
"""

from velojimaps import canonjson, distance, numtext, source, vrp
from velojimaps.canonjson import Raw

CAPABILITIES = vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY}
MANIFEST_MAX_DEPTH = 16


class Refused(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def _mm(value):
    return Raw(numtext.to_text(value, 3))


def to_source(manifest_bytes, route_part_bytes):
    m = canonjson.integers_only(canonjson.loads(manifest_bytes, MANIFEST_MAX_DEPTH))
    read = vrp.read(route_part_bytes, CAPABILITIES)
    if read.outcome.result != "load":
        raise Refused(read.outcome.code or read.outcome.result, "the route part does not load")
    p = read.profile
    points = list(zip(p.east, p.north, p.up))
    if distance.dist_mm(points, p.closed_loop) != (list(p.dist_mm), p.length_mm):
        raise Refused("dist_model_mismatch", "the stored distances are not the distance model's")
    look = m["routes"][0].get("road", {}).get("look", {})
    road = {"rideHalfWidthM": _mm(p.ride_half_width_mm), "pavementM": _mm(p.pavement_mm)}
    if look:
        road["look"] = {"master": look["master"]}
        if "sideInsetMm" in look:
            road["look"]["sideInsetM"] = _mm(look["sideInsetMm"])
        if "depthMm" in look:
            road["look"]["depthM"] = _mm(look["depthMm"])
    route = {"routeId": p.route_id, "points": {"file": "route.json"}, "closedLoop": bool(p.closed_loop), "road": road}
    if dict(p.steering) != vrp.DEFAULT_STEERING:
        route["steering"] = {name: _mm(p.steering[profile_name]) for name, profile_name, _ in source.STEERING_FIELDS}
    names = {o["id"]: o.get("name") for o in m.get("objects", [])}
    objects = []
    for o in p.objects:
        if o.type_key == "core.start":
            objects.append({"id": o.id, "type": "core.start", "typeVersion": 1, "routeId": p.route_id,
                            "props": {"atDistM": _mm(o.props[0])}})
        else:
            objects.append({"id": o.id, "type": "core.segment", "typeVersion": 1, "routeId": p.route_id,
                            "props": {"name": names[o.id], "fromDistM": _mm(o.props[0]), "toDistM": _mm(o.props[1])}})
    f = m["frame"]
    tree = {"sourceFormat": m["sourceFormat"], "defaultLocale": m["defaultLocale"], "name": m["name"],
            "frame": {"kind": f["kind"], "epsg": f["epsg"],
                      "origin": {"latDeg": Raw(numtext.to_text(f["originLatNanoDeg"], 9)),
                                 "lonDeg": Raw(numtext.to_text(f["originLonNanoDeg"], 9)),
                                 "heightM": _mm(f["originHeightMm"])},
                      "heightDatum": f["heightDatum"],
                      "horizontalScale": Raw(numtext.to_text(f["horizontalScalePpb"], 9))},
            "routes": [route], "objects": objects}
    if "environment" in m:
        tree["environment"] = m["environment"]
    for member in ("description", "render"):
        if member in m:
            tree[member] = m[member]
    if m.get("attribution"):
        tree["attribution"] = [{"key": a["key"], "appliesTo": a["appliesTo"]} for a in m["attribution"]]
    provenance = m.get("provenance", {})
    if "derivedFrom" in provenance:
        tree["provenance"] = {"derivedFrom": provenance["derivedFrom"]}
    columns = ["eastM", "northM", "upM"] + (["rideLeftM", "rideRightM"] if p.widths is not None else [])
    rows = []
    for i in range(p.point_count):
        row = [_mm(p.east[i]), _mm(p.north[i]), _mm(p.up[i])]
        if p.widths is not None:
            row += [_mm(p.widths[0][i]), _mm(p.widths[1][i])]
        rows.append(row)
    files = {"map.json": canonjson.dumps_pretty(tree),
             "route.json": canonjson.dumps_pretty({"format": "veloji.routePoints", "version": 1, "columns": columns,
                                                   "rows": rows})}
    settings = {"mapId": m["mapId"], "revision": m["revision"], "openRoute": not p.closed_loop,
                "compiler": {"name": provenance["compiler"]["name"], "version": provenance["compiler"]["version"]}}
    if "source" in provenance:
        settings["sourceSnapshot"] = provenance["source"]
    return files, settings
