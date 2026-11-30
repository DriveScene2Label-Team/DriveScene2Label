"""Briefly stop this project's cache and verify source fallback; always restart it."""
import json
from pathlib import Path
import subprocess
import time
import urllib.request
import uuid


def read(path):
    with urllib.request.urlopen('http://127.0.0.1:8088/api/data-catalog/' + path, timeout=10) as response:
        return json.load(response)


def main():
    container = 'drivescene-hybrid-redis-cache-1'
    before = read('datasets')
    result = {'scope': 'real cache outage; catalog reads fall back to RDS and new CLIP text still runs'}
    try:
        subprocess.run(['docker', 'stop', container], check=True, capture_output=True)
        started = time.perf_counter()
        assert read('datasets') == before
        result.update(catalog_equal=True, catalog_seconds=time.perf_counter()-started)
        code = "import json,sys,urllib.request; req=urllib.request.Request('http://127.0.0.1:8000/embedding/text',data=json.dumps({'text':sys.argv[1]}).encode(),headers={'Content-Type':'application/json'}); d=json.load(urllib.request.urlopen(req,timeout=20)); print(json.dumps({'dimension':d['dimension'],'valid':len(d['embedding'])==768}))"
        test = subprocess.run(['docker', 'exec', 'drivescene-hybrid-ai-server-1', 'python', '-c', code,
                               'A road with a vehicle. Outage check ' + uuid.uuid4().hex],
                              capture_output=True, text=True, check=True)
        result['ai'] = json.loads(test.stdout)
        result['catalog_cache'] = read('cache-status')
    finally:
        subprocess.run(['docker', 'start', container], check=True, capture_output=True)
    time.sleep(2.2)  # Let the bounded fallback circuit close after Redis is available again.
    assert read('datasets') == before
    assert read('datasets') == before
    result['recovered'] = True
    output = Path('.local/redis-serving/outage.json')
    output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
