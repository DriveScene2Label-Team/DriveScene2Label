"""Private upload endpoint for the camera conversion worker. Run one or more instances on the job volume."""
import asyncio
import errno
import hashlib
import json
import logging
import os
import secrets
import tempfile
import zipfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .camera_queue import CONVERT_QUEUE, DEPTH_QUEUE, connect, declare, job_dir, publish, status_document, update_status
from .folder import read_folder
from .model import IngestError
from services.uploaded_dataset import MAX_ARCHIVE_BYTES, extract_archive
from services.gpu_lock import file_lock

logger = logging.getLogger("uvicorn.error.camera")


def jobs_root():
    return Path(os.environ["CAMERA_INGEST_ROOT"]).resolve() / "jobs"


def authorize(authorization: str = Header(default="")):
    token = os.environ["CAMERA_INGEST_TOKEN"]
    if not token or not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "Invalid camera ingest credentials")


def path_for(job_id):
    try:
        return job_dir(job_id)
    except ValueError as error:
        raise HTTPException(400, "Expected a canonical job UUID") from error


def dispatch_pending():
    markers = list(jobs_root().glob("????????-????-????-????-????????????/pending-publish"))
    if not markers:
        return
    connection = connect()
    try:
        channel = connection.channel()
        declare(channel)
        for marker in markers:
            if marker.exists():
                queue = CONVERT_QUEUE if (marker.parent / 'input' / 'lidar').is_dir() else DEPTH_QUEUE
                publish(channel, queue, marker.parent.name)
                marker.unlink(missing_ok=True)
    finally:
        connection.close()


async def dispatch_loop():
    while True:
        try:
            await run_in_threadpool(dispatch_pending)
        except Exception as exc:
            logger.warning("Camera queue unavailable, queued submissions will retry (%s)", type(exc).__name__)
        await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(app):
    if not os.environ.get("CAMERA_INGEST_TOKEN") or not os.environ.get("CAMERA_AMQP_URL"):
        raise RuntimeError("Set CAMERA_INGEST_TOKEN and CAMERA_AMQP_URL before starting the gateway")
    jobs_root().mkdir(parents=True, exist_ok=True)
    task = asyncio.create_task(dispatch_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(lifespan=lifespan, dependencies=[Depends(authorize)], docs_url=None, redoc_url=None)


@app.get("/health")
def health():
    connection = connect()
    try:
        declare(connection.channel())
    finally:
        connection.close()
    return {"status": "ready"}


def current(path):
    try:
        return json.loads((path / "status.json").read_text())
    except FileNotFoundError as error:
        raise HTTPException(404, "Camera job not found") from error


def existing(path, digest):
    if (path / "sha256").read_text() != digest:
        raise HTTPException(409, "A different archive already uses this job ID")
    result = current(path)
    if result["state"] == "failed":
        # The Spring upload-session retry sends the same bytes under the same ID.
        with file_lock(path / "work" / "worker.lock"):
            if current(path)["state"] == "failed":
                (path / "pending-publish").touch()
                update_status(path.name, "queued", "convert" if (path / "input" / "lidar").is_dir() else "depth")
            result = current(path)
    return result


def prepare(staging, destination, digest):
    if destination.exists():
        return existing(destination, digest)
    input_dir = staging / "input"
    input_dir.mkdir()
    raw = staging / "raw.zip"
    try:
        if not zipfile.is_zipfile(raw):
            raise ValueError("Expected a ZIP archive")
        extract_archive(raw, input_dir, int(os.environ.get("UPLOAD_MAX_EXPANDED_BYTES", 8 * 1024**3)))
        data = read_folder(input_dir)
        if (input_dir / "lidar").exists() and not data.rig.lidar_channel:
            raise ValueError("lidar/ requires LiDAR calibration in rig.json")
    except (ValueError, TypeError, AttributeError, KeyError, IngestError, zipfile.BadZipFile, FileExistsError) as error:
        raise HTTPException(422, str(error)) from error
    initial = status_document("queued", "convert" if data.lidar else "depth")
    (staging / "status.json").write_text(json.dumps(initial))
    (staging / "sha256").write_text(digest)
    (staging / "pending-publish").touch()
    try:
        staging.rename(destination)
    except OSError as error:
        if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not destination.is_dir():
            raise
        return existing(destination, digest)
    return initial


@app.put("/jobs/{job_id}", status_code=202)
async def submit(job_id: str, request: Request):
    destination = path_for(job_id)
    total = 0
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=jobs_root()) as temp:
        staging = Path(temp) / "job"
        staging.mkdir()
        with (staging / "raw.zip").open("wb") as f:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise HTTPException(413, "Camera archive exceeds 5 GB")
                digest.update(chunk)
                f.write(chunk)
        return await run_in_threadpool(prepare, staging, destination, digest.hexdigest())


@app.get("/jobs/{job_id}")
def status(job_id: str):
    return current(path_for(job_id))


@app.get("/jobs/{job_id}/archive")
def archive(job_id: str):
    path = path_for(job_id)
    if current(path)["state"] != "completed":
        raise HTTPException(409, "Camera conversion is not complete")
    return FileResponse(path / "result.zip", media_type="application/zip", filename="camera-only.zip")
