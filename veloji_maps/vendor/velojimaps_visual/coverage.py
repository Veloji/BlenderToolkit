"""Blank the parts of a picture that no triangle shows. gzip then stores them for next to nothing.

A picture often holds more than its meshes show of it: the margins of an unwrapped photo, the far side of a tile, a
sheet of which one card is used. Every ASTC block that no sample can reach, in every mip level, becomes the block of the
picture's own smallest level: one plain colour, its mean. The file keeps its size in memory, its levels and its format.

- Shown marks the cells of CELL x CELL texels that the triangles touch, never too few: a cell counts with a hair around
  it, a very busy picture counts whole.
- A sample of a level reads texels up to MARGIN away from the triangle: 8 for half of the longest anisotropic probe (16
  texels), 8 for a pixel whose middle lies outside the triangle (multisampling), 1 for the bilinear neighbour. The margin
  goes round the edge of the picture as well.
- READS says how the app reads a picture. A slot that is not there is never blanked.
"""

import numpy as np

from velojimaps.visual import ktx2, vmesh
from velojimaps_visual import cache, index, source, texture, unpack2

FORMAT = "ktx2astc@1"
CELL = 8
MARGIN = 17
HAIR = 1e-3                    # cells: far more than the rounding of a UV, far less than the margin
BATCH = 1 << 16                # triangles drawn together
ROWS = 1 << 19                 # rows of cells drawn together. A triangle longer than this shows the whole picture
ROWS_MAX = 1 << 25             # rows of cells drawn for one picture. A busier one counts whole
# (material, slot): the mesh's UV set, and whether the picture repeats outside 0..1.
READS = {("mat.ground@1", "photo"): (0, False), ("mat.foliage@1", "photo"): (0, False),
         ("mat.billboard@1", "photo"): (0, False), ("mat.repeat@1", "photo"): (0, True),
         ("mat.baked@1", "photo"): (0, True), ("mat.baked@1", "shadow"): (1, False)}


class Shown:
    """The cells of a picture that its triangles touch, and what a sample of each level can reach from there."""

    def __init__(self, width, height):
        self.size = np.array((-(-width // CELL), -(-height // CELL)))         # columns, rows
        self.sides = width, height
        self.cells = np.zeros(self.size[::-1], bool)
        self.waiting = []
        self.rows = 0

    def add(self, uv, triangles, *, repeats):
        """Count the triangles (m x 3 rows of `uv`, n x 2 as the file has them)."""
        t = np.asarray(uv, np.float64)[triangles] * self.size
        if not repeats:
            # Past its edge such a picture goes on with its last texels.
            for axis, line in ((0, self.cells.T), (1, self.cells)):
                line[0] |= t[:, :, axis].min() < 0
                line[-1] |= t[:, :, axis].max() > self.size[axis]
        self.waiting.append(t - np.floor(t.min(1) / self.size)[:, None] * self.size)      # to the first repeat
        if sum(map(len, self.waiting)) >= BATCH:
            self._draw()

    def share(self):
        """The part of the picture that its triangles touch, 0 to 1."""
        self._draw()
        return float(self.cells.mean())

    def reach(self, level, block):
        """Which blocks of a level some sample can read (rows, columns)."""
        self._draw()
        across, down = (max(1, side >> level) for side in self.sides)
        return _reach(_reach(self.cells, across, block).T, down, block).T

    def _draw(self):
        if not self.waiting:
            return
        t = np.concatenate(self.waiting)
        self.waiting = []
        t = t[self._news(t)]
        if not len(t) or self.cells.all():
            return
        # Meshes repeat the same card many times.
        t = t[np.unique(np.rint(t * 1024).astype(np.int64).reshape(-1, 6), axis=0, return_index=True)[1]]
        first = np.floor(t[:, :, 1].min(1) - HAIR).astype(np.int64)
        rows = np.floor(t[:, :, 1].max(1) + HAIR).astype(np.int64) - first + 1
        self.rows += int(rows.sum())
        if rows.max() > ROWS or self.rows > ROWS_MAX:
            self.cells[:] = True
            return
        ends = np.cumsum(rows)
        begin = 0
        while begin < len(t):
            end = max(begin + 1, int(np.searchsorted(ends, ends[begin] - rows[begin] + ROWS, "right")))
            self._fill(t[begin:end], first[begin:end], rows[begin:end])
            begin = end

    def _news(self, t):
        """False for a triangle whose whole box is marked already: meshes that share a picture mostly show the same of it."""
        if not self.cells.any():
            return np.ones(len(t), bool)
        low = np.floor(t.min(1) - HAIR).astype(np.int64)
        span = np.minimum(np.floor(t.max(1) + HAIR).astype(np.int64) - low + 1, self.size)
        low %= self.size
        x, y = low.T
        right, bottom = (low + span).T
        sums = np.pad(np.tile(self.cells, (2, 2)), ((1, 0), (1, 0))).cumsum(0, np.int32).cumsum(1)
        return sums[bottom, right] - sums[y, right] - sums[bottom, x] + sums[y, x] < span.prod(1)

    def _fill(self, t, first, rows):
        """Mark, in each row of cells a triangle passes, the columns from where it enters to where it leaves."""
        width, height = self.size
        of = np.repeat(np.arange(len(t)), rows)
        row = np.arange(len(of)) - np.repeat(np.cumsum(rows) - rows, rows) + first[of]
        top, bottom = row - HAIR, row + 1 + HAIR
        left, right = np.full(len(of), np.inf), np.full(len(of), -np.inf)
        for k in range(3):
            (ax, ay), (bx, by) = t[of, k].T, t[of, (k + 1) % 3].T
            passes = (np.maximum(ay, by) >= top) & (np.minimum(ay, by) <= bottom)
            down = np.where(ay == by, np.inf, by - ay)
            for line, flat in ((top, 0), (bottom, 1)):
                along = np.where(ay == by, flat, np.clip((line - ay) / down, 0, 1))
                x = ax + along * (bx - ax)
                left = np.where(passes, np.minimum(left, x), left)
                right = np.where(passes, np.maximum(right, x), right)
        low = np.floor(left - HAIR).astype(np.int64)
        span = np.minimum(np.floor(right + HAIR).astype(np.int64) - low + 1, width)
        # Count the spans open at each cell of two pictures side by side: a span may go on past the edge.
        at = row % height * (2 * width + 1) + low % width
        size = height * (2 * width + 1)
        change = np.bincount(at, minlength=size) - np.bincount(at + span, minlength=size)
        touched = np.cumsum(change.reshape(height, -1), 1)[:, :-1] > 0
        self.cells |= touched[:, :width] | touched[:, width:]


def _reach(cells, side, block):
    """any() along the rows of `cells` within MARGIN texels of each block of a level `side` texels wide, round its edge."""
    count = cells.shape[1]
    first = np.arange(0, side, block)
    low = (first - MARGIN) * count // side
    span = np.minimum(-(-(np.minimum(first + block, side) + MARGIN) * count // side) - low, count)
    low %= count
    sums = np.pad(np.tile(cells, 2), ((0, 0), (1, 0))).cumsum(1, np.int32)
    return sums[:, low + span] > sums[:, low]


def blanked(raw, shown):
    """The same ktx2astc@1 file with one plain block wherever no sample can reach."""
    picture = ktx2.read(raw)
    plain = np.frombuffer(picture.levels[-1], np.uint8)
    levels = []
    for number, level in enumerate(picture.levels):
        blocks = np.frombuffer(level, np.uint8).reshape(-1, 16).copy()
        blocks[~shown.reach(number, picture.block).ravel()] = plain
        levels.append(blocks.tobytes())
    return texture.ktx2(levels, picture.width, picture.height, picture.block, picture.srgb)


def pictures(scenery, meshes, images):
    """What shows each picture file: {its address: [(mesh file, UV set, repeats)]}, by content, as one picture can be linked
    under two names. A picture that is also read in a way READS does not know is left out."""
    catalogue = index.catalogue()
    shown, unknown = {}, {file.sha256 for (_, _, _, sky), file in images.items() if sky}
    for row in meshes:
        material = scenery.materials[row["material"]]
        slots = source.material_fields(material, catalogue, row["id"])["textures"]
        for slot, name in material["textures"].items():
            file = images[name, slots[slot]["colour"], slots[slot]["maxSize"], False]
            read = READS.get((material["key"], slot))
            if read is None:
                unknown.add(file.sha256)
                continue
            for level in (row, *row.get("lods", [])):
                for part in level["files"]:
                    shown.setdefault(file.sha256, {})[part.sha256, *read] = part
    return {picture: [(part, *key[1:]) for key, part in sorted(parts.items())]
            for picture, parts in shown.items() if picture not in unknown}


def recipe(file, parts):
    """The build cache's key of shown_file's result."""
    return cache.key("coverage", FORMAT, {"cell": CELL, "margin": MARGIN},
                     [file.sha256, sorted([part.sha256, uv, repeats] for part, uv, repeats in parts)])


def shown_file(file, parts):
    """(the file with what nothing shows blanked, the part of the picture that is shown). The file itself where that saves
    nothing."""
    whole = file.raw
    picture = ktx2.read(whole)
    shown = Shown(picture.width, picture.height)
    for part, uv, repeats in parts:
        geometry = vmesh.read(unpack2.unpack(part.raw))
        shown.add(np.frombuffer(getattr(geometry, f"uv{uv}"), np.float32).reshape(-1, 2),
                  np.frombuffer(geometry.indices, np.uint32).reshape(-1, 3), repeats=repeats)
    raw = blanked(whole, shown)
    if raw != whole:
        smaller = index.visual_file(FORMAT, raw)
        if smaller.entry["size"] < file.entry["size"]:
            return smaller, shown.share()
    return file, shown.share()
