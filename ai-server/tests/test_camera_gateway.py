import io
import json
from pathlib import Path
import sys
import zipfile
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest import camera_gateway as gateway
from ingest.camera_queue import job_dir, update_status
from services.gpu_gate import GpuBusy, GpuGate
from services.gpu_lock import file_lock


def camera_zip(member="images/CAM_FRONT/100.jpg", content=b"frame"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("rig.json", json.dumps({"cameras": {"CAM_FRONT": {"K": [[2,0,1],[0,2,1],[0,0,1]],
            "width": 2, "height": 2, "translation": [0,0,0], "rotation": [1,0,0,0]}}, "lidar": None}))
        archive.writestr(member, content)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMERA_INGEST_ROOT", str(tmp_path))
    monkeypatch.setenv("CAMERA_AMQP_URL", "amqp://localhost")
    monkeypatch.setenv("CAMERA_INGEST_TOKEN", "local-test")
    monkeypatch.setattr(gateway, "dispatch_pending", lambda: None)
    with TestClient(gateway.app) as session:
        session.headers["Authorization"] = "Bearer local-test"
        yield session


def test_upload_retry_and_completed_archive(client):
    job_id = str(uuid4())
    path = "/jobs/" + job_id
    payload = camera_zip()
    assert client.get(path).status_code == 404
    assert client.put(path, content=payload).json()["state"] == "queued"
    assert (job_dir(job_id) / "pending-publish").exists()
    assert client.put(path, content=payload).status_code == 202
    assert client.put(path, content=camera_zip(content=b"different")).status_code == 409
    assert client.get(path + "/archive").status_code == 409
    (job_dir(job_id) / "result.zip").write_bytes(b"ready")
    update_status(job_id, "completed", "converted")
    assert client.get(path + "/archive").content == b"ready"
    assert client.put(path, content=payload).json()["state"] == "completed"


def test_unsafe_or_oversize_input_never_queued(client, monkeypatch):
    path = "/jobs/" + str(uuid4())
    assert client.put(path, content=camera_zip("../outside")).status_code == 422
    monkeypatch.setattr(gateway, "MAX_ARCHIVE_BYTES", 3)
    assert client.put(path, content=b"1234").status_code == 413
    assert client.get(path).status_code == 404
    assert client.get("/jobs/bad-id").status_code == 400
    assert client.get(path, headers={"Authorization": "Bearer other"}).status_code == 401


def test_lidar_zip_goes_straight_to_conversion_and_keeps_measured_points(client):
    import cv2
    import numpy as np
    from ingest.camera_queue import CONVERT_QUEUE
    from ingest.camera_worker import process_job

    job = str(uuid4())
    rig = {"cameras": {"CAM_FRONT": {"K": [[32,0,16],[0,32,12],[0,0,1]], "width": 32,
           "height": 24, "translation": [0,0,1.5], "rotation": [0.5,-0.5,0.5,-0.5]}},
           "lidar": {"channel": "LIDAR_TOP"}, "lidar_height_m": 1.5}
    stamps = [1_000_000 + i * 500_000 for i in range(8)]
    cloud = np.array([[3,0,0,0.4,1], [6,1,-1,0.8,2]], dtype="<f4")
    image = cv2.imencode(".jpg", np.zeros((24,32,3), np.uint8))[1].tobytes()
    source = io.BytesIO()
    with zipfile.ZipFile(source,"w") as archive:
        archive.writestr("rig.json", json.dumps(rig))
        archive.writestr("poses.json", json.dumps([{"timestamp_us": t, "rotation": [1,0,0,0],
                         "translation": [i,0,0]} for i,t in enumerate(stamps)]))
        for t in stamps:
            archive.writestr(f"images/CAM_FRONT/{t}.jpg", image)
            archive.writestr(f"lidar/{t}.bin", cloud.tobytes())
    queued = client.put("/jobs/" + job, content=source.getvalue())
    assert queued.status_code == 202
    assert queued.json()["stage"] == "convert"
    process_job(job, CONVERT_QUEUE)
    result = client.get("/jobs/" + job + "/archive")
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert json.loads(archive.read("ingest.json"))["input_kind"] == "lidar_camera"
        assert len([n for n in archive.namelist() if n.endswith(".bin")]) == 8


def test_configured_expanded_limit_applies_before_queueing(client, monkeypatch):
    payload = camera_zip()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        expanded = sum(member.file_size for member in archive.infolist())
    path = "/jobs/" + str(uuid4())
    monkeypatch.setenv("UPLOAD_MAX_EXPANDED_BYTES", str(expanded - 1))
    rejected = client.put(path, content=payload)
    assert rejected.status_code == 422
    assert "Expanded archive exceeds limit" in rejected.json()["detail"]
    assert client.get(path).status_code == 404
    assert list(gateway.jobs_root().iterdir()) == []
    monkeypatch.setenv("UPLOAD_MAX_EXPANDED_BYTES", str(expanded))
    assert client.put(path, content=payload).status_code == 202


def test_failed_same_upload_explicit_retry_requeues_job(client):
    job_id = str(uuid4())
    path = "/jobs/" + job_id
    payload = camera_zip()
    assert client.put(path, content=payload).status_code == 202
    marker = job_dir(job_id) / "pending-publish"
    marker.unlink()
    update_status(job_id, "failed", "depth", "temporary GPU failure")
    assert client.get(path).json()["state"] == "failed"
    assert client.put(path, content=payload).json()["state"] == "queued"
    assert marker.exists()


def test_gpu_busy_across_workers_releases_gate(tmp_path, monkeypatch):
    path = tmp_path / "device.lock"
    monkeypatch.setenv("GPU_DEVICE_LOCK", str(path))
    gate = GpuGate(timeout=.02)
    with file_lock(path):
        with pytest.raises(GpuBusy), gate.hold("vespa"):
            pytest.fail("An ingest worker has the GPU")
    with gate.hold("vespa"):
        pass
    assert (gate.completed, gate.rejected) == (1, 1)
