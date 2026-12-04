from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import json
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.catalog_frame import CatalogFrameRequest, asset, label_frame
from services.vespa_service import VespaError
from services.catalog_frame_metrics import box_metrics


def test_box_matches_are_one_to_one_and_exclude_other_categories():
    truth = [("car",[0,0,10,10]),("pedestrian",[20,0,30,10]),("van",[40,0,50,10])]
    labels = [{"name":"car","box":[0,0,10,10]}] * 2
    metrics = box_metrics(truth, labels, {"car","pedestrian"})
    assert (metrics["gt"],metrics["tp"],metrics["fp"],metrics["fn"]) == (2,1,1,1)
    assert metrics["precision"] == metrics["recall"] == metrics["missRate"] == 0.5
    assert metrics["meanMatchedIoU"] == 1


def test_frame_accepts_only_an_asset_below_its_upload(tmp_path):
    (tmp_path / "frame.png").touch()
    assert asset(tmp_path, "frame.png", ".png") == str(tmp_path / "frame.png")
    for invalid in ("../other.png", str(tmp_path / "frame.png"), "frame.npz"):
        with pytest.raises(VespaError):
            asset(tmp_path, invalid, ".png")


@pytest.mark.parametrize("filename", ["frame.jpg", "frame.jpeg", "frame.JPEG"])
def test_jpeg_reaches_single_photo_inference(tmp_path, monkeypatch, filename):
    photo = tmp_path / filename
    photo.touch()
    body = CatalogFrameRequest(dataset_key=uuid4(), frame_id=17, image_path=filename, cuboids=True)
    service = SimpleNamespace(executor="local", uploaded_datasets=SimpleNamespace(ensure=lambda key: tmp_path))

    def scene(service, root, image, request):
        assert root == tmp_path and image == photo and request.lidar_path is None
        return {"frameId": request.frame_id, "labels": [], "useLidar": False}

    monkeypatch.setattr("services.catalog_frame.native_scene", scene)
    assert label_frame(service, body)["frameId"] == 17
    with pytest.raises(VespaError):
        asset(tmp_path, filename, ".png")


@pytest.mark.parametrize("use_lidar", [False, True])
def test_frame_runs_only_registered_sensors_and_preserves_empty_results(tmp_path, monkeypatch, use_lidar):
    (tmp_path / "image.png").touch()
    (tmp_path / "scan.npz").touch()
    body = CatalogFrameRequest(dataset_key=uuid4(), frame_id=17, image_path="image.png",
                               lidar_path="scan.npz" if use_lidar else None)
    service = SimpleNamespace(executor="local", uploaded_datasets=SimpleNamespace(ensure=lambda key: tmp_path),
                              python=Path("python"), repo=tmp_path)
    if use_lidar:
        def scene(service, root, image, request):
            assert root == tmp_path and image.name == "image.png" and request.lidar_path == "scan.npz"
            return {"frameId":17,"labels":[],"useLidar":True}
        monkeypatch.setattr("services.catalog_frame.native_scene",scene)
    def run(args, **kwargs):
        assert ("--lidar" in args) == use_lidar
        Path(args[args.index("--output") + 1]).write_text(json.dumps({"labels": [],"useLidar": use_lidar}))
    monkeypatch.setattr("services.catalog_frame.subprocess.run", run)
    result = label_frame(service, body)
    assert result["frameId"] == 17 and result["labels"] == [] and result["useLidar"] == use_lidar


def test_camera_corners_follow_the_documented_order_in_the_camera_view_frame():
    import math
    import numpy as np
    from services.catalog_scene import camera_corners

    # Camera 1 m above the world origin, looking along world +x; box yawed 90 degrees (length along world y).
    world_from_scan = np.eye(4)
    world_from_scan[2, 3] = 1.0
    yaw = [math.cos(math.pi / 4), 0, 0, math.sin(math.pi / 4)]
    box = {"translation": [10.0, 2.0, 0.75], "size": [2.0, 4.0, 1.5], "rotation": yaw}
    corners = camera_corners(box, np.linalg.inv(world_from_scan))

    assert corners.shape == (8, 3)
    assert np.allclose(corners.mean(axis=0), [10.0, 2.0, -0.25])
    bottom, top = corners[[0, 2, 6, 4]], corners[[1, 3, 7, 5]]
    assert np.allclose(bottom[:, 2], -1.0) and np.allclose(top[:, 2], 0.5)
    assert np.allclose(top[:, :2], bottom[:, :2])
    # Yawed 90 degrees: the 4 m length runs along camera y, the 2 m width along camera x.
    assert np.isclose(np.ptp(corners[:, 0]), 2.0) and np.isclose(np.ptp(corners[:, 1]), 4.0)
