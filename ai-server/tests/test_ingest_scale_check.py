"""Ground-plane scale check of monocular depth (ingest/scale_check.py)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.model import CameraCalib  # noqa: E402
from ingest.scale_check import ground_height, scale_check  # noqa: E402

K = np.eye(3)
CAM = CameraCalib("CAM_FRONT", K, None, 10, 10, [1.7, 0.0, 1.5], [0.5, -0.5, 0.5, -0.5])


def scene(rng, ground_z):
    x, y = rng.uniform(2, 30, 3000), rng.uniform(-8, 8, 3000)
    ground = np.stack([x, y, ground_z + rng.normal(0, 0.02, 3000)], 1)
    box = np.stack([rng.uniform(10, 12, 400), rng.uniform(-1, 1, 400), rng.uniform(ground_z, ground_z + 1.5, 400)], 1)
    return np.vstack([ground, box])


def test_flat_ground_height():
    pts = scene(np.random.default_rng(0), -1.5)
    assert ground_height(pts) == pytest.approx(1.5, abs=0.05)


def test_ratio_flags_scale_error():
    rng = np.random.default_rng(1)
    good = [np.hstack([scene(rng, 0.0), np.zeros((3400, 2))]) for _ in range(3)]  # rig origin on the ground
    ok = scale_check(good, CAM, 1.5)
    assert ok["ok"] and ok["ratio"] == pytest.approx(1.0, abs=0.05)
    # Depth 0.7x too short: every point (and the ground) is pulled towards the camera.
    shrunk = [np.hstack([(c[:, :3] - CAM.translation) * 0.7 + CAM.translation, c[:, 3:]]) for c in good]
    bad = scale_check(shrunk, CAM, 1.5)
    assert not bad["ok"] and bad["ratio"] == pytest.approx(0.7, abs=0.05)


def test_no_camera_height_skips():
    assert scale_check([np.zeros((10, 5))], CAM, None) is None


def test_no_ground_returns_none():
    rng = np.random.default_rng(2)
    wall = np.stack([np.full(2000, 10.0), rng.uniform(-5, 5, 2000), rng.uniform(-3, -0.5, 2000)], 1)
    assert ground_height(wall) is None
