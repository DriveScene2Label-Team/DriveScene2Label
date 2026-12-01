"""Optional Linux file lock shared by AI and ingest containers that use the same GPU."""
from contextlib import contextmanager
import os
from pathlib import Path
import time


@contextmanager
def file_lock(path, timeout=None):
    import fcntl

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if timeout is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("GPU device is occupied") from None
                    time.sleep(min(remaining, 0.1))
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def device_lock(timeout=None):
    path = os.environ.get("GPU_DEVICE_LOCK")
    if path:
        with file_lock(path, timeout):
            yield
    else:
        yield
