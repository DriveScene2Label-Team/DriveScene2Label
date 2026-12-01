"""Metric depth -> pseudo LiDAR points in the rig frame (ingest/pseudo_cloud.py)."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.model import CameraCalib, pose_matrix  # noqa: E402
from ingest.pseudo_cloud import CloudSettings, backproject, keyframe_cloud  # noqa: E402

K = np.array([[100.0, 0, 50], [0, 100.0, 50], [0, 0, 1]])
FRONT = [0.5, -0.5, 0.5, -0.5]  # camera z (forward) -> ego x, camera x (right) -> ego -y, camera y (down) -> ego -z


def test_backproject_center_pixel():
    depth = np.full((100, 100), 10.0)
    pts = backproject(depth, K, stride=1, min_depth=1, max_depth=40, edge_radius=2, edge_rel=0.1)
    centre = pts[np.argmin(np.linalg.norm(pts[:, :2], axis=1))]
    assert np.allclose(centre, [0, 0, 10])
    assert len(pts) == 100 * 100


def test_depth_range_and_edges():
    depth = np.full((100, 100), 5.0)
    depth[:, 50:] = 60.0
    pts = backproject(depth, K, stride=1, min_depth=1, max_depth=40, edge_radius=2, edge_rel=0.1)
    assert (pts[:, 2] > 40).sum() == 0
    u = pts[:, 0] / pts[:, 2] * 100 + 50
    assert not np.any((u >= 47.5) & (u < 50))   # columns 48, 49 are within 2 px of the 5 m / 60 m edge


def test_conf_drop_removes_lowest_fraction():
    depth = np.full((100, 100), 10.0)
    conf = np.tile(np.arange(100, dtype=float), (100, 1))
    cam = CameraCalib("CAM_FRONT", K, None, 100, 100, [0, 0, 0], FRONT)
    full = keyframe_cloud({"CAM_FRONT": (depth, None)}, {"CAM_FRONT": cam}, {"CAM_FRONT": np.eye(4)}, np.eye(4),
                          CloudSettings(stride=1))
    half = keyframe_cloud({"CAM_FRONT": (depth, conf)}, {"CAM_FRONT": cam}, {"CAM_FRONT": np.eye(4)}, np.eye(4),
                          CloudSettings(stride=1, conf_drop=0.5))
    assert abs(len(half) / len(full) - 0.5) < 0.02


def test_cloud_in_ego_frame():
    depth = np.full((101, 101), 10.0)
    k = np.array([[100.0, 0, 50], [0, 100.0, 50], [0, 0, 1]])
    cam = CameraCalib("CAM_FRONT", k, None, 101, 101, [1.7, 0, 1.5], FRONT)
    cloud = keyframe_cloud({"CAM_FRONT": (depth, None)}, {"CAM_FRONT": cam}, {"CAM_FRONT": np.eye(4)}, np.eye(4),
                           CloudSettings(stride=1, edge_rel=0))
    assert cloud.shape[1] == 5 and cloud.dtype == np.float32 and np.all(cloud[:, 3:] == 0)
    centre = cloud[np.argmin(np.abs(cloud[:, 1]) + np.abs(cloud[:, 2] - 1.5))]
    assert np.allclose(centre[:3], [11.7, 0, 1.5], atol=1e-5)


def test_moving_ego_between_camera_and_keyframe():
    depth = np.full((101, 101), 10.0)
    cam = CameraCalib("CAM_FRONT", K, None, 101, 101, [0, 0, 0], FRONT)
    still = keyframe_cloud({"CAM_FRONT": (depth, None)}, {"CAM_FRONT": cam}, {"CAM_FRONT": np.eye(4)}, np.eye(4),
                           CloudSettings(stride=4, edge_rel=0))
    ahead = keyframe_cloud({"CAM_FRONT": (depth, None)}, {"CAM_FRONT": cam},
                           {"CAM_FRONT": pose_matrix([1, 0, 0], [1, 0, 0, 0])}, np.eye(4),
                           CloudSettings(stride=4, edge_rel=0))
    assert np.allclose(ahead[:, 0] - still[:, 0], 1.0, atol=1e-5)
