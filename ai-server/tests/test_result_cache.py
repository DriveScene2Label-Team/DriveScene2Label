from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.result_cache import JsonCache


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.lock = threading.Lock()
    def get(self, key):
        with self.lock:
            return self.values.get(key)
    def set(self, key, value, nx=False, ex=None):
        with self.lock:
            if nx and key in self.values:
                return False
            self.values[key] = value.encode() if isinstance(value, str) else value
            return True
    def delete(self, key):
        with self.lock:
            self.values.pop(key, None)


def test_cache_invalidation_generation_eviction_and_mutation():
    cache = JsonCache('test', MemoryRedis())
    calls = []
    def source():
        calls.append(1)
        return {'items': [len(calls)]}
    assert cache.load('list', source) == {'items': [1]}
    cache.load('list', source)['items'][0] = 999
    assert cache.load('list', source) == {'items': [1]}
    cache.invalidate()
    assert cache.load('list', source) == {'items': [2]}
    cache.client.delete(cache.prefix + ':generation')
    assert cache.load('list', source) == {'items': [3]}


def test_concurrent_readers_load_source_once():
    cache = JsonCache('test', MemoryRedis())
    calls = []
    def source():
        calls.append(1)
        time.sleep(.02)
        return {'ok': True}
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert all(pool.map(lambda _: cache.load('same', source), range(10)))
    assert len(calls) == 1


def test_outage_falls_back_and_corrupt_entries_are_ignored(caplog):
    class Broken:
        def get(self, key):
            raise OSError('redis://private-password@private-host')
    cache = JsonCache('test', Broken())
    assert cache.load('key', lambda: {'source': True}) == {'source': True}
    assert 'private-password' not in caplog.text
    cache = JsonCache('test', MemoryRedis())
    key = cache.key('private query')
    assert 'private query' not in key
    cache.client.set(key, b'broken-json')
    assert cache.get(key) is None
    cache.put(key, 'x' * (1024 * 1024), 10)
    assert cache.get(key) is None


def test_invalidation_during_source_read_cannot_repopulate_new_generation():
    cache = JsonCache('test', MemoryRedis())
    def old_source():
        cache.invalidate()
        return {'version': 'old'}
    assert cache.load('list', old_source)['version'] == 'old'
    assert cache.load('list', lambda: {'version': 'new'})['version'] == 'new'
