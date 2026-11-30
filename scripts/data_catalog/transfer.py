"""Parallel immutable archive uploads, bounded retries, full S3 read-back integrity."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
import zipfile
from common import ROOT, EXPECTED_BUCKET, digest, json_bytes, read, safe_path, save
import requests


def transfer(plan_path, workers=4):
    if not 1<=workers<=8:raise ValueError('Use 1..8 transfer workers')
    plan=read(plan_path)
    if plan['bucket']!=EXPECTED_BUCKET:raise ValueError('Unexpected destination bucket')
    started=time.perf_counter()
    def one(item):
        key=item['dataset_key']; archive=item['archive']
        manifest=read(ROOT/'manifests'/f'{key}.json')
        record=next(a for a in manifest['archives'] if a['name']==archive)
        if item['key']!=record['s3_key']:raise ValueError('Signed destination differs from manifest')
        source=ROOT/'archives'/key/archive
        if digest(source)!=record['sha256']:raise ValueError('Prepared archive changed')
        destination=ROOT/'restored-archives'/key/archive;destination.parent.mkdir(parents=True,exist_ok=True)
        uploaded=time.perf_counter(); retries=0
        with requests.Session() as session:
            for attempt in range(3):
                try:
                    with source.open('rb') as body:
                        response=session.put(item['put_url'],data=body,headers=item['headers'],timeout=(10,120))
                    status=response.status_code;response.close()
                    if status in (200,412):break
                    if status not in (429,500,502,503,504):raise ValueError(f'Upload HTTP {status}')
                except (requests.ConnectionError,requests.Timeout):
                    if attempt==2:raise RuntimeError('S3 upload transport failed') from None
                if attempt==2:raise RuntimeError('S3 upload retry limit reached')
                retries+=1;time.sleep(.5*2**attempt)
            upload_seconds=time.perf_counter()-uploaded
            downloaded=time.perf_counter()
            for attempt in range(3):
                try:
                    with session.get(item['get_url'],stream=True,timeout=(10,120)) as response:
                        if response.status_code!=200:raise RuntimeError(f'Read-back HTTP {response.status_code}')
                        received=0
                        with destination.open('wb') as output:
                            for chunk in response.iter_content(1024*1024):
                                received+=len(chunk)
                                if received>record['size_bytes']:raise ValueError('Read-back exceeds manifest size')
                                output.write(chunk)
                    if received!=record['size_bytes'] or digest(destination)!=record['sha256']:raise ValueError('S3 round-trip hash mismatch')
                    break
                except (requests.ConnectionError,requests.Timeout):
                    if attempt==2:raise RuntimeError('S3 read-back transport failed') from None
                    retries+=1;time.sleep(.5*2**attempt)
        assets=[a for a in manifest['files'] if a['archive']==archive]
        with zipfile.ZipFile(destination) as source_zip:
            if len(source_zip.namelist())!=len(assets) or set(source_zip.namelist())!={a['path'] for a in assets}:raise ValueError('Archive member set mismatch')
            for asset in assets:
                target=safe_path(ROOT/'restored'/key,asset['path']);target.parent.mkdir(parents=True,exist_ok=True)
                data=source_zip.read(asset['path'])
                import hashlib
                if len(data)!=asset['size_bytes'] or hashlib.sha256(data).hexdigest()!=asset['sha256']:raise ValueError('Asset hash mismatch')
                target.write_bytes(data)
        result={'dataset_key':key,'name':archive,'s3_key':record['s3_key'],'sha256':record['sha256'],'bytes':record['size_bytes'],
                'upload_seconds':upload_seconds,'download_seconds':time.perf_counter()-downloaded,'retries':retries,'verified':True}
        print(json_bytes({'event':'archive_verified',**result}).decode(),flush=True)
        return result
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:results=list(pool.map(one,plan['objects']))
        elapsed=time.perf_counter()-started
        receipt={'bucket':EXPECTED_BUCKET,'workers':workers,'wall_seconds':elapsed,'total_bytes':sum(x['bytes'] for x in results),
                 'roundtrip_mib_per_second':sum(x['bytes'] for x in results)*2/elapsed/1024/1024,'archives':results}
        save(ROOT/'transfer-verified.json',receipt)
        return receipt
    finally:
        Path(plan_path).unlink(missing_ok=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--plan',type=Path,required=True);p.add_argument('--workers',type=int,default=4);a=p.parse_args()
    try: print(json_bytes(transfer(a.plan,a.workers)).decode())
    except Exception as error:
        # Signed request URLs must never appear in logs or exception tracebacks.
        print(json_bytes({'event':'transfer_failed','error_type':type(error).__name__}).decode());raise SystemExit(1) from None


if __name__=='__main__':main()
