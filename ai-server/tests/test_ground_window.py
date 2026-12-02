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
