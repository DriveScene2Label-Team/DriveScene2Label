"""Opt-in tests against real Redis; inference is synthetic and consumes no GPU."""
from pathlib import Path
import os
import sys
import time
import uuid
from unittest.mock import patch

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.result_cache import JsonCache
from services.clip_service import ClipService


@pytest.fixture
def redis_cache(monkeypatch):
    url = os.environ.get('DS2L_TEST_REDIS_URL')
    if not url:
        pytest.skip('Set DS2L_TEST_REDIS_URL for real Redis tests')
    namespace = 'ds2l:test:' + uuid.uuid4().hex
    monkeypatch.setenv('REDIS_URL', url)
    monkeypatch.setenv('DS2L_CACHE_NAMESPACE', namespace)
    cache = JsonCache('integration')
    assert cache.client.ping()
    yield cache
    # Exact test namespace only, never FLUSHDB or application keys.
    for key in cache.client.scan_iter(match=namespace + ':*'):
        cache.client.delete(key)


def test_real_redis_ttl_and_invalidation(redis_cache):
    key = redis_cache.key('ttl')
    redis_cache.put(key, {'ready': True}, 1)
    assert redis_cache.get(key) == {'ready': True}
    time.sleep(1.1)
    assert redis_cache.get(key) is None
    assert redis_cache.load('list', lambda: [1]) == [1]
    redis_cache.invalidate()
    assert redis_cache.load('list', lambda: [2]) == [2]


def test_clip_reuses_between_instances_and_separates_model_revisions(redis_cache, monkeypatch):
    monkeypatch.setenv('CLIP_TEXT_CACHE_SIZE', '0')
    monkeypatch.setenv('CLIP_CACHE_MODEL_REVISION', 'checkpoint-a')
    first, second = ClipService(), ClipService()
    for item in (first, second):
        item.model, item.device = object(), 'cpu'
    vector = torch.zeros(768); vector[0] = 1
    with patch('services.clip_service.gpu_available', return_value=True), patch('clip_core.encode_text', return_value=vector) as encode:
        assert first.encode_text('road').embedding == second.encode_text('road').embedding
        assert encode.call_count == 1
        assert second.shared_cache.snapshot()['hits'] == 1
        monkeypatch.setenv('CLIP_CACHE_MODEL_REVISION', 'checkpoint-b')
        third = ClipService(); third.model, third.device = object(), 'cpu'
        third.encode_text('road')
        assert encode.call_count == 2
        key = first.shared_cache.key([first.cache_identity, 'road'])
        first.shared_cache.put(key, [0] * 768, 60)
        second.encode_text('road')
        assert encode.call_count == 3
        first.close(); second.close(); third.close()
