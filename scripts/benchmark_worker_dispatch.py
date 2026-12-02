"""Measure camera wake-up on a real broker, or compare scene-frame binding SQL on PostgreSQL."""
import argparse
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event
from uuid import uuid4


def report(metric, values, **context):
    values = [round(ms, 3) for ms in values]
    print(json.dumps(dict(metric=metric, unit="ms", n=len(values), p50=statistics.median(values),
                          p95=sorted(values)[math.ceil(len(values) * .95) - 1],
                          samples=values, **context)), flush=True)


def rabbit(args):
    import pika
    sys.path.insert(0, str(Path(args.source).resolve() / "ai-server"))
    from ingest import camera_worker as worker

    prefix = "benchmark." + uuid4().hex
    worker.DEPTH_QUEUE = prefix + ".depth"
    worker.CONVERT_QUEUE = prefix + ".convert"
    queues = (worker.DEPTH_QUEUE, worker.CONVERT_QUEUE)
    ready, stop = Event(), Event()
    arrivals = Queue()
    gets = []
    original_get = pika.adapters.blocking_connection.BlockingChannel.basic_get

    def counted_get(channel, *params, **options):
        gets.append(time.perf_counter())
        return original_get(channel, *params, **options)

    def declare(channel):
        for queue in queues:
            channel.queue_declare(queue, durable=True)
        channel.confirm_delivery()
        ready.set()

    def run():
        with pika.BlockingConnection(pika.URLParameters(os.environ["BENCH_AMQP_URL"])) as connection:
            worker.consume(connection, 2, stop)

    worker.declare = declare
    # Measure delivery plus executor dispatch. Inference and file conversion are excluded.
    def received(job, *_):
        arrivals.put((job, time.perf_counter()))

    worker.convert_with_device_lock = received
    with tempfile.TemporaryDirectory() as root, ThreadPoolExecutor(1) as executor, \
            pika.BlockingConnection(pika.URLParameters(os.environ["BENCH_AMQP_URL"])) as publisher:
        os.environ["CAMERA_INGEST_ROOT"] = root
        channel = publisher.channel()
        channel.confirm_delivery()
        pika.adapters.blocking_connection.BlockingChannel.basic_get = counted_get
        task = executor.submit(run)
        try:
            if not ready.wait(5):
                task.result(timeout=1)
                raise RuntimeError("Consumer did not start")
            time.sleep(0.1)
            idle_start = time.perf_counter()
            time.sleep(2)
            idle_gets = sum(t >= idle_start for t in gets)
            samples = []
            rng = random.Random(42)
            for _ in range(args.trials):
                job = str(uuid4())
                folder = worker.job_dir(job)
                folder.mkdir(parents=True)
                (folder / "status.json").write_text("{}")
                time.sleep(rng.uniform(.04, .48))
                start = time.perf_counter()
                channel.basic_publish("", worker.CONVERT_QUEUE, job.encode(), mandatory=True,
                                      properties=pika.BasicProperties(delivery_mode=2, message_id=job))
                claimed, end = arrivals.get(timeout=10)
                assert claimed == job
                samples.append((end - start) * 1000)
            report("camera_publish_to_handler", samples, idle_seconds=2, idle_basic_get=idle_gets)
        finally:
            stop.set()
            try:
                task.result(timeout=10)
            finally:
                pika.adapters.blocking_connection.BlockingChannel.basic_get = original_get
                for queue in queues:
                    channel.queue_delete(queue)


def database(args):
    import psycopg
    # Session-private tables, indexed to match the hot path. No application rows are touched.
    with psycopg.connect(os.environ["BENCH_DB_DSN"], autocommit=True) as db:
        db.execute("CREATE TEMP TABLE sample(dataset_id bigint, token text, scene_token text, timestamp_us bigint, PRIMARY KEY(dataset_id,token))")
        db.execute("CREATE INDEX ON sample(dataset_id,scene_token,timestamp_us)")
        db.execute("CREATE TEMP TABLE auto_label_job_sample(job_id bigint, dataset_id bigint, sample_token text, PRIMARY KEY(job_id,sample_token), FOREIGN KEY(dataset_id,sample_token) REFERENCES sample(dataset_id,token))")
        for frames in (39, 404):
            db.execute("TRUNCATE auto_label_job_sample,sample")
            db.execute("INSERT INTO sample SELECT 1,'f'||i,'s',i FROM generate_series(1,%s) i", (frames,))
            db.execute("ANALYZE sample")
            runs = {"per_frame": [], "insert_select": []}
            for i in range(args.trials + 1):
                for method in (tuple(runs) if i % 2 else tuple(reversed(runs))):
                    job = i * 2 + (method == "per_frame")
                    start = time.perf_counter()
                    with db.transaction():
                        if method == "per_frame":
                            rows = db.execute("SELECT token FROM sample WHERE dataset_id=%s AND scene_token=%s ORDER BY timestamp_us,token", (1, "s")).fetchall()
                            for (token,) in rows:
                                db.execute("INSERT INTO auto_label_job_sample VALUES(%s,%s,%s)", (job, 1, token))
                        else:
                            db.execute("INSERT INTO auto_label_job_sample SELECT %s,dataset_id,token FROM sample WHERE dataset_id=%s AND scene_token=%s", (job, 1, "s"))
                    elapsed = (time.perf_counter() - start) * 1000
                    assert db.execute("SELECT count(*) FROM auto_label_job_sample WHERE job_id=%s", (job,)).fetchone()[0] == frames
                    if i:
                        runs[method].append(elapsed)
            for method, samples in runs.items():
                report("bind_scene_frames", samples, method=method, frames=frames,
                       sql_statements=1 if method == "insert_select" else frames + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("rabbit", "db"))
    parser.add_argument("--source", default=Path(__file__).resolve().parents[1])
    parser.add_argument("--trials", type=int, default=30)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    (rabbit if args.mode == "rabbit" else database)(args)
