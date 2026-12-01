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
