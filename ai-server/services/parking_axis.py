"""Conservative stationary-car axis refinement for the VESPA rigid runner.

Coordinates inside the fitter are ego metres, with arbitrary sensor mounting.
Never use annotations, sequence names, image coordinates, or known parking sides.
The inferred long axis is undirected; keep the polarity closest to the input box.
"""

import os
from dataclasses import dataclass
from math import atan2, cos, degrees, pi, sin

import numpy as np

MAX_PARKING_SPEED = 0.5


def parking_enabled(real_lidar):
    return (
        real_lidar
        and os.environ.get("VESPA_RIGID_ENABLED", "true").lower() == "true"
        and os.environ.get("VESPA_PARKING_AXIS", "auto").lower() == "auto"
    )


def axis_delta(a, b):
    return (a - b + pi / 2) % pi - pi / 2


@dataclass
class Car:
    index: int
    pose: np.ndarray
    length: float
    width: float

    @property
    def xy(self):
        return self.pose[:2, 3]

    @property
    def angle(self):
        return atan2(self.pose[1, 0], self.pose[0, 0])


def _candidates(frame, to_ego, *, dense=False):
    cars = []
    for i, obj in enumerate(frame.objects):
        if obj.sam_label != "car" or (obj.velocity is None and not dense):
            continue
        if obj.velocity is not None and (
            not np.isfinite(obj.velocity).all() or np.linalg.norm(obj.velocity) >= MAX_PARKING_SPEED
        ):
            continue
        length, width, height = map(float, obj.bbox_dims)
        if not (
            2.7 <= length <= 6.2
            and 1.3 <= width <= (3.0 if dense else 2.6)
            and length > 1.35 * width
            and 1 <= height <= 2.7
        ):
            continue
        pose = to_ego @ obj.bbox_to_lidar
        if np.isfinite(pose).all() and np.linalg.norm(pose[:2, 3]) <= 55:
            cars.append(Car(i, pose, length, width))
    return cars


def _clusters(frame, to_ego, cars):
    """Sparse connected components in XY. No all-pairs point distance matrix."""
    points = np.asarray(frame.lidar)
    if points.ndim != 2 or points.shape[1] < 3 or len(points) < 10:
        return []
    points = points[:, :3] @ to_ego[:3, :3].T + to_ego[:3, 3]
    bottom = np.median([car.pose[2, 3] for car in cars])
    points = points[
        np.isfinite(points).all(axis=1) & (points[:, 2] > bottom + 0.30) & (points[:, 2] < bottom + 2.0)
    ]
    near = np.zeros(len(points), dtype=bool)
    for car in cars:
        near |= np.sum((points[:, :2] - car.xy) ** 2, axis=1) < (car.length * 0.9) ** 2
    points = points[near]
    if len(points) < 10:
        return []
    cell = 0.24
    # Combine returns from the same cell before radius searches. Each grid
    # location has at most 24 neighbors, even when a scan is very dense.
    grid, inv = np.unique(np.floor(points[:, :2] / cell).astype(int), axis=0, return_inverse=True)
    inv = inv.ravel()
    count = np.bincount(inv)
    centers = np.column_stack([np.bincount(inv, weights=col) / count for col in points[:, :2].T])
    cells = {tuple(key): i for i, key in enumerate(grid.tolist())}
    labels = np.full(len(grid), -1, dtype=int)
    groups = []
    while cells:
        _, first = cells.popitem()
        label = len(groups)
        stack = [first]
        size = 0
        while stack:
            j = stack.pop()
            labels[j] = label
            size += count[j]
            x, y = grid[j].tolist()
            for u in range(x - 2, x + 3):
                for v in range(y - 2, y + 3):
                    k = cells.get((u, v))
                    if k is not None and ((centers[j] - centers[k]) ** 2).sum() <= 0.55**2:
                        stack.append(cells.pop((u, v)))
        groups.append(size)
    member = labels[inv]
    result = []
    for i, size in enumerate(groups):
        if size < 8:
            continue
        g = points[member == i]
        span = np.ptp(g, axis=0)
        if 0.7 <= np.linalg.norm(span[:2]) <= 6.5 and span[2] >= 0.25:
            result.append(g[:, :2])
    return result


def _associate(cars, groups):
    # Give a car with only one plausible group priority over a car with
    # multiple nearby options. Never reuse a point group for another vehicle.
    means = np.array([g.mean(axis=0) for g in groups])
    options = []
    for i, car in enumerate(cars):
        distances = np.linalg.norm(means - car.xy, axis=1)
        possible = np.flatnonzero(distances < 0.65 * car.length)
        for j in possible:
            options.append((len(possible) > 1, float(distances[j]), i, int(j)))
    assigned, used = {}, set()
    for _, _, i, j in sorted(options):
        if i not in assigned and j not in used:
            assigned[i] = groups[j]
            used.add(j)
    return assigned


def _row(i, anchors, cars, support):
    """At least 3 independently detected cars with sub-length slot spacing."""
    offsets = anchors - anchors[i]
    distances = np.linalg.norm(offsets, axis=1)
    best = None
    for j in np.flatnonzero((distances >= 1.6) & (distances < cars[i].length)):
        direction = offsets[j] / distances[j]
        normal = np.array([-direction[1], direction[0]])
        mask = (np.abs(offsets @ normal) < 1.0) & (distances < 10)
        ids = np.flatnonzero(mask)
        if len(ids) < 3:
            continue
        ordered = np.sort(offsets[ids] @ direction)
        gaps = np.diff(ordered)
        # A single missing slot is allowed. Reject lines of parallel-parked
        # cars and stopped traffic spaced a vehicle length apart.
        length = np.median([cars[k].length for k in ids])
        if gaps.min() < 1.5 or gaps.max() > 1.8 * length or np.count_nonzero(gaps >= length) > 1:
            continue
        if gaps.max() >= length:
            k = int(np.argmax(gaps))
            midpoint = anchors[i] + direction * (ordered[k] + ordered[k + 1]) / 2
            if np.min(np.linalg.norm(support - midpoint, axis=1)) > 1.0:
                continue
            gaps = np.append(np.delete(gaps, k), [gaps[k] / 2] * 2)
        if np.median(gaps) >= 0.87 * length:
            continue
        centered = anchors[ids] - anchors[ids].mean(axis=0)
        _, _, axes = np.linalg.svd(centered, full_matrices=False)
        scatter = np.max(np.abs(centered @ axes[1]))
        if scatter > 0.55:
            continue
        rank = (-len(ids), scatter)
        if best is None or rank < best[0]:
            best = (rank, atan2(axes[1, 1], axes[1, 0]), ids)
    return best


def _rows(anchors, cars, support):
    # All members of a row share a fit, including the outside stalls.
    rows = {}
    for i in range(len(anchors)):
        row = _row(i, anchors, cars, support)
        if row is None:
            continue
        for k in row[2]:
            if k not in rows or row[0] < rows[k][0]:
                rows[k] = row
    return {k: row[1:] for k, row in rows.items()}


def _pair(i, anchors, cars):
    offsets = anchors - anchors[i]
    distances = np.linalg.norm(offsets, axis=1)
    # A pair can establish a row only if the other car already has a
    # perpendicular long axis and the spacing rules out parallel parking.
    for j in np.argsort(distances):
        if 1.9 < distances[j] < 0.9 * min(cars[i].length, cars[j].length):
            angle = cars[j].angle
            across = abs(offsets[j] @ [-sin(angle), cos(angle)])
            along = abs(offsets[j] @ [cos(angle), sin(angle)])
            if across > 0.95 * max(cars[i].width, cars[j].width) and along < 0.4 * cars[j].length:
                return angle, [i, j]
    return None


def _faces(xy, angles):
    """Project onto orthogonal axes. Score alignment with the two visible faces."""
    c, s = np.cos(angles), np.sin(angles)
    # Sample the angular objective on a bounded number of returns per car.
    if len(xy) > 512:
        xy = xy[np.linspace(0, len(xy) - 1, 512, dtype=int)]
    x, y = xy.T
    u = x[:, None] * c + y[:, None] * s
    v = -x[:, None] * s + y[:, None] * c
    low, high = np.percentile(np.stack([u, v]), [3, 97], axis=1)
    # Reflective/recessed panels can expose either edge. Choose a single
    # pair for the entire cluster rather than switching faces per point.
    errors = [
        np.minimum(np.minimum(abs(u - l), abs(v - w)), 0.22).mean(axis=0)
        for l in (low[0], high[0])
        for w in (low[1], high[1])
    ]
    return np.min(errors, axis=0), low, high


def _fit(car, xy, row, clusters, sensor_xy):
    if row is not None:
        normal, ids = row
        angles = normal + np.deg2rad(np.arange(-16, 17))
        scores = np.mean([_faces(clusters[j], angles)[0] for j in ids], axis=0)
        scores += 0.005 * np.abs(angles - normal) / np.deg2rad(16)
        if scores.min() > 0.125:
            return None
    else:
        angles = np.deg2rad(np.arange(0, 180, 2))
    residual, low, high = _faces(xy, angles)
    length, width = high - low
    valid = (width < car.width + 0.35) & (length < car.length + 0.4) & (residual < 0.14)
    if row is None:
        # A short edge alone is ambiguous by 90 degrees. Require observed
        # length beyond any plausible width, not just a good rectangle fit.
        valid &= (length > car.width + 0.35) & (length > 1.35 * width)
        scores = residual
    else:
        valid &= (width >= 0.4 * car.width) | (length >= 0.55 * car.width)
    if row is None and len(xy) < 15:
        return None
    if not valid.any():
        return None
    j = int(np.argmin(np.where(valid, scores, np.inf)))
    turn = axis_delta(angles[j], car.angle)
    if abs(turn) < np.deg2rad(15):
        return None
    angle = angles[j]
    axes = np.array([[cos(angle), -sin(angle)], [sin(angle), cos(angle)]])
    dims = np.array([car.length, car.width])
    lo, hi = low[:, j], high[:, j]
    # Extend unobserved portions away from the sensor. If an entire face
    # is visible, anchor its midpoint instead of extending from a corner.
    mid = (lo + hi) / 2
    inferred = np.where(mid >= sensor_xy @ axes, lo + dims / 2, hi - dims / 2)
    if row is not None and hi[0] - lo[0] < 0.3 * car.length:
        inferred[1] = mid[1]
    center = axes @ np.where(hi - lo >= 0.70 * dims, mid, inferred)
    shift = np.linalg.norm(center - car.xy)
    if shift > min(2.0, 0.52 * car.length):
        return None
    err = abs((xy - center) @ axes) - dims / 2
    if (err.max(axis=1) > 0.3).mean() > 0.12:
        return None
    return turn, center, float(residual[j])


def _overlap(a, b):
    """Separating axis test with a small tolerance for touching bumpers."""
    for car in (a, b):
        for axis in car.pose[:2, :2].T:
            radius = sum(abs(axis @ o.pose[:2, :2]) @ [o.length, o.width] / 2 for o in (a, b))
            if abs(axis @ (a.xy - b.xy)) >= radius - 0.15:
                return False
    return True


def _vehicles(frame, to_ego):
    for i, obj in enumerate(frame.objects):
        if obj.sam_label in ("car", "truck", "bus", "trailer", "construction_vehicle"):
            length, width, _ = map(float, obj.bbox_dims)
            if 0 < length and 0 < width and np.isfinite(obj.bbox_to_lidar).all():
                yield Car(i, to_ego @ obj.bbox_to_lidar, length, width)


# Work at a finer resolution than the single-scan pass. A wide radius can
# merge two parked cars into one when the space between them is very small.
_CELL = 0.14
_HALF_GRID = 400


def _stable_components(scans):
    """Find footprints seen in at least two ego-motion compensated scans."""
    size = 2 * _HALF_GRID
    counts = np.zeros((size, size), np.uint8)
    seen = np.zeros_like(counts, dtype=bool)
    for points, transform in scans:
        xyz = np.asarray(points)
        if xyz.ndim != 2 or xyz.shape[1] < 3:
            continue
        xyz = xyz[:, :3] @ transform[:3, :3].T + transform[:3, 3]
        xy = xyz[(xyz[:, 2] > 0.38) & (xyz[:, 2] < 1.55), :2]
        xy = xy[np.all(np.abs(xy) < (_HALF_GRID - 2) * _CELL, axis=1)]
        ij = np.floor(xy / _CELL).astype(int) + _HALF_GRID
        occ = np.zeros_like(seen)
        occ[ij[:, 0], ij[:, 1]] = True
        seen |= occ
        wide = occ | np.roll(occ, 1, axis=0) | np.roll(occ, -1, axis=0)
        counts += wide | np.roll(wide, 1, axis=1) | np.roll(wide, -1, axis=1)
    # Eight-connected components over occupied cells. Neighbouring returns
    # within one cell count as repeated observations, never multiple votes
    # from the same scan.
    cells = set(np.flatnonzero(seen & (counts >= 2)).tolist())
    offsets = (-size - 1, -size, -size + 1, -1, 1, size - 1, size, size + 1)
    while cells:
        component = [cells.pop()]
        for cell in component:
            for offset in offsets:
                key = cell + offset
                if key in cells:
                    cells.remove(key)
                    component.append(key)
        if 18 <= len(component) <= 620:
            grid = np.column_stack(divmod(np.array(component), size))
            yield (grid - _HALF_GRID + 0.5) * _CELL


@dataclass
class Footprint:
    xy: np.ndarray
    center: np.ndarray
    angle: float
    major: float
    minor: float

    @property
    def elongated(self):
        return self.major >= 2.35 and self.major > 1.35 * self.minor


def _footprint(xy):
    """Minimum-area rectangle after trimming isolated returns."""
    if np.any(np.ptp(xy, axis=0) > 6.5):
        return None
    angles = np.deg2rad(np.arange(0, 90))
    c, s = np.cos(angles), np.sin(angles)
    x, y = xy.T
    u = x[:, None] * c + y[:, None] * s
    v = -x[:, None] * s + y[:, None] * c
    lo, hi = np.percentile([u, v], [1, 99], axis=1)
    span = hi - lo
    k = np.argmin(span[0] * span[1])
    major, minor = sorted(span[:, k], reverse=True)
    if not (1.25 <= major <= 5.6 and 0.45 <= minor <= 2.45):
        return None
    angle = angles[k] + (pi / 2 if span[0, k] < span[1, k] else 0)
    return Footprint(xy, xy.mean(0), angle, major, minor)


def _dense_axis(index, footprints):
    """Fit a row through independent clusters, including nearby unlabelled cars."""
    centers = np.array([g.center for g in footprints])
    offsets = centers - centers[index]
    distance = np.linalg.norm(offsets, axis=1)
    best = None
    for j in np.flatnonzero((distance >= 1.85) & (distance <= 3.65)):
        tangent = offsets[j] / distance[j]
        normal = np.array([-tangent[1], tangent[0]])
        ids = np.flatnonzero((abs(offsets @ normal) < 1.0) & (distance < 10.0))
        if len(ids) < 3:
            continue
        gaps = np.diff(np.sort(offsets[ids] @ tangent))
        if gaps.min() < 1.6 or gaps.max() > 3.85 or np.median(gaps) > 3.4:
            continue
        pts = centers[ids]
        _, _, axes = np.linalg.svd(pts - pts.mean(0), full_matrices=False)
        scatter = np.max(abs((pts - pts.mean(0)) @ axes[1]))
        if scatter > 0.78:
            continue
        across = atan2(axes[1, 1], axes[1, 0])
        # The row normal resolves the 90 degree ambiguity for short edges.
        # Full sides carry more information, especially for diagonal parking.
        votes = []
        anchors = 0
        for k in ids:
            g = footprints[k]
            d = axis_delta(g.angle, across)
            if g.elongated:
                if abs(d) > np.deg2rad(42):
                    break
                votes.extend([d] * 3)
                anchors += 1
            else:
                votes.append(min((d, axis_delta(g.angle + pi / 2, across)), key=abs))
        else:
            if not anchors:
                continue
            delta = float(np.median(votes))
            if np.median(abs(np.array(votes) - delta)) > np.deg2rad(15):
                continue
            rank = (-len(ids), -anchors, scatter)
            if best is None or rank < best[0]:
                best = (rank, across + delta, len(ids))
    if best:
        return best[1:]
    # At the end of a row, two well-observed, parallel long edges can
    # suffice. Do not infer a pair from two ambiguous short returns.
    g = footprints[index]

    def clear_side(piece):
        return piece.major >= 2.8 and piece.minor >= 1.15 and piece.major > 1.55 * piece.minor

    if not clear_side(g):
        return None
    for j in np.argsort(distance):
        if not 1.95 <= distance[j] <= 3.6 or not clear_side(footprints[j]):
            continue
        d = axis_delta(footprints[j].angle, g.angle)
        axis = g.angle + d / 2
        along = abs(offsets[j] @ [cos(axis), sin(axis)])
        across = abs(offsets[j] @ [-sin(axis), cos(axis)])
        if abs(d) < np.deg2rad(10) and along < 1.3 and across > 1.85:
            return axis, 2
    return None


def _row_fit(car, piece, angle, sensor, mask_support, fixed):
    """Compare input, quarter-turn, and continuous row direction in metres."""
    dims = np.array([car.length, car.width])

    def evaluate(a):
        axes = np.array([[cos(a), -sin(a)], [sin(a), cos(a)]])
        local = piece.xy @ axes
        lo, hi = np.percentile(local, [1, 99], axis=0)
        span = hi - lo
        mid = (lo + hi) / 2
        # Complete an obscured long side away from the sensor. A short edge
        # gives a lateral midpoint, not the left or right edge of the car.
        if span[0] < 0.8 * car.length:
            mid[0] = lo[0] + car.length / 2 if mid[0] > sensor @ axes[:, 0] else hi[0] - car.length / 2
        center = axes @ mid
        overflow = np.maximum(0.0, np.abs(local - mid) - dims / 2).max(axis=1)
        shift = np.linalg.norm(center - car.xy)
        score = (
            np.maximum(span - dims, 0).sum()
            + np.percentile(overflow, 90)
            + car.width * 0.5 * abs(sin(a - angle))
            + 0.08 * shift
        )
        return float(score), center, shift, overflow

    angles = [car.angle, car.angle + pi / 2, angle]
    scores = [evaluate(a) for a in angles]
    k = min(range(len(scores)), key=lambda j: scores[j][0])
    score, center, shift, overflow = scores[k]
    turn = axis_delta(angles[k], car.angle)
    if (
        abs(turn) < np.deg2rad(15)
        or scores[0][0] - score < 0.18
        or abs(sin(angles[k] - angle)) > 0.28
        or shift > min(1.95, car.length * 0.5)
        or np.mean(overflow > 0.25) > 0.1
    ):
        return None
    # A large move along the row risks borrowing the next stall even
    # when the mask overlaps a convincing neighbouring footprint.
    if abs((center - car.xy) @ [-sin(angle), cos(angle)]) > 0.75 * car.width and mask_support < 0.85:
        return None
    pose = car.pose.copy()
    pose[:2, :3] = np.array([[cos(turn), -sin(turn)], [sin(turn), cos(turn)]]) @ pose[:2, :3]
    candidate = Car(car.index, pose, car.length, car.width)
    # If a fixed neighbour blocks this fit, allow up to two grid cells
    # plus half the unobserved width. Only move further towards the
    # original center, always rechecking point coverage and collisions.
    normal = np.array([-sin(angles[k]), cos(angles[k])])
    offsets = [0.0, _CELL, -_CELL, 2 * _CELL, -2 * _CELL]
    limit = min(0.3 * car.width, max(0.0, (car.width - np.ptp(piece.xy @ normal)) / 2) + 2 * _CELL)
    towards = (car.xy - center) @ normal
    for step in np.arange(3 * _CELL, limit + 1e-6, _CELL):
        if step <= abs(towards):
            offsets.append(np.sign(towards) * step)
    for offset in offsets:
        pose[:2, 3] = center + offset * normal
        shift = np.linalg.norm(candidate.xy - car.xy)
        if shift > min(1.95, car.length * 0.5):
            continue
        if any(
            _overlap(candidate, o) and _intersection(candidate, o) + 0.05 >= _intersection(car, o)
            for o in fixed
        ):
            continue
        local = (piece.xy - candidate.xy) @ np.array(
            [[cos(angles[k]), -sin(angles[k])], [sin(angles[k]), cos(angles[k])]]
        )
        overflow = np.maximum(0.0, np.abs(local) - dims / 2).max(axis=1)
        if np.mean(overflow > 0.25) <= 0.1:
            break
    else:
        return None
    return candidate, {
        "lateral_adjustment_m": round(float(abs(offset)), 3),
        "index": car.index,
        "reason": "dense_row",
        "points": len(piece.xy),
        "ambiguous_center": False,
        "turn_deg": round(degrees(turn), 3),
        "shift_m": round(float(shift), 4),
        "residual_m": round(float(overflow.mean()), 4),
        "scores_m": {
            name: round(val[0], 4) for name, val in zip(("original", "quarter_turn", "row"), scores)
        },
        "selected": ("original", "quarter_turn", "row")[k],
    }


def _dense_proposals(frame, to_ego, protected, neighbors):
    """Use independent scan geometry, not a missing velocity treated as zero."""
    cars = _candidates(frame, to_ego, dense=True)
    if not cars or not neighbors:
        return {}
    eligible = {c.index for c in cars if c.index not in protected}
    fixed = [o for o in _vehicles(frame, to_ego) if o.index not in eligible]
    scans = [(frame.lidar, to_ego), *neighbors]
    centers = np.array([c.xy for c in cars])
    pieces = []
    for xy in _stable_components(scans):
        if np.min(np.linalg.norm(centers - xy.mean(0), axis=1)) > 10:
            continue
        g = _footprint(xy)
        if g is not None:
            pieces.append(g)
    if len(pieces) < 2:
        return {}
    # Resolve ownership from the LiDAR points actually inside each mask.
    # Dense adjacent vehicles may both be close to the same predicted center.
    options = []
    for car in cars:
        pts = getattr(frame.objects[car.index], "lidar_cluster", None)
        pts = np.asarray(pts)
        if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) < 12:
            continue
        xyz = pts[:, :3] @ to_ego[:3, :3].T + to_ego[:3, 3]
        xy = xyz[(xyz[:, 2] > 0.38) & (xyz[:, 2] < 1.55), :2]
        if len(xy) < 12:
            continue
        if len(xy) > 256:
            xy = xy[np.linspace(0, len(xy) - 1, 256, dtype=int)]
        for i, g in enumerate(pieces):
            distance = np.linalg.norm(car.xy - g.center)
            if distance > min(2.45, car.length * 0.65):
                continue
            near = np.sum((xy[:, None, :] - g.xy) ** 2, axis=2).min(axis=1) < 0.23**2
            if near.mean() >= 0.45:
                options.append((-float(near.mean()), distance, car.index, i, car))
    proposals = {}
    taken = set()
    assigned = set()
    for negative_fraction, _, idx, i, car in sorted(options):
        if i in taken or idx in protected or idx in assigned:
            continue
        taken.add(i)
        assigned.add(idx)
        row = _dense_axis(i, pieces)
        if not row or ((row[1] == 2 or car.width > 2.6) and -negative_fraction < 0.85):
            continue
        fit = _row_fit(car, pieces[i], row[0], to_ego[:2, 3], -negative_fraction, fixed)
        if fit:
            fit[1].update(
                row_members=row[1],
                mask_support=round(-negative_fraction, 3),
                velocity_missing=frame.objects[idx].velocity is None,
            )
            proposals[idx] = fit
    return proposals


def _intersection(a, b):
    """Area of a clipped by b, used only for pre-existing conflicts."""
    polygon = (
        np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * [a.length / 2, a.width / 2] @ a.pose[:2, :2].T
        + a.xy
    )
    for axis, half in zip(b.pose[:2, :2].T, [b.length / 2, b.width / 2]):
        for sign in (-1, 1):
            offsets = (polygon - b.xy) @ (axis * sign) - half
            clipped = []
            for j, d in enumerate(offsets):
                prev = offsets[j - 1]
                if (prev > 0) != (d > 0):
                    clipped.append(polygon[j - 1] + (polygon[j] - polygon[j - 1]) * prev / (prev - d))
                if d <= 0:
                    clipped.append(polygon[j])
            if len(clipped) < 3:
                return 0.0
            polygon = np.array(clipped)
    x, y = polygon.T
    return 0.5 * abs(x @ np.roll(y, 1) - y @ np.roll(x, 1))


def _neighbor_scans(scene, t):
    f = scene.frames[t]
    if getattr(f, "world_to_ego", None) is None or getattr(f, "lidar_timestamp", None) is None:
        return []
    scans = []
    timestamps = set()
    for k in range(max(0, t - 2), min(len(scene.frames), t + 3)):
        other = scene.frames[k]
        if (
            k == t
            or getattr(other, "world_to_ego", None) is None
            or getattr(other, "lidar_timestamp", None) is None
        ):
            continue
        if not 0.15 <= abs(f.lidar_timestamp - other.lidar_timestamp) <= 1.25:
            continue
        if other.lidar_timestamp in timestamps:
            continue
        try:
            transform = f.world_to_ego @ np.linalg.inv(scene.ego_to_lidar @ other.world_to_ego)
        except (np.linalg.LinAlgError, ValueError):
            continue
        if transform.shape == (4, 4) and np.isfinite(transform).all():
            scans.append((other.lidar, transform))
            timestamps.add(other.lidar_timestamp)
    return scans


def refine_frame(frame, ego_to_lidar, *, protected=(), neighbors=()):
    """Return a new frame and an audit trail keyed by pre-filter object index."""
    if frame.objects is None or not len(frame.objects):
        return frame, []
    to_ego = np.linalg.inv(ego_to_lidar)
    proposals = _dense_proposals(frame, to_ego, protected, neighbors) if neighbors else {}
    cars = _candidates(frame, to_ego)
    groups = _clusters(frame, to_ego, cars) if cars else []
    matches = _associate(cars, groups) if groups else {}
    ids = sorted(matches)
    clusters = [matches[i] for i in ids]
    matched = [cars[i] for i in ids]
    anchors = np.array([xy.mean(axis=0) for xy in clusters])
    support = np.array([g.mean(axis=0) for g in groups])
    rows = _rows(anchors, matched, support)
    unused = np.array([g.mean(axis=0) for g in groups if all(g is not c for c in clusters)]).reshape(-1, 2)
    for i, (car, xy) in enumerate(zip(matched, clusters)):
        if car.index in protected or car.index in proposals:
            continue
        row = rows.get(i) or _pair(i, anchors, matched)
        fit = _fit(car, xy, row, clusters, to_ego[:2, 3])
        if fit is None:
            continue
        turn, center, residual = fit
        # An adjacent unassigned cluster can be another occluded vehicle.
        # Do not move this track between stalls if both are plausible.
        closest = np.linalg.norm(unused - car.xy, axis=1)
        ambiguous = bool(np.any(closest < np.linalg.norm(anchors[i] - car.xy) + 0.6))
        if ambiguous:
            center = car.xy
        pose = car.pose.copy()
        rot = np.array([[cos(turn), -sin(turn)], [sin(turn), cos(turn)]])
        pose[:2, :3] = rot @ pose[:2, :3]
        pose[:2, 3] = center
        if ambiguous:
            # The original center must still explain most observed points.
            local = (xy - center) @ pose[:2, :2]
            outside = np.abs(local) - np.array([car.length, car.width]) / 2
            if np.mean(outside.max(axis=1) > 0.30) > 0.15:
                continue
        revised = Car(car.index, pose, car.length, car.width)
        proposals[car.index] = (
            revised,
            {
                "index": car.index,
                "points": len(xy),
                "ambiguous_center": ambiguous,
                "reason": "row" if row is not None else "side",
                "turn_deg": round(degrees(turn), 3),
                "residual_m": round(residual, 4),
                "shift_m": round(float(np.linalg.norm(center - car.xy)), 4),
            },
        )
    # Reject conflicts together. Iterate because reverting one proposal can
    # reveal another collision with the original box.
    obstacles = list(_vehicles(frame, to_ego)) if proposals else []
    original = {c.index: c for c in obstacles}

    def conflicts_with(p, o):
        if o.index == p.index or not _overlap(p, o):
            return False
        # Preserve the collision guard. In a crowded row an old detection
        # can already intersect another box. Require a smaller intersection.
        if proposals[p.index][1]["reason"] != "dense_row":
            return True
        return _intersection(p, o) + 0.05 >= _intersection(original[p.index], original[o.index])

    while proposals:
        final = [proposals[c.index][0] if c.index in proposals else c for c in obstacles]
        conflicts = [i for i, (p, _) in proposals.items() if any(conflicts_with(p, o) for o in final)]
        if not conflicts:
            break
        for i in conflicts:
            proposals.pop(i)
    if not proposals:
        return frame, []
    objects, audit = list(frame.objects), []
    for i, (p, info) in proposals.items():
        before = objects[i]
        objects[i] = before.with_box(ego_to_lidar @ p.pose, before.bbox_dims)
        audit.append(
            dict(
                info,
                before_lidar=before.bbox_to_lidar.tolist(),
                after_lidar=objects[i].bbox_to_lidar.tolist(),
            )
        )
    return frame.with_objects(objects), audit


def refine_scene(scene, tracks):
    tids = {(t, i): tid for tid, track in enumerate(tracks) for t, i in track}
    # A zero speed in a single frame may simply be a pause. Avoid changing
    # a car if the same track moves in either adjacent observation.
    protected = [set() for frame in scene.frames]
    for track in tracks:
        for k, (t, i) in enumerate(track):
            velocity = scene.frames[t].objects[i].velocity
            if velocity is not None and np.linalg.norm(velocity) >= MAX_PARKING_SPEED:
                for frame_id, object_id in track[max(k - 1, 0) : k + 2]:
                    protected[frame_id].add(object_id)
    updated, changes = [], []
    for t, frame in enumerate(scene.frames):
        revised, audit = refine_frame(
            frame, scene.ego_to_lidar, protected=protected[t], neighbors=_neighbor_scans(scene, t)
        )
        updated.append(revised)
        changes.extend(
            dict(note, sample_token=frame.sample_token, track_id=tids.get((t, note["index"])))
            for note in audit
        )
    return scene.with_new_frames(updated), changes
