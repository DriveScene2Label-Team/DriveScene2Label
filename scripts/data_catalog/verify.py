"""Compare every registered source field with the verified immutable manifests."""
from common import ROOT, REPO, connect, digest, json_bytes, read, safe_path, save


def verify():
    output=[]
    with connect(readonly=True) as conn:
        for path in sorted((ROOT/'manifests').glob('*.json')):
            manifest=read(path)
            dataset=conn.execute('SELECT * FROM data_catalog_dataset WHERE dataset_key=%s',(manifest['dataset_key'],)).fetchone()
            assert dataset and dataset['manifest']==manifest and dataset['status']=='READY'
            ident=dataset['id']
            assets=conn.execute('''SELECT a.*,r.name AS archive FROM data_catalog_asset a JOIN data_catalog_archive r ON r.id=a.archive_id
              WHERE a.dataset_id=%s ORDER BY a.path''',(ident,)).fetchall()
            assert len(assets)==len(manifest['files'])
            expected_assets={a['path']:a for a in manifest['files']}
            assert {a['path'] for a in assets}==set(expected_assets)
            for asset in assets:
                expected=expected_assets[asset['path']]
                for field in ['path','kind','sensor','content_type','size_bytes','sha256','archive']:assert asset[field]==expected[field],field
                assert digest(safe_path(ROOT/'restored'/manifest['dataset_key'],asset['path']))==asset['sha256']
            frames=conn.execute('SELECT * FROM data_catalog_frame WHERE dataset_id=%s ORDER BY source_id',(ident,)).fetchall()
            assert len(frames)==len(manifest['frames'])
            annotation_count=0
            expected_frames={f['source_id']:f for f in manifest['frames']}
            assert {f['source_id'] for f in frames}==set(expected_frames)
            for frame in frames:
                expected=expected_frames[frame['source_id']]
                for field in ['source_id','width','height','timestamp_us','metadata']:assert frame[field]==expected[field],field
                actual=conn.execute('SELECT source_id,kind,category,coordinate_frame,origin,payload FROM data_catalog_annotation WHERE frame_id=%s ORDER BY source_id',(frame['id'],)).fetchall()
                assert {a['source_id']:a for a in actual}=={a['source_id']:a for a in expected['annotations']}
                annotation_count+=len(actual)
            output.append({'dataset_key':manifest['dataset_key'],'frames':len(frames),'files':len(assets),'annotations':annotation_count,'all_fields_equal':True})
        baseline=read(REPO/'.local/kitti-ingest/db-preflight.json')['public_counts']
        actual={table:conn.execute(f'SELECT count(*) AS n FROM public.{table}').fetchone()['n'] for table in ['dataset','scene','sample','gt_annotation','auto_label_job','predicted_annotation']}
        assert actual==baseline,'Existing nuScenes counts changed'
        kitti={table:conn.execute(f'SELECT count(*) AS n FROM public.{table}').fetchone()['n'] for table in ['camera_dataset','camera_frame','camera_asset','camera_annotation_gt']}
        assert kitti=={'camera_dataset':1,'camera_frame':50,'camera_asset':150,'camera_annotation_gt':349}
        tls=conn.execute('SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone()
    result={'datasets':output,'existing_nuscenes_counts':actual,'existing_kitti_counts':kitti,'tls':tls}
    save(ROOT/'verification.json',result);print(json_bytes(result).decode())


if __name__=='__main__':verify()
