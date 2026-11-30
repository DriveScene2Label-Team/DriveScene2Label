"""KITTI S3 round-trip, transactional RDS ingestion and read-back verification.

Credentials are loaded privately from the existing protected runtime file.
The tool never prints connection strings, passwords, or signed URLs.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import urllib.parse
import zipfile

from PIL import Image
import requests
from prepare import ROOT, save_json, sha256

sys.path.insert(0, str(ROOT / 'vendor'))

EXPECTED_HOST = 'ds2l-hybrid-database.c1quca8ggb9y.ap-northeast-2.rds.amazonaws.com'
EXPECTED_BUCKET = 'ds2l-189750306426-ap-northeast-2-data'
PUBLIC_TABLES = ('dataset', 'scene', 'sample', 'gt_annotation', 'auto_label_job', 'predicted_annotation')


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def connect(readonly=False):
    import psycopg
    from psycopg.rows import dict_row
    runtime = Path(os.environ['LOCALAPPDATA']) / 'DriveScene2Label/hybrid/compose.env'
    env = {}
    for line in runtime.read_text(encoding='utf-8-sig').splitlines():
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            env[key] = value.strip().strip("'\"")
    url = urllib.parse.urlparse(env['DB_URL'].removeprefix('jdbc:'))
    if url.hostname != EXPECTED_HOST or url.path != '/drivescene':
        raise ValueError('Unexpected database target')
    cert = ROOT / 'ap-northeast-2-bundle.pem'
    if not cert.exists():
        response = requests.get('https://truststore.pki.rds.amazonaws.com/ap-northeast-2/ap-northeast-2-bundle.pem', timeout=30)
        response.raise_for_status()
        if b'-----BEGIN CERTIFICATE-----' not in response.content:
            raise ValueError('Invalid RDS trust bundle')
        cert.parent.mkdir(parents=True, exist_ok=True)
        cert.write_bytes(response.content)
    return psycopg.connect(host=url.hostname, port=url.port or 5432, dbname='drivescene',
                          user=env['DB_USERNAME'], password=env['DB_PASSWORD'],
                          sslmode='verify-full', sslrootcert=os.path.relpath(cert, Path.cwd()), connect_timeout=12,
                          application_name='ds2l-kitti-ingest', row_factory=dict_row,
                          options='-c statement_timeout=60000 -c lock_timeout=10000'
                                  + (' -c default_transaction_read_only=on' if readonly else ''))


def calibration(text):
    result = {}
    expected = {'P0': 12, 'P1': 12, 'P2': 12, 'P3': 12, 'R0_rect': 9,
                'Tr_velo_to_cam': 12, 'Tr_imu_to_velo': 12}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, values = line.split(':', 1)
        numbers = [float(v) for v in values.split()]
        if key in result or key not in expected or len(numbers) != expected[key] or not all(map(math.isfinite, numbers)):
            raise ValueError(f'Invalid calibration field: {key}')
        result[key] = numbers
    if set(result) != set(expected):
        raise ValueError('Incomplete camera calibration')
    return result


def labels(text):
    result = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        values = raw.split()
        if len(values) != 15:
            raise ValueError(f'Expected 15 KITTI GT fields on line {line_number}')
        numbers = [float(v) for v in values[1:]]
        if not all(map(math.isfinite, numbers)):
            raise ValueError('Non-finite GT value')
        category = values[0]
        bbox = numbers[3:7]
        if bbox[2] < bbox[0] or bbox[3] < bbox[1]:
            raise ValueError('Invalid 2D box')
        ignored = category == 'DontCare'
        hwl, xyz = numbers[7:10], numbers[10:13]
        if not ignored and (min(hwl) <= 0 or xyz[2] <= 0):
            raise ValueError('Invalid 3D box dimensions/depth')
        result.append({
            'source_line': line_number, 'annotation_kind': 'IGNORE_2D' if ignored else 'BOX_3D',
            'category': category, 'truncated': numbers[0], 'occluded': int(values[2]), 'alpha': numbers[2],
            'bbox_xyxy': bbox, 'dimensions_hwl': None if ignored else hwl,
            'bottom_center_xyz': None if ignored else xyz,
            'geometric_center_xyz': None if ignored else [xyz[0], xyz[1] - hwl[0] / 2, xyz[2]],
            'rotation_y': None if ignored else numbers[13], 'raw_line': raw,
        })
    return result


def verify_archive(bundle, prepared, destination):
    if sha256(bundle.read_bytes()) != prepared['bundle_sha256']:
        raise ValueError('S3 archive SHA-256 mismatch')
    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        expected = {'manifest.json', *[entry['path'] for entry in manifest['members']]}
        if len(archive.namelist()) != len(expected) or set(archive.namelist()) != expected:
            raise ValueError('Archive member set mismatch')
        for entry in manifest['members']:
            path = (destination / entry['path']).resolve()
            if not path.is_relative_to(destination.resolve()):
                raise ValueError('Unsafe archive member')
            data = archive.read(entry['path'])
            if len(data) != entry['size_bytes'] or sha256(data) != entry['sha256']:
                raise ValueError('S3 asset SHA-256 mismatch')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        save_json(destination / 'manifest.json', manifest)
    return manifest


def transfer(url_file):
    prepared = load_json(ROOT / 'prepared.json')
    config = load_json(url_file)
    if config['bucket'] != EXPECTED_BUCKET or not config['key'].startswith('datasets/kitti/'):
        raise ValueError('Unexpected S3 destination')
    original = Path(prepared['bundle'])
    if sha256(original.read_bytes()) != prepared['bundle_sha256']:
        raise ValueError('Local archive changed after preparation')
    try:
        if config.get('put_url'):
            with original.open('rb') as body:
                response = requests.put(config['put_url'], data=body, headers=config.get('headers', {}), timeout=180)
            if response.status_code not in (200, 412):
                raise RuntimeError(f'S3 upload failed: HTTP {response.status_code}')
        response = requests.get(config['get_url'], timeout=180, stream=True)
        if response.status_code != 200:
            raise RuntimeError(f'S3 download failed: HTTP {response.status_code}')
        restored = ROOT / 's3-roundtrip.zip'
        with response, restored.open('wb') as output:
            for chunk in response.iter_content(1024 * 1024):
                output.write(chunk)
        destination = ROOT / 'restored' / prepared['dataset_key']
        manifest = verify_archive(restored, prepared, destination)
        receipt = {**prepared, 's3_bucket': config['bucket'], 's3_key': config['key'],
                   'restored_directory': str(destination), 'verified_assets': len(manifest['members']),
                   's3_roundtrip_sha256_match': True}
        save_json(ROOT / 's3-roundtrip.json', receipt)
        print(json.dumps(receipt), flush=True)
    finally:
        Path(url_file).unlink(missing_ok=True)


def source_frames(receipt):
    root = Path(receipt['restored_directory'])
    manifest = load_json(root / 'manifest.json')
    frames = []
    for source_id in manifest['frame_ids']:
        with Image.open(root / f'training/image_2/{source_id}.png') as image:
            width, height = image.size
        frames.append({'source_frame_id': source_id, 'image_width': width, 'image_height': height,
                       'calibration': calibration((root / f'training/calib/{source_id}.txt').read_text()),
                       'annotations': labels((root / f'training/label_2/{source_id}.txt').read_text()),
                       'assets': [entry for entry in manifest['members'] if entry['frame_id'] == source_id]})
    return manifest, frames


def public_counts(conn):
    # Names are a fixed internal allowlist; no user-provided SQL identifiers.
    return {table: conn.execute(f'SELECT count(*) AS n FROM public.{table}').fetchone()['n'] for table in PUBLIC_TABLES}


def preflight():
    with connect() as conn:
        result = {'database': conn.execute('SELECT current_database() AS name').fetchone()['name'],
                  'tls': conn.execute('SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone(),
                  'public_counts': public_counts(conn),
                  'schema_exists': conn.execute("SELECT to_regclass('public.camera_schema_migration') IS NOT NULL AS yes").fetchone()['yes']}
    save_json(ROOT / 'db-preflight.json', result)
    print(json.dumps(result), flush=True)


def migrate(conn):
    sql = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
    checksum = sha256(sql.encode())
    exists = conn.execute("SELECT to_regclass('public.camera_schema_migration') IS NOT NULL AS yes").fetchone()['yes']
    if exists:
        row = conn.execute('SELECT checksum FROM public.camera_schema_migration WHERE version=1').fetchone()
        if not row or row['checksum'] != checksum:
            raise ValueError('Camera schema migration checksum conflict')
        return False
    conn.execute(sql)
    conn.execute('INSERT INTO public.camera_schema_migration(version,checksum) VALUES (1,%s)', (checksum,))
    return True


def ingest():
    from psycopg.types.json import Jsonb
    receipt = load_json(ROOT / 's3-roundtrip.json')
    # Re-verify the downloaded package before applying any DB mutation.
    verify_archive(ROOT / 's3-roundtrip.zip', receipt, Path(receipt['restored_directory']))
    manifest, frames = source_frames(receipt)
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ds2l-camera-catalog-ingestion'))")
        before = public_counts(conn)
        migrated = migrate(conn)
        existing = conn.execute('SELECT id,archive_sha256 FROM public.camera_dataset WHERE dataset_key=%s',
                                (receipt['dataset_key'],)).fetchone()
        created = existing is None
        if existing:
            if existing['archive_sha256'] != receipt['bundle_sha256']:
                raise ValueError('Existing dataset differs; use a new dataset key')
            dataset_id = existing['id']
        else:
            dataset_id = conn.execute('''INSERT INTO public.camera_dataset
                (dataset_key,dataset_type,source_split,selection_description,source_url,s3_bucket,s3_key,
                 archive_sha256,archive_bytes,manifest) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                (manifest['dataset_key'],manifest['dataset_type'],manifest['source_split'],manifest['selection'],
                 manifest['source_homepage'],receipt['s3_bucket'],receipt['s3_key'],receipt['bundle_sha256'],
                 receipt['bundle_size'],Jsonb(manifest))).fetchone()['id']
            columns = ('source_line','annotation_kind','category','truncated','occluded','alpha','bbox_xyxy',
                       'dimensions_hwl','bottom_center_xyz','geometric_center_xyz','rotation_y','raw_line')
            for frame in frames:
                frame_id = conn.execute('''INSERT INTO public.camera_frame
                    (dataset_id,source_frame_id,image_width,image_height,calibration)
                    VALUES (%s,%s,%s,%s,%s) RETURNING id''',
                    (dataset_id,frame['source_frame_id'],frame['image_width'],frame['image_height'],
                     Jsonb(frame['calibration']))).fetchone()['id']
                with conn.cursor() as cur:
                    cur.executemany('''INSERT INTO public.camera_asset
                        (frame_id,kind,archive_member,sha256,size_bytes) VALUES (%s,%s,%s,%s,%s)''',
                        [(frame_id,a['kind'],a['path'],a['sha256'],a['size_bytes']) for a in frame['assets']])
                    cur.executemany(f'''INSERT INTO public.camera_annotation_gt
                        (frame_id,{','.join(columns)}) VALUES ({','.join(['%s'] * 13)})''',
                        [(frame_id,*[a[c] for c in columns]) for a in frame['annotations']])
        after = public_counts(conn)
        if before != after:
            raise RuntimeError('Public catalog changed during ingestion; transaction rolled back')
    result = {'dataset_id': dataset_id, 'created': created, 'migration_applied': migrated,
              'public_counts_before': before, 'public_counts_after': after}
    save_json(ROOT / ('ingest-created.json' if created else 'ingest-repeated.json'), result)
    print(json.dumps(result), flush=True)
    verify()


def verify():
    receipt = load_json(ROOT / 's3-roundtrip.json')
    manifest, source = source_frames(receipt)
    with connect() as conn:
        dataset = conn.execute('SELECT * FROM public.camera_dataset WHERE dataset_key=%s', (manifest['dataset_key'],)).fetchone()
        if dataset is None or dataset['archive_sha256'] != receipt['bundle_sha256'] or dataset['manifest'] != manifest:
            raise ValueError('Dataset metadata round-trip mismatch')
        actual = conn.execute('SELECT * FROM public.camera_frame WHERE dataset_id=%s ORDER BY source_frame_id', (dataset['id'],)).fetchall()
        if len(actual) != len(source):
            raise ValueError('Frame count mismatch')
        counts = Counter()
        for expected, frame in zip(source, actual):
            for field in ('source_frame_id','image_width','image_height','calibration'):
                if frame[field] != expected[field]:
                    raise ValueError(f'Frame round-trip mismatch: {field}')
            assets = conn.execute('SELECT * FROM public.camera_asset WHERE frame_id=%s ORDER BY kind', (frame['id'],)).fetchall()
            if len(assets) != 3:
                raise ValueError('Asset count mismatch')
            for asset, entry in zip(assets, sorted(expected['assets'],key=lambda a:a['kind'])):
                if (asset['kind'],asset['archive_member'],asset['sha256'],asset['size_bytes']) != (entry['kind'],entry['path'],entry['sha256'],entry['size_bytes']):
                    raise ValueError('Asset metadata round-trip mismatch')
            rows = conn.execute('SELECT * FROM public.camera_annotation_gt WHERE frame_id=%s ORDER BY source_line', (frame['id'],)).fetchall()
            if len(rows) != len(expected['annotations']):
                raise ValueError('Annotation count mismatch')
            for row, annotation in zip(rows,expected['annotations']):
                if any(row[k] != value for k,value in annotation.items()):
                    raise ValueError('Annotation numeric/raw round-trip mismatch')
                counts[row['annotation_kind']] += 1
                if row['annotation_kind'] == 'BOX_3D':
                    counts['category:' + row['category']] += 1
        tls = conn.execute('SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone()
    result = {'dataset_id':dataset['id'],'dataset_key':manifest['dataset_key'], 'frames':len(actual),
              'assets':len(actual)*3,'box_3d':counts['BOX_3D'],'ignore_2d':counts['IGNORE_2D'],
              'categories':{k.removeprefix('category:'):v for k,v in counts.items() if k.startswith('category:')},
              'all_calibration_and_annotation_values_equal':True,'tls':tls,
              's3_bucket':dataset['s3_bucket'],'s3_key':dataset['s3_key']}
    save_json(ROOT / 'verification.json',result)
    print(json.dumps(result),flush=True)
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['transfer','preflight','ingest','verify'])
    parser.add_argument('--urls',type=Path)
    args=parser.parse_args()
    if args.action=='transfer':
        transfer(args.urls)
    else:
        globals()[args.action]()
