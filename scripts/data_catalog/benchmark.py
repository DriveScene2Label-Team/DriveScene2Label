"""Read-only S3 concurrency comparison and rollback-only RDS COPY comparison."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import statistics
import time
import requests
from common import ROOT, connect, json_bytes, read, save
from psycopg.types.json import Jsonb


def database_comparison():
    manifest=read(ROOT/'manifests/a2d2-front-center-first-016.json')
    annotations=[a['payload'] for f in manifest['frames'] for a in f['annotations']]
    rows=[(i,Jsonb(annotations[i%len(annotations)])) for i in range(512)]
    cases=[]
    with connect() as conn:
        conn.execute('CREATE TEMP TABLE catalog_copy_benchmark (id INTEGER PRIMARY KEY, payload JSONB NOT NULL) ON COMMIT DROP')
        for mode in ['executemany','copy','copy','executemany']:
            conn.execute('TRUNCATE catalog_copy_benchmark')
            start=time.perf_counter()
            with conn.cursor() as cursor:
                if mode=='copy':
                    with cursor.copy('COPY catalog_copy_benchmark(id,payload) FROM STDIN') as stream:
                        for row in rows:stream.write_row(row)
                else:cursor.executemany('INSERT INTO catalog_copy_benchmark(id,payload) VALUES(%s,%s)',rows)
            elapsed=time.perf_counter()-start
            actual=conn.execute('SELECT id,payload FROM catalog_copy_benchmark ORDER BY id').fetchall()
            if [(r['id'],r['payload']) for r in actual]!=[(i,annotations[i%len(annotations)]) for i in range(512)]:raise ValueError('Database benchmark row mismatch')
            cases.append({'method':mode,'rows':len(rows),'seconds':elapsed})
        conn.rollback()
    return {'cases':cases,'median_seconds':{m:statistics.median(c['seconds'] for c in cases if c['method']==m) for m in ('executemany','copy')},
            'scope':'512 native annotation JSON rows; same TLS connection; temp table; excludes connection, foreign keys and commit; all rolled back'}


def download_comparison(path):
    plan=read(path);cases=[]
    def one(item):
        h=hashlib.sha256();size=0
        with requests.get(item['url'],stream=True,timeout=(10,120)) as response:
            if response.status_code!=200:raise ValueError(f'S3 HTTP {response.status_code}')
            for block in response.iter_content(1024*1024):
                size+=len(block)
                if size>item['bytes']:raise ValueError('Unexpected body length')
                h.update(block)
        if size!=item['bytes'] or h.hexdigest()!=item['sha256']:raise ValueError('Benchmark S3 hash mismatch')
        return size
    try:
        for workers in [1,4,4,1]:
            start=time.perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool:total=sum(pool.map(one,plan['objects']))
            elapsed=time.perf_counter()-start
            cases.append({'workers':workers,'bytes':total,'seconds':elapsed,'mib_per_second':total/elapsed/1024/1024})
        return {'cases':cases,'median_seconds':{str(w):statistics.median(c['seconds'] for c in cases if c['workers']==w) for w in (1,4)},
                'scope':'same six stored archives; full GET plus SHA-256; no S3 mutations; download comparison only'}
    finally:Path(path).unlink(missing_ok=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--download-plan',type=Path);a=p.parse_args()
    result={'database':database_comparison()}
    if a.download_plan:result['s3_download']=download_comparison(a.download_plan)
    save(ROOT/'performance.json',result);print(json_bytes(result).decode())


if __name__=='__main__':main()
