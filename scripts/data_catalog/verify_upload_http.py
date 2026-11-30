"""Submit a real native archive via the same local upload API and record full elapsed time."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time
import requests


def main():
    parser=argparse.ArgumentParser();parser.add_argument('archive',type=Path);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    source=args.archive;base='http://127.0.0.1:5173/api/data-catalog/uploads';headers={'Origin':'http://127.0.0.1:5173'}
    started=time.perf_counter()
    response=requests.post(base,json={'filename':source.name,'size_bytes':source.stat().st_size},headers=headers,timeout=20);response.raise_for_status();job=response.json()
    def send(index):
        with source.open('rb') as stream:
            stream.seek(index*job['chunk_bytes']);body=stream.read(job['chunk_bytes'])
        r=requests.post(f'{base}/{job["id"]}/parts/{index}',data=body,headers={**headers,'Content-Type':'application/octet-stream','X-Chunk-SHA256':hashlib.sha256(body).hexdigest()},timeout=30);r.raise_for_status()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(send,range((source.stat().st_size+job['chunk_bytes']-1)//job['chunk_bytes'])))
    transferred=time.perf_counter()
    r=requests.post(f'{base}/{job["id"]}/complete',json={},headers=headers,timeout=20);r.raise_for_status()
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        r=requests.get(f'{base}/{job["id"]}',timeout=20);r.raise_for_status();job=r.json()
        if job['status'] in ('COMPLETED','FAILED'):break
        time.sleep(.1)
    report={'scope':'Python HTTP client via Vite; includes chunk hashing/disk writes, validation, S3 and RDS; excludes browser file chooser.',
        'bytes':source.stat().st_size,'transfer_seconds':transferred-started,'total_seconds':time.perf_counter()-started,
        'status':job['status'],'result':job['result'],'metrics':job['metrics'],'job':job['id']}
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False))
    if job['status']!='COMPLETED':raise SystemExit(1)


if __name__=='__main__':main()
