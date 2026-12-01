"""Ego poses: interpolation of given poses, KISS-ICP LiDAR odometry, and ATE against a reference."""
import math

import numpy as np

from .model import IngestError, quaternion, rotation_matrix


def _slerp(q0, q1, t):
    q0, q1 = np.asarray(q0, float), np.asarray(q1, float)
    dot = float(np.dot(q0, q1))
    if dot < 0:
        q1, dot = -q1, -dot
    if dot > 0.9995:
        q = q0 + t * (q1 - q0)
        return q / np.linalg.norm(q)
    theta = math.acos(min(1.0, dot))
    return (math.sin((1 - t) * theta) * q0 + math.sin(t * theta) * q1) / math.sin(theta)


def interpolate_poses(poses, timestamps_us, clamp_us=0):
    """poses: [(t, 4x4)] in time order. Translation is linear, rotation slerp.

    A time outside [first, last] is clamped to the end pose when it is within clamp_us, otherwise
    IngestError INGEST_POSE_RANGE."""
    if not poses:
        raise IngestError("INGEST_POSE_RANGE", "no poses to interpolate")
    ts = np.array([t for t, _ in poses], dtype=np.int64)
    out = []
    for t in timestamps_us:
        t = int(t)
        if t < ts[0] or t > ts[-1]:
            end = 0 if t < ts[0] else len(ts) - 1
            if abs(t - int(ts[end])) <= clamp_us:
                out.append(np.array(poses[end][1], dtype=float))
                continue
            raise IngestError("INGEST_POSE_RANGE",
                              f"time {t} is outside the poses ({int(ts[0])}..{int(ts[-1])})")
        j = int(np.searchsorted(ts, t))
        if ts[j] == t:
            out.append(np.array(poses[j][1], dtype=float))
            continue
        (t0, m0), (t1, m1) = poses[j - 1], poses[j]
        a = (t - t0) / (t1 - t0)
        m = np.eye(4)
        m[:3, :3] = rotation_matrix(_slerp(quaternion(m0[:3, :3]), quaternion(m1[:3, :3]), a))
        m[:3, 3] = (1 - a) * m0[:3, 3] + a * m1[:3, 3]
        out.append(m)
    return out


def lidar_odometry(scans, timestamps_us, max_range=100.0):
    """KISS-ICP over time-ordered scans (N x 3+). Returns world <- LiDAR per scan, the first being identity.

    kiss-icp is imported here so the rest of ingest works without it (it does not build on every platform)."""
    try:
        from kiss_icp.config import KISSConfig
        from kiss_icp.kiss_icp import KissICP
    except ImportError as error:
        raise IngestError("INGEST_ODOMETRY_UNAVAILABLE",
                          "kiss-icp is not installed; install requirements-ingest.txt or provide poses.json") from error
    config = KISSConfig()
    config.data.max_range = max_range
    # These scans have frame timestamps only. Deskew needs a time offset for each point.
    config.data.deskew = False
    if getattr(config.mapping, "voxel_size", None) is None:
        config.mapping.voxel_size = max_range / 100.0
    odometry = KissICP(config=config)
    poses = []
    for scan in scans:
        xyz = np.ascontiguousarray(np.asarray(scan)[:, :3], dtype=np.float64)
        odometry.register_frame(xyz, np.zeros(len(xyz)))
        pose = odometry.last_pose if hasattr(odometry, "last_pose") else odometry.poses[-1]
        poses.append(np.array(pose, dtype=float))
    first = np.linalg.inv(poses[0])
    return [first @ p for p in poses]


def ate_m(estimated, reference):
    """Translation RMSE after expressing both trajectories relative to their first pose."""
    if len(estimated) != len(reference) or not estimated:
        raise ValueError("trajectories must be non-empty and the same length")
    e0, r0 = np.linalg.inv(estimated[0]), np.linalg.inv(reference[0])
    err = [np.linalg.norm((e0 @ e)[:3, 3] - (r0 @ r)[:3, 3]) for e, r in zip(estimated, reference)]
    return float(np.sqrt(np.mean(np.square(err))))
