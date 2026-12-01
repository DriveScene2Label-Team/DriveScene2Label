"""nuScenes metadata writer (ingest/nuscenes_writer.py)."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

AI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI))
sys.path.insert(0, str(AI / "services"))
from ingest.model import CameraCalib, pose_matrix  # noqa: E402
from ingest.nuscenes_writer import CameraRecord, SceneRecords, SweepRecord, write_scene  # noqa: E402
from sensor_setup import analyze, from_tables  # noqa: E402

VERSION = "v1.0-trainval"
TABLES = ["log", "map", "scene", "sample", "sensor", "calibrated_sensor", "ego_pose", "sample_data", "category",
          "instance", "visibility", "attribute", "sample_annotation"]
EMPTY = ["category", "instance", "visibility", "attribute", "sample_annotation"]
K = np.array([[1000.0, 0, 800], [0, 1000.0, 450], [0, 0, 1]])
FRONT = [0.5, -0.5, 0.5, -0.5]   # camera z (forward) -> ego x
BACK = [0.5, -0.5, -0.5, 0.5]    # camera z -> ego -x


def records():
    cams = {"CAM_FRONT": CameraCalib("CAM_FRONT", K, None, 1600, 900, [1.7, 0, -0.3], FRONT),
            "CAM_BACK": CameraCalib("CAM_BACK", K, None, 1600, 900, [-1.0, 0, -0.3], BACK)}
    pose = lambda x: pose_matrix([x, 0, 0], [1, 0, 0, 0])
    sweeps = [SweepRecord(t, f"sweeps/LIDAR_TOP/{t}.bin", pose(t / 1e6), t in (0, 500_000))
              for t in (0, 100_000, 200_000, 300_000, 500_000)]
    kf_cams = [[CameraRecord(c, t + 10_000, f"samples/{c}/{t}.jpg", 1600, 900, K, pose(t / 1e6)) for c in cams]
               for t in (0, 500_000)]
    return SceneRecords("scene-0001", "test-site", cams, sweeps, kf_cams)


@pytest.fixture()
def out(tmp_path):
    write_scene(tmp_path, VERSION, records(), {"input_kind": "lidar_camera"})
    return tmp_path


def load(out, name):
    return json.loads((out / VERSION / f"{name}.json").read_text())


def test_writes_all_13_tables(out):
    for name in TABLES:
        assert isinstance(load(out, name), list)
    for name in EMPTY:
        assert load(out, name) == []
    assert json.loads((out / "ingest.json").read_text())["input_kind"] == "lidar_camera"


def test_lidar_chain_follows_all_sweeps(out):
    sensors = {s["token"]: s for s in load(out, "sensor")}
    calib = {c["token"]: sensors[c["sensor_token"]]["channel"] for c in load(out, "calibrated_sensor")}
    lidar = {sd["token"]: sd for sd in load(out, "sample_data") if calib[sd["calibrated_sensor_token"]] == "LIDAR_TOP"}
    start = next(sd for sd in lidar.values() if sd["prev"] == "")
    chain, sd = [], start
    while sd:
        chain.append(sd)
        sd = lidar.get(sd["next"])
    assert [s["timestamp"] for s in chain] == [0, 100_000, 200_000, 300_000, 500_000]
    assert [s["is_key_frame"] for s in chain] == [True, False, False, False, True]
    samples = load(out, "sample")
    assert chain[0]["sample_token"] == samples[0]["token"] and chain[4]["sample_token"] == samples[1]["token"]
    assert all(s["sample_token"] == samples[1]["token"] for s in chain[1:4])  # sweeps belong to the next keyframe


def test_lidar_calibration_is_identity(out):
    sensors = {s["token"]: s for s in load(out, "sensor")}
    (lid,) = [c for c in load(out, "calibrated_sensor") if sensors[c["sensor_token"]]["channel"] == "LIDAR_TOP"]
    assert lid["translation"] == [0, 0, 0] and lid["rotation"] == [1, 0, 0, 0] and lid["camera_intrinsic"] == []


def test_sample_chain_and_scene_counts(out):
    (scene,) = load(out, "scene")
    samples = load(out, "sample")
    assert scene["nbr_samples"] == 2 and scene["name"] == "scene-0001"
    assert scene["first_sample_token"] == samples[0]["token"] and scene["last_sample_token"] == samples[1]["token"]
    assert samples[0]["next"] == samples[1]["token"] and samples[1]["prev"] == samples[0]["token"]
    assert samples[0]["timestamp"] == 0 and samples[1]["timestamp"] == 500_000
    (log,) = load(out, "log")
    (m,) = load(out, "map")
    assert m["log_tokens"] == [log["token"]] and scene["log_token"] == log["token"]


def test_sensor_setup_accepts_output(out):
    setup = analyze(from_tables(out, VERSION, "scene-0001"))
    assert set(setup["cameras"]) == {"CAM_FRONT", "CAM_BACK"} and setup["camera_pairs_left_right"] == []


def test_camera_calibration_matches_rig(out):
    sensors = {s["token"]: s for s in load(out, "sensor")}
    (front,) = [c for c in load(out, "calibrated_sensor") if sensors[c["sensor_token"]]["channel"] == "CAM_FRONT"]
    assert front["camera_intrinsic"] == K.tolist()
    assert front["translation"] == [1.7, 0, -0.3] and front["rotation"] == FRONT


def test_tokens_are_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_scene(a, VERSION, records(), {})
    write_scene(b, VERSION, records(), {})
    for name in TABLES:
        assert (a / VERSION / f"{name}.json").read_text() == (b / VERSION / f"{name}.json").read_text()


def test_nuscenes_devkit_loads_output(out):
    nuscenes = pytest.importorskip("nuscenes.nuscenes")
    nusc = nuscenes.NuScenes(VERSION, dataroot=str(out), verbose=False)
    sample = nusc.get("sample", nusc.scene[0]["first_sample_token"])
    assert set(sample["data"]) == {"LIDAR_TOP", "CAM_FRONT", "CAM_BACK"}
    cam = nusc.get("sample_data", sample["data"]["CAM_FRONT"])
    assert cam["sensor_modality"] == "camera" and cam["width"] == 1600


def test_scene_name_must_match_the_auto_label_api(tmp_path):
    from ingest.model import IngestError
    r = records()
    r.scene_name = "my drive"
    with pytest.raises(IngestError) as e:
        write_scene(tmp_path, VERSION, r, {})
    assert e.value.code == "INGEST_SCENE_NAME"


def test_lidar_height_puts_ego_origin_on_the_ground(tmp_path):
    """VESPA's ground filter looks around z = -(LIDAR_TOP calibration z) in the LiDAR frame (remove_ground.py)."""
    r = records()
    r.lidar_height_m = 1.8
    write_scene(tmp_path, VERSION, r, {})
    sensors = {s["token"]: s["channel"] for s in load(tmp_path, "sensor")}
    calib = {sensors[c["sensor_token"]]: c for c in load(tmp_path, "calibrated_sensor")}
    assert calib["LIDAR_TOP"]["translation"] == [0, 0, 1.8] and calib["LIDAR_TOP"]["rotation"] == [1, 0, 0, 0]
    ego_to_lidar = np.linalg.inv(pose_matrix(calib["LIDAR_TOP"]["translation"], calib["LIDAR_TOP"]["rotation"]))
    assert -np.linalg.inv(ego_to_lidar)[2, 3] == pytest.approx(-1.8)      # VESPA chassis_ground_z
    assert calib["CAM_FRONT"]["translation"] == pytest.approx([1.7, 0, 1.5])  # -0.3 m below the LiDAR
    ego = {e["token"]: e for e in load(tmp_path, "ego_pose")}
    for sd in load(tmp_path, "sample_data"):
        if sd["fileformat"] != "pcd":
            continue
        e = ego[sd["ego_pose_token"]]
        world_from_lidar = pose_matrix(e["translation"], e["rotation"]) @ np.linalg.inv(ego_to_lidar)
        assert np.allclose(world_from_lidar[:3, 3], [sd["timestamp"] / 1e6, 0, 0])   # unchanged LiDAR pose
        assert e["translation"][2] == pytest.approx(-1.8)


def test_map_record_points_at_a_real_file(out):
    (m,) = load(out, "map")
    assert m["filename"] and (out / m["filename"]).is_file()   # Spring DatasetFiles.resolve rejects blank/missing
    import cv2
    img = cv2.imdecode(np.frombuffer((out / m["filename"]).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    assert img is not None and img.shape[:2] == (1, 1)


def test_version_must_be_one_spring_and_vespa_accept(tmp_path):
    from ingest.model import IngestError
    with pytest.raises(IngestError) as e:
        write_scene(tmp_path, "v1.0-user", records(), {})
    assert e.value.code == "INGEST_VERSION"
