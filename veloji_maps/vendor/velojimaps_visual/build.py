"""Write a scenery index and its files using the same writers as the synthetic packs."""
from velojimaps import hashing, safefs
from velojimaps.visual import gzipstrict
from velojimaps_visual import VisualError, blocks, index, lean, mesh, source, texture


class WrittenFile(index.VisualFile):
    """The index needs one raw file at a time, even for a many-block scene."""

    def __init__(self, entry, path):
        self.entry = entry
        self.sha256 = entry["sha256"]
        self.format = entry["format"]
        self.codec = entry["codec"]
        self.path = path

    @classmethod
    def cached(cls, cache, item):
        entry = {k: item[k] for k in ("format", "size", "rawSize", "codec")}
        entry.update(sha256="sha256:" + item["sha256"], platforms=list(index.PLATFORMS[item["format"]]))
        return cls(entry, cache.files / item["sha256"])

    @property
    def stored(self):
        data = safefs.read_bounded(self.path, self.entry["size"])
        if hashing.blob_id(data) != self.sha256:
            raise VisualError("hash_blob", "a prepared visual file changed")
        return data

    @property
    def raw(self):
        return gzipstrict.decode(self.stored, self.codec, self.entry["rawSize"])


def build_scenery(scenery, route, out, cache=None, astcenc=None, *, images=None, levels=None, meshes=None):
    """Build into an unpublished version. Optional prepared inputs use the same file and index checks."""
    if not isinstance(out, safefs.OutputDir):
        out = safefs.OutputDir(out, require_empty=True)
    written = {}

    def keep(file):
        if file.sha256 not in written:
            name = hashing.blob_path(file.sha256[7:])
            if cache and isinstance(file, WrittenFile) and file.path.parent == cache.files:
                cache.link({"sha256": file.sha256[7:]}, out.root / "blobs")
            else:
                out.write(name, file.stored)
            written[file.sha256] = WrittenFile(file.entry, out.path_of(name))
        return written[file.sha256]

    settings = scenery.settings
    until = settings.get("lodUntilMm", [30000, 90000, 400000])
    splats = []
    for i, block in enumerate(scenery.blocks):
        lods = []
        for j, level in enumerate(block["levels"]):
            if j >= len(until):
                raise VisualError("index_lod_order", block["name"])
            if levels is None:
                parts = [index.visual_file("vspl@1", raw)
                         for raw in blocks.level_files(level, block["name"], cache=cache)]
            else:
                parts = levels[i][j]
            lods.append({"untilMm": until[j], "files": [keep(f) for f in parts]})
        splats.append({"id": block["name"], "placement": blocks.block_placement(block),
                       "needMm": block["needMm"], "lods": lods})

    tiles = {}
    if images is not None:
        for use, raw in images:
            file = raw if isinstance(raw, WrittenFile) else index.visual_file("ktx2astc@1", raw)
            tiles[use] = keep(file)

    def image(name, colour, cap, sky=False):
        use = (name, colour, cap, sky)
        if use not in tiles:
            raw = texture.authored_file(scenery.textures[name], colour, max_size=cap, sky=sky, tools=astcenc)
            tiles[use] = keep(index.visual_file("ktx2astc@1", raw))
        return tiles[use]

    catalogue = index.catalogue()
    if meshes is None:
        recipes = lean.recipes(scenery.materials, lambda name: scenery.textures[name].shape[1::-1])
        meshes = mesh.build_groups(scenery.meshes, cache=cache, prepared=cache is not None, recipes=recipes)
    for row in meshes:
        desc = scenery.materials[row["material"]]
        entry = source.material_fields(desc, catalogue, row["id"])
        slots = {}
        for slot, name in desc["textures"].items():
            rule = entry["textures"][slot]
            slots[slot] = image(name, rule["colour"], rule["maxSize"])
        row["material"] = dict(desc, textures=slots)
        for level in (row, *row.get("lods", [])):
            level["files"] = [keep(part if cache else index.visual_file(mesh.file_format(part), part))
                              for part in level["files"]]
        if row["drawMm"] is None:
            del row["drawMm"]

    hidden = []
    for stretch in scenery.hidden:
        covered = set(source.ground_for(scenery, stretch))
        ids = sorted(row["id"] for row in meshes if covered.intersection(row["members"]))
        hidden.append({"fromMm": stretch[0], "toMm": stretch[1], "meshes": ids})
    sky = None
    if scenery.sky:
        sky = {"file": image(scenery.sky["image"], "srgb", None, sky=True),
               "yawMdeg": scenery.sky["yawMdeg"] % 360000}
    streaming = None
    if any(k in settings for k in index.STREAMING_DEFAULTS):
        streaming = {k: settings.get(k, v) for k, v in index.STREAMING_DEFAULTS.items()}
    built = index.build(route, blocks=splats, meshes=meshes, sky=sky, hidden_road=hidden,
                        streaming=streaming, shown=settings.get("shownMm"))
    keep(built.file)
    return built
