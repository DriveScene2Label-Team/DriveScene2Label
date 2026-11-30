"""Measure the real upload implementation with fresh, test-only S3 keys; clean only those keys."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
import requests
from common import ROOT, EXPECTED_BUCKET, read, save
from upload_jobs import store, s3_client, CHUNK_BYTES


def main():
    spec=read(ROOT/'manifests/a2d2-upload-60c6cc9531af239a057a2afa9053957c455987eb2c03b95c5eff369fa9d4c845.json')
    result={'scope':'34.9 MB A2D2 subset; fresh test-only S3 keys for every PUT, S3-computed SHA-256 verification. Existing local source files; no OS cache flush. Two runs per concurrency, mixed order.', 's3':[]}
    cleanup=s3_client()
    try:
        for workers in (1,4,4,1):
            trial=deepcopy(spec)
            prefix='uploads/measurement/'+uuid.uuid4().hex+'/'
            for archive in trial['archives']:
                archive['s3_key']=prefix+archive['name']
            try:
                measured=store(trial,workers)
                result['s3'].append({'workers':workers,'bytes':sum(a['size_bytes'] for a in trial['archives']),
                    'upload_seconds':measured['upload_seconds'],'verify_seconds':measured['verify_seconds'],'total_seconds':measured['wall_seconds'],
                    'verified_download_bytes':sum(a['verified_download_bytes'] for a in measured['archives'])})
                save(ROOT/'upload-measurement.json',result)
                print(json.dumps(result['s3'][-1]),flush=True)
            finally:
                # Unique keys allocated above; never deletes an uploaded dataset or pre-existing object.
                for archive in trial['archives']:
                    if not archive['s3_key'].startswith(prefix):raise ValueError('Measurement cleanup scope mismatch')
                    cleanup.delete_object(Bucket=EXPECTED_BUCKET,Key=archive['s3_key'])
    finally:
        cleanup.close()
    result['median_upload_seconds']={str(n):statistics.median(x['upload_seconds'] for x in result['s3'] if x['workers']==n) for n in (1,4)}
    # Exercise the complete local HTTP route again. It should match the existing catalog, not insert a duplicate.
    source=ROOT/'upload-check-a2d2-8.zip'
    base='http://127.0.0.1:5173/api/data-catalog/uploads'
    headers={'Origin':'http://127.0.0.1:5173'}
    started=time.perf_counter()
    response=requests.post(base,json={'filename':source.name,'size_bytes':source.stat().st_size},headers=headers,timeout=20)
    response.raise_for_status();job=response.json()
    def send(index):
        with source.open('rb') as stream:
            stream.seek(index*CHUNK_BYTES);data=stream.read(CHUNK_BYTES)
        response=requests.post(f'{base}/{job["id"]}/parts/{index}',data=data,
            headers={**headers,'Content-Type':'application/octet-stream','X-Chunk-SHA256':hashlib.sha256(data).hexdigest()},timeout=30)
        response.raise_for_status()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(send,range((source.stat().st_size+CHUNK_BYTES-1)//CHUNK_BYTES)))
    transferred=time.perf_counter()
    response=requests.post(f'{base}/{job["id"]}/complete',json={},headers=headers,timeout=20);response.raise_for_status()
    deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        response=requests.get(f'{base}/{job["id"]}',timeout=20);response.raise_for_status();job=response.json()
        if job['status'] in ('COMPLETED','FAILED'):break
        time.sleep(.1)
    if job['status']!='COMPLETED' or job['result']['created']:raise RuntimeError('Repeat upload did not match the existing dataset')
    result['http_repeat']={'scope':'Python HTTP client through same Vite API; 4 parallel chunks; includes hashing and disk writes. Existing dataset match, no S3 PUT or DB INSERT.',
        'bytes':source.stat().st_size,'transfer_seconds':transferred-started,'total_seconds':time.perf_counter()-started,'job':job['id'],'result':job['result'],'server_metrics':job['metrics']}
    save(ROOT/'upload-measurement.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
