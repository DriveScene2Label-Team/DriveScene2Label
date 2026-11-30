"""Local resumable upload jobs. Source of truth is S3 + RDS, never browser cache."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
import weakref

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError, BotoCoreError
import requests

from common import ROOT, EXPECTED_BUCKET, connect, digest, json_bytes, read, save
from ingest import ingest, migrate
from upload_adapters import extract, detect, inspect, nuscenes_hint, InvalidUpload
from s3_checksums import encoded_sha256, multipart_sha256, verify_checksum

CHUNK_BYTES = 4_000_000
MAX_BYTES = 5_000_000_000
JOBS = ROOT / 'uploads'
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix='catalog-upload')
LOCK = threading.RLock()
DATASET_LOCKS = weakref.WeakValueDictionary()


def db():
    JOBS.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(JOBS / 'jobs.sqlite', timeout=20)
    connection.row_factory = sqlite3.Row
    return connection


def initialize():
    with closing(db()) as connection, connection:
        connection.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        for row in connection.execute('SELECT id,body FROM jobs'):
            job = json.loads(row['body'])
            if job['status'] in ('PROCESSING', 'QUEUED'):
                job.update(status='FAILED', error='서버가 재시작되었습니다. 같은 파일로 다시 시도해 주세요.')
                connection.execute('UPDATE jobs SET body=? WHERE id=?', (json_bytes(job).decode(), row['id']))


def status(ident):
    if not re.fullmatch(r'[0-9a-f]{32}', ident):
        raise InvalidUpload('유효하지 않은 업로드 ID입니다.')
    with closing(db()) as connection:
        row = connection.execute('SELECT body FROM jobs WHERE id=?', (ident,)).fetchone()
    if row is None:
        raise FileNotFoundError('업로드 세션이 없습니다.')
    return json.loads(row['body'])


def update(ident, **values):
    with LOCK:
        job = status(ident)
        job.update(values, updated_at=time.time())
        with closing(db()) as connection, connection:
            connection.execute('UPDATE jobs SET body=? WHERE id=?', (json_bytes(job).decode(), ident))
        return job


def create(filename, size):
    if not isinstance(filename, str) or len(filename) > 255 or not re.search(r'\.(zip|tgz|tar\.gz)$', filename, re.I):
        raise InvalidUpload('ZIP, TGZ 또는 TAR.GZ 파일을 선택해 주세요.')
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_BYTES:
        raise InvalidUpload('압축 파일은 5GB 이하만 지원합니다.')
    JOBS.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(JOBS).free
    required_bytes = 2 * size + 9 * 1024**3
    if free_bytes < required_bytes:
        raise InvalidUpload(f'로컬 디스크 여유가 부족합니다. 현재 {free_bytes / 1024**3:.2f}GiB, '
                            f'필요 {required_bytes / 1024**3:.2f}GiB '
                            '(압축 파일 크기 × 2 + 9GiB). 공간을 확보한 뒤 다시 시도해 주세요.')
    with LOCK, closing(db()) as connection, connection:
        pending = [json.loads(r[0]) for r in connection.execute('SELECT body FROM jobs')]
        if sum(j['status'] not in ('COMPLETED', 'FAILED') for j in pending) >= 4:
            raise InvalidUpload('진행 중인 업로드가 4개입니다. 기존 업로드가 끝난 뒤 시도해 주세요.')
        ident = uuid.uuid4().hex
        job = dict(id=ident, filename=Path(filename).name, size_bytes=size, chunk_bytes=CHUNK_BYTES,
                   status='RECEIVING', phase='전송 대기', parts={}, received_bytes=0, family=None,
                   error=None, result=None, metrics={}, created_at=time.time(), updated_at=time.time())
        (JOBS / ident).mkdir()
        connection.execute('INSERT INTO jobs VALUES(?,?)', (ident, json_bytes(job).decode()))
    return job


def part(ident, index, body, expected_hash):
    actual_hash = hashlib.sha256(body).hexdigest()
    if actual_hash != expected_hash:
        raise InvalidUpload('전송 조각의 SHA-256이 일치하지 않습니다.')
    with LOCK:
        job = status(ident)
        expected_size = min(CHUNK_BYTES, job['size_bytes'] - index * CHUNK_BYTES)
        if job['status'] != 'RECEIVING' or index < 0 or expected_size <= 0 or len(body) != expected_size:
            raise InvalidUpload('파일 조각의 위치·크기 또는 업로드 상태가 잘못되었습니다.')
        previous = job['parts'].get(str(index))
        if previous and previous != actual_hash:
            raise InvalidUpload('이미 전송한 파일과 내용이 다릅니다. 새 업로드로 시작해 주세요.')
        destination = JOBS / ident / f'{index}.part'
        if not previous:
            staging = destination.with_suffix('.tmp')
            with staging.open('wb') as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            staging.replace(destination)
            job['parts'][str(index)] = actual_hash
            job = update(ident, parts=job['parts'], received_bytes=job['received_bytes'] + len(body))
        return job


def submit(ident):
    with LOCK:
        job = status(ident)
        if job['status'] in ('QUEUED', 'PROCESSING', 'COMPLETED'):
            return job
        if job['received_bytes'] != job['size_bytes']:
            raise InvalidUpload('파일 전송이 아직 완료되지 않았습니다.')
        job = update(ident, status='QUEUED', phase='처리 대기', error=None)
        POOL.submit(process, ident)
        return job


def s3_client():
    # Existing one-hour S3-only role; reload for every job so refreshed credentials take effect.
    session_file = Path(os.environ.get('DS2L_S3_SESSION_FILE', str(Path(os.environ['LOCALAPPDATA']) / 'DriveScene2Label/hybrid/aws/session.json')))
    config = Config(connect_timeout=10, read_timeout=120, retries={'mode': 'standard', 'total_max_attempts': 3}, max_pool_connections=8)
    if session_file.exists():
        credentials = read(session_file)
        expires = datetime.fromisoformat(credentials['Expiration'].replace('Z', '+00:00'))
        if expires <= datetime.now(timezone.utc):
            raise InvalidUpload('로컬 S3 인증이 만료되었습니다. AWS 로그인·S3 세션을 갱신한 뒤 같은 파일로 재시도해 주세요.')
        return boto3.client('s3', region_name='ap-northeast-2', config=config,
                            aws_access_key_id=credentials['AccessKeyId'], aws_secret_access_key=credentials['SecretAccessKey'],
                            aws_session_token=credentials['SessionToken'])
    return boto3.client('s3', region_name='ap-northeast-2', config=config)


def pack(spec, directory):
    groups, group, size = [], [], 0
    for item in sorted(spec['files'], key=lambda a: a['path']):
        if group and size + item['size_bytes'] > 16 * 1024**2:
            groups.append(group)
            group, size = [], 0
        group.append(item)
        size += item['size_bytes']
    if group:
        groups.append(group)
    archives = []
    for index, items in enumerate(groups):
        name = f'part-{index:04d}.zip'
        destination = ROOT / 'archives' / spec['dataset_key'] / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, 'w', zipfile.ZIP_STORED) as archive:
            for item in items:
                info = zipfile.ZipInfo(item['path'], date_time=(2026, 1, 1, 0, 0, 0))
                info.external_attr = 0o600 << 16
                with archive.open(info, 'w') as output, (directory / item['path']).open('rb') as source:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                item['archive'] = name
        checksum = digest(destination)
        archives.append(dict(name=name, sha256=checksum, size_bytes=destination.stat().st_size,
                             s3_key=f'uploads/catalog/{spec["dataset_key"]}/{checksum}/{name}'))
    spec.update(archives=archives, format_version=1)
    path = ROOT / 'manifests' / f'{spec["dataset_key"]}.json'
    save(path, spec)
    return path


def store(spec, workers=4, part_mib=16):
    if not 1 <= workers <= 8 or part_mib not in (16, 32):
        raise ValueError('Use 1..8 S3 workers and 16 or 32 MiB parts')
    client = s3_client()
    key = spec['dataset_key']
    def upload_one(item):
        source = ROOT / 'archives' / key / item['name']
        started = time.perf_counter()
        reused = False
        # Content-addressed keys make retries immutable in meaning; small shards also use a conditional PUT.
        if item['size_bytes'] < 64 * 1024**2:
            expected_checksum = encoded_sha256(item['sha256'])
            checksum_type = 'FULL_OBJECT'
            try:
                with source.open('rb') as body:
                    client.put_object(Bucket=EXPECTED_BUCKET, Key=item['s3_key'], Body=body,
                                      ContentType='application/zip', IfNoneMatch='*',
                                      ChecksumAlgorithm='SHA256', ChecksumSHA256=expected_checksum)
            except ClientError as error:
                if error.response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 412:
                    raise
                reused = True
        else:
            expected_checksum = multipart_sha256(source, item['sha256'], part_mib * 1024**2)
            checksum_type = 'COMPOSITE'
            client.upload_file(str(source), EXPECTED_BUCKET, item['s3_key'],
                ExtraArgs={'ContentType': 'application/zip', 'ChecksumAlgorithm': 'SHA256', 'ChecksumType': 'COMPOSITE'},
                Config=TransferConfig(multipart_threshold=64*1024**2, multipart_chunksize=part_mib*1024**2,
                                      max_concurrency=workers, preferred_transfer_client='classic'))
        return dict(item, upload_seconds=time.perf_counter()-started, expected_checksum=expected_checksum,
                    checksum_type=checksum_type, reused=reused)
    def verify_one(item):
        started = time.perf_counter()
        verification = verify_checksum(client, EXPECTED_BUCKET, item, item['expected_checksum'],
                                       item['checksum_type'], allow_legacy=item['reused'])
        return dict(dataset_key=key, name=item['name'], sha256=item['sha256'], s3_key=item['s3_key'], verified=True,
                    upload_seconds=item['upload_seconds'], verify_seconds=time.perf_counter()-started, **verification)
    started = time.perf_counter()
    try:
        small = [item for item in spec['archives'] if item['size_bytes'] < 64 * 1024**2]
        large = [item for item in spec['archives'] if item['size_bytes'] >= 64 * 1024**2]
        # Parallel small objects OR one multipart object: do not multiply outer and SDK concurrency.
        with ThreadPoolExecutor(max_workers=workers) as pool:
            uploaded = list(pool.map(upload_one, small))
            uploaded.extend(upload_one(item) for item in large)
            upload_seconds = time.perf_counter()-started
            verify_start = time.perf_counter()
            archives = list(pool.map(verify_one, uploaded))
            verify_seconds = time.perf_counter()-verify_start
    finally:
        client.close()
    return dict(bucket=EXPECTED_BUCKET, workers=workers, part_mib=part_mib, archives=archives, wall_seconds=time.perf_counter()-started,
                upload_seconds=upload_seconds, verify_seconds=verify_seconds)


def nuscenes(ident, archive):
    """Feed the already validated upload to the existing durable nuScenes importer."""
    base = 'http://127.0.0.1:8080/api/dataset-uploads/sessions'
    job = status(ident)
    def call(method, url, **kw):
        response = requests.request(method, url, timeout=(10, 120), **kw)
        if not response.ok:
            raise InvalidUpload(f'nuScenes 적재 서버 응답 오류(HTTP {response.status_code}). 기존 업로드 처리기·S3 인증을 확인해 주세요.')
        return response.json()
    session_id = job.get('nuscenes_session')
    if session_id:
        session = call('GET', base+'/'+session_id)
    else:
        session = call('POST', base, json={'filename': job['filename'], 'sizeBytes': job['size_bytes']})
        update(ident, nuscenes_session=session['id'])
    if not session['workerEnabled'] and session['status'] != 'COMPLETED':
        raise InvalidUpload('nuScenes 업로드 처리 작업자가 꺼져 있습니다.')
    if session['status'] == 'RECEIVING':
        with archive.open('rb') as source:
            source.seek(session['receivedBytes'])
            for offset in range(session['receivedBytes'], job['size_bytes'], session['chunkBytes']):
                call('POST', f'{base}/{session["id"]}/parts?offset={offset}', data=source.read(session['chunkBytes']), headers={'Content-Type':'application/octet-stream'})
    if session['status'] in ('RECEIVING', 'FAILED'):
        session = call('POST', f'{base}/{session["id"]}/complete')
    deadline = time.monotonic() + 3600
    while session['status'] in ('QUEUED', 'PROCESSING'):
        if time.monotonic() > deadline:
            raise InvalidUpload('nuScenes 적재 대기 시간이 초과되었습니다. 같은 파일 재시도로 기존 작업을 확인할 수 있습니다.')
        time.sleep(1)
        session = call('GET', f'{base}/{session["id"]}')
    if session['status'] != 'COMPLETED':
        raise InvalidUpload(session.get('errorMessage') or 'nuScenes 적재에 실패했습니다.')
    return dict(catalog_id=f'nuscenes-{session["datasetId"]}', family='NUSCENES', scene_count=session['sceneCount'], created=True)


def process(ident):
    started = time.perf_counter()
    metrics = {}
    stage = JOBS / ident / 'expanded'
    dataset_lock = None
    try:
        job = update(ident, status='PROCESSING', phase='파일 검증·형식 판별')
        archive = JOBS / ident / 'source.archive'
        if not archive.exists():
            temporary = archive.with_suffix('.tmp')
            with temporary.open('wb') as output:
                for index in range((job['size_bytes']+CHUNK_BYTES-1)//CHUNK_BYTES):
                    source = JOBS / ident / f'{index}.part'
                    if digest(source) != job['parts'].get(str(index)):
                        raise InvalidUpload('보관 중인 파일 조각이 변경되었습니다. 새 업로드로 시작해 주세요.')
                    with source.open('rb') as part_file:
                        shutil.copyfileobj(part_file, output, 1024*1024)
            temporary.replace(archive)
            for source in (JOBS / ident).glob('*.part'):
                source.unlink()
        if archive.stat().st_size != job['size_bytes']:
            raise InvalidUpload('전송 파일 크기가 다릅니다.')
        source_sha = digest(archive)
        if job.get('assembled_sha256') and job['assembled_sha256'] != source_sha:
            raise InvalidUpload('보관 중인 업로드 원본이 변경되었습니다. 새 업로드로 시작해 주세요.')
        update(ident, assembled_sha256=source_sha)
        if stage.exists():
            shutil.rmtree(stage)  # Fixed child of the validated job UUID, never a user path.
        if nuscenes_hint(archive):
            family, spec = 'NUSCENES', None
        else:
            paths = extract(archive, stage)
            family = detect(paths)
            spec = inspect(stage, paths, family)
        metrics['validation_seconds'] = time.perf_counter()-started
        update(ident, family=family, phase=f'{family} DB 매칭 확인', metrics=metrics)
        if family == 'NUSCENES':
            t = time.perf_counter()
            with closing(db()) as connection:
                candidates = [json.loads(r[0]) for r in connection.execute('SELECT body FROM jobs WHERE id<>?',(ident,))]
            previous = next((j for j in candidates if j['status']=='COMPLETED' and j.get('assembled_sha256')==source_sha and j.get('family')=='NUSCENES'),None)
            if previous:
                result = dict(previous['result'], created=False)
                metrics['deduplicated'] = True
            else:
                result = nuscenes(ident, archive)
            metrics['nuscenes_import_seconds'] = time.perf_counter()-t
        else:
            with LOCK:
                dataset_lock = DATASET_LOCKS.get(spec['dataset_key'])
                if dataset_lock is None:
                    dataset_lock = threading.Lock()
                    DATASET_LOCKS[spec['dataset_key']] = dataset_lock
            dataset_lock.acquire()
            # Same native files map to one immutable dataset even when re-zipped or retried.
            with connect(readonly=True) as connection:
                previous = connection.execute('SELECT id FROM data_catalog_dataset WHERE dataset_key=%s', (spec['dataset_key'],)).fetchone()
                if previous is None:
                    signature = sorted((a['path'],a['sha256'],a['size_bytes']) for a in spec['files'])
                    for candidate in connection.execute('SELECT id,manifest FROM data_catalog_dataset WHERE family=%s AND status=%s',(family,'READY')):
                        if sorted((a['path'],a['sha256'],a['size_bytes']) for a in candidate['manifest']['files']) == signature:
                            previous = candidate
                            break
            if previous:
                result = dict(catalog_id=f'catalog-{previous["id"]}', family=family, frame_count=len(spec['frames']), created=False)
                metrics['deduplicated'] = True
            else:
                update(ident, phase='S3 병렬 저장·해시 검증')
                manifest_path = pack(spec, stage)
                receipt = store(spec)
                metrics.update(s3_store_verify_seconds=receipt['wall_seconds'], s3_upload_seconds=receipt['upload_seconds'],
                               s3_verify_seconds=receipt['verify_seconds'], s3_archives=receipt['archives'],
                               s3_verified_download_bytes=sum(a['verified_download_bytes'] for a in receipt['archives']))
                destination = ROOT / 'restored' / spec['dataset_key']
                destination.parent.mkdir(parents=True, exist_ok=True)
                # Per-dataset DB lock handles simultaneous identical uploads. Existing cache is verified by ingest.
                if not destination.exists():
                    try:
                        stage.rename(destination)
                    except FileExistsError:
                        pass
                update(ident, phase='RDS 데이터셋·파일·라벨 등록', metrics=metrics)
                t = time.perf_counter()
                ingested = ingest(manifest_path, receipt)
                metrics['database_seconds'] = time.perf_counter()-t
                result = dict(catalog_id=f'catalog-{ingested["id"]}', family=family, frame_count=len(spec['frames']), created=ingested['created'])
        metrics['processing_seconds'] = time.perf_counter()-started
        metrics['source_sha256'] = source_sha
        from cache_store import CACHE
        CACHE.invalidate()  # After the RDS commit, before the UI observes completion.
        update(ident, status='COMPLETED', phase='등록 완료', result=result, metrics=metrics)
        # The verified S3 copy and canonical local cache remain; incoming upload scratch is no longer needed.
        archive.unlink(missing_ok=True)
        if stage.exists():
            shutil.rmtree(stage)
    except Exception as error:
        metrics['processing_seconds'] = time.perf_counter()-started
        message = str(error) if isinstance(error, InvalidUpload) else '파일 처리에 실패했습니다. S3 인증·RDS 연결·파일 구조를 확인한 뒤 같은 파일로 재시도해 주세요.'
        update(ident, status='FAILED', phase='처리 실패', error=message, metrics=metrics)
        import traceback
        print(json_bytes({'event':'catalog_upload_failed', 'id':ident, 'error_type':type(error).__name__,
            'stack':[(Path(f.filename).name,f.lineno,f.name) for f in traceback.extract_tb(error.__traceback__)]}).decode(), flush=True)
    finally:
        if dataset_lock is not None:
            dataset_lock.release()


def client_metrics(ident, values):
    metrics = {key: values[key] for key in ('total_seconds','transfer_seconds','processing_wait_seconds','sent_bytes','reused_bytes')
               if isinstance(values.get(key), (int, float)) and 0 <= values[key] <= 5_000_000_000}
    return update(ident, client_metrics=metrics)


def handle(handler):
    from urllib.parse import urlsplit
    path = urlsplit(handler.path).path
    if not path.startswith('/api/data-catalog/uploads'):
        return False
    try:
        if handler.command == 'GET':
            match = re.fullmatch(r'/api/data-catalog/uploads/([0-9a-f]{32})', path)
            if not match:
                raise FileNotFoundError()
            value = status(match[1])
        else:
            # JSON/octet-stream + exact local origin prevents cross-site form submission into the local importer.
            if handler.headers.get('Origin') not in ('http://127.0.0.1:5173','http://localhost:5173','http://127.0.0.1:4173','http://localhost:4173'):
                handler.send_json(403, {'error':'허용된 로컬 앱에서 업로드해 주세요.'})
                return True
            content_type = handler.headers.get('Content-Type', '').split(';')[0]
            length = int(handler.headers.get('Content-Length', '0'))
            part_match = re.fullmatch(r'/api/data-catalog/uploads/([0-9a-f]{32})/parts/(\d+)', path)
            if part_match:
                if content_type != 'application/octet-stream' or not 0 < length <= CHUNK_BYTES:
                    raise InvalidUpload('파일 조각의 형식·크기가 올바르지 않습니다.')
                value = part(part_match[1], int(part_match[2]), handler.rfile.read(length), handler.headers.get('X-Chunk-SHA256'))
            else:
                if content_type != 'application/json' or not 0 <= length <= 16384:
                    raise InvalidUpload('올바른 JSON 요청이 필요합니다.')
                body = json.loads(handler.rfile.read(length) or b'{}')
                if path == '/api/data-catalog/uploads':
                    value = create(body.get('filename'), body.get('size_bytes'))
                else:
                    match = re.fullmatch(r'/api/data-catalog/uploads/([0-9a-f]{32})/(complete|metrics)', path)
                    if not match:
                        raise FileNotFoundError()
                    value = submit(match[1]) if match[2] == 'complete' else client_metrics(match[1], body)
        handler.send_json(200, value)
    except FileNotFoundError:
        handler.send_json(404, {'error':'업로드 세션을 찾을 수 없습니다.'})
    except (InvalidUpload, ValueError, TypeError):
        import sys
        error = sys.exception()
        handler.send_json(400, {'error':str(error) if isinstance(error, InvalidUpload) else '올바르지 않은 요청입니다.'})
    except Exception as error:
        print(json_bytes({'event':'catalog_upload_request_failed','error_type':type(error).__name__}).decode(), flush=True)
        handler.send_json(503, {'error':'업로드 서버에 연결할 수 없습니다. 잠시 후 재시도해 주세요.'})
    return True
