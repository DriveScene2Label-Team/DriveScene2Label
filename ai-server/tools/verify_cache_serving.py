"""Run inside the AI container: real HTTP and model; no dataset/job writes.

cold creates a reference. Restart this container (not Redis), then run warm.
The restarted service must serve the prior result from Redis with zero inference.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import statistics
import time
import urllib.error
import urllib.request
import uuid


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request('http://127.0.0.1:8000/' + path, data=data,
                                     headers={'Content-Type': 'application/json'})
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=25) as response:
        return time.perf_counter() - started, json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['cold', 'warm'])
    parser.add_argument('--state', type=Path, default=Path('/tmp/ds2l-cache-check.json'))
    args = parser.parse_args()
    call('health')
    before = call('runtime/cache')[1]['clip_cache']
    if args.phase == 'cold':
        text = 'A car on an urban road. Cache verification ' + uuid.uuid4().hex
        elapsed, reference = call('embedding/text', {'text': text})
        args.state.write_text(json.dumps({'text': text, 'reference': reference}))
        times = []
        for _ in range(10):
            duration, result = call('embedding/text', {'text': text})
            assert result == reference
            times.append(duration)
        after = call('runtime/cache')[1]['clip_cache']
        assert after.get('inferences', 0) - before.get('inferences', 0) == 1
        print(json.dumps({'phase': 'cold', 'real_gpu_inferences': 1, 'first_seconds': elapsed,
                          'local_hit_median_seconds': statistics.median(times), 'identical_responses': 11,
                          'stats': after}))
    else:
        saved = json.loads(args.state.read_text())
        elapsed, value = call('embedding/text', {'text': saved['text']})
        assert value == saved['reference']
        after_hit = call('runtime/cache')[1]['clip_cache']
        assert after_hit.get('inferences', 0) - before.get('inferences', 0) == 0
        assert after_hit.get('redis_hits', 0) - before.get('redis_hits', 0) == 1
        prefix = uuid.uuid4().hex
        def distinct(index):
            retries = 0
            for attempt in range(3):
                try:
                    duration, result = call('embedding/text', {'text': f'A vehicle on road {index}. {prefix}'})
                    assert result['dimension'] == 768
                    return {'seconds': duration, 'busy_retries': retries}
                except urllib.error.HTTPError as error:
                    payload = json.load(error)
                    if error.code != 503 or payload.get('detail', {}).get('code') != 'GPU_BUSY':
                        raise
                    retries += 1
                    time.sleep(2)
            raise RuntimeError('GPU admission never recovered')
        with ThreadPoolExecutor(max_workers=10) as pool:
            concurrent = list(pool.map(distinct, range(10)))
        after = call('runtime/cache')[1]
        assert after['clip_cache'].get('inferences', 0) - after_hit.get('inferences', 0) == 10
        assert after['gpu_gate']['active'] is None and after['gpu_gate']['waiting'] == 0
        print(json.dumps({'phase': 'warm_after_service_restart', 'redis_hit_seconds': elapsed,
                          'redis_hit_inferences': 0, 'response_identical': True,
                          'distinct_concurrent_requests': 10, 'real_gpu_inferences': 10,
                          'requests': concurrent, 'stats': after}))


if __name__ == '__main__':
    main()
