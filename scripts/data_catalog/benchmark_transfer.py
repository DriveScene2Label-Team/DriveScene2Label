"""Measure this PC's real S3 path using disposable synthetic objects, never dataset keys."""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import statistics
import time
import uuid

from common import ROOT, EXPECTED_BUCKET, save
from s3_checksums import verify_readback
from upload_jobs import s3_client, store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run_id = uuid.uuid4().hex
    key = 'transfer-benchmark-' + run_id
    root = ROOT / 'archives' / key
    root.mkdir(parents=True)
    prefix = 'uploads/measurement/' + run_id + '/'
    report = {'scope': 'synthetic bytes from this PC to Seoul S3; 256MiB multipart and eight 16MiB shards; two interleaved trials per configuration; no DB writes',
              'trials': [], 'cleanup_complete': False}
    sources = []
    cleanup = s3_client()
    remote_keys = []
    try:
        # Real allocated bytes, bounded RAM. Reuse the same bytes for every configuration.
        whole = hashlib.sha256()
        source = root / 'large.zip'
        sources.append(source)
        with source.open('wb') as output:
            for _ in range(256):
                block = os.urandom(1024**2)
                output.write(block)
                whole.update(block)
        multipart = {'dataset_key': key, 'archives': [{'name':source.name, 'size_bytes':source.stat().st_size,
                      'sha256':whole.hexdigest()}]}
        shards = {'dataset_key': key, 'archives': []}
        with source.open('rb') as stream:
            for index in range(8):
                block = stream.read(16 * 1024**2)
                shard = root / f'shard-{index}.zip'
                sources.append(shard)
                shard.write_bytes(block)
                shards['archives'].append({'name':shard.name, 'size_bytes':len(block), 'sha256':hashlib.sha256(block).hexdigest()})
        sequence = [('multipart',4,16),('multipart',8,32),('multipart',8,16),('multipart',4,32),
                    ('shards',4,16),('shards',8,16),('shards',8,16),('shards',4,16),
                    ('multipart',4,32),('multipart',8,16),('multipart',8,32),('multipart',4,16)]
        for index,(mode,workers,part_mib) in enumerate(sequence):
            spec = deepcopy(multipart if mode == 'multipart' else shards)
            for item in spec['archives']:
                item['s3_key'] = prefix + str(index) + '/' + item['name']
                remote_keys.append(item['s3_key'])
            try:
                result = store(spec, workers=workers, part_mib=part_mib)
                count = sum(item['size_bytes'] for item in spec['archives'])
                trial = {'mode':mode, 'workers':workers, 'part_mib':part_mib, 'bytes':count,
                         'upload_seconds':result['upload_seconds'], 'verify_seconds':result['verify_seconds'],
                         'total_seconds':result['wall_seconds'], 'upload_MBps':count/1_000_000/result['upload_seconds'],
                         'verified_download_bytes':sum(a['verified_download_bytes'] for a in result['archives']),
                         'verification_methods':sorted({a['verification_method'] for a in result['archives']})}
                assert trial['verified_download_bytes'] == 0
                # An independent full readback audits correctness and measures the removed cost.
                if mode == 'multipart' and workers == 4 and part_mib == 16:
                    started = time.perf_counter()
                    trial['audit_readback_bytes'] = sum(verify_readback(cleanup,EXPECTED_BUCKET,item) for item in spec['archives'])
                    trial['audit_readback_seconds'] = time.perf_counter()-started
                report['trials'].append(trial)
                save(args.output,report)
                print(json.dumps(trial),flush=True)
            finally:
                for item in spec['archives']:
                    if not item['s3_key'].startswith(prefix):
                        raise ValueError('Benchmark cleanup prefix mismatch')
                    cleanup.delete_object(Bucket=EXPECTED_BUCKET,Key=item['s3_key'])
                    remote_keys.remove(item['s3_key'])
        report['medians'] = []
        for mode,workers,part_mib in sorted(set(sequence)):
            trials = [t for t in report['trials'] if (t['mode'],t['workers'],t['part_mib']) == (mode,workers,part_mib)]
            report['medians'].append({'mode':mode,'workers':workers,'part_mib':part_mib,
                **{field:statistics.median(t[field] for t in trials) for field in ('upload_seconds','verify_seconds','total_seconds','upload_MBps')}})
    finally:
        try:
            for remote_key in remote_keys:
                if not remote_key.startswith(prefix):
                    raise ValueError('Benchmark cleanup prefix mismatch')
                cleanup.delete_object(Bucket=EXPECTED_BUCKET,Key=remote_key)
            report['cleanup_complete'] = True
        finally:
            cleanup.close()
            # Only exact fixture files created above; no recursive cleanup of dataset directories.
            for source in sources:
                if source.parent.resolve() != root.resolve() or root.parent.resolve() != (ROOT/'archives').resolve():
                    raise ValueError('Benchmark fixture cleanup scope mismatch')
                source.unlink(missing_ok=True)
            root.rmdir()
            save(args.output,report)
    print(json.dumps({'medians':report['medians'],'cleanup_complete':report['cleanup_complete']}),flush=True)


if __name__ == '__main__':
    main()
