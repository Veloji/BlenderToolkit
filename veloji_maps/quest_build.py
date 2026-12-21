"""Build-only side of the Quest transport. No Blender or device calls."""

import json
from pathlib import Path


def checked_copy(folder, stage):
    """Freeze just the checked files in a private directory. Never send the project tree.

    The caller compared the live document with this saved build on Blender's main thread.
    Validate the build receipt again and run the vendored writer and scenery readers here.
    """
    from velojimaps import buildrec, hashing, safefs
    from . import build_state

    folder = Path(folder)
    project = folder.parent.parent
    if (not folder.is_absolute() or folder.parent.name != "build" or project.suffix != ".veloji"
            or ".." in folder.parts or str(folder).startswith(("\\\\", "//"))
            or any(safefs.is_link(p) for p in (project, folder.parent, folder))):
        raise ValueError("not a local Blender build")
    rec = buildrec.read(folder)
    receipt = json.loads(safefs.read_in_folder(project, "last-build.json", 1024))
    scenery = receipt["scenery"]
    if (folder.name != f"{rec['mapId']}@{rec['revision']}" or rec["maker"]["name"] != "veloji_maps"
            or rec["blender"] is None or receipt["version"] != 1
            or receipt["mapId"] != rec["mapId"] or receipt["revision"] != rec["revision"]
            or scenery is not None and not hashing.is_hex64(scenery)
            or receipt["proof"] != build_state._digest([rec, scenery])):
        raise ValueError("not the last completed export")

    return _copy(folder, stage, rec["manifestSha256"], rec)


def copy_archive(source, stage, expected):
    """Verify an explicitly opened delivered snapshot. No synthetic export receipt."""
    from velojimaps import hashing, safefs
    folder = Path(source)
    if (not folder.is_absolute() or ".." in folder.parts or str(folder).startswith(("\\\\", "//"))
            or safefs.is_link(folder) or not hashing.is_hex64(expected)):
        raise ValueError("not a local archive")
    return _copy(folder, stage, "sha256:" + expected, None)


def _copy(folder, stage, manifest_hash, rec):
    from velojimaps import hashing, limits, reader, safefs, vrp
    from velojimaps.visual import vscn
    from velojimaps.visual.check import BuildFiles

    # Both readers must see the same pinned manifest.
    class Snapshot(BuildFiles):
        def __getitem__(self, name):
            return raw if name == "manifest.json" else super().__getitem__(name)

    raw = safefs.read_in_folder(folder, "manifest.json", limits.MANIFEST_MAX_BYTES)
    files = Snapshot(folder)
    if hashing.manifest_sha256(raw) != manifest_hash:
        raise ValueError("manifest changed")
    doc = json.loads(raw)
    if rec is not None and (doc["mapId"] != rec["mapId"] or doc["revision"] != rec["revision"]):
        raise ValueError("wrong build")
    route = reader.read_pack_files(files, writer=True,
                                   capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY})
    if route.outcome.result != "load" or (rec is not None and (
            route.gameplay_hash != rec["gameplayHash"] or route.manifest.route_id != rec["routeId"])):
        raise ValueError("route changed")
    visual = vscn.read_scenery(files, counts_only=True)
    names = {doc["routes"][0]["profile"]}
    if visual is not None:
        names.add(doc["layers"][0]["index"])
    if names != {b["sha256"] for b in doc["blobs"]}:
        raise ValueError("unexpected part")
    if visual is not None:
        names.update(visual[0].listed)
    inventory = {hashing.blob_path(hashing.parse_blob_id(name)): name[7:] for name in names}
    if set(files) != {"manifest.json", *inventory}:
        raise ValueError("inventory mismatch")

    # Recheck hashes while staging, even if a concurrent build replaced the folder.
    out = safefs.OutputDir(stage, require_empty=True)
    for rel, digest in inventory.items():
        data = files[rel]
        if hashing.sha256_hex(data) != digest:
            raise ValueError("blob changed")
        out.write(rel, data)
    out.write("manifest.json", raw)
    inventory["manifest.json"] = manifest_hash[7:]
    return dict(sorted(inventory.items()))
