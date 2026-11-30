"""Upload a real archive, verify DB matching and cache invalidation; keep registered data."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time

import redis
import requests


BASE = 'http://127.0.0.1:5173/api/data-catalog'
HEADERS = {'Origin': 'http://127.0.0.1:5173'}


def call(method, path, **kwargs):
    response = requests.request(method, BASE + path, headers=HEADERS, timeout=30, **kwargs)
    if not response.ok:
        raise RuntimeError(f'HTTP {response.status_code}: {response.text[:500]}')
    return response.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--expect-created', choices=('yes', 'no'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = args.archive
    cache = redis.Redis.from_url('redis://127.0.0.1:16379/0', socket_timeout=2)
    report = {'scope': 'real local Vite HTTP upload, S3/RDS matching, Redis generation and cached list; keeps uploaded data',
              'bytes': source.stat().st_size}
    started = time.perf_counter()
    try:
        job = call('POST', '/uploads', json={'filename': source.name, 'size_bytes': report['bytes']})
        report['job'] = job['id']

        def send(index):
            with source.open('rb') as stream:
                stream.seek(index * job['chunk_bytes'])
                body = stream.read(job['chunk_bytes'])
            response = requests.post(f'{BASE}/uploads/{job["id"]}/parts/{index}', data=body,
                headers={**HEADERS, 'Content-Type': 'application/octet-stream',
                         'X-Chunk-SHA256': hashlib.sha256(body).hexdigest()}, timeout=30)
            response.raise_for_status()

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(send, range((report['bytes'] + job['chunk_bytes'] - 1) // job['chunk_bytes'])))
        report['transfer_seconds'] = time.perf_counter() - started

        # Prime immediately before completion so this exercises invalidation of a populated cache.
        before = call('GET', '/datasets')
        assert call('GET', '/datasets') == before
        before_stats = call('GET', '/cache-status')
        generation_before = cache.get('ds2l:v1:catalog:generation')
        assert generation_before is not None
        call('POST', f'/uploads/{job["id"]}/complete', json={})
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            job = call('GET', f'/uploads/{job["id"]}')
            if job['status'] in ('COMPLETED', 'FAILED'):
                break
            time.sleep(.1)
        report.update(status=job['status'], result=job['result'], metrics=job['metrics'],
                      total_seconds=time.perf_counter() - started)
        assert job['status'] == 'COMPLETED', job.get('error') or job['status']
        assert job['result']['created'] == (args.expect_created == 'yes')
        generation_after = cache.get('ds2l:v1:catalog:generation')
        assert generation_after is not None and generation_after != generation_before
        after = call('GET', '/datasets')
        after_stats = call('GET', '/cache-status')
        assert call('GET', '/datasets') == after
        warm_stats = call('GET', '/cache-status')
        before_ids = {item['id'] for item in before['datasets']}
        after_ids = {item['id'] for item in after['datasets']}
        ident = job['result']['catalog_id']
        assert after_ids == before_ids | {ident}
        assert len(after_ids) == len(before_ids) + int(args.expect_created == 'yes')
        assert after_stats['source_loads'] - before_stats.get('source_loads', 0) == 1
        assert warm_stats['hits'] - after_stats.get('hits', 0) == 1
        report['cache'] = {'generation_changed': True, 'source_loads_after_completion': 1,
                           'next_read_hit': True, 'datasets_before': len(before_ids),
                           'datasets_after': len(after_ids)}
        item = next(item for item in after['datasets'] if item['id'] == ident)
        report['dataset'] = {key: item[key] for key in ('id', 'family', 'frame_count', 'file_count', 'annotation_count')}
        scratch = Path('.local/data-catalog/uploads') / job['id']
        # Completion is published just before scratch cleanup; allow that final filesystem work.
        cleanup_deadline = time.monotonic() + 5
        while (scratch / 'source.archive').exists() or (scratch / 'expanded').exists():
            assert time.monotonic() < cleanup_deadline, 'Upload scratch cleanup did not finish'
            time.sleep(.05)
        report['upload_scratch_removed'] = True
    finally:
        cache.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
