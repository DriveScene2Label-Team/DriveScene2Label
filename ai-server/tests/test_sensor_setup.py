"""Camera/LiDAR detection that decides VESPA's neighbouring-camera pairs (services/sensor_setup.py)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from sensor_setup import SensorSetupError, analyze, apply_to_config, from_tables, neighbour_pairs  # noqa: E402

PROJECT = Path(__file__).resolve().parents[2]
MINI = Path(os.environ.get("NUSCENES_MINI_ROOT", PROJECT / "v1.0-mini"))
NUSCENES_PAIRS = {("CAM_FRONT_LEFT", "CAM_FRONT"), ("CAM_FRONT", "CAM_FRONT_RIGHT"), ("CAM_FRONT_RIGHT", "CAM_BACK_RIGHT"),
                  ("CAM_BACK_RIGHT", "CAM_BACK"), ("CAM_BACK", "CAM_BACK_LEFT"), ("CAM_BACK_LEFT", "CAM_FRONT_LEFT")}


def deg(v):
    import math
    return math.radians(v)


def test_pairs_follow_overlap_and_left_right_order():
    views = {"F": (deg(0), deg(65)), "FL": (deg(55), deg(65)), "B": (deg(180), deg(65))}
    assert neighbour_pairs(views) == [["FL", "F"]]          # FL is left of F; B overlaps neither
    assert neighbour_pairs({"F": views["F"]}) == []
    # Across the +-180 deg seam: B (180) and BL (110) with a 90 deg back camera.
    assert neighbour_pairs({"B": (deg(180), deg(90)), "BL": (deg(110), deg(65))}) == [["B", "BL"]]
    assert neighbour_pairs({"B": (deg(-179), deg(90)), "BR": (deg(-110), deg(65))}) == [["BR", "B"]]


def frame(cameras, lidar=("LIDAR_TOP",)):
    f = {c: {"modality": "camera", "rotation": [0.5, -0.5, 0.5, -0.5], "intrinsic": [[1266, 0, 800], [0, 1266, 450], [0, 0, 1]],
             "width": 1600} for c in cameras}
    f.update({l: {"modality": "lidar", "rotation": [1, 0, 0, 0], "intrinsic": [], "width": 0} for l in lidar})
    return f


@pytest.mark.parametrize("frames,code", [
    ([], "SENSOR_SCENE_EMPTY"),
    ([frame([])], "SENSOR_CAMERA_REQUIRED"),
    ([frame(["CAM_FRONT"], lidar=())], "SENSOR_LIDAR_REQUIRED"),
    ([frame(["CAM_FRONT"]), frame(["CAM_FRONT"], lidar=())], "SENSOR_LIDAR_REQUIRED"),
    ([frame(["CAM_FRONT"], lidar=("LIDAR_TOP", "LIDAR_LEFT"))], "SENSOR_LIDAR_UNSUPPORTED"),
    ([frame(["CAM_FRONT", "CAM_BACK"]), frame(["CAM_FRONT"])], "SENSOR_CAMERA_SET_CHANGES"),
])
def test_refused_setups(frames, code):
    with pytest.raises(SensorSetupError) as caught:
        analyze(frames)
    assert caught.value.code == code


def test_bad_calibration_is_refused():
    f = frame(["CAM_FRONT"])
    f["CAM_FRONT"]["intrinsic"] = []
    with pytest.raises(SensorSetupError) as caught:
        analyze([f])
    assert caught.value.code == "SENSOR_CALIBRATION_INVALID"


def test_apply_replaces_only_the_pairs():
    config = {"multicam_object_merge": {"camera_pairs_left_right": [["A", "B"]], "lidar_common_threshold": 0.01}}
    before = apply_to_config(config, {"camera_pairs_left_right": [("X", "Y")]})
    assert before == [["A", "B"]]
    assert config == {"multicam_object_merge": {"camera_pairs_left_right": [["X", "Y"]], "lidar_common_threshold": 0.01}}


@pytest.mark.skipif(not (MINI / "v1.0-mini/sample_data.json").is_file(), reason="nuScenes v1.0-mini metadata not present")
def test_real_nuscenes_mini_gives_the_p_final_pairs():
    import json
    scenes = [s["name"] for s in json.loads((MINI / "v1.0-mini/scene.json").read_text())]
    for scene in scenes:
        setup = analyze(from_tables(MINI, "v1.0-mini", scene))
        assert setup["cameras"] == ["CAM_FRONT_LEFT", "CAM_FRONT", "CAM_FRONT_RIGHT", "CAM_BACK_RIGHT", "CAM_BACK", "CAM_BACK_LEFT"]
        assert {tuple(p) for p in setup["camera_pairs_left_right"]} == NUSCENES_PAIRS, scene
        assert setup["keyframes"] > 0


def test_camera_only_manifest_sets_acc_m_and_marks_no_lidar(tmp_path):
    from sensor_setup import apply_ingest_manifest, read_ingest_manifest
    (tmp_path / "ingest.json").write_text('{"input_kind": "camera_only", "scene": "s1", '
                                          '"depth_source": "unidepth-v2-vitl14", "pose_source": "droid-slam-rgbd"}')
    manifest = read_ingest_manifest(tmp_path, "s1")
    config = {"remove_ground": {"acc_M": 5, "other": 1}}
    info = apply_ingest_manifest(config, manifest)
    assert config == {"remove_ground": {"acc_M": 2, "other": 1}}
    assert info == {"input_kind": "camera_only", "depth_source": "unidepth-v2-vitl14",
                    "pose_source": "droid-slam-rgbd", "acc_M": 2, "use_lidar": False}


def test_no_or_other_manifest_keeps_defaults(tmp_path):
    from sensor_setup import apply_ingest_manifest, read_ingest_manifest
    assert read_ingest_manifest(tmp_path, "s1") is None
    config = {"remove_ground": {"acc_M": 5}}
    assert apply_ingest_manifest(config, None) == {"use_lidar": True}
    (tmp_path / "ingest.json").write_text('{"input_kind": "camera_only", "scene": "other-scene"}')
    assert read_ingest_manifest(tmp_path, "s1") is None    # manifest of another scene is ignored
    (tmp_path / "ingest.json").write_text('{"input_kind": "lidar_camera", "scene": "s1"}')
    assert apply_ingest_manifest(config, read_ingest_manifest(tmp_path, "s1")) == {"input_kind": "lidar_camera",
                                                                                    "use_lidar": True}
    assert config == {"remove_ground": {"acc_M": 5}}
