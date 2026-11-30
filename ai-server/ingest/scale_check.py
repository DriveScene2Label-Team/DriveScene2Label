"""Check the metric scale of monocular depth against the known camera height above the road.

Only a check: the result is recorded in ingest.json and nothing is rescaled, so a depth-scale problem stays visible
in the measurements instead of being hidden by a correction.
"""
import numpy as np

MAX_TILT_DEG = 20.0
MIN_INLIERS = 500
RATIO_OK = (0.8, 1.25)


def ground_height(points, iterations=200, inlier_m=0.1, seed=0):
    """Distance from the origin to the dominant near-horizontal plane below it, or None if there is none."""
    p = np.asarray(points, dtype=float)[:, :3]
    p = p[p[:, 2] < 0]
    if len(p) < MIN_INLIERS:
        return None
    rng = np.random.default_rng(seed)
    cos_tilt = np.cos(np.radians(MAX_TILT_DEG))
    best, best_count = None, 0
    for _ in range(iterations):
        a, b, c = p[rng.choice(len(p), 3, replace=False)]
        n = np.cross(b - a, c - a)
        norm = np.linalg.norm(n)
        if norm < 1e-9:
            continue
        n /= norm
        if abs(n[2]) < cos_tilt:
            continue
        d = -float(n @ a)
        count = int((np.abs(p @ n + d) < inlier_m).sum())
        if count > best_count:
            best, best_count = (n, d), count
    if best is None or best_count < MIN_INLIERS:
        return None
    n, d = best
    inliers = p[np.abs(p @ n + d) < inlier_m]
    # Refit on the inliers (least squares z = ax + by + c) for a less noisy height.
    A = np.c_[inliers[:, 0], inliers[:, 1], np.ones(len(inliers))]
    (ax, by, c), *_ = np.linalg.lstsq(A, inliers[:, 2], rcond=None)
    return float(abs(c) / np.sqrt(ax * ax + by * by + 1))


def scale_check(clouds_ego, pose_cam, camera_height_m):
    """clouds_ego: keyframe clouds (N x 3+) in the rig frame. Measures the ground below the pose camera's position
    (axes stay the rig's) and compares it with camera_height_m. None when the height is unknown."""
    if camera_height_m is None:
        return None
    origin = np.asarray(pose_cam.translation, dtype=float)
    heights = [h for h in (ground_height(np.asarray(c, dtype=float)[:, :3] - origin) for c in clouds_ego)
               if h is not None]
    if not heights:
        return {"ground_height_median_m": None, "expected_m": camera_height_m, "ratio": None, "ok": False,
                "frames_with_ground": 0}
    median = float(np.median(heights))
    ratio = median / camera_height_m
    return {"ground_height_median_m": round(median, 3), "expected_m": camera_height_m, "ratio": round(ratio, 3),
            "ok": bool(RATIO_OK[0] <= ratio <= RATIO_OK[1]), "frames_with_ground": len(heights)}
