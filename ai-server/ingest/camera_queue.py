"""Durable RabbitMQ messages carry a job ID. The data and status live on the shared job volume."""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pika

DEPTH_QUEUE = "camera.depth"
CONVERT_QUEUE = "camera.convert"


def job_dir(job_id):
    if str(UUID(job_id)) != job_id:
        raise ValueError("Expected a canonical job UUID")
    return Path(os.environ["CAMERA_INGEST_ROOT"]).resolve() / "jobs" / job_id


def connect():
    params = pika.URLParameters(os.environ["CAMERA_AMQP_URL"])
    params.heartbeat = 60
    params.blocked_connection_timeout = 30
    params.socket_timeout = 5
    return pika.BlockingConnection(params)


def declare(channel):
    for queue in (DEPTH_QUEUE, CONVERT_QUEUE):
        channel.queue_declare(queue=queue, durable=True)
    channel.confirm_delivery()


def publish(channel, queue, job_id):
    job_dir(job_id)
    channel.basic_publish(exchange="", routing_key=queue, mandatory=True, body=job_id.encode("ascii"),
                          properties=pika.BasicProperties(delivery_mode=2, message_id=job_id,
                                                          content_type="text/plain"))


def status_document(state, stage, error=None):
    data = {"state": state, "stage": stage, "updated_at": datetime.now(timezone.utc).isoformat()}
    if error:
        data["error"] = str(error)
    return data


def update_status(job_id, state, stage, error=None):
    path = job_dir(job_id) / "status.json"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(status_document(state, stage, error), f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)
