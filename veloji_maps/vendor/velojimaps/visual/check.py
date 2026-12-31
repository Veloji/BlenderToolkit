"""Strict validation and decoded scenery counts for an on-disk version."""

from collections import Counter
from collections.abc import Mapping

from velojimaps import limits, reader, safefs, vrp
from velojimaps.visual import vmesh2, vscn
from velojimaps.visual.gzipstrict import Refused


class BuildFiles(Mapping):
    """A bounded snapshot. Reading the route does not load the whole scenery."""

    def __init__(self, folder):
        self.folder = folder
        # list_snapshot counts directories, including the 256 SHA-256 prefix folders.
        overhead = 256 + 2 + 4
        self.names = set(safefs.list_snapshot(folder, limits.SCENERY_INDEX_FILES_MAX + overhead, 4))
        self.names.discard("build.json")

    def __contains__(self, name):
        return name in self.names

    def __iter__(self):
        return iter(sorted(self.names))

    def __len__(self):
        return len(self.names)

    def __getitem__(self, name):
        if name not in self.names:
            raise KeyError(name)
        size = limits.MANIFEST_MAX_BYTES if name == "manifest.json" else limits.VISUAL_FILE_STORED_MAX
        return safefs.read_in_folder(self.folder, name, size)


def _read(folder, unpack):
    try:
        files = BuildFiles(folder)
        route = reader.read_pack_files(files, capabilities=vrp.CLIENT_CAPABILITIES | {vrp.OPEN_ROUTE_CAPABILITY},
                                       writer=True)
        if route.outcome.result != "load":
            raise Refused(route.outcome.code or route.outcome.result)
        return vscn.read_scenery(files, counts_only=True, unpack=unpack)
    except safefs.TooLarge:
        raise Refused("stored_too_large") from None
    except (OSError, safefs.UnsafePath):
        raise Refused("hash_blob") from None


def check_build(folder, unpack=vmesh2.unpack):
    """Return the first refusal code, or accept all the written parts."""
    try:
        _read(folder, unpack)
    except Refused as error:
        return {"result": "refused", "code": error.code}
    return {"result": "accepted"}


def inspect(folder, unpack=vmesh2.unpack):
    """Count distinct scenery files and the splats assigned to each detail level."""
    checked = _read(folder, unpack)
    if checked is None:
        return None
    index, files = checked
    counts = {"files": len(files), "byFormat": dict(Counter(e["format"] for e in index.listed.values())),
              "splatsPerLevel": [], "vertices": 0, "triangles": 0, "textureLevels": 0,
              "storedBytes": 0, "rawBytes": 0}
    for block in index.document.get("splatBlocks", []):
        for level, lod in enumerate(block["lods"]):
            if len(counts["splatsPerLevel"]) == level:
                counts["splatsPerLevel"].append(0)
            counts["splatsPerLevel"][level] += lod["splats"]
    for name, entry in index.listed.items():
        counts["storedBytes"] += entry["size"]
        counts["rawBytes"] += entry["rawSize"]
        if entry["format"] in vscn.MESH_FORMATS:
            counts["vertices"] += files[name].vertices
            counts["triangles"] += files[name].triangles
        elif entry["format"] == "ktx2astc@1":
            counts["textureLevels"] += files[name].texture_levels
    return counts
