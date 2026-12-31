"""The add-on's functions for AI clients (A1-R1): plain functions that take plain values and return one small dict.

Every result has `ok`; a failure also has `error` and `fix`. Results hold numbers, names and hash prefixes, never
bytes, links or bpy objects, and are at most 8 KiB (only guide() and help() may be longer). Each function catches its
own errors. In Blender `import veloji_maps` gives this module (the alias register() sets).
"""

import functools
import json
import os
import sys

ADDON_VERSION = "0.8.0"
CONVENTIONS_VERSION = 2              # VLJ_Map["veloji_schema"] (spec/blender_scene.md)
MAX_RESULT_BYTES = 8 * 1024
MAX_LONG_BYTES = 20000               # guide() and help()
VENDOR = None                        # <add-on>/vendor, set by register()
FOREIGN_LIBRARY = None               # the file of a velojimaps imported from elsewhere, if any (A2's "imported twice")
PUBLIC = {}                          # name -> (function, one-line contract)


def _file_of(module):
    return os.path.abspath(getattr(module, "__file__", "") or "")


def use_vendor(vendor):
    """Called by register(): remember the vendored folder; refuse to run if another velojimaps is already imported.

    An update in a running Blender imports this module anew but leaves the old version's libraries loaded, so the
    first call drops them. Later calls (the add-on disabled and enabled) must not: this version's modules hold them."""
    global VENDOR, FOREIGN_LIBRARY
    inside = os.path.abspath(vendor) + os.sep
    if VENDOR is None:
        for name, module in list(sys.modules.items()):
            if name.split(".")[0] in ("velojimaps", "velojimaps_visual") and _file_of(module).startswith(inside):
                del sys.modules[name]
    VENDOR = vendor
    loaded = sys.modules.get("velojimaps")
    FOREIGN_LIBRARY = None
    if loaded is not None and not _file_of(loaded).startswith(inside):
        FOREIGN_LIBRARY = _file_of(loaded)


def _size(res):
    return len(json.dumps(res, ensure_ascii=False, default=str).encode("utf-8"))


def shorten(res, limit=MAX_RESULT_BYTES):
    """Keep a result within `limit` bytes: halve its longest list or mapping and say how many items were left out."""
    res = json.loads(json.dumps(res, ensure_ascii=False, default=str))
    while _size(res) > limit:
        longest = None
        for key, value in res.items():
            if isinstance(value, (list, dict)) and len(value) > 1:
                n = _size(value)
                if longest is None or n > longest[1]:
                    longest = (key, n)
        if longest is None:
            return {"ok": False, "error": "result_too_large", "fix": "ask for a shorter stretch or fewer items"}
        key = longest[0]
        value = res[key]
        keep = len(value) // 2
        omitted = len(value) - keep + res.get(key + "Omitted", 0)
        res[key] = value[:keep] if isinstance(value, list) else dict(list(value.items())[:keep])
        res[key + "Omitted"] = omitted
    return res


def _in_edit_mode():
    import bpy
    return next((o.name for o in bpy.data.objects if o.mode == "EDIT"), None)


def _undo_step(name):
    """One undo step per changing call in a window (S2.4: the bridge can push undo and the unsaved mark works)."""
    import bpy
    if not bpy.app.background:
        try:
            bpy.ops.ed.undo_push(message=f"veloji_maps: {name}")
        except RuntimeError:
            pass


def public(contract, long=False, mutating=False):
    """Register a function for Claude and the command line; catch its errors; keep its result small. A changing
    function works in Object Mode only and is one undo step in a window."""
    def wrap(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                if FOREIGN_LIBRARY is not None and fn.__name__ not in ("hello", "help"):
                    return {"ok": False, "error": "velojimaps_imported_twice",
                            "fix": "another add-on or path loaded its own velojimaps; disable it and restart Blender"}
                if mutating and _in_edit_mode():
                    return {"ok": False, "error": "edit_mode", "fix": f"leave Edit Mode on {_in_edit_mode()} first"}
                res = fn(*args, **kwargs)
                if mutating and isinstance(res, dict) and res.get("ok", True) and res.get("applied", True):
                    _undo_step(fn.__name__)
                if callable(res):                    # job_wait's deferred checker for the Blender MCP
                    return res
                res = {"ok": True} if res is None else res
                res.setdefault("ok", True)
                if long:
                    return res if _size(res) <= MAX_LONG_BYTES else {"ok": False, "error": "result_too_large",
                                                                     "fix": "ask for one topic"}
                return shorten(res)
            except Exception as ex:  # noqa: BLE001 - every function answers with a dict
                return shorten({"ok": False, "error": f"{type(ex).__name__}: {ex}", "fix": "see help()"})
        PUBLIC[fn.__name__] = (call, contract)
        return call
    return wrap


def _library():
    import velojimaps
    from velojimaps import rules
    return velojimaps, rules


def _profile_folder():
    if (__package__ or "").startswith("bl_ext."):
        import bpy
        return bpy.utils.extension_path_user(__package__, path="", create=True)
    return None


@public("pid, Blender version, open file, add-on version, profile folder, noPictures (call it first)")
def hello():
    import bpy
    from . import scene_keys
    return {"pid": os.getpid(), "blender": bpy.app.version_string, "file": bpy.data.filepath,
            "addon": ADDON_VERSION, "profile": _profile_folder(), "noPictures": scene_keys.no_pictures()}


@public("every function with its one-line contract", long=True)
def help():  # noqa: A001 - the name Claude calls
    return {"functions": {name: contract for name, (_, contract) in sorted(PUBLIC.items())}}


@public("versions, Blender, file, is there a map, unsaved changes, jobs running, noPictures")
def status():
    import hashlib

    import bpy

    from . import scene_keys
    velojimaps, rules = _library()
    where = os.path.abspath(velojimaps.__file__)
    ours = VENDOR is not None and where.startswith(os.path.abspath(VENDOR) + os.sep)
    table_bytes = rules.TABLE_PATH.read_bytes()
    table = json.loads(table_bytes)
    return {"addon": ADDON_VERSION, "velojimaps": velojimaps.__version__, "velojimapsFrom": "vendor" if ours else "path",
            "conventions": CONVENTIONS_VERSION,
            "ruleTable": {"version": table["version"], "rows": len(table["rules"]),
                          "sha256": hashlib.sha256(table_bytes).hexdigest()[:8]},
            "blender": bpy.app.version_string, "file": os.path.basename(bpy.data.filepath),
            "hasMap": scene_keys.has_map(), "unsaved": bool(bpy.data.is_dirty), "jobsRunning": _jobs_running(),
            "noPictures": scene_keys.no_pictures()}


def _jobs_running():
    from . import jobs
    return jobs.running()


def command_line(argv):
    """The Blender command line: `veloji <function> <json>`, one JSON line, exit 0 when ok, else 1 (A1-R1)."""
    if len(argv) != 2:
        print(json.dumps({"ok": False, "error": "usage", "fix": "veloji <function> <json object of its arguments>"}))
        return 1
    name, text = argv
    entry = PUBLIC.get(name)
    if entry is None:
        print(json.dumps({"ok": False, "error": f"unknown function {name}", "fix": "veloji help '{}'"}))
        return 1
    try:
        kwargs = json.loads(text)
        if not isinstance(kwargs, dict):
            raise ValueError("the arguments are not a JSON object")
    except ValueError as ex:
        print(json.dumps({"ok": False, "error": f"bad arguments: {ex}", "fix": "give one JSON object, '{}' for none"}))
        return 1
    res = entry[0](**kwargs)
    if name in ("build_start", "test_on_quest", "benchmark") and res.get("ok"):
        import time
        while True:                                   # the command line waits for the launched job
            res = build_status(res["job"]) if name == "build_start" else quest_job()
            if res.get("state") != "running":
                break
            print(json.dumps({"progress": res.get("progress", {})}))
            time.sleep(1.0)
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0 if res.get("ok") else 1


def _doc():
    from . import scene
    return scene.read()


def _mm_of(metres):
    return int(round(float(metres) * 1000))


@public("position (m), heading, widths at a distance along the route (m)")
def where(at_m):
    from . import view
    doc = _doc()
    return view.point_at(doc["VLJ_Route"]["points"], doc["VLJ_Route"]["cyclic"], _mm_of(at_m))


@public("frame the window's 3D view on the route at a distance (m); no picture, no file; framed false without a window")
def show(at_m):
    from . import view
    p = where(at_m)
    if not p.get("ok"):
        return p
    p["framed"] = view.frame((p["eastM"], p["northM"], p["upM"]), 60.0)
    return p


@public("frame the window's 3D view on the whole route; framed false without a window")
def show_overview():
    from . import view
    pts = _doc()["VLJ_Route"]["points"]
    east, north, up = pts["veloji_east_mm"], pts["veloji_north_mm"], pts["veloji_up_mm"]
    centre = ((min(east) + max(east)) / 2000.0, (min(north) + max(north)) / 2000.0, (min(up) + max(up)) / 2000.0)
    radius = max(max(east) - min(east), max(north) - min(north)) / 1000.0
    return {"framed": view.frame(centre, radius), "centreM": [round(c, 1) for c in centre], "spanM": round(radius, 1)}


GPX_IN_CALL_BYTES = 1_048_576            # larger GPX files are shaped by a job (R57)
FIX_GPX = "use a GPX recording of a loop, or a larger privacy_m for a recording that does not close"


def _issues(issues):
    """Codes and places only, never a text of the source (M16)."""
    out = []
    for i in issues:
        i = i.to_json() if hasattr(i, "to_json") else i
        out.append({k: i[k] for k in ("code", "at", "file") if k in i})
    return out


def _write(doc):
    from . import scene
    drawn = scene.write(doc)
    segments = sum(1 for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "segment")
    return {"points": len(doc["VLJ_Route"]["points"]["veloji_east_mm"]), "lengthM": drawn["lengthMm"] / 1000.0,
            "segments": segments, "loop": bool(doc["VLJ_Route"]["cyclic"])}


NOTICES = {"steering_reset": "this map's own auto-steering is replaced by the common one"}     # ruling E20 (2)


def _with_notices(out, codes):
    if codes:
        out["notices"] = out.get("notices", []) + [{"code": c, "message": NOTICES[c]} for c in codes]
    return out


def _source_files(folder):
    from pathlib import Path

    from velojimaps import source
    snap = source.FolderSnapshot(Path(folder))
    return {name: snap.read(name, source.SOURCE_FILE_MAX_BYTES) for name in snap.names()}


@public("a format v1 source folder (map.json + points) into the scene; refusals with the compiler's codes; a notice "
        "steering_reset when its own auto-steering is replaced by the common one")
def import_source(folder):
    from velojimaps import mapdoc
    notices = []
    try:
        doc = mapdoc.from_source(_source_files(folder), notices)
    except mapdoc.Refused as refused:
        issues = _issues(refused.issues)
        return {"ok": False, "error": issues[0]["code"], "issues": issues,
                "fix": "correct the source as the format description says, then import it again"}
    return _with_notices(_write(doc), notices)


def _table_min_length_mm():
    from velojimaps import rules
    row = next((r for r in rules.load_table()["rules"] if r["code"] == "route_too_short"), None)
    return int(row["minMm"]) if row and "minMm" in row else 0


def _shaped(files, shaping, shaping_id):
    from velojimaps import draft, mapdoc
    shaping = draft.plain(shaping)
    doc = mapdoc.from_source({k: (v.encode("utf-8") if isinstance(v, str) else v) for k, v in files.items()})
    if shaping.get("lineShiftM") is not None:
        from . import road
        road.mark_smoothed(doc["VLJ_Route"])
    out = _write(doc)
    out["shapingId"] = shaping_id
    if str(shaping.get("trimmedM")) in ("0", "None"):
        out["notices"] = [{"code": "starts_where_recording_began",
                           "message": "the line starts where the recording began"}]
    out["shaping"] = {k: shaping[k] for k in ("pointsRead", "pointsUsed", "endsApartM", "trimmedM", "privacyM",
                                               "spacingM", "lineShiftM") if k in shaping}
    return out


def _apply_shaped(result):
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error"), "issues": _issues(result.get("issues", [])), "fix": FIX_GPX}
    return _shaped(result["files"], result["shaping"], result["shapingId"])


@public("shape a GPX file into the scene (map_id only for the start gate's id, named back as shapingId); a file over "
        "1 MiB is a job: poll job_status(job)")
def import_gpx(path, name, start_at_m=0, spacing_m=2, privacy_m=300, map_id=None):
    from velojimaps import draft, gpxshape

    from . import jobs, scene_keys
    shaping_id = map_id or scene_keys.map_id() or draft.new_shaping_id()
    args = {"path": os.path.abspath(path), "name": name, "mapId": shaping_id, "spacingMm": _mm_of(spacing_m),
            "privacyMm": _mm_of(privacy_m), "startMm": _mm_of(start_at_m), "minLengthMm": _table_min_length_mm()}
    if os.path.getsize(path) > GPX_IN_CALL_BYTES:
        jobs.on_done("shape_gpx", _apply_shaped)
        st = jobs.start_job("shape_gpx", args)
        if not st.get("ok"):
            return st
        return {"ok": True, "job": st["job"], "state": "running", "shapingId": shaping_id,
                "fix": "poll job_status(job)"}
    shaped = gpxshape.shape_file(args["path"], shaping_id, name, spacing_mm=args["spacingMm"],
                                 privacy_mm=args["privacyMm"], min_route_length_mm=args["minLengthMm"],
                                 start_mm=args["startMm"])
    if not shaped.ok:
        return {"ok": False, "error": shaped.issues[0]["code"], "issues": _issues(draft.plain(shaped.issues)),
                "fix": FIX_GPX}
    return _shaped(shaped.files, shaped.shaping, shaping_id)


def _pack_files(folder):
    from pathlib import Path

    from velojimaps import safefs
    folder = Path(folder)
    return {name: safefs.read_in_folder(folder, name, 2 * 1024 * 1024 * 1024)
            for name in safefs.list_snapshot(folder, 4096, 4) if name != "build.json"}


def _read_delivered(folder):
    """(manifest, route part) of a delivered version read as a reader reads it; (None, code) when refused."""
    from velojimaps import delivered, hashing, reader
    files = _pack_files(folder)
    read = reader.read_pack_files(files, None, capabilities=delivered.CAPABILITIES)
    if read.outcome.result != "load":
        return None, read.outcome.code or read.outcome.result
    profile = json.loads(files["manifest.json"])["routes"][0]["profile"]
    return (files["manifest.json"], files[hashing.blob_path(profile.split(":")[1])], files), None


@public("a delivered version from a folder into the scene, read as a reader reads "
        "it; records its map id and revision as basedOn; a notice steering_reset as import_source")
def open_route(pack_folder):
    from velojimaps import delivered, mapdoc
    parts, code = _read_delivered(pack_folder)
    if parts is None:
        return {"ok": False, "error": code, "fix": "open a version a reader loads"}
    notices = []
    try:
        doc = mapdoc.from_delivered(*parts[:2], notices)
    except delivered.Refused as refused:
        return {"ok": False, "error": refused.code, "fix": "open a version whose stored distances are the model's"}
    except mapdoc.Refused as refused:
        issues = _issues(refused.issues)
        return {"ok": False, "error": issues[0]["code"], "issues": issues, "fix": "open another version"}
    lost = _rules_the_scene_cannot_hold(parts[2], doc)
    if lost:
        return {"ok": False, "error": lost[0], "fix": "this version breaks a rule on bytes a scene does not keep "
                                                     "(the table's fix says which); open another version"}
    out = _write(doc)
    out.update(mapId=doc["VLJ_Map"]["veloji_map_id"], revision=doc["VLJ_Map"]["veloji_based_on"]["revision"])
    return _with_notices(out, notices)


COMMON_STEERING_CODE = "steering_not_default"     # the table's code for a version's own auto-steering (ruling E19)


def _rules_the_scene_cannot_hold(files, doc):
    """The table's refusals of a delivered version whose map, built again from a scene, is accepted: rules on bytes
    the scene does not keep (a credit's text, for example). open_route refuses those (S2.15). A version's own
    auto-steering is not one of them: a scene holds no steering, so its build has the common one (ruling E19)."""
    from velojimaps import rules
    theirs = [i["code"] for i in rules.check_version(files)
              if i["severity"] == "error" and i["code"] != COMMON_STEERING_CODE]
    if not theirs:
        return []
    based = doc["VLJ_Map"]["veloji_based_on"]
    ours = {i["code"] for i in build_in_memory(doc, map_id=doc["VLJ_Map"]["veloji_map_id"],
                                               revision=based["revision"])["issues"] if i["severity"] == "error"}
    return [] if ours else theirs              # the scene still holds a refusal of its own: the author fixes that


@public("check the saved version in folder and count its scenery files in a background job")
def inspect(folder):
    import bpy
    from . import jobs
    root = os.path.dirname(bpy.data.filepath)
    return jobs.start_job("inspect", {"folder": os.path.abspath(os.path.join(root, os.fspath(folder)))})


@public("state, phase, counts, refusals of any job; applies a finished GPX import")
def job_status(job):
    from . import jobs
    jobs.on_done("shape_gpx", _apply_shaped)
    return jobs.job_status(job)


@public("ask a running job to stop")
def job_cancel(job):
    from . import jobs
    return jobs.job_cancel(job)


@public("in a window, wait for a job up to max_s (capped at 22.5 s) as a deferred answer; else the status now")
def job_wait(job, max_s=0):
    from . import jobs
    jobs.on_done("shape_gpx", _apply_shaped)
    return jobs.job_wait(job, max_s)


def _rewrite(doc, **extra):
    out = _write(doc)
    out.update(extra)
    return out


def _segments(doc):
    return [m for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "segment"]


def _renumber(doc):
    start = [m for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "start"]
    segs = _segments(doc)
    for k, m in enumerate(segs):
        m["name"] = f"VLJ_Segment_{k + 1}"
    doc["VLJ_Markers"] = start + segs


def _segment(doc, seg_id):
    found = next((m for m in _segments(doc) if m["properties"]["veloji_id"] == seg_id), None)
    if found is None:
        raise LookupError(f"no segment {seg_id}")
    return found


@public("set the map's name in one locale (default: the map's default locale)", mutating=True)
def set_name(text, locale=None):
    doc = _doc()
    locale = locale or doc["VLJ_Map"]["veloji_default_locale"]
    doc["VLJ_Map"]["veloji_name"][locale] = text
    return _rewrite(doc, locale=locale)


@public("move the start gate to a distance (m) along the route; no point moves. turned: true, the loop now begins at the "
        "gate and distances count from there. With scenery, ride widths or a hidden road turned is false: only the gate "
        "moves, and distances count from where they did", mutating=True)
def set_start(at_m):
    from velojimaps import mapdoc, startmove

    from . import road, scene, scene_visual, view
    doc = _doc()
    _, length = view.distances(doc["VLJ_Route"]["points"], doc["VLJ_Route"]["cyclic"])
    start = next(m for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "start")
    target = _mm_of(at_m)
    delta = (target - start["properties"]["veloji_at_mm"]) % length if doc["VLJ_Route"]["cyclic"] else \
        target - start["properties"]["veloji_at_mm"]
    if delta == 0:
        return {"changed": False, "atM": target / 1000.0}
    route = doc["VLJ_Route"]
    settled = "veloji_left_mm" in route["points"] or route["properties"].get("veloji_hidden_road_mm") or \
        any(True for name in scene.VISUAL for _ in scene_visual._objects(name))
    # startmove turns a loop whose start is at 0, its heights and distances too. Scenery and ride widths would not follow,
    # so there, as with any other start, only the gate moves (the format's atDistM)
    stays = not route["cyclic"] or start["properties"]["veloji_at_mm"] != 0 or settled
    if stays and not (0 <= target < length if route["cyclic"] else 0 <= target <= length):
        return {"ok": False, "error": "move_outside_route", "fix": f"give a distance under {length / 1000.0} m"}
    place = target if stays else target % length
    for marker in _segments(doc):
        low, high = (marker["properties"][key] for key in ("veloji_from_mm", "veloji_to_mm"))
        if low < place < high or low > high and not high <= place <= low:
            return {"ok": False, "error": "start_inside_segment", "fix": "choose a place outside the timed segment "
                    f"from {low / 1000.0} to {high / 1000.0} m"}
    if stays:
        start["properties"]["veloji_at_mm"] = target
        return _rewrite(doc, atM=target / 1000.0, turned=False)
    from velojimaps import canonjson
    src = mapdoc.to_source(doc)
    tree = mapdoc._raw(canonjson.loads(src["map.json"], 64, keys_ascii_unique_case=False, reject_null=False,
                                       reject_nul=False))
    tree["routes"][0]["distanceModel"] = mapdoc.DISTANCE_MODEL           # what startmove reads (the shaper writes it)
    moved = startmove.move(canonjson.dumps_pretty(tree), src["route.json"], delta)
    if moved.result != "moved":
        issue = moved.issues[0]
        issue = issue.to_json() if hasattr(issue, "to_json") else issue
        return {"ok": False, "error": issue["code"], "fix": "choose another place for the start"}
    new = mapdoc.from_source(moved.files)
    for key in ("veloji_map_id", "veloji_based_on", "veloji_kept_json"):
        if key in doc["VLJ_Map"]:
            new["VLJ_Map"][key] = doc["VLJ_Map"][key]
    if road.is_smoothed(route):
        road.mark_smoothed(new["VLJ_Route"])
    return _rewrite(new, atM=target / 1000.0, turned=True)


@public("add a timed segment from_m to to_m (m along the route) with a name in the default locale", mutating=True)
def add_segment(name, from_m, to_m):
    import secrets, time
    doc = _doc()
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    seg_id = "".join("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[(value >> (5 * i)) & 31] for i in range(25, -1, -1))
    doc["VLJ_Markers"].append({"name": "VLJ_Segment_0", "properties": {
        "veloji_type": "segment", "veloji_id": seg_id, "veloji_name": {doc["VLJ_Map"]["veloji_default_locale"]: name},
        "veloji_from_mm": _mm_of(from_m), "veloji_to_mm": _mm_of(to_m)}})
    _renumber(doc)
    return _rewrite(doc, id=seg_id)


@public("change a segment's name (default locale), from_m or to_m", mutating=True)
def set_segment(id, name=None, from_m=None, to_m=None):  # noqa: A002 - the name Claude calls
    doc = _doc()
    seg = _segment(doc, id)["properties"]
    if name is not None:
        seg["veloji_name"][doc["VLJ_Map"]["veloji_default_locale"]] = name
    if from_m is not None:
        seg["veloji_from_mm"] = _mm_of(from_m)
    if to_m is not None:
        seg["veloji_to_mm"] = _mm_of(to_m)
    return _rewrite(doc, id=id)


@public("remove a segment", mutating=True)
def remove_segment(id):  # noqa: A002
    doc = _doc()
    seg = _segment(doc, id)
    doc["VLJ_Markers"].remove(seg)
    _renumber(doc)
    return _rewrite(doc, removed=id)


@public("paint the ride widths left_m and right_m from from_m to to_m (m), with ramps of 4 cm a metre: outside a "
        "narrower stretch, inside a wider one. Says how long the ramps are (rampM) and the widths reached",
        mutating=True)
def set_ride_widths(from_m, to_m, left_m, right_m):
    from velojimaps import mapdoc, ridingline

    from . import road, view
    doc = _doc()
    route = doc["VLJ_Route"]
    pts, props, start, end = route["points"], route["properties"], _mm_of(from_m), _mm_of(to_m)
    if end < start and not route["cyclic"]:
        return {"ok": False, "error": "stretch_order", "fix": "give from_m before to_m: only a loop has a stretch "
                "across its start"}
    dist, length = view.distances(pts, route["cyclic"])
    keys = ("veloji_left_mm", "veloji_right_mm")
    before = [pts.get(key) or [props["veloji_half_width_mm"]] * len(dist) for key in keys]
    ramps, reached, notices = [], [], []
    for key, side, old, width in zip(keys, ("left", "right"), before, (left_m, right_m)):
        pts[key] = list(old)
        ramp, most = ridingline.paint(pts[key], dist, length, route["cyclic"], start, end, _mm_of(width))
        ramps.append(ramp)
        reached.append(most)
        beside = road.ramps_left(pts[key], dist, length, start, end, _mm_of(width)) if most is not None else None
        if beside:
            whole = f"from {beside[0] // 1000} to {beside[1] // 1000 + 1} m"
            notices.append({"code": "ramps_left", "message": f"the road stays narrower on the {side} beside the stretch: "
                            f"these may be the ramps of an earlier width. Paint {whole} to take them away"})
    props["veloji_widths_mode"] = True
    props["veloji_route_sha256"] = mapdoc.route_sha256(pts)
    out = _rewrite(doc, pointsPainted=sum(1 for a, b in zip(zip(*before), zip(*(pts[key] for key in keys))) if a != b),
                   rampM=max(ramps) / 1000.0)
    if reached[0] is not None:
        out.update(leftM=reached[0] / 1000.0, rightM=reached[1] / 1000.0)
        if reached[0] < _mm_of(left_m) or reached[1] < _mm_of(right_m):
            notices.append({"code": "stretch_too_short", "message": "the stretch is too short for its ramps and does "
                            "not reach the whole width: make it longer"})
    if notices:
        out["notices"] = notices
    return out


@public("compare the ride widths with the drawn road: medians (m) and places outside it or unused. apply=True fits them "
        "margin_m inside the asphalt, with ramps. objects names the road's meshes, by default those with mat.road@1",
        mutating=True)
def fit_ride_widths(objects=None, margin_m=0.35, apply=False):
    from . import road
    doc = _doc()
    out = road.fit_ride_widths(doc, objects, margin_m, apply)
    return _rewrite(doc, **out) if out.get("applied") else out


@public("preview the line without its kinks, which jolt a rider at the edge of the road: kinks before and after, shift "
        "(m, at most 0.5). apply=True moves the line. Start and segments keep their places on the ground", mutating=True)
def smooth_route(apply=False):
    from . import road
    doc = _doc()
    out = road.smooth_route(doc, apply)
    return _rewrite(doc, **out) if out.get("applied") else out


@public("set the road's ride half width and pavement (m)", mutating=True)
def set_road(half_width_m=None, pavement_m=None):
    doc = _doc()
    props = doc["VLJ_Route"]["properties"]
    if half_width_m is not None:
        props["veloji_half_width_mm"] = _mm_of(half_width_m)
    if pavement_m is not None:
        props["veloji_pavement_mm"] = _mm_of(pavement_m)
    return _rewrite(doc)


@public("set the credits: a list of [key, appliesTo] from the credit catalogue", mutating=True)
def set_credits(credits):
    doc = _doc()
    if credits:
        doc["VLJ_Map"]["veloji_credits"] = [[str(k), str(a)] for k, a in credits]
    else:
        doc["VLJ_Map"].pop("veloji_credits", None)
    return _rewrite(doc)


@public("bring the INT truth up to date after a person edited the curve; says how many points changed; "
        "mode='reversed' keeps a switched direction", mutating=True)
def sync_route(mode=None):
    from . import scene
    return scene.sync_route(mode)


_LAST_BUILD = {}                     # the last in-memory build, by its key (ruling E20 (4))


def forget_last_build():
    """Drop the kept build (for tests: the next build is made afresh)."""
    _LAST_BUILD.clear()


def _build_numbers(doc):
    """The numbers a build of this scene takes: veloji_map_id and veloji_based_on.revision + 1, else a draft (None,
    None); and veloji_based_on."""
    from velojimaps import draft

    vmap = doc["VLJ_Map"]
    map_id = vmap.get("veloji_map_id")
    if not map_id or map_id == draft.DRAFT_MAP_ID:
        return None, None, None
    based = vmap.get("veloji_based_on")
    return map_id, (based["revision"] + 1 if based else None), based


def build_in_memory(doc=None, map_id=None, revision=None, files=None):
    """draft.build of the scene's exported source (`files`, else made from `doc` or the scene). The last result is kept
    under the SHA-256 of each exported file and the numbers: draft.build gives the same version for the same source
    and numbers, so build_start() reuses validate()'s build of the same scene state, and any change to the scene
    makes a new key (ruling E20 (4))."""
    from velojimaps import draft, hashing, mapdoc
    files = files if files is not None else mapdoc.to_source(doc or _doc())
    key = (tuple((name, hashing.sha256_hex(data)) for name, data in sorted(files.items())), map_id, revision)
    if _LAST_BUILD.get("key") != key:
        built = draft.build(files, map_id=map_id, revision=revision)
        _LAST_BUILD.clear()
        _LAST_BUILD.update(key=key, built=built)
    return dict(_LAST_BUILD["built"])


@public("record the map id and revision of a prepared version, after checking that its route part "
        "is the scene's last build; else not_last_build", mutating=True)
def set_based_on(pack_folder):
    from velojimaps import delivered, hashing, vrp

    from . import scene
    parts, code = _read_delivered(pack_folder)
    if parts is None:
        return {"ok": False, "error": code, "fix": "give the prepared version folder"}
    manifest, part, _ = parts
    theirs = vrp.read(part, delivered.CAPABILITIES).gameplay_hash
    ours = build_in_memory()["gameplayHash"]
    if ours != theirs:
        return {"ok": False, "error": "not_last_build", "fix": "build the scene and upload that build"}
    tree = json.loads(manifest)
    scene.set_key("map", "veloji_map_id", tree["mapId"])
    scene.set_key("map", "veloji_based_on", {"revision": tree["revision"], "manifestSha256": hashing.sha256_hex(manifest),
                                             "gameplayHash": theirs.split(":", 1)[1]})
    _, next_revision, _ = _build_numbers({"VLJ_Map": scene.root()})
    return {"mapId": tree["mapId"], "revision": tree["revision"], "nextRevision": next_revision or 1}


VIEW_EXACT_MM = 16_384_000                # float32 holds whole mm exactly up to 16,384 m from the origin (F37, F45)


def _issue(i):
    """One issue for Claude: code, severity, where, fix, actor (the rule table's texts; never a source text)."""
    out = {"code": i["code"], "severity": i.get("severity", "error"), "where": i.get("on") or i.get("at") or "",
           "fix": i.get("fix", ""), "actor": i.get("actor", "claude")}
    if i.get("message"):
        out["message"] = i["message"]
    return out


WARNING_FIXES = {
    "comfort_kink": "a rider at the edge of the road is jolted here: call v.smooth_route(apply=True) once, but not on "
                    "a line from Creator Kit 1.8.0, which is smoothed already. Corners that stay need a rounder curve",
    "width_step": "a rider at the edge of the road is jolted here: paint the narrower stretch again with "
                  "v.set_ride_widths(from_m, to_m, left_m, right_m), which makes ramps at both ends"}
SMOOTHED_FIX = ("a rider at the edge of the road is jolted here, and the line is smoothed already: move its points here "
                "onto a rounder curve in Edit Mode, then call v.sync_route()")


def _warning(w, smoothed):
    fix = SMOOTHED_FIX if smoothed and w["code"] == "comfort_kink" else WARNING_FIXES.get(w["code"], "")
    return {"code": w["code"], "severity": "warning", "where": w.get("at", ""), "params": w.get("params", {}),
            "fix": fix, "actor": "claude" if fix else "person"}


def _scene_issues(doc):
    from velojimaps import mapdoc

    from . import scene
    out = []
    from . import scene_visual
    if scene_visual.has_visual():
        out.extend(scene_visual.issues_for(doc))
    pts = doc["VLJ_Route"]["points"]
    stored = doc["VLJ_Route"]["properties"].get("veloji_route_sha256")
    if stored and mapdoc.route_sha256(pts) != stored:
        out.append({"code": "route_not_synced", "severity": "error", "where": "VLJ_Route",
                    "fix": "the route was changed outside the add-on: call sync_route()", "actor": "claude"})
    far = [i for i in range(len(pts["veloji_east_mm"]))
           if max(abs(pts[k][i]) for k in ("veloji_east_mm", "veloji_north_mm", "veloji_up_mm")) > VIEW_EXACT_MM]
    if far:
        out.append({"code": "view_precision", "severity": "warning", "where": f"VLJ_Route points {far[0]} to {far[-1]}",
                    "fix": "the window shows these points to about 1 mm only; the build uses the exact values",
                    "actor": "person", "points": len(far)})
    for key in scene.unknown_keys():
        out.append({"code": "keys.unknown", "severity": "warning", "where": key, "fix": "the key is not read",
                    "actor": "person"})
    return out


def _cache_warnings():
    import bpy
    from pathlib import Path
    from velojimaps_visual.cache import BuildCache
    if not bpy.data.filepath:
        return []
    folder = Path(bpy.data.filepath).with_suffix(".veloji") / "cache"
    return [dict(warning, where="cache", actor="person") for warning in BuildCache(folder).warnings]


def _check_built(built, doc):
    """draft.build's issues (the compiler's and the table's) and its comfort warnings, as Claude reads them."""
    from . import road
    smoothed = road.is_smoothed(doc["VLJ_Route"])
    return [_issue(i) for i in built["issues"]], [_warning(w, smoothed) for w in built["warnings"]] + _cache_warnings()


@public("remove cached visual files unused by the latest keep_versions builds of this saved map")
def clean_cache(keep_versions=3):
    from pathlib import Path
    import bpy
    from velojimaps_visual import cache
    if not bpy.data.filepath:
        return {"ok": False, "error": "file_not_saved", "fix": "save the file first"}
    if type(keep_versions) is not int or keep_versions < 0:
        return {"ok": False, "error": "invalid_argument", "fix": "set keep_versions to a nonnegative integer"}
    blend = Path(bpy.data.filepath)
    return cache.clean(blend.with_suffix(".veloji") / "cache", keep_versions)


@public("measure selected vertical wall quads in Object Mode. Use apply=True for mat.building@1, three UV maps and RGBA", mutating=True)
def prepare_facades(object_name, *, kind="house", seed=.5, colour=(.62, .48, .33, 1.), apply=False):
    from .facade import prepare_facades as prepare
    return prepare(object_name, kind=kind, seed=seed, colour=colour, apply=apply)


@public("estimate ground repeat mesh costs. Use apply=True to split UV0 at tile borders and keep the original outside export", mutating=True)
def repeat_ground(object_name, *, apply=False, max_vertices=180000):
    from .repeat import repeat_ground as prepare
    return prepare(object_name, apply=apply, max_vertices=max_vertices)


@public("preview a supplied mesh level in metres. Use apply=True to assign, zero to detach. See guide('mesh-lods')",
        mutating=True)
def set_mesh_lod(base, alternate, from_m, apply=False):
    from . import scene_visual
    return scene_visual.set_mesh_lod(base, alternate, from_m, apply)


@public("agent discovery of static casters and photo receivers in VLJ_Scenery. See guide('native-surfaces')")
def surface_plan(*, offset=0, limit=12):
    from . import surfaces
    return surfaces.plan(offset, limit)


@public("preview UV0 Repeat, then apply=True for mat.repeat@1 with no extra triangles", mutating=True)
def native_repeat(object_name, *, apply=False):
    from . import surfaces
    return surfaces.prepare(object_name, apply=apply)


@public("preview static casters or pass object names. apply=True bakes UV1 and keeps repeating UV0",
        mutating=True)
def bake_shadows(object_name, *, casters=None, sun_direction=None, resolution=512, strength=0.75, apply=False):
    from . import surfaces
    return surfaces.prepare(object_name, apply=apply, bake=True, casters=casters, sun_direction=sun_direction,
                            resolution=resolution, strength=strength)


@public("choose one of the ten materials and set its preview. Alpha Cutout is mat.foliage@1, Fixed Leaves is "
        "mat.billboard@1: both take {}, UV0 and an sRGB RGBA veloji:photo. See guide('materials')", mutating=True)
def set_material(material, key, params):
    from . import scene_visual
    return scene_visual.set_material(material, key, params)


@public("how finely one image is stored: fine, normal (what every picture has) or light, about half the size of normal. "
        "picture_plan() leaves a chosen one alone, also with normal; None takes the choice back. See guide('download-size')",
        mutating=True)
def set_picture_detail(image_name, detail):
    from . import pictures
    return pictures.set_detail(image_name, detail)


@public("the largest side one image is stored with: 256, 512, 1024, 2048 or 4096 pixels, or None for the whole picture. "
        "The file of the picture stays as it is. See guide('download-size')", mutating=True)
def set_picture_size(image_name, side):
    from . import pictures
    return pictures.set_size(image_name, side)


@public("photos finer than riders can see from the road, how to store them lighter, and the MB it would save. target_mb plans "
        "for a whole map of that size, from the last build. It leaves out ground, and what is named like grass or leaves: "
        "read the rows (offset for the next) before apply=True marks all of them. set_picture_detail(name, 'normal') leaves "
        "one out. A large map takes up to a minute", mutating=True)
def picture_plan(target_mb=None, apply=False, offset=0):
    from . import pictures
    return pictures.plan(target_mb, apply, offset)


@public("the one rule table, the compiler's checks and the comfort warnings; issues with code, severity, where, fix, "
        "actor; no audience")
def validate():
    doc = _doc()
    scene_issues = _scene_issues(doc)
    map_id, revision, _ = _build_numbers(doc)          # the version build_start() writes (it reuses this build)
    issues, warnings = _check_built(build_in_memory(doc, map_id=map_id, revision=revision), doc)
    issues = scene_issues + issues
    if doc["VLJ_Map"].get("veloji_map_id"):            # a next revision: the store checks the earlier types
        warnings.append({"code": "object_types_checked_by_store", "severity": "warning", "where": "objects",
                         "fix": "", "actor": "veloji"})
    errors = [i for i in issues if i["severity"] == "error"]
    return {"accepted": not errors, "code": errors[0]["code"] if errors else None, "issues": issues + warnings}


def _blend_paths():
    import bpy
    path = bpy.data.filepath
    folder, name = os.path.split(path)
    return folder, os.path.splitext(name)[0]


def _hex(value):
    return value.split(":", 1)[-1] if isinstance(value, str) else value


@public("a version into <file name>.veloji/build/<mapId>@<rev>/ (a new map: the draft 00000000000000000000000000@1), "
        "named as folder; start-and-poll: poll build_status(job)")
def build_start():
    import bpy
    from . import jobs

    if jobs.running("quest"):
        return {"ok": False, "error": "quest_busy", "fix": "Wait for quest_job() to finish before rebuilding."}
    if not bpy.data.is_saved:
        return {"ok": False, "error": "file_not_saved", "fix": "save the file first"}
    from . import scene
    if scene.has_visual():
        if bpy.data.is_dirty:
            return {"ok": False, "error": "file_not_saved", "fix": "save the file first: call save(reason)"}
        issue = scene.visual_preflight()
        if issue:
            return issue
        return jobs.start_job("build", {}, saved_file=True)
    job_id = jobs.new_job_id()
    jobs.record_finished("build", _build_version(job_id), job_id=job_id)
    return {"ok": True, "job": job_id, "state": "running", "fix": "poll build_status(job)"}


def _build_version(job_id, *, job_folder=None, cache=None):
    import shutil

    import bpy
    from velojimaps import buildrec, hashing, mapdoc, safefs
    from . import build_state, size_report

    doc = _doc()
    map_id, revision, based = _build_numbers(doc)
    files = mapdoc.to_source(doc)
    built = build_in_memory(doc, map_id=map_id, revision=revision, files=files)     # validate()'s, if unchanged
    issues, warnings = _check_built(built, doc)
    result = {"ok": built["ok"], "issues": issues, "warnings": warnings}
    if built["ok"]:
        folder_of_blend, stem = _blend_paths()
        base = os.path.join(folder_of_blend, stem + ".veloji", "build")
        name = f"{built['mapId']}@{built['revision']}"
        final = os.path.join(base, name)
        scenery_key = None
        if job_folder is not None:
            from .workers import checked_version, export_visual
            scenery = export_visual.checked_scene(doc, job_folder)
            from velojimaps_visual import mesh
            from . import scene_visual
            meshes = mesh.build_groups(scenery.meshes, cache=cache, prepared=True,
                                       recipes=scene_visual.mesh_recipes(scenery, cache))
            fingerprint = checked_version.fingerprint(scenery, meshes, built["files"], based, files)
            scenery_key = build_state.scenery_digest(scenery, checked=True)
            previous_result = checked_version.reuse(job_folder, final, fingerprint, cache)
            if (job_folder / "cancel").exists():
                return {"ok": False, "error": "cancelled"}
            if previous_result and size_report.known(final):
                build_state.remember(final, scenery_key)
                return {**previous_result, "warnings": warnings, "issues": issues}
        incoming = os.path.join(base, ".incoming-" + job_id)
        out = safefs.OutputDir(incoming, require_empty=True)
        extra_files, extra_bytes = 0, 0
        if job_folder is not None:
            built = dict(built)
            try:
                extra_files, extra_bytes, names = export_visual.attach(scenery, meshes, built, out, job_folder, cache)
            except Exception:
                shutil.rmtree(incoming, onexc=cache.unlink_readonly)
                raise
        for rel in sorted(built["files"]):
            out.write(rel, built["files"][rel])
        if job_folder is not None:
            del scenery, meshes
            from velojimaps.visual import check
            from velojimaps_visual import unpack2
            verdict = check.check_build(incoming, unpack2.unpack)
            if verdict["result"] != "accepted":
                shutil.rmtree(incoming, onexc=cache.unlink_readonly)
                issue = {"severity": "error", "code": verdict["code"], "on": "scenery",
                         "actor": "author", "fix": "Correct the scenery and build again."}
                return {"ok": False, "error": issue["code"], "fix": issue["fix"], "issues": [issue]}
        buildrec.write(out, {
            "format": "veloji.build", "version": 1, "mapId": built["mapId"], "revision": built["revision"],
            "manifestSha256": built["manifestSha256"], "gameplayHash": built["gameplayHash"],
            "routeId": built["routeId"], "library": {"name": "velojimaps", "version": _library()[0].__version__},
            "maker": {"name": "veloji_maps", "version": ADDON_VERSION}, "blender": bpy.app.version_string,
            "source": {"map.json": hashing.blob_id(files["map.json"]), "route.json": hashing.blob_id(files["route.json"])},
            "basedOn": {"mapId": map_id, "revision": based["revision"], "manifestSha256": "sha256:" + based["manifestSha256"]}
            if based else None})
        if job_folder is not None and (job_folder / "cancel").exists():
            shutil.rmtree(incoming, onexc=cache.unlink_readonly)
            return {"ok": False, "error": "cancelled"}
        previous = os.path.join(base, ".previous-" + job_id)
        replaced = os.path.isdir(final)
        if replaced:
            os.replace(final, previous)
        try:
            os.replace(incoming, final)
        except OSError:
            if replaced:
                os.replace(previous, final)
            raise
        if replaced:
            from velojimaps_visual.cache import BuildCache
            old_cache = cache or BuildCache(os.path.join(folder_of_blend, stem + ".veloji", "cache"))
            shutil.rmtree(previous, onexc=old_cache.unlink_readonly)
        manifest = built["files"]["manifest.json"]
        part = next(v for k, v in built["files"].items() if k != "manifest.json")
        result.update(folder=os.path.relpath(final, folder_of_blend).replace("\\", "/"), mapId=built["mapId"],
                      revision=built["revision"], manifest={"sha256": _hex(built["manifestSha256"])[:8],
                                                            "bytes": len(manifest)},
                      routePart={"sha256": hashing.sha256_hex(part)[:8], "bytes": len(part)},
                      gameplayHash=_hex(built["gameplayHash"])[:8], files=len(built["files"]) + extra_files,
                      storedBytes=extra_bytes + sum(len(data) for data in built["files"].values()))
        if job_folder is not None:
            size_report.remember(final, built["manifestSha256"], names)
        result["size"] = size_report.line(final)
        if job_folder is not None:
            checked_version.remember(job_folder, final, fingerprint, cache, result)
        build_state.remember(final, scenery_key)
    else:
        errors = [i for i in issues if i["severity"] == "error"]
        result.update(error=errors[0]["code"] if errors else "refused", fix=errors[0]["fix"] if errors else "")
    return result


@public("the state of a build: done with its folder, hash prefixes, sizes and checks, or refused with its issues")
def build_status(job):
    from . import jobs
    st = jobs.job_status(job)
    if st.get("state") == "failed" and "issues" in jobs.read_result(job):
        res = jobs.read_result(job)
        return {"ok": False, "job": job, "state": "refused", "error": res.get("error"), "fix": res.get("fix", ""),
                "issues": res.get("issues", [])}
    return st


@public("what a finished build weighs: the download before the start and during the ride, MB by kind, the largest pictures "
        "and meshes by your names, and what would help. The last build, or a build folder")
def size_report(folder=None):
    from . import size_report as sizes
    return sizes.of(folder)


@public("map.json and route.json of the scene into an empty folder (for tests; a map's source is its .blend)")
def export_source(folder):
    from velojimaps import mapdoc, safefs
    out = safefs.OutputDir(folder, require_empty=True)
    files = mapdoc.to_source(_doc())
    for name in sorted(files):
        out.write(name, files[name])
    return {"files": sorted(files)}


@public("an empty map: a name and a frame from one place (lat_deg, lon_deg); no route yet", mutating=True)
def new_map(name, lat_deg, lon_deg, locale="en"):
    from velojimaps import numtext

    from . import scene
    lat, lon = float(lat_deg), float(lon_deg)
    zone = int((lon + 180.0) // 6.0) % 60 + 1
    epsg = (32600 if lat >= 0 else 32700) + zone
    if scene.root() is not None:
        return {"ok": False, "error": "map_exists", "fix": "open a new empty file for a new map"}
    scene.write_map_only({"veloji_schema": CONVENTIONS_VERSION, "veloji_map_id": "", "veloji_source_format": "1.0",
                          "veloji_default_locale": locale, "veloji_name": {locale: name},
                          "veloji_frame": {"kind": "utm", "epsg": epsg,
                                           "origin": {"latDeg": numtext.to_text(round(lat * 1e9), 9),
                                                      "lonDeg": numtext.to_text(round(lon * 1e9), 9), "heightM": "0"},
                                           "heightDatum": "EGM2008", "horizontalScale": "1"},
                          "veloji_environment": {"preset": "env.day@1"}})
    return {"epsg": epsg, "fix": "add a route: import_gpx or import_source"}


@public("points, length, climb, steepest 50 m, start, segments with km, widths mode, frame, names, based-on "
        "version, changed since the last build")
def summary():
    from velojimaps import analysis

    from . import build_state, view
    doc = _doc()
    route = doc["VLJ_Route"]
    pts = route["points"]
    points = list(zip(pts["veloji_east_mm"], pts["veloji_north_mm"], pts["veloji_up_mm"]))
    a = analysis.analyse(points, route["cyclic"])
    dist, length = view.distances(pts, route["cyclic"])
    vmap = doc["VLJ_Map"]
    start = next(m["properties"] for m in doc["VLJ_Markers"] if m["properties"]["veloji_type"] == "start")
    based = vmap.get("veloji_based_on")
    return {"points": len(points), "lengthM": length / 1000.0, "loop": bool(route["cyclic"]),
            "climbM": a.climb_mm / 1000.0, "steepest50mPercent": a.max_grade_tenths / 10.0,
            "startM": start["veloji_at_mm"] / 1000.0,
            "segments": [{"id": m["properties"]["veloji_id"], "name": m["properties"]["veloji_name"],
                          "fromKm": round(m["properties"]["veloji_from_mm"] / 1e6, 1),
                          "toKm": round(m["properties"]["veloji_to_mm"] / 1e6, 1)} for m in _segments(doc)],
            "widthsMode": bool(route["properties"]["veloji_widths_mode"]),
            "frame": {"epsg": vmap["veloji_frame"]["epsg"], "origin": vmap["veloji_frame"]["origin"]},
            "name": vmap["veloji_name"], "mapId": vmap.get("veloji_map_id") or None,
            "basedOn": {"revision": based["revision"], "manifestSha256": based["manifestSha256"][:8]} if based else None,
            "changedSinceLastBuild": build_state.changed(doc)}


@public("heights and widths over a stretch from_m to to_m (m), at most 100 rows")
def route_info(from_m, to_m):
    from . import view
    doc = _doc()
    pts, closed = doc["VLJ_Route"]["points"], doc["VLJ_Route"]["cyclic"]
    dist = view.distances(pts, closed)
    lo, hi = _mm_of(from_m), _mm_of(to_m)
    rows = max(2, min(100, (hi - lo) // 10_000 + 1))
    out = []
    for k in range(rows):
        at = lo + (hi - lo) * k // (rows - 1)
        p = view.point_at(pts, closed, at, dist)
        out.append({key: p[key] for key in ("atM", "upM", "headingDeg", "leftM", "rightM") if key in p})
    return {"fromM": lo / 1000.0, "toM": hi / 1000.0, "rows": out}


@public("save an existing project; say why (the reason is not stored)", mutating=False)
def save(reason):
    import bpy
    if not bpy.data.filepath:
        return {"ok": False, "error": "file_not_saved", "fix": "ask the author to save the file once with File, Save As"}
    bpy.ops.wm.save_mainfile()
    return {"saved": os.path.basename(bpy.data.filepath), "reason": str(reason)[:200]}


@public("guide topics: road for the riding line and the ride widths, "
        "materials for all ten materials and fixed leaves, visual-parts for 2K terrain and cutouts, "
        "native-surfaces for tiling photos and baked shadows, mesh-lods for mesh levels, download-size for what a build weighs "
        "and lighter pictures, facades, quest-setup for USB "
        "tests, or all. How scenery should look is in the Veloji MCP tool read_scenery_guide", long=True)
def guide(topic="all"):
    extra = {"materials": "materials.md", "native-surfaces": "native-surfaces.md", "mesh-lods": "mesh-lods.md",
             "download-size": "download-size.md", "road": "road.md"}
    if isinstance(topic, str):
        topic = topic.strip().lower()
    name = extra.get(topic, "guide.md") if isinstance(topic, str) else "guide.md"
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if name != "guide.md":
        return {"topic": topic, "text": text}
    if topic in (None, "", "all"):
        return {"topic": "all", "text": text}
    sections = {}
    for part in text.split("\n## ")[1:]:
        title, _, body = part.partition("\n")
        sections[title.strip().lower()] = body.strip()
    if topic not in sections:
        return {"ok": False, "error": "unknown_topic", "fix": "one of: all, " + ", ".join(sorted(set(extra) | set(sections)))}
    return {"topic": topic, "text": sections[topic][:6000]}


@public("first save to a new absolute .blend filename and prepare VLJ_Scenery")
def create_project(path):
    from . import creator
    return creator.create(path)


@public("save this editable .blend, validate scenery and start a local build. Poll build_status(job)")
def build_project(path):
    from . import creator
    return creator.project_build(path)


@public("after MCP read_draft, check the prepared manifest against the local build and save its revision")
def record_upload(pack_folder, map_id, revision, manifest_sha256):
    from . import creator
    return creator.record(pack_folder, map_id, revision, manifest_sha256)


@public("open a verified local release in a new read-only Quest project. Use a fresh scene and a new absolute .blend filename")
def open_quest_build(pack_folder, project_path):
    from . import quest_archive
    return quest_archive.open_build(pack_folder, project_path)


@public("explicit USB check for one Quest, synchronous. See guide('quest-setup') before testing")
def quest_status():
    from . import quest_jobs
    return quest_jobs.probe()


def _quest_start(mode):
    from . import quest_jobs, ui
    result = quest_jobs.start(mode)
    if result.get("ok"):
        ui.watch_quest()
    return result


@public("test the saved project's current build on Quest over USB. Poll quest_job()")
def test_on_quest():
    return _quest_start("preview")


@public("remove the headset first. Automated movement on Quest using this project's current build. Poll quest_job()")
def benchmark():
    return _quest_start("benchmark")


@public("progress or result of the latest Quest job in this Blender session, including benchmark metrics")
def quest_job():
    from . import quest_jobs
    return quest_jobs.current()
