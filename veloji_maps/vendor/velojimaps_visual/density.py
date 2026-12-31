"""How finely the riders of a route can see a picture: its texels per degree where they come nearest."""
import numpy as np

EYE_M = 1.6            # the eyes over the road
STEP_M = 2.0           # between the places along the route where the distance is measured
SPLIT = 8              # a triangle is measured in parts smaller than its distance over this
MANY, FEW = 1024, 32   # so many neighbours are looked up at once, and then so few
COARSE = 40            # far away the places are thinned to the distance over this


def eyes(points, closed, sides=None):
    """Where the riders' eyes pass: the route's points in metres, no more than STEP_M apart, EYE_M up. sides: how far they
    may ride to the left and to the right of each point. Those places follow, one side after the other."""
    points = np.asarray(points, np.float64)
    if closed:
        points = np.concatenate([points, points[:1]])
    along = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    at = np.linspace(0, along[-1], int(np.ceil(along[-1] / STEP_M)) + 1)
    middle = np.stack([np.interp(at, along, points[:, axis]) for axis in range(3)], 1) + (0, 0, EYE_M)
    if sides is None or len(middle) < 2:
        return middle
    ahead = np.gradient(middle[:, :2], axis=0)
    ahead /= np.maximum(np.linalg.norm(ahead, axis=1), 1e-9)[:, None]
    out = [middle]
    for width, (east, north) in zip(sides, ((-1, 1), (1, -1))):
        width = np.interp(at, along, np.append(width, width[0]) if closed else width)
        out.append(middle + np.stack([ahead[:, 1] * east * width, ahead[:, 0] * north * width, 0 * width], 1))
    return np.concatenate(out)


def _nearest(centres, places):
    """The distance from each centre to the route, never too long: less than to the nearest of the places looked at."""
    # Neighbours in space follow each other: the bits of the three coordinates take turns.
    grid = np.floor(centres - centres.min(0)).astype(np.int64)
    order = np.argsort(sum((grid[:, axis] >> bit & 1) << 3 * bit + axis for axis in range(3) for bit in range(18)))
    found = np.empty(len(centres))

    def close(some, places):
        """The places one of which is the nearest of each centre, and how far from all of them the nearest centre is."""
        middle = (some.min(0) + some.max(0)) / 2
        radius = np.linalg.norm(some - middle, axis=1).max()
        far = np.linalg.norm(places - middle, axis=1)
        return places[far <= far.min() + 2 * radius], far.min() - radius

    for start in range(0, len(centres), MANY):
        rows = order[start:start + MANY]
        near, away = close(centres[rows], places)
        step = max(1, int(away / (COARSE * STEP_M)))
        if step > 1:
            near, _ = close(centres[rows], places[::step])
        for some in np.split(rows, range(FEW, len(rows), FEW)):
            nearer, _ = close(centres[some], near)
            squares = ((centres[some][:, None] - nearer[None]) ** 2).sum(2)
            found[some] = np.sqrt(squares.min(1)) - (step - .5) * STEP_M
    return found


def distances(triangles, places):
    """(the index of its triangle, the share of it, its distance) of each part. The distance is never too long: it is the
    centre's, less the part's radius."""
    triangles = np.asarray(triangles, np.float64)
    which, share = np.arange(len(triangles)), np.ones(len(triangles))
    done = []
    while len(triangles):
        centres = triangles.mean(1)
        radius = np.linalg.norm(triangles - centres[:, None], axis=2).max(1)
        away = _nearest(centres, places)
        ready = (radius <= away / SPLIT) | (radius <= STEP_M / 2)
        done.append((which[ready], share[ready], np.maximum(away - radius, 0)[ready]))
        a, b, c = triangles[~ready].transpose(1, 0, 2)
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        triangles = np.concatenate([np.stack(part, 1) for part in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
        which, share = np.tile(which[~ready], 4), np.tile(share[~ready] / 4, 4)
    return tuple(np.concatenate(column) for column in zip(*done)) if done else (which, share, np.zeros(0))


def texels_per_degree(triangles, texels, places, parts=None):
    """(density, weight, distance) of each part of triangles whose corners lie at `texels` of the picture. The weight is
    the part's area as the rider sees it from there. Parts that show a single line of the picture have no detail to lose.
    parts: what distances() said of these triangles, if somebody has asked it before."""
    triangles, texels = np.asarray(triangles, np.float64), np.asarray(texels, np.float64)
    area = np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1) / 2
    (ax, ay), (bx, by) = (texels[:, 1] - texels[:, 0]).T, (texels[:, 2] - texels[:, 0]).T
    shown = np.abs(ax * by - ay * bx) / 2
    real = (area > 1e-9) & (shown > 1e-9)
    which, share, away = distances(triangles, places) if parts is None else parts
    which, share, away = (column[real[which]] for column in (which, share, away))
    area, shown = area[which], shown[which]
    return np.sqrt(shown / area) * away * np.pi / 180, area * share / np.maximum(away, 1) ** 2, away


def low_end(values, weights, share=.05):
    """The value that all but `share` of the weight reaches."""
    order = np.argsort(values)
    return float(values[order][np.searchsorted(np.cumsum(weights[order]), share * weights.sum())])
