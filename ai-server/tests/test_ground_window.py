from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from vespa_runner import bound_ground_window


@pytest.mark.parametrize("frames,requested,expected", [
    (1, 5, 0), (6, 5, 2), (8, 5, 3), (11, 5, 5), (39, 5, 5), (6, 2, 2),
])
def test_upstream_window_only_uses_available_scans(frames, requested, expected):
    scene = SimpleNamespace(frames=list(range(frames)))
    config = {"acc_M": requested}
    timer = Mock()
    remove = Mock(return_value=scene)
    assert bound_ground_window(remove, timer)(scene, config, "output") is scene
    remove.assert_called_once_with(scene, {"acc_M": expected}, "output")
    assert config["acc_M"] == requested
    assert timer.emit.call_count == int(requested != expected)


@pytest.mark.parametrize("photo,height,adjusted", [(True, 4.71, True), (True, 1.7, False), (False, 4.71, False)])
def test_single_photo_visible_ground(photo, height, adjusted):
    import numpy as np

    # A sloped road in front of the camera with a high outlier and a distant return.
    x, y = np.meshgrid(np.linspace(8, 10, 20), np.linspace(-3, 3, 10))
    road = np.column_stack([x.ravel(), y.ravel(), (0.3 * x - 4.5).ravel()])
    cloud = np.vstack([road, [9, 0, 5], [80, 0, -4.7]])
    transform = np.eye(4)
    transform[2, 3] = -height
    scene = SimpleNamespace(frames=[SimpleNamespace(lidar=cloud)], ego_to_lidar=transform)
    config = dict(acc_M=0, ground_filter_xyradius_threshold=40,
                  ground_filter_zmin_threshold=-1, ground_filter_zmax_threshold=1)
    remove = Mock()
    bound_ground_window(remove, Mock(), single_photo=photo)(scene, config, "out")
    used = remove.call_args.args[1]
    if adjusted:
        low, high = used["ground_filter_zmin_threshold"] - height, used["ground_filter_zmax_threshold"] - height
        assert low <= road[:, 2].min() and road[:, 2].max() <= high < 0
        assert high - low == pytest.approx(2)
    else:
        assert used is config
    assert config["ground_filter_zmin_threshold"] == -1
    assert transform[2, 3] == -height
