from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.gpu_gate import GpuGate, GpuBusy
from services.clip_service import ClipService


def test_mixed_work_is_serial_and_exception_releases_slot():
    gate = GpuGate(timeout=3, max_waiters=16)
    active = peak = 0
    lock = threading.Lock()
    def run(index):
        nonlocal active, peak
        with gate.hold('vespa' if index % 2 else 'clip'):
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(.01)
            with lock:
                active -= 1
    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(run, range(10)))
    assert peak == 1
    assert gate.snapshot()['completed'] == 10
    with pytest.raises(ValueError), gate.hold('failing'):
        raise ValueError('test')
    with gate.hold('recovered'):
        assert gate.snapshot()['active'] == 'recovered'


def test_wait_timeout_does_not_execute_or_leak_slot():
    gate = GpuGate(timeout=.03, max_waiters=1)
    entered = threading.Event()
    release = threading.Event()
    def occupy():
        with gate.hold('vespa'):
            entered.set()
            assert release.wait(3)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(occupy)
        assert entered.wait(3)
        try:
            with pytest.raises(GpuBusy), gate.hold('clip'):
                pytest.fail('Must not enter the occupied GPU')
            assert gate.snapshot()['waiting'] == 0
        finally:
            release.set()
        future.result(3)
    with gate.hold('next'):
        pass


def test_cached_text_bypasses_occupied_gpu_but_miss_is_rejected(monkeypatch):
    monkeypatch.delenv('REDIS_URL', raising=False)
    monkeypatch.delenv('CLIP_CACHE_MODEL_REVISION', raising=False)
    monkeypatch.setenv('CLIP_TEXT_CACHE_SIZE', '2')
    service = ClipService()
    service.model, service.device = object(), 'cpu'
    gate = GpuGate(timeout=.03)
    vector = torch.zeros(768); vector[0] = 1
    with patch('services.clip_service.GPU_GATE', gate), patch('services.clip_service.gpu_available', return_value=True), patch('clip_core.encode_text', return_value=vector) as encode:
        expected = service.encode_text('cached')
        with gate.hold('vespa'):
            assert service.encode_text('cached').embedding == expected.embedding
            with pytest.raises(GpuBusy):
                service.encode_text('new input')
        assert encode.call_count == 1
    service.close()
