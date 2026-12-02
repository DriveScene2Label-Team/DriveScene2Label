import json
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest import camera_worker as worker
from ingest.camera_queue import CONVERT_QUEUE, DEPTH_QUEUE, job_dir, update_status


def test_duplicate_delivery_reuses_depth_and_returns_one_valid_archive(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMERA_INGEST_ROOT", str(tmp_path))
    job_id = str(uuid4())
    root = job_dir(job_id)
    images = root / "input" / "images" / "CAM_FRONT"
    images.mkdir(parents=True)
    calib = dict(K=[[50, 0, 32], [0, 50, 24], [0, 0, 1]], width=64, height=48,
                 rotation=[1, 0, 0, 0], translation=[0, 0, 0])
    (root / "input" / "rig.json").write_text(json.dumps({"camera_height_m": 1.5, "cameras": {"CAM_FRONT": calib}}))
    for index in range(25):
        assert cv2.imwrite(str(images / f"{index * 100_000}.jpg"), np.zeros((48, 64, 3), np.uint8))
    update_status(job_id, "queued", "depth")

    def infer(frames, out):
        out.mkdir()
        for frame in frames:
            np.savez(out / (frame["id"] + ".npz"), depth=np.full((48, 64), 8, np.float16))

    def trajectory(frames, *_):
        return [(frame["timestamp_us"], np.eye(4)) for frame in frames]

    finish = worker.finish_camera_scene
    monkeypatch.setattr(worker, "finish_camera_scene", lambda *args: finish(*args, droid=trajectory))
    session = Mock()
    session.run.side_effect = infer
    assert worker.process_job(job_id, CONVERT_QUEUE) == DEPTH_QUEUE
    assert worker.process_job(job_id, DEPTH_QUEUE, session) == CONVERT_QUEUE
    assert worker.process_job(job_id, DEPTH_QUEUE, session) == CONVERT_QUEUE
    session.run.assert_called_once()
    assert worker.process_job(job_id, CONVERT_QUEUE) is None
    with zipfile.ZipFile(root / "result.zip") as archive:
        assert json.loads(archive.read("ingest.json"))["input_kind"] == "camera_only"
        assert len([p for p in archive.namelist() if p.startswith("samples/LIDAR_TOP/")]) == 5
    assert json.loads((root / "status.json").read_text())["state"] == "completed"
    monkeypatch.setattr(worker, "run_conversion", lambda *_: pytest.fail("completed job was repeated"))
    assert worker.process_job(job_id, CONVERT_QUEUE) is None


def test_publish_error_leaves_previous_stage_unacknowledged(monkeypatch):
    channel, connection = Mock(), Mock()
    def unavailable(*_):
        raise ConnectionError("broker unavailable")
    monkeypatch.setattr(worker, "publish", unavailable)
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(ConnectionError, match="broker unavailable"):
        worker.finish_delivery(connection, channel, pool, DEPTH_QUEUE, (str(uuid4()), 9), lambda *_: CONVERT_QUEUE)
    channel.basic_ack.assert_not_called()


def test_two_deliveries_share_session_and_release_before_conversion(monkeypatch):
    channel, connection, session = Mock(), Mock(), object()
    events = []

    @contextmanager
    def batch():
        events.append("start")
        try:
            yield session
        finally:
            events.append("release")

    def process(job, queue, current):
        assert current is session and queue == DEPTH_QUEUE
        events.append(job)
        return CONVERT_QUEUE

    monkeypatch.setattr(worker, "depth_batch", batch)
    monkeypatch.setattr(worker, "process_job", process)
    inbox = Mock()
    inbox.take.return_value = ("second", 2)
    monkeypatch.setattr(worker, "publish", lambda _, queue, job: events.append((queue, job)))
    channel.basic_ack.side_effect = lambda delivery_tag: events.append(("ack", delivery_tag))
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker.consume_depth_batch(connection, channel, pool, ("first", 1), 2, Event(), inbox)
    assert events == ["start", "first", (CONVERT_QUEUE, "first"), ("ack", 1),
                      "second", (CONVERT_QUEUE, "second"), ("ack", 2), "release"]
