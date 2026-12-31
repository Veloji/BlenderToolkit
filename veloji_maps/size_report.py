"""What a finished build weighs, by the names its creator gave."""
import json
from pathlib import Path

from velojimaps import hashing, limits, safefs
from velojimaps.visual import gzipstrict, vscn
from velojimaps.visual.gzipstrict import Refused
from velojimaps_visual import unpack2

from . import jobs

ROWS = 12
BROKEN = (OSError, ValueError, TypeError, KeyError, Refused, safefs.UnsafePath, safefs.TooLarge)
LITTLE = 0.25              # a picture shown on less than this part of it
LITTLE_BYTES = 500_000   # and that takes at least this much headset memory


def _mb(size):
    return round(size / 1e6, 2)


def _short(name):
    return name if len(name) <= 48 else name[:45] + "..."


def _names_file(folder):
    folder = Path(folder)
    return folder.parent.parent / "names" / (folder.name + ".json")


def names(scene, meshes, images, shown):
    """The link from the files of a build to the creator's names. Take it before the index replaces the names."""
    pictures = {}
    for (name, *_), file in sorted(images.items(), key=lambda item: item[0][0]):
        row = pictures.setdefault(file.sha256, {"names": [], "shown": shown.get(file.sha256)})
        if any(key in scene.textures[name] for key in ("detail", "side")):
            row["chosen"] = True
        if name not in row["names"]:
            row["names"].append(name)
            path = scene.textures[name]["file"]
            row.setdefault("fileBytes", {})[name] = Path(path).stat().st_size if path and Path(path).is_file() else None
    objects = {row["name"]: row["object"] for row in scene.meshes}
    return {"pictures": pictures, "meshes": {row["id"]: {"object": objects[row["members"][0]], "material": row["material"]}
                                             for row in meshes}}


def remember(folder, manifest_sha256, links):
    """Beside the build and never in it: a pack carries no name of the creator's files."""
    path = _names_file(folder)
    path.parent.mkdir(exist_ok=True)
    jobs.write_json(str(path), dict(links, manifestSha256=manifest_sha256))


def known(folder):
    """The names that belong to exactly this build, or None."""
    links = jobs.read_json(str(_names_file(folder)))
    try:
        manifest = safefs.read_in_folder(folder, "manifest.json", limits.MANIFEST_MAX_BYTES)
    except (OSError, safefs.UnsafePath, safefs.TooLarge):
        return None
    return links if links and links.get("manifestSha256") == hashing.manifest_sha256(manifest) else None


def _read(folder, entry):
    stored = safefs.read_in_folder(folder, hashing.blob_path(entry["sha256"][7:]), limits.VISUAL_FILE_STORED_MAX)
    return vscn.read_file(entry, stored, unpack=unpack2.unpack)


def _pictures(folder, document, entries, links):
    """(the rows of the largest, the row of the pictures shown on few texels)."""
    materials = {}
    for mesh in document.get("meshes", []):
        name = links["meshes"][mesh["id"]]["material"] if links else mesh["material"]["key"]
        for sha in mesh["material"].get("textures", {}).values():
            materials.setdefault(sha, set()).add(name)
    if "sky" in document:
        materials.setdefault(document["sky"]["file"], set()).add("the sky")
    known_as = links["pictures"] if links else {}

    def name(entry):
        return known_as[entry["sha256"]]["names"] if links else [entry["sha256"][7:19]]

    largest = []
    for entry in entries[:ROWS]:
        picture = _read(folder, entry)
        first, *others = name(entry)
        users = sorted(materials.get(entry["sha256"], ()))
        row = {"picture": first, "mb": _mb(entry["size"]), "pixels": f"{picture.width} x {picture.height}",
               "blocks": f"{picture.block}x{picture.block}", "materials": [_short(user) for user in users[:2]]}
        if len(users) > 2:
            row["moreMaterials"] = len(users) - 2
        if others:
            row["alsoNamed"] = [_short(other) for other in others[:2]]
        share = known_as.get(entry["sha256"], {}).get("shown")
        if share is not None:
            row["shownPercent"] = round(100 * share)
        largest.append(row)
    little = []
    for entry in entries:
        share = known_as.get(entry["sha256"], {}).get("shown")
        if share is not None and share < LITTLE and entry["rawSize"] >= LITTLE_BYTES:
            little.append((entry["rawSize"] * (share - 1), {"picture": name(entry)[0],
                                                            "shownPercent": round(100 * share, 1),
                                                            "headsetMb": _mb(entry["rawSize"])}))
    return largest, [row for _, row in sorted(little, key=lambda item: item[0])[:ROWS // 2]]


def _meshes(folder, document, entries, links):
    """The largest groups. A file that several groups share counts once, for the first of them."""
    sizes = {entry["sha256"]: entry for entry in entries}
    owned, users = set(), {}
    groups = []
    for mesh in document.get("meshes", []):
        users.setdefault(mesh["files"][0], []).append(mesh["id"])
        files = {sha for level in (mesh, *mesh.get("lods", [])) for sha in level["files"]} - owned
        owned |= files
        groups.append((sum(sizes[sha]["size"] for sha in files), mesh))
    rows = []
    for size, mesh in sorted(groups, key=lambda group: (-group[0], group[1]["id"]))[:ROWS]:
        link = links["meshes"][mesh["id"]] if links else {"object": mesh["id"], "material": mesh["material"]["key"]}
        row = {"mesh": _short(link["object"]), "mb": _mb(size), "material": _short(link["material"]),
               "triangles": sum(len(_read(folder, sizes[sha]).indices) for sha in mesh["files"]) // 3}
        if "lods" in mesh:
            row["farLevels"] = len(mesh["lods"])
        if len(users[mesh["files"][0]]) > 1:
            row["copies"] = len(users[mesh["files"][0]])
        rows.append(row)
    return rows


def hints(kinds, little):
    """What to do about the largest kind, and about pictures that are mostly unused."""
    largest = max(kinds, key=kinds.get)
    lines = {"pictures": ["v.picture_plan() finds photos finer than riders can see. v.picture_plan(target_mb=500) plans for a "
                          "map of that size.",
                          "v.set_picture_detail(name, 'light') and v.set_picture_size(name, 1024) mark one picture."],
             "meshes": ["Remove faces that no rider sees and use fewer triangles in the largest meshes: "
                        "v.guide('download-size')."],
             "splats": ["Use fewer splats in the blocks farthest from the road: v.guide('download-size')."]}.get(largest, [])
    if little:
        lines.append("Crop the pictures in littleShown. Their unused part costs no download, but it fills headset memory.")
    return lines


def _open(folder):
    """(the manifest's bytes, its blobs, the scenery index or nothing) of a build folder."""
    manifest = safefs.read_in_folder(folder, "manifest.json", limits.MANIFEST_MAX_BYTES)
    blobs, document = json.loads(manifest)["blobs"], {}
    for blob in blobs:
        if blob["format"] == "vscn@1":
            stored = safefs.read_in_folder(folder, hashing.blob_path(blob["sha256"][7:]), limits.VISUAL_FILE_STORED_MAX)
            if hashing.blob_id(stored) != blob["sha256"]:
                raise Refused("hash_blob")
            document = json.loads(gzipstrict.decode(stored, blob["codec"], blob["rawSize"]))
    return manifest, blobs, document


def report(folder):
    """The report of one build folder. One of BROKEN when it is not a finished build."""
    folder = Path(folder)
    manifest, blobs, document = _open(folder)
    kinds = {"index": len(manifest)}
    scenery = sorted(document.get("files", []), key=lambda entry: (-entry["size"], entry["sha256"]))
    kind_of = {"ktx2astc": "pictures", "vmesh": "meshes", "vspl": "splats", "vscn": "index"}
    files = {}
    for entry in [*blobs, *scenery]:
        kind = kind_of.get(entry["format"].split("@")[0], "route")
        kinds[kind] = kinds.get(kind, 0) + entry["size"]
        files.setdefault(kind, []).append(entry)
    links = known(folder)
    pictures, little = _pictures(folder, document, files.get("pictures", []), links)
    total = sum(kinds.values())
    result = {"totalMb": _mb(total)}
    if not document or "budget" in document:               # another writer may leave the budget out
        riding = document["budget"]["totalBytes"] - document["budget"]["startBytes"] if document else 0
        result.update(beforeStartMb=_mb(total - riding), whileRidingMb=_mb(riding))
    result = {**result, "byKindMb": {kind: _mb(size) for kind, size in sorted(kinds.items())},
              "counts": {"pictures": len(files.get("pictures", [])), "meshes": len(document.get("meshes", []))},
              "pictures": pictures, "meshes": _meshes(folder, document, files.get("meshes", []), links),
              "littleShown": little, "hints": hints(kinds, bool(little))}
    if scenery and links is None:
        result["notice"] = "The names of this build are not on this computer: pictures show their hash, meshes their id."
    return result


def line(folder):
    """The report in one line, for the result of the build itself."""
    got = report(folder)
    rows = sorted([("picture " + row["picture"], row["mb"]) for row in got["pictures"]]
                  + [("mesh " + row["mesh"], row["mb"]) for row in got["meshes"]], key=lambda row: -row[1])[:3]
    text = f"{got['totalMb']} MB."
    if rows:
        text += " Largest: " + ", ".join(f"{name} {mb} MB" for name, mb in rows) + ". See v.size_report()."
    return text


def _last_folder():
    from . import build_state
    import bpy
    return build_state.last_folder(Path(bpy.data.filepath).with_suffix(".veloji")) if bpy.data.filepath else None


def last_total():
    """The megabytes of this project's last build, or None."""
    folder = _last_folder()
    try:
        return report(folder)["totalMb"] if folder else None
    except BROKEN:
        return None


def last_is_known():
    """Whether this version of the add-on made this project's last build. Older ones kept no names. A route alone has none,
    and weighs the same from every version."""
    folder = _last_folder()
    try:
        return folder is not None and (known(folder) is not None or not _open(folder)[2])
    except BROKEN:
        return False


def stored_pictures(file_bytes):
    """{the creator's name: its bytes} of the pictures that this project's last build stored whole, at normal detail, and
    whose own files are as large as they were then. file_bytes(name) tells how large one is now."""
    folder = _last_folder()
    try:
        links = folder and known(folder)
        sizes = {entry["sha256"]: entry["size"] for entry in _open(folder)[2]["files"]} if links else {}
    except BROKEN:
        return {}
    return {name: sizes[sha] for sha, picture in links["pictures"].items() if not picture.get("chosen")
            for name in picture["names"] if picture["fileBytes"][name] == file_bytes(name)} if links else {}


def of(folder=None):
    import bpy

    given = folder is not None
    if not given:
        folder = _last_folder()
        if folder is None:
            return {"ok": False, "error": "no_build", "fix": "build first with v.build_project(path), or name a build folder"}
    try:
        result = report(folder)
    except BROKEN:
        return {"ok": False, "error": "not_a_build", "fix": "name the folder of a finished build, the one with manifest.json"}
    shown = str(folder) if given else Path(folder).relative_to(Path(bpy.data.filepath).parent).as_posix()
    return {"folder": shown, **result}
