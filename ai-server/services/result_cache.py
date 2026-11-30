"""Optional, bounded Redis JSON cache. Durable jobs and locks never live here."""
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections import Counter

logger = logging.getLogger('uvicorn.error').getChild('cache')


class JsonCache:
    def __init__(self, category, client=None):
        self.prefix = os.environ.get('DS2L_CACHE_NAMESPACE', 'ds2l:v1') + ':' + category
        self.client = client
        self.stats = Counter()
        self.lock = threading.Lock()
        self.stripes = [threading.Lock() for _ in range(32)]
        self.retry_at = 0.0
        if client is None and os.environ.get('REDIS_URL'):
            from redis import Redis
            from redis.backoff import NoBackoff
            from redis.retry import Retry
            self.client = Redis.from_url(os.environ['REDIS_URL'], socket_connect_timeout=.15,
                socket_timeout=.15, max_connections=16, retry=Retry(NoBackoff(), 0),
                health_check_interval=30, decode_responses=False)

    def _count(self, name):
        with self.lock:
            self.stats[name] += 1

    def _call(self, method, *args, **kwargs):
        if self.client is None or time.monotonic() < self.retry_at:
            return None
        try:
            return getattr(self.client, method)(*args, **kwargs)
        except Exception as error:
            # Never log connection URLs, credentials, cache keys or input text.
            with self.lock:
                self.stats['errors'] += 1
                if time.monotonic() >= self.retry_at:
                    logger.warning('Redis cache unavailable category=%s error=%s; using source',
                                   self.prefix, type(error).__name__)
                self.retry_at = time.monotonic() + 2
            return None

    def key(self, identity):
        raw = json.dumps(identity, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        return self.prefix + ':' + hashlib.sha256(raw).hexdigest()

    def get(self, key):
        raw = self._call('get', key)
        if raw is not None:
            try:
                if len(raw) > 1024 * 1024:
                    raise ValueError('Cache value too large')
                value = json.loads(raw)
                if value['version'] != 1:
                    raise ValueError('Cache version mismatch')
                self._count('hits')
                return value['data']
            except (ValueError, KeyError, TypeError):
                self._count('invalid')
                self._call('delete', key)
        self._count('misses')
        return None

    def put(self, key, value, ttl):
        raw = json.dumps({'version': 1, 'data': value}, ensure_ascii=False, allow_nan=False,
                         separators=(',', ':'), default=str).encode()
        if len(raw) > 1024 * 1024:
            self._count('oversize')
            return
        if self._call('set', key, raw, ex=ttl):
            self._count('writes')

    def generation(self):
        key = self.prefix + ':generation'
        value = self._call('get', key)
        if value is None:
            candidate = uuid.uuid4().hex.encode()
            if self._call('set', key, candidate, nx=True):
                value = candidate
            else:
                value = self._call('get', key)
        # A missing/evicted generation must never resurrect an older cache key.
        return value.decode() if isinstance(value, bytes) else value

    def invalidate(self):
        self._call('set', self.prefix + ':generation', uuid.uuid4().hex)

    def load(self, identity, loader, ttl=15):
        generation = self.generation() if self.client else None
        if generation is None:
            self._count('source_loads')
            return loader()
        key = self.key([generation, identity])
        value = self.get(key)
        if value is not None:
            return value
        with self.stripes[int(key[-2:], 16) % len(self.stripes)]:
            value = self.get(key)
            if value is None:
                self._count('source_loads')
                value = loader()
                if value is not None:
                    self.put(key, value, ttl)
            return value

    def snapshot(self):
        with self.lock:
            return {'enabled': self.client is not None, **dict(self.stats)}
