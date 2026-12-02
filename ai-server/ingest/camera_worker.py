"""Consume camera.depth and camera.convert on one GPU. Run with python -m ingest.camera_worker."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import tempfile
from threading import Event

import pika

from services.gpu_lock import device_lock, file_lock
from .camera_queue import CONVERT_QUEUE, DEPTH_QUEUE, connect, declare, job_dir, publish, update_status
from .convert_camera_only import finish_camera_scene, prepare_camera_scene
from .convert_folder import convert_folder, zip_folder
from .depth_session import DepthSession


log = logging.getLogger(__name__)


def run_depth(root, session):
    work = root / "work"
    ready = work / "depth.ready"
    if ready.is_file():
        return
    plan_file = work / "camera-plan.json"
    if plan_file.is_file():
        plan = json.loads(plan_file.read_text())
    else:
        plan = prepare_camera_scene(root / "input", work / "prepared", work)
        pending = work / "camera-plan.pending"
        pending.write_text(json.dumps(plan))
        pending.replace(plan_file)
    session.run(plan["depth_frames"], work / "depth")
    ready.touch()


def link_or_copy(source, destination):
    try:
        os.link(source, destination)
    except OSError:
        shutil.copyfile(source, destination)


def run_conversion(root):
    work = root / "work"
    converted = root / "converted"
    if not converted.is_dir():
        with tempfile.TemporaryDirectory(dir=work) as scratch:
            output = Path(scratch) / "converted"
            if (root / "input" / "lidar").is_dir():
                convert_folder(root / "input", output)
            else:
                plan = json.loads((work / "camera-plan.json").read_text())
                depths = {f["id"]: work / "depth" / (f["id"] + ".npz") for f in plan["depth_frames"]}
                shutil.copytree(work / "prepared", output, copy_function=link_or_copy)
                finish_camera_scene(plan, output, work, depths)
            output.rename(converted)
    pending = work / "result.pending.zip"
    zip_folder(converted, pending)
    pending.replace(root / "result.zip")


def process_job(job_id, queue, session=None):
    """Commit a result or checkpoint under the job lock before deciding the next delivery."""
    root = job_dir(job_id)
    with file_lock(root / "work" / "worker.lock"):
        if (root / "result.zip").is_file():
            update_status(job_id, "completed", "converted")
            return
        if json.loads((root / "status.json").read_text())["state"] == "failed":
            return
        if queue == CONVERT_QUEUE and not (root / "input" / "lidar").is_dir() and not (root / "work" / "depth.ready").is_file():
            return DEPTH_QUEUE
        stage = "depth" if queue == DEPTH_QUEUE else "convert"
        update_status(job_id, "running", stage)
        try:
            if queue == DEPTH_QUEUE:
                run_depth(root, session)
            else:
                run_conversion(root)
        except Exception as exc:
            log.exception("Camera job %s failed during %s", job_id, stage)
            update_status(job_id, "failed", stage, str(exc))
            return
        if queue == DEPTH_QUEUE:
            update_status(job_id, "queued", "convert")
            return CONVERT_QUEUE
        update_status(job_id, "completed", "converted")


def wait_while_connected(connection, future):
    # The pika connection belongs to this thread. GPU and file locks can take minutes.
    def wake_connection(_):
        try:
            connection.add_callback_threadsafe(lambda: None)
        except pika.exceptions.ConnectionWrongStateError:
            pass

    future.add_done_callback(wake_connection)
    while not future.done():
        connection.process_data_events(time_limit=0.5)
    return future.result()


class CameraInbox:
    """Each subscription holds at most one unacknowledged delivery."""

    def __init__(self, channel):
        self.ready = {CONVERT_QUEUE: deque(), DEPTH_QUEUE: deque()}
        channel.basic_qos(prefetch_count=1)
        for queue in self.ready:
            channel.basic_consume(queue, self.delivered, auto_ack=False)

    def delivered(self, channel, method, properties, body):
        queue = method.routing_key
        try:
            job_id = body.decode("ascii")
            if not (job_dir(job_id) / "status.json").is_file():
                raise ValueError("unknown camera job")
        except (ValueError, UnicodeError):
            log.warning("Discarding invalid or unknown camera job from %s", queue)
            channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
            return
        self.ready[queue].append((job_id, method.delivery_tag))

    def take(self, queue):
        return self.ready[queue].popleft() if self.ready[queue] else None


def finish_delivery(connection, channel, pool, queue, delivery, handler, session=None):
    job_id, tag = delivery
    next_queue = wait_while_connected(connection, pool.submit(handler, job_id, queue, session))
    if next_queue:
        # Mandatory confirmed delivery. If this fails, leave the old message unacknowledged.
        publish(channel, next_queue, job_id)
    channel.basic_ack(delivery_tag=tag)


@contextmanager
def depth_batch():
    with device_lock(), DepthSession() as session:
        yield session


def consume_depth_batch(connection, channel, pool, first, limit, stopping, inbox):
    batch = depth_batch()
    acquire = pool.submit(batch.__enter__)
    try:
        session = wait_while_connected(connection, acquire)
        delivery = first
        for index in range(limit):
            if index:
                if stopping.is_set():
                    break
                connection.process_data_events(time_limit=0)
                delivery = inbox.take(DEPTH_QUEUE)
                if delivery is None:
                    break
            finish_delivery(connection, channel, pool, DEPTH_QUEUE, delivery, process_job, session)
    finally:
        # A lost AMQP connection must not strand a live CUDA process or release the lock too early.
        if acquire.result() is not None:
            release = pool.submit(batch.__exit__, None, None, None)
            if connection.is_open:
                wait_while_connected(connection, release)
            release.result()


def convert_with_device_lock(job_id, queue, session):
    with device_lock():
        return process_job(job_id, queue, session)


def consume(connection, depth_batch_size, stopping):
    channel = connection.channel()
    declare(channel)
    inbox = CameraInbox(channel)
    prefer = CONVERT_QUEUE
    with ThreadPoolExecutor(max_workers=1) as pool:
        while connection.is_open and not stopping.is_set():
            # A delivery wakes this call immediately. The timeout only bounds shutdown latency.
            connection.process_data_events(time_limit=0 if any(inbox.ready.values()) else 0.5)
            other = DEPTH_QUEUE if prefer == CONVERT_QUEUE else CONVERT_QUEUE
            for queue in (prefer, other):
                delivery = inbox.take(queue)
                if delivery is None:
                    continue
                if queue == CONVERT_QUEUE:
                    finish_delivery(connection, channel, pool, queue, delivery, convert_with_device_lock)
                    prefer = DEPTH_QUEUE
                else:
                    consume_depth_batch(connection, channel, pool, delivery, depth_batch_size, stopping, inbox)
                    prefer = CONVERT_QUEUE
                break


def main():
    logging.basicConfig(level=logging.INFO)
    limit = int(os.environ.get("CAMERA_DEPTH_BATCH_SIZE", "2"))
    if limit < 1:
        raise ValueError("CAMERA_DEPTH_BATCH_SIZE must be positive")
    # Finish the current stage and release the model under the GPU lock on service shutdown.
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    while not stopping.is_set():
        connection = None
        try:
            connection = connect()
            consume(connection, limit, stopping)
        except (pika.exceptions.AMQPError, OSError):
            if not stopping.is_set():
                log.exception("Camera worker lost its connection. Retrying in 3 seconds")
                stopping.wait(3)
        finally:
            if connection and connection.is_open:
                connection.close()


if __name__ == "__main__":
    main()
