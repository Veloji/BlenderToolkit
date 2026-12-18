"""The scene conventions without Blender (stage S2, S2.10; spec/blender_scene.md, spec/blender_scene.schema.json).

A doc is the JSON form of a map's scene, for a map with only a route: {"format": "veloji.blenderScene", "version": 2,
"VLJ_Map": {custom properties}, "VLJ_Route": {"properties", "points", "cyclic"}, "VLJ_Markers": [{"name",
"properties"}]}, every value plain JSON (ints, texts, bools, lists, dicts). The add-on's scene.py only copies a doc into
a Blender scene and back; the INT point arrays are the truth, the view is derived (`float32(mm / 1000.0)`).

from_source(files, notices=None): a format v1 source ({"map.json": bytes, <points file>: bytes}), read by
    velojimaps.source.load (phases A to G, the same refusals as the compiler: Refused), into a doc. Width stretches are painted into per-point
    widths on the model's distances (compiler.apply_stretches: the same route part). The source's top-level extras and
    provenance.generator / shapedFrom are kept as JSON text in veloji_kept_json, never built. Auto-steering is the
    same for every map (ruling E19): a doc holds no steering, and its source writes none, so a build has the eight
    defaults (a source's own steering is not kept). A source whose steering differs from the eight defaults appends
    STEERING_RESET to `notices` (a list, when given): the import says that the map's own auto-steering is replaced by
    the common one (ruling E20 (2)).
from_delivered(manifest, part, notices=None): a delivered version (velojimaps.delivered.to_source, dist_model_mismatch
    refused) into a doc that also records the version's map id and its numbers as veloji_based_on; `notices` as above
    (delivered.to_source writes a version's steering into its source only when it is not the defaults).
to_source(doc): the doc as a source {"map.json", "route.json"}, in the form delivered.to_source writes, so that
    source, doc, source is byte-equal for every delivered version (tests/test_mapdoc.py).
"""

import json

from velojimaps import canonjson, compiler, delivered, distance, hashing, numtext, source, vrp
from velojimaps.canonjson import Num, Raw

FORMAT = "veloji.blenderScene"
VERSION = 2
DISTANCE_MODEL = "ue-catmullrom-gl5@1"
ROUTE_ID = "main"                      # sourceFormat 1.0 has one route, main (velojimaps/source.py)
POINTS_FILE = "route.json"
INT_KEYS = ("veloji_east_mm", "veloji_north_mm", "veloji_up_mm")
WIDTH_KEYS = ("veloji_left_mm", "veloji_right_mm")
STEERING_RESET = "steering_reset"      # the import's notice: the map's own auto-steering is replaced (ruling E20 (2))


class Refused(ValueError):
    """The source is refused by phases A to G; `issues` are velojimaps.source.Issue objects."""

    def __init__(self, issues):
        super().__init__(", ".join(sorted({i.code for i in issues})))
        self.issues = issues


def route_sha256(points):
    """veloji_route_sha256: SHA-256 of the INT arrays east, north, up, then left and right when present, each as
    little-endian signed 32-bit integers in point order, concatenated (spec/blender_scene.md)."""
    keys = INT_KEYS + (WIDTH_KEYS if WIDTH_KEYS[0] in points else ())
    raw = b"".join(int(v).to_bytes(4, "little", signed=True) for key in keys for v in points[key])
    return hashing.sha256_hex(raw)


def _raw(tree):
    """canonjson's tree with every Num as Raw text, so it is written again exactly as it was read."""
    if isinstance(tree, Num):
        return Raw(tree.text)
    if isinstance(tree, dict):
        return {k: _raw(v) for k, v in tree.items()}
    if isinstance(tree, list):
        return [_raw(v) for v in tree]
    return tree


def _kept(tree):
    kept = {}
    if "extras" in tree:
        kept["extras"] = tree["extras"]
    provenance = tree.get("provenance")
    if isinstance(provenance, dict):
        for key in ("generator", "shapedFrom"):
            if key in provenance:
                kept.setdefault("provenance", {})[key] = provenance[key]
    return canonjson.dumps(_raw(kept), allow_raw=True).decode("utf-8") if kept else None


def own_steering(route):
    """True when a loaded source route's steering, over the eight defaults (as the compiler takes it), differs from
    them."""
    return bool(route["steering"]) and dict(vrp.DEFAULT_STEERING, **route["steering"]) != vrp.DEFAULT_STEERING


def from_source(files, notices=None):
    snapshot = source.MemorySnapshot(files)
    try:
        src = source.load(snapshot, staff=True)
    except source.Refused as refused:
        raise Refused(refused.issues) from None
    tree = source.parse_json(snapshot.read("map.json", source.SOURCE_MAP_MAX_BYTES), "map.json")
    route = src.route
    if notices is not None and own_steering(route):
        notices.append(STEERING_RESET)
    closed = bool(route["closed"])
    points = [tuple(p) for p in src.points]
    half = route["half_width_mm"]
    widths = None
    if src.point_widths is not None or route["stretches"]:
        widths = [list(w) for w in src.point_widths] if src.point_widths is not None else [[half, half] for _ in points]
        dist, _ = distance.dist_mm(points, closed)
        compiler.apply_stretches(dist, [s[:4] for s in route["stretches"]], widths)
    f = src.frame
    frame_tree = tree["frame"]
    vmap = {"veloji_schema": VERSION, "veloji_map_id": "", "veloji_source_format": src.source_format,
            "veloji_default_locale": src.default_locale, "veloji_name": dict(src.name),
            "veloji_frame": {"kind": frame_tree["kind"], "epsg": f["epsg"],
                             "origin": {"latDeg": numtext.to_text(f["lat_nanodeg"], 9),
                                        "lonDeg": numtext.to_text(f["lon_nanodeg"], 9),
                                        "heightM": numtext.to_text(f["height_mm"], 3)},
                             "heightDatum": f["datum"], "horizontalScale": numtext.to_text(f["scale_ppb"], 9)},
            "veloji_environment": {"preset": src.environment}}
    if src.description:
        vmap["veloji_description"] = dict(src.description)
    if src.render is not None:
        vmap["veloji_render"] = {"foveation": {"level": src.render["level"], "dynamic": src.render["dynamic"]}}
    if src.attribution:
        vmap["veloji_credits"] = [[key, applies] for key, applies in src.attribution]
    if src.derived_from is not None:
        vmap["veloji_derived_from"] = dict(src.derived_from)
    kept = _kept(tree)
    if kept is not None:
        vmap["veloji_kept_json"] = kept
    master, inset, depth = route["look"]
    props = {"veloji_widths_mode": widths is not None, "veloji_half_width_mm": half,
             "veloji_pavement_mm": route["pavement_mm"],
             "veloji_look": {"master": master, "side_inset_mm": inset, "depth_mm": depth},
             "veloji_distance_model": DISTANCE_MODEL}
    arrays = {"veloji_east_mm": [p[0] for p in points], "veloji_north_mm": [p[1] for p in points],
              "veloji_up_mm": [p[2] for p in points]}
    if widths is not None:
        arrays["veloji_left_mm"] = [w[0] for w in widths]
        arrays["veloji_right_mm"] = [w[1] for w in widths]
    props["veloji_route_sha256"] = route_sha256(arrays)
    markers = []
    n = 0
    for obj in src.objects:
        if obj["type"] == "core.start":
            markers.insert(0, {"name": "VLJ_Start", "properties": {"veloji_type": "start", "veloji_id": obj["id"],
                                                                   "veloji_at_mm": obj["at"]}})
        else:
            n += 1
            markers.append({"name": f"VLJ_Segment_{n}",
                            "properties": {"veloji_type": "segment", "veloji_id": obj["id"],
                                           "veloji_name": dict(obj["name"]), "veloji_from_mm": obj["from"],
                                           "veloji_to_mm": obj["to"]}})
    return {"format": FORMAT, "version": VERSION, "VLJ_Map": vmap,
            "VLJ_Route": {"properties": props, "points": arrays, "cyclic": closed}, "VLJ_Markers": markers}


def from_delivered(manifest_bytes, route_part_bytes, notices=None):
    files, settings = delivered.to_source(manifest_bytes, route_part_bytes)
    doc = from_source(files, notices)
    read = vrp.read(route_part_bytes, delivered.CAPABILITIES)
    doc["VLJ_Map"]["veloji_map_id"] = settings["mapId"]
    doc["VLJ_Map"]["veloji_based_on"] = {"revision": settings["revision"],
                                         "manifestSha256": hashing.sha256_hex(manifest_bytes),
                                         "gameplayHash": read.gameplay_hash.split(":", 1)[1]}
    return doc


def _mm(value):
    return Raw(numtext.to_text(value, 3))


def to_source(doc):
    vmap = doc["VLJ_Map"]
    vroute = doc["VLJ_Route"]
    props = vroute["properties"]
    look = props["veloji_look"]
    road = {"rideHalfWidthM": _mm(props["veloji_half_width_mm"]), "pavementM": _mm(props["veloji_pavement_mm"]),
            "look": {"master": look["master"], "sideInsetM": _mm(look.get("side_inset_mm", 6000)),
                     "depthM": _mm(look.get("depth_mm", 4000))}}
    route = {"routeId": ROUTE_ID, "points": {"file": POINTS_FILE}, "closedLoop": bool(vroute["cyclic"]), "road": road}
    objects = []
    for marker in doc["VLJ_Markers"]:
        p = marker["properties"]
        if p["veloji_type"] == "start":
            objects.append({"id": p["veloji_id"], "type": "core.start", "typeVersion": 1, "routeId": ROUTE_ID,
                            "props": {"atDistM": _mm(p["veloji_at_mm"])}})
        else:
            objects.append({"id": p["veloji_id"], "type": "core.segment", "typeVersion": 1, "routeId": ROUTE_ID,
                            "props": {"name": p["veloji_name"], "fromDistM": _mm(p["veloji_from_mm"]),
                                      "toDistM": _mm(p["veloji_to_mm"])}})
    objects.sort(key=lambda o: o["id"].encode("ascii"))       # the route part's order (vrp.profile_records)
    f = vmap["veloji_frame"]
    tree = {"sourceFormat": vmap["veloji_source_format"], "defaultLocale": vmap["veloji_default_locale"],
            "name": vmap["veloji_name"],
            "frame": {"kind": f["kind"], "epsg": f["epsg"],
                      "origin": {"latDeg": Raw(f["origin"]["latDeg"]), "lonDeg": Raw(f["origin"]["lonDeg"]),
                                 "heightM": Raw(f["origin"]["heightM"])},
                      "heightDatum": f["heightDatum"], "horizontalScale": Raw(f["horizontalScale"])},
            "routes": [route], "objects": objects}
    if "veloji_environment" in vmap:
        tree["environment"] = vmap["veloji_environment"]
    if "veloji_description" in vmap:
        tree["description"] = vmap["veloji_description"]
    if "veloji_render" in vmap:
        tree["render"] = vmap["veloji_render"]
    if vmap.get("veloji_credits"):
        tree["attribution"] = [{"key": key, "appliesTo": applies} for key, applies in vmap["veloji_credits"]]
    provenance = {}
    if "veloji_derived_from" in vmap:
        provenance["derivedFrom"] = vmap["veloji_derived_from"]
    if "veloji_kept_json" in vmap:
        kept = _raw(canonjson.loads(vmap["veloji_kept_json"].encode("utf-8"), 64, keys_ascii_unique_case=False,
                                    reject_null=False, reject_nul=False))
        if "extras" in kept:
            tree["extras"] = kept["extras"]
        provenance.update(kept.get("provenance", {}))
    if provenance:
        tree["provenance"] = provenance
    points = vroute["points"]
    widths = props["veloji_widths_mode"]
    columns = ["eastM", "northM", "upM"] + (["rideLeftM", "rideRightM"] if widths else [])
    rows = []
    for i in range(len(points["veloji_east_mm"])):
        row = [_mm(points[key][i]) for key in INT_KEYS]
        if widths:
            row += [_mm(points[key][i]) for key in WIDTH_KEYS]
        rows.append(row)
    return {"map.json": canonjson.dumps_pretty(tree),
            POINTS_FILE: canonjson.dumps_pretty({"format": "veloji.routePoints", "version": 1, "columns": columns,
                                                 "rows": rows})}


def plain(doc):
    """The doc as compact JSON text (for tests and for kept copies)."""
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
