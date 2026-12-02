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
