"""Atomic COPY ingestion, immutable manifests and repeat-safe registry migrations."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import time
from common import ROOT, connect, digest, json_bytes, read, safe_path, save
from psycopg.types.json import Jsonb


def migrate():
    sql=Path(__file__).with_name('schema.sql').read_text(encoding='utf-8');checksum=hashlib.sha256(sql.encode()).hexdigest()
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ds2l-data-catalog-migration'))")
        exists=conn.execute("SELECT to_regclass('public.data_catalog_migration') IS NOT NULL AS yes").fetchone()['yes']
        if exists:
            row=conn.execute('SELECT checksum FROM public.data_catalog_migration WHERE version=1').fetchone()
            if not row or row['checksum']!=checksum:raise ValueError('Registry migration checksum conflict')
        else:
            conn.execute(sql)
            conn.execute('INSERT INTO public.data_catalog_migration(version,checksum) VALUES(1,%s)',(checksum,))
        for version in (2,):
            migration=Path(__file__).with_name(f'schema-{version:03d}.sql').read_text(encoding='utf-8')
            new_checksum=hashlib.sha256(migration.encode()).hexdigest()
            previous=conn.execute('SELECT checksum FROM public.data_catalog_migration WHERE version=%s',(version,)).fetchone()
            if previous and previous['checksum']!=new_checksum:raise ValueError('Registry migration checksum conflict')
            if not previous:
                conn.execute(migration)
                conn.execute('INSERT INTO public.data_catalog_migration(version,checksum) VALUES(%s,%s)',(version,new_checksum))
    return True


TABLE_COLUMNS={
    'archive':'dataset_id,name,s3_bucket,s3_key,sha256,size_bytes',
    'sequence':'dataset_id,source_id,metadata',
    'frame':'dataset_id,source_id,sequence_id,timestamp_us,width,height,metadata',
    'asset':'dataset_id,frame_id,archive_id,path,kind,sensor,content_type,size_bytes,sha256,metadata',
    'annotation':'dataset_id,frame_id,source_id,kind,category,coordinate_frame,origin,payload',
}


def copy_rows(conn, table, rows):
    columns=TABLE_COLUMNS[table]
    with conn.cursor().copy(f'COPY public.data_catalog_{table} ({columns}) FROM STDIN') as stream:
        for row in rows:stream.write_row(row)


def counts(conn, dataset_id):
    return {table:conn.execute(f'SELECT count(*) AS n FROM public.data_catalog_{table} WHERE dataset_id=%s',(dataset_id,)).fetchone()['n']
            for table in TABLE_COLUMNS}


def ingest(path, receipt):
    manifest=read(path);checksum=hashlib.sha256(json_bytes(manifest)).hexdigest();key=manifest['dataset_key']
    expected={'archive':len(manifest['archives']),'sequence':len({f['sequence'] for f in manifest['frames'] if f.get('sequence')}),
              'frame':len(manifest['frames']),'asset':len(manifest['files']),'annotation':sum(len(f['annotations']) for f in manifest['frames'])}
    for archive in manifest['archives']:
        verified=next((a for a in receipt['archives'] if a['dataset_key']==key and a['name']==archive['name']),None)
        if not verified or not verified['verified'] or (verified['sha256'],verified['s3_key'])!=(archive['sha256'],archive['s3_key']):raise ValueError('Missing verified S3 receipt')
    for asset in manifest['files']:
        file=safe_path(ROOT/'restored'/key,asset['path'])
        if file.stat().st_size!=asset['size_bytes'] or digest(file)!=asset['sha256']:raise ValueError('Restored asset differs from manifest')
    started=time.perf_counter()
    with connect() as conn:
        conn.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('ds2l-registry:'+key,))
        existing=conn.execute('SELECT id,manifest_sha256 FROM public.data_catalog_dataset WHERE dataset_key=%s',(key,)).fetchone()
        if existing:
            if existing['manifest_sha256']!=checksum:raise ValueError('Existing immutable dataset has a different manifest')
            if counts(conn,existing['id'])!=expected:raise ValueError('Existing dataset is incomplete')
            return {'dataset_key':key,'id':existing['id'],'created':False,'counts':expected}
        cols=['dataset_key','family','name','source_version','source_split','description','source_url','license','license_url','modalities','label_types']
        values=[manifest[c] for c in cols]+[checksum,Jsonb(manifest),'READY']
        row=conn.execute(f"INSERT INTO public.data_catalog_dataset ({','.join(cols)},manifest_sha256,manifest,status) VALUES ({','.join(['%s']*len(values))}) RETURNING id",values).fetchone();dataset_id=row['id']
        copy_rows(conn,'archive',[(dataset_id,a['name'],receipt['bucket'],a['s3_key'],a['sha256'],a['size_bytes']) for a in manifest['archives']])
        archives={a['name']:a['id'] for a in conn.execute('SELECT id,name FROM public.data_catalog_archive WHERE dataset_id=%s',(dataset_id,))}
        copy_rows(conn,'sequence',[(dataset_id,s,Jsonb({})) for s in sorted({f['sequence'] for f in manifest['frames'] if f.get('sequence')})])
        sequences={s['source_id']:s['id'] for s in conn.execute('SELECT id,source_id FROM public.data_catalog_sequence WHERE dataset_id=%s',(dataset_id,))}
        copy_rows(conn,'frame',[(dataset_id,f['source_id'],sequences.get(f.get('sequence')),f.get('timestamp_us'),f['width'],f['height'],Jsonb(f['metadata'])) for f in manifest['frames']])
        frames={f['source_id']:f['id'] for f in conn.execute('SELECT id,source_id FROM public.data_catalog_frame WHERE dataset_id=%s',(dataset_id,))}
        copy_rows(conn,'asset',[(dataset_id,frames.get(a['frame_source_id']),archives[a['archive']],a['path'],a['kind'],a['sensor'],a['content_type'],a['size_bytes'],a['sha256'],Jsonb({'source_url':a['url']})) for a in manifest['files']])
        copy_rows(conn,'annotation',[(dataset_id,frames[f['source_id']],a['source_id'],a['kind'],a['category'],a['coordinate_frame'],a['origin'],Jsonb(a['payload'])) for f in manifest['frames'] for a in f['annotations']])
        actual=counts(conn,dataset_id)
        if actual!=expected:raise ValueError('COPY row count mismatch; rolling back')
        metrics={'database_seconds_before_commit':time.perf_counter()-started,'method':'COPY','rows':sum(actual.values()),'transfer_workers':receipt['workers']}
        conn.execute('INSERT INTO public.data_catalog_ingestion(dataset_id,manifest_sha256,metrics) VALUES(%s,%s,%s)',(dataset_id,checksum,Jsonb(metrics)))
    from cache_store import CACHE
    CACHE.invalidate()
    result={'dataset_key':key,'id':dataset_id,'created':True,'counts':actual,'database_seconds':time.perf_counter()-started}
    save(ROOT/f'ingested-{key}.json',result);return result


def main():
    p=argparse.ArgumentParser();p.add_argument('--workers',type=int,default=2);a=p.parse_args()
    if not 1<=a.workers<=2:raise ValueError('Use at most two dataset transactions on the current RDS')
    migrate();receipt=read(ROOT/'transfer-verified.json')
    paths=[ROOT/'manifests'/f'{key}.json' for key in sorted({a['dataset_key'] for a in receipt['archives']})]
    with ThreadPoolExecutor(max_workers=a.workers) as pool:results=list(pool.map(lambda path:ingest(path,receipt),paths))
    save(ROOT/'ingestion.json',{'datasets':results,'workers':a.workers});print(json_bytes(results).decode())


if __name__=='__main__':main()
