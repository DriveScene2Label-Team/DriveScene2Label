"""Read-only local-cache HTTP observations; does not pretend to flush the OS page cache."""
import hashlib
import json
from pathlib import Path
import statistics
import time
import requests

ROOT=Path(__file__).resolve().parents[2]/'.local/data-catalog'


def main():
    base='http://127.0.0.1:5173'
    report={'scope':'Existing disk cache, three repeated HTTP requests; RDS queried on every HTTP call. OS/browser cold cache not simulated.','cases':{}}
    with requests.Session() as session:
        detail=session.get(base+'/api/data-catalog/datasets/catalog-2',timeout=20).json()
        image=detail['frames'][0]['image_url']
        for name,url in [('dataset_list','/api/data-catalog/datasets'),('camera_image',image)]:
            values=[]
            for _ in range(3):
                started=time.perf_counter()
                response=session.get(base+url,timeout=20);response.raise_for_status()
                body=response.content
                values.append({'seconds':time.perf_counter()-started,'bytes':len(body),'sha256':hashlib.sha256(body).hexdigest()})
            report['cases'][name]={'runs':values,'median_seconds':statistics.median(r['seconds'] for r in values)}
    report['disk_bytes']={name:sum(p.stat().st_size for p in (ROOT/name).rglob('*') if p.is_file()) for name in ['datasets','archives','restored','restored-archives','uploads']}
    (ROOT/'cache-observations.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':main()
