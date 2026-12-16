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


def _candidates(frame, to_ego):
    cars = []
    for i, obj in enumerate(frame.objects):
        if obj.sam_label != "car" or obj.velocity is None:
            continue
        speed = np.linalg.norm(obj.velocity)
        if not np.isfinite(speed) or speed >= MAX_PARKING_SPEED:
            continue
        length, width, height = map(float, obj.bbox_dims)
        if not (
            2.7 <= length <= 6.2 and 1.3 <= width <= 2.6 and length > 1.35 * width and 1 <= height <= 2.7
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


def refine_frame(frame, ego_to_lidar, *, protected=()):
    """Return a new frame and an audit trail keyed by pre-filter object index."""
    if frame.objects is None or not len(frame.objects):
        return frame, []
    to_ego = np.linalg.inv(ego_to_lidar)
    cars = _candidates(frame, to_ego)
    if not cars:
        return frame, []
    groups = _clusters(frame, to_ego, cars)
    if not groups:
        return frame, []
    matches = _associate(cars, groups)
    ids = sorted(matches)
    clusters = [matches[i] for i in ids]
    matched = [cars[i] for i in ids]
    anchors = np.array([xy.mean(axis=0) for xy in clusters])
    support = np.array([g.mean(axis=0) for g in groups])
    rows = _rows(anchors, matched, support)
    unused = np.array([g.mean(axis=0) for g in groups if all(g is not c for c in clusters)]).reshape(-1, 2)
    proposals = {}
    for i, (car, xy) in enumerate(zip(matched, clusters)):
        if car.index in protected:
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
    while proposals:
        final = [proposals[c.index][0] if c.index in proposals else c for c in obstacles]
        conflicts = [
            i for i, (p, _) in proposals.items() if any(o.index != i and _overlap(p, o) for o in final)
        ]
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
        revised, audit = refine_frame(frame, scene.ego_to_lidar, protected=protected[t])
        updated.append(revised)
        changes.extend(
            dict(note, sample_token=frame.sample_token, track_id=tids.get((t, note["index"])))
            for note in audit
        )
    return scene.with_new_frames(updated), changes
