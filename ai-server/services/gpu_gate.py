"""One bounded FIFO gate shared by CLIP and the local VESPA child process.

The deployed AI service runs exactly one uvicorn worker. This gate does not
coordinate unrelated containers/processes or make an oversized job fit VRAM.
"""
from collections import deque
from contextlib import contextmanager, ExitStack
import logging
import os
import threading
import time
from .gpu_lock import device_lock

logger = logging.getLogger('uvicorn.error').getChild('gpu')


class GpuBusy(RuntimeError):
    status_code = 503
    code = 'GPU_BUSY'

    def __init__(self):
        super().__init__('GPU is busy. Keep the job queued and retry later.')


class GpuGate:
    def __init__(self, timeout=5, max_waiters=8):
        if timeout <= 0 or not 1 <= max_waiters <= 64:
            raise ValueError('Invalid GPU gate limits')
        self.timeout, self.max_waiters = timeout, max_waiters
        self.condition = threading.Condition()
        self.waiters = deque()
        self.active = None
        self.completed = self.rejected = 0

    @contextmanager
    def hold(self, kind):
        started = time.monotonic()
        ticket = object()
        with self.condition:
            if len(self.waiters) >= self.max_waiters:
                self.rejected += 1
                raise GpuBusy()
            self.waiters.append(ticket)
            while self.active is not None or self.waiters[0] is not ticket:
                remaining = self.timeout - (time.monotonic() - started)
                if remaining <= 0:
                    self.waiters.remove(ticket)
                    self.rejected += 1
                    self.condition.notify_all()
                    raise GpuBusy()
                self.condition.wait(remaining)
            self.waiters.popleft()
            self.active = kind
        acquired = False
        try:
            # Other containers must mount the same lock file on this GPU host.
            with ExitStack() as stack:
                try:
                    stack.enter_context(device_lock(max(0, self.timeout - (time.monotonic() - started))))
                except TimeoutError:
                    with self.condition:
                        self.rejected += 1
                    raise GpuBusy() from None
                acquired = True
                logger.info('[GPU_GATE] kind=%s event=acquired wait_ms=%.3f', kind,
                            (time.monotonic()-started)*1000)
                yield
        finally:
            with self.condition:
                self.active = None
                if acquired:
                    self.completed += 1
                self.condition.notify_all()

    def snapshot(self):
        with self.condition:
            return dict(active=self.active, waiting=len(self.waiters), concurrency=1,
                        max_waiters=self.max_waiters, completed=self.completed, rejected=self.rejected)


GPU_GATE = GpuGate(float(os.environ.get('GPU_GATE_WAIT_SECONDS', '5')),
                   int(os.environ.get('GPU_GATE_MAX_WAITERS', '8')))
