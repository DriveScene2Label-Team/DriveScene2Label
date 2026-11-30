"""User sensor folder + rig.json reading (ingest/folder.py)."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.folder import load_rig, read_folder  # noqa: E402
from ingest.model import IngestError  # noqa: E402

K = [[1000.0, 0.0, 800.0], [0.0, 1000.0, 450.0], [0.0, 0.0, 1.0]]


def rig(cameras=("CAM_FRONT",), lidar=True, **camera_overrides):
    cams = {c: dict({"K": K, "dist": None, "width": 1600, "height": 900,
                     "translation": [1.7, 0.0, -0.3], "rotation": [0.5, -0.5, 0.5, -0.5]}, **camera_overrides)
            for c in cameras}
    return {"cameras": cams, "lidar": {"channel": "LIDAR_TOP"} if lidar else None, "camera_height_m": 1.5}


def make(root, rig_doc, images=None, lidar=None, poses=None):
    (root / "rig.json").write_text(json.dumps(rig_doc))
    for channel, stamps in (images or {}).items():
        (root / "images" / channel).mkdir(parents=True, exist_ok=True)
        for t in stamps:
            (root / "images" / channel / f"{t}.jpg").write_bytes(b"jpg")
    if lidar is not None:
        (root / "lidar").mkdir(exist_ok=True)
        for t in lidar:
            (root / "lidar" / f"{t}.bin").write_bytes(b"")
    if poses is not None:
        (root / "poses.json").write_text(json.dumps(poses))
    return root


def test_reads_sorted_images_and_lidar(tmp_path):
    data = read_folder(make(tmp_path, rig(), {"CAM_FRONT": [2000, 1000]}, [1000]))
    assert [t for t, _ in data.images["CAM_FRONT"]] == [1000, 2000]
    assert [t for t, _ in data.lidar] == [1000]
    assert data.images["CAM_FRONT"][0][1].name == "1000.jpg"
    assert data.rig.cameras["CAM_FRONT"].K.shape == (3, 3)
    assert data.rig.lidar_channel == "LIDAR_TOP"


def test_unknown_camera_folder_is_rejected(tmp_path):
    with pytest.raises(IngestError) as e:
        read_folder(make(tmp_path, rig(), {"CAM_FRONT": [1], "CAM_X": [1]}, [1]))
    assert e.value.code == "INGEST_UNKNOWN_CAMERA"


def test_rig_requires_3x3_K_and_size(tmp_path):
    (tmp_path / "rig.json").write_text(json.dumps(rig(K=[[1, 0, 0], [0, 1, 0]])))
    with pytest.raises(IngestError) as e:
        load_rig(tmp_path / "rig.json")
    assert e.value.code == "INGEST_RIG_INVALID"
    (tmp_path / "rig.json").write_text(json.dumps(rig(width=0)))
    with pytest.raises(IngestError) as e:
        load_rig(tmp_path / "rig.json")
    assert e.value.code == "INGEST_RIG_INVALID"


def test_poses_optional(tmp_path):
    a = tmp_path / "a"; a.mkdir()
    assert read_folder(make(a, rig(), {"CAM_FRONT": [1]}, [1])).poses is None
    b = tmp_path / "b"; b.mkdir()
    data = read_folder(make(b, rig(), {"CAM_FRONT": [1]}, [1],
                            poses=[{"timestamp_us": 5, "translation": [1, 2, 3], "rotation": [1, 0, 0, 0]}]))
    (t, m), = data.poses
    assert t == 5 and m.shape == (4, 4)
    assert np.allclose(m[:3, 3], [1, 2, 3]) and np.allclose(m[:3, :3], np.eye(3))


def test_non_integer_filename_rejected(tmp_path):
    make(tmp_path, rig(), {"CAM_FRONT": [1]}, [1])
    (tmp_path / "images" / "CAM_FRONT" / "a.jpg").write_bytes(b"")
    with pytest.raises(IngestError) as e:
        read_folder(tmp_path)
    assert e.value.code == "INGEST_BAD_TIMESTAMP"


def test_camera_only_folder_has_no_lidar(tmp_path):
    data = read_folder(make(tmp_path, rig(lidar=False), {"CAM_FRONT": [1]}))
    assert data.lidar == [] and data.rig.lidar_channel is None


def test_lidar_required_when_rig_declares_it(tmp_path):
    with pytest.raises(IngestError) as e:
        read_folder(make(tmp_path, rig(), {"CAM_FRONT": [1]}))
    assert e.value.code == "INGEST_LIDAR_MISSING"


def test_duplicate_timestamp_rejected(tmp_path):
    make(tmp_path, rig(), {"CAM_FRONT": [1]}, [1000])
    (tmp_path / "lidar" / "1000.pcd").write_bytes(b"")
    with pytest.raises(IngestError) as e:
        read_folder(tmp_path)
    assert e.value.code == "INGEST_BAD_TIMESTAMP"


def test_lidar_height_read_from_rig(tmp_path):
    doc = dict(rig(), lidar_height_m=1.84)
    assert read_folder(make(tmp_path, doc, {"CAM_FRONT": [1]}, [1])).rig.lidar_height_m == 1.84
