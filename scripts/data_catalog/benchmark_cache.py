"""Real localhost/RDS/Redis reads. No dataset mutation or cache-wide flush."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import statistics
import time
import urllib.request
import uuid
from pathlib import Path

import redis


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    client = redis.Redis.from_url('redis://127.0.0.1:16379/0')
    def read(path):
        start = time.perf_counter()
        with urllib.request.urlopen('http://127.0.0.1:8088/api/data-catalog/' + path, timeout=10) as response:
            value = json.load(response)
        return time.perf_counter() - start, value
    def invalidate():
        client.set('ds2l:v1:catalog:generation', uuid.uuid4().hex)
    cold, warm = [], []
    expected = None
    for _ in range(5):
        invalidate()
        elapsed, value = read('datasets')
        expected = value if expected is None else expected
        assert value == expected
        cold.append(elapsed)
        for _ in range(4):
            elapsed, value = read('datasets')
            assert value == expected
            warm.append(elapsed)
    invalidate()
    before = read('cache-status')[1]
    with ThreadPoolExecutor(max_workers=10) as pool:
        concurrent = list(pool.map(lambda _: read('datasets'), range(10)))
    assert all(value == expected for _, value in concurrent)
    after = read('cache-status')[1]
    assert after['source_loads'] - before.get('source_loads', 0) == 1
    result = {'scope': 'real local HTTP + current RDS + Redis; five interleaved cold and twenty warm reads',
              'dataset_instances': len(expected['datasets']), 'cold_seconds': cold, 'warm_seconds': warm,
              'cold_median_seconds': statistics.median(cold), 'warm_median_seconds': statistics.median(warm),
              'concurrent_requests': 10, 'concurrent_source_loads': 1, 'responses_equal': True,
              'cache_stats': after}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
