"""Ego pose interpolation, ATE, and KISS-ICP LiDAR odometry (ingest/odometry.py)."""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.model import IngestError, pose_matrix  # noqa: E402
from ingest.odometry import ate_m, interpolate_poses, lidar_odometry  # noqa: E402


def yaw_q(deg):
    a = math.radians(deg) / 2
    return [math.cos(a), 0, 0, math.sin(a)]


def test_interpolate_midpoint():
    poses = [(0, pose_matrix([0, 0, 0], yaw_q(0))), (1000, pose_matrix([2, 0, 0], yaw_q(90)))]
    (m,) = interpolate_poses(poses, [500])
    assert np.allclose(m[:3, 3], [1, 0, 0])
    assert math.degrees(math.atan2(m[1, 0], m[0, 0])) == pytest.approx(45)
    exact = interpolate_poses(poses, [0, 1000])
    assert np.allclose(exact[0], poses[0][1]) and np.allclose(exact[1], poses[1][1])


def test_interpolate_out_of_range_raises():
    poses = [(0, np.eye(4)), (1000, np.eye(4))]
    with pytest.raises(IngestError) as e:
        interpolate_poses(poses, [1001])
    assert e.value.code == "INGEST_POSE_RANGE"


def test_interpolate_clamps_within_tolerance():
    poses = [(0, np.eye(4)), (1000, pose_matrix([1, 0, 0], [1, 0, 0, 0]))]
    (m,) = interpolate_poses(poses, [1040], clamp_us=50)
    assert np.allclose(m[:3, 3], [1, 0, 0])


def test_ate_zero_for_identical_and_ignores_start_offset():
    ref = [pose_matrix([i, 0, 0], [1, 0, 0, 0]) for i in range(5)]
    assert ate_m(ref, ref) == pytest.approx(0)
    shifted = [pose_matrix([10, 5, 0], [1, 0, 0, 0]) @ p for p in ref]
    assert ate_m(shifted, ref) == pytest.approx(0, abs=1e-9)
    off = [pose_matrix([i * 1.1, 0, 0], [1, 0, 0, 0]) for i in range(5)]
    assert ate_m(off, ref) == pytest.approx(math.sqrt(sum((0.1 * i) ** 2 for i in range(5)) / 5))


def synthetic_scene(rng):
    walls = []
    for x in np.linspace(-30, 30, 120):
        for z in np.linspace(0, 3, 8):
            walls += [[x, 8, z], [x, -8, z]]
    for y in np.linspace(-8, 8, 40):
        for z in np.linspace(0, 3, 8):
            walls += [[30, y, z]]
    for x in np.linspace(-30, 30, 60):
        for y in np.linspace(-8, 8, 20):
            walls += [[x, y, 0]]
    for _ in range(40):  # poles break the corridor's symmetry along x
        px, py = rng.uniform(-28, 28), rng.choice([-6.0, 6.0])
        walls += [[px, py, z] for z in np.linspace(0, 3, 10)]
    return np.array(walls) + rng.normal(0, 0.01, (len(walls), 3))


def test_odometry_recovers_straight_motion():
    pytest.importorskip("kiss_icp")
    rng = np.random.default_rng(0)
    world = synthetic_scene(rng)
    truth, scans = [], []
    for i in range(20):
        pose = pose_matrix([0.5 * i, 0, 0], [1, 0, 0, 0])
        truth.append(pose)
        local = (world - pose[:3, 3]) @ pose[:3, :3]
        scans.append(np.hstack([local, np.zeros((len(local), 2))]).astype(np.float32))
    est = lidar_odometry(scans, [i * 100_000 for i in range(20)])
    assert len(est) == 20 and np.allclose(est[0], np.eye(4))
    assert ate_m(est, truth) < 0.05
