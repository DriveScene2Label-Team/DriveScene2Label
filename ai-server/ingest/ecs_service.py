"""Start the GPU task's co-located services and forward ECS termination to their process groups."""
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.parse import quote


def prepare_weights():
    weights = Path(os.environ["DROID_WEIGHTS"])
    expected = "46476ef64cde45a97504910d6f3de2eef7b398ec1c6e4e668815c29076024526"
    weights.parent.mkdir(parents=True, exist_ok=True)
    if not weights.exists():
        pending = weights.with_suffix(".partial")
        subprocess.run([os.environ["DROID_PYTHON"], "-m", "gdown", "1PpqVt1H4maBa_GbPJp4NwxRsd9jk-elh", "-O", str(pending)], check=True)
        with pending.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                raise ValueError("Downloaded DROID weights failed checksum verification")
        pending.replace(weights)
    else:
        with weights.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                raise ValueError("Cached DROID weights failed checksum verification")


def main():
    api = [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
    if os.environ.get("CAMERA_INGEST_ENABLED") != "true":
        os.execv(api[0], api)
    if not os.environ.get("CAMERA_INGEST_TOKEN") or not os.environ.get("CAMERA_QUEUE_PASSWORD"):
        raise ValueError("Camera service credentials are required")
    prepare_weights()
    root = Path(os.environ["CAMERA_INGEST_ROOT"])
    root.mkdir(parents=True, exist_ok=True)
    password = quote(os.environ["CAMERA_QUEUE_PASSWORD"], safe="")
    port = int(os.environ.get("CAMERA_AMQP_PORT", "5673"))
    camera_env = {**os.environ, "CAMERA_AMQP_URL": f"amqp://camera:{password}@127.0.0.1:{port}/%2F"}
    python = os.environ["UNIDEPTH_PYTHON"]
    gateway = [python, "-m", "uvicorn", "ingest.camera_gateway:app", "--host",
               os.environ.get("CAMERA_INGEST_BIND", "127.0.0.1"), "--port", os.environ.get("CAMERA_INGEST_PORT", "8791")]
    children = []
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for command, env in [(api, os.environ), (gateway, camera_env), ([python, "-m", "ingest.camera_worker"], camera_env)]:
            children.append(subprocess.Popen(command, env=env, start_new_session=True))
        while not stopping:
            for child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"GPU service {child.args[2]} exited with status {child.returncode}")
            time.sleep(0.5)
    finally:
        for child in children:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + 20
        for child in children:
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


if __name__ == "__main__":
    main()
