"""Metric depth maps -> one pseudo LiDAR point cloud per keyframe, in the rig (ego) frame.

Each kept pixel (every stride-th, min_depth..max_depth, not on a depth edge, not in the lowest conf_drop fraction of
confidence) is back-projected with K, moved from the camera into the ego frame at the image time, then into the ego
frame at the keyframe time. The virtual LIDAR_TOP sits at the ego origin with an identity calibration.
Moved from vespa-unidepth-experiment/pseudo_lidar.py (edge_mask, backproject).
"""
from dataclasses import dataclass

import numpy as np


@dataclass
class CloudSettings:
    stride: int = 8
    min_depth: float = 1.0
    max_depth: float = 40.0
    edge_radius: int = 2
    edge_rel: float = 0.10
    conf_drop: float = 0.0


def edge_mask(depth, radius, rel):
    """True where the depth range in a (2r+1)^2 window exceeds rel * depth ("flying pixels" between surfaces)."""
    h, w = depth.shape
    pad = np.pad(depth, radius, mode="edge")
    lo, hi = depth.copy(), depth.copy()
    for dy in range(2 * radius + 1):
        for dx in range(2 * radius + 1):
            win = pad[dy:dy + h, dx:dx + w]
            np.minimum(lo, win, out=lo)
            np.maximum(hi, win, out=hi)
    return (hi - lo) > rel * depth


def backproject(depth, K, stride, min_depth, max_depth, edge_radius, edge_rel, keep=None):
    """Depth map (H, W) in metres -> (N, 3) points in the camera frame (x right, y down, z forward)."""
    h, w = depth.shape
    v, u = np.mgrid[stride // 2:h:stride, stride // 2:w:stride]
    d = depth[v, u]
    ok = np.isfinite(d) & (d >= min_depth) & (d <= max_depth)
    if edge_rel:
        ok &= ~edge_mask(depth, edge_radius, edge_rel)[v, u]
    if keep is not None:
        ok &= keep[v, u]
    u, v, d = u[ok].astype(np.float64), v[ok].astype(np.float64), d[ok].astype(np.float64)
    x = (u - K[0, 2]) / K[0, 0] * d
    y = (v - K[1, 2]) / K[1, 1] * d
    return np.stack([x, y, d], axis=1)


def keyframe_cloud(depths, cams, cam_ego_poses, lidar_ego_pose, s):
    """depths: channel -> (depth, confidence or None); cam_ego_poses: channel -> world <- ego at the image time;
    lidar_ego_pose: world <- ego at the keyframe time. Returns float32 N x 5 (x, y, z, 0, 0)."""
    to_key = np.linalg.inv(lidar_ego_pose)
    parts = []
    for channel in sorted(depths):
        depth, conf = depths[channel]
        cam = cams[channel]
        keep = conf >= np.quantile(conf, s.conf_drop) if conf is not None and s.conf_drop > 0 else None
        pts = backproject(np.asarray(depth, dtype=np.float64), np.asarray(cam.K, dtype=float), s.stride,
                          s.min_depth, s.max_depth, s.edge_radius, s.edge_rel, keep)
        m = to_key @ cam_ego_poses[channel] @ cam.ego_from_camera()
        parts.append(pts @ m[:3, :3].T + m[:3, 3])
    xyz = np.concatenate(parts) if parts else np.zeros((0, 3))
    cloud = np.zeros((len(xyz), 5), dtype=np.float32)
    cloud[:, :3] = xyz
    return cloud
