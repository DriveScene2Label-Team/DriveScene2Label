"""Read-only dataset library spanning existing catalogs and extensible source adapters."""
import hashlib
import json
import re
import urllib.parse
from common import ROOT, connect, safe_path
from cache_store import CACHE
from segmentation_preview import preview_descriptor, render_mask


def datasets():
    with connect(readonly=True) as conn:
        registered=conn.execute('''SELECT d.id,d.name,d.family,d.source_version,d.source_split,d.description,d.source_url,d.license,d.license_url,
          d.modalities,d.label_types,d.status,d.created_at,
          (SELECT count(*) FROM data_catalog_frame f WHERE f.dataset_id=d.id) AS frame_count,
          (SELECT count(*) FROM data_catalog_sequence s WHERE s.dataset_id=d.id) AS sequence_count,
          (SELECT count(*) FROM data_catalog_asset a WHERE a.dataset_id=d.id) AS file_count,
          (SELECT sum(size_bytes)::bigint FROM data_catalog_archive a WHERE a.dataset_id=d.id) AS total_bytes,
          (SELECT count(*) FROM data_catalog_annotation a WHERE a.dataset_id=d.id) AS annotation_count,
          (SELECT a.id FROM data_catalog_frame f JOIN data_catalog_asset a ON a.frame_id=f.id AND a.kind='camera'
           LEFT JOIN data_catalog_sequence s ON s.id=f.sequence_id
           WHERE f.dataset_id=d.id ORDER BY s.source_id,f.source_id,a.id LIMIT 1) AS thumbnail_asset
          FROM data_catalog_dataset d ORDER BY d.id''').fetchall()
        result=[]
        for row in registered:
            ident=row.pop('id');thumb=row.pop('thumbnail_asset')
            result.append({**row,'id':f'catalog-{ident}','backend':'catalog','thumbnail_url':f'/api/data-catalog/assets/{thumb}' if thumb else None,'browse_url':None})
        for row in conn.execute('''SELECT d.id,d.dataset_key,d.dataset_type,d.source_split,d.selection_description,d.source_url,d.archive_bytes,d.created_at,
          (SELECT min(f.source_frame_id) FROM camera_frame f WHERE f.dataset_id=d.id) AS first_frame,
          (SELECT count(*) FROM camera_frame f WHERE f.dataset_id=d.id) AS frame_count,
          (SELECT count(*) FROM camera_asset a JOIN camera_frame f ON f.id=a.frame_id WHERE f.dataset_id=d.id) AS file_count,
          (SELECT count(*) FROM camera_annotation_gt a JOIN camera_frame f ON f.id=a.frame_id WHERE f.dataset_id=d.id AND annotation_kind='BOX_3D') AS annotation_count
          FROM camera_dataset d ORDER BY d.id'''):
            result.append({'id':f'kitti-{row["id"]}','backend':'kitti','family':'KITTI','name':'KITTI · 카메라',
                'source_version':row['dataset_type'],'source_split':row['source_split'],'description':'왼쪽 컬러 카메라·보정값·정답 3D 박스. 현재 적재본에는 LiDAR 파일이 없습니다.',
                'source_url':row['source_url'],'license':'CC BY-NC-SA 3.0','license_url':row['source_url'],
                'modalities':['camera'],'label_types':['BOX_3D','IGNORE_2D'],'status':'READY','created_at':row['created_at'],
                'frame_count':row['frame_count'],'sequence_count':None,'file_count':row['file_count'],'total_bytes':row['archive_bytes'],
                'annotation_count':row['annotation_count'],'thumbnail_url':f'/api/camera-catalog/images/{row["first_frame"]}.png' if row['first_frame'] is not None else None,
                'browse_url':'/camera-datasets/kitti/frames'})
        for row in conn.execute('''SELECT d.*,
          (SELECT sd.id FROM (SELECT token FROM scene WHERE dataset_id=d.id ORDER BY name,id LIMIT 1) first_scene
           JOIN sample sm ON sm.dataset_id=d.id AND sm.scene_token=first_scene.token
           JOIN sample_data sd ON sd.dataset_id=d.id AND sd.sample_token=sm.token AND sd.is_key_frame
           JOIN calibrated_sensor cs ON cs.dataset_id=d.id AND cs.token=sd.calibrated_sensor_token
           JOIN sensor sn ON sn.dataset_id=d.id AND sn.token=cs.sensor_token AND sn.modality='camera'
           ORDER BY sm.timestamp_us,sm.id,(sn.channel='CAM_FRONT') DESC,sn.channel,sd.id LIMIT 1) AS thumbnail_id,
          (SELECT count(*) FROM scene s WHERE s.dataset_id=d.id) AS sequence_count,
          (SELECT count(*) FROM sample s WHERE s.dataset_id=d.id) AS frame_count,
          (SELECT count(*) FROM sample_data s WHERE s.dataset_id=d.id) AS file_count,
          (SELECT count(*) FROM gt_annotation g WHERE g.dataset_id=d.id) AS annotation_count,
          (SELECT array_agg(DISTINCT modality) FROM sensor s WHERE s.dataset_id=d.id) AS modalities,
          (SELECT max(size_bytes) FROM dataset_upload_session u WHERE u.dataset_id=d.id AND status='COMPLETED') AS total_bytes
          FROM dataset d ORDER BY d.id'''):
            result.append({'id':f'nuscenes-{row["id"]}','backend':'nuscenes','family':'NUSCENES','name':f'nuScenes · {row["version"]}',
                'source_version':row['version'],'source_split':row['version'],'description':row['name'],
                'source_url':'https://www.nuscenes.org/','license':'nuScenes dataset terms','license_url':'https://www.nuscenes.org/terms-of-use',
                'modalities':row['modalities'] or [],'label_types':['BOX_3D'],'status':'READY','created_at':None,
                'frame_count':row['frame_count'],'sequence_count':row['sequence_count'],'file_count':row['file_count'],
                'total_bytes':row['total_bytes'],'annotation_count':row['annotation_count'],'thumbnail_url':f'/api/sensor-files/{row["thumbnail_id"]}/content' if row['thumbnail_id'] else None,
                'browse_url':f'/scenes?dataset={row["id"]}'})
    return sorted(result,key=lambda d:d['family'])


def decode_id(value):
    match=re.fullmatch(r'(catalog|kitti|nuscenes)-(\d+)',value)
    if not match:raise ValueError('Invalid dataset ID')
    return match[1],int(match[2])


def detail(value):
    backend,ident=decode_id(value)
    dataset=next((d for d in datasets() if d['id']==value),None)
    if dataset is None:return None
    frames=[];archives=[];metrics=[]
    with connect(readonly=True) as conn:
        if backend=='catalog':
            frames=conn.execute('''SELECT f.id,f.source_id,f.width,f.height,s.source_id AS sequence,
              (SELECT id FROM data_catalog_asset a WHERE a.frame_id=f.id AND kind='camera' ORDER BY id LIMIT 1) AS image_asset,
              (SELECT count(*) FROM data_catalog_annotation a WHERE a.frame_id=f.id) AS annotation_count
              FROM data_catalog_frame f LEFT JOIN data_catalog_sequence s ON s.id=f.sequence_id WHERE f.dataset_id=%s ORDER BY f.source_id LIMIT 100''',(ident,)).fetchall()
            for frame in frames:frame['image_url']=f'/api/data-catalog/assets/{frame.pop("image_asset")}'
            archives=conn.execute('SELECT name,s3_bucket,s3_key,sha256,size_bytes FROM data_catalog_archive WHERE dataset_id=%s ORDER BY name',(ident,)).fetchall()
            metrics=[r['metrics'] for r in conn.execute('SELECT metrics FROM data_catalog_ingestion WHERE dataset_id=%s ORDER BY id DESC LIMIT 1',(ident,))]
        elif backend=='kitti':
            archives=conn.execute("SELECT 'source.zip' AS name,s3_bucket,s3_key,archive_sha256 AS sha256,archive_bytes AS size_bytes FROM camera_dataset WHERE id=%s",(ident,)).fetchall()
        else:
            archives=conn.execute('''SELECT filename AS name,size_bytes,updated_at FROM dataset_upload_session
              WHERE dataset_id=%s AND status='COMPLETED' ORDER BY updated_at DESC''',(ident,)).fetchall()
    return {'dataset':dataset,'frames':frames,'frames_limit':100,'archives':archives,'metrics':metrics}


def files(value,offset=0,limit=50):
    backend,ident=decode_id(value)
    with connect(readonly=True) as conn:
        if backend=='catalog':
            rows=conn.execute('''SELECT a.id,a.path,a.kind,a.sensor,a.content_type,a.size_bytes,a.sha256,r.name AS archive
              FROM data_catalog_asset a JOIN data_catalog_archive r ON r.id=a.archive_id WHERE a.dataset_id=%s
              ORDER BY a.path LIMIT %s OFFSET %s''',(ident,limit+1,offset)).fetchall()
        elif backend=='kitti':
            rows=conn.execute('''SELECT a.id,a.archive_member AS path,a.kind,NULL AS sensor,NULL AS content_type,a.size_bytes,a.sha256,'source.zip' AS archive
              FROM camera_asset a JOIN camera_frame f ON f.id=a.frame_id WHERE f.dataset_id=%s ORDER BY a.archive_member LIMIT %s OFFSET %s''',(ident,limit+1,offset)).fetchall()
        else:
            rows=conn.execute('''SELECT id,relative_path AS path,fileformat AS kind,NULL AS sensor,NULL AS content_type,NULL AS size_bytes,NULL AS sha256,NULL AS archive
              FROM sample_data WHERE dataset_id=%s ORDER BY relative_path LIMIT %s OFFSET %s''',(ident,limit+1,offset)).fetchall()
    return {'items':rows[:limit],'next_offset':offset+limit if len(rows)>limit else None,'offset':offset}


def frame_detail(value,frame_id):
    backend,ident=decode_id(value)
    if backend!='catalog':return None
    with connect(readonly=True) as conn:
        frame=conn.execute('''SELECT f.id,f.source_id,f.width,f.height,f.metadata,d.family FROM data_catalog_frame f
          JOIN data_catalog_dataset d ON d.id=f.dataset_id WHERE f.dataset_id=%s AND f.id=%s''',(ident,frame_id)).fetchone()
        if frame is None:return None
        frame['assets']=conn.execute('SELECT id,path,kind,size_bytes FROM data_catalog_asset WHERE frame_id=%s ORDER BY kind',(frame_id,)).fetchall()
        frame['annotations']=conn.execute('SELECT source_id,kind,category,coordinate_frame,origin,payload FROM data_catalog_annotation WHERE frame_id=%s ORDER BY id',(frame_id,)).fetchall()
    frame['segmentation_preview']=preview_descriptor(frame)
    return frame


def asset_bytes(ident, semantic=False):
    def metadata():
        with connect(readonly=True) as conn:
            return conn.execute('''SELECT a.path,a.kind,a.content_type,a.sha256,a.size_bytes,d.dataset_key,d.family,f.width,f.height,
              EXISTS(SELECT 1 FROM data_catalog_annotation n WHERE n.frame_id=a.frame_id AND n.origin='GROUND_TRUTH'
                AND n.kind='SEMANTIC_MASK' AND n.coordinate_frame='IMAGE_PIXELS' AND n.payload->>'asset_path'=a.path) AS is_gt_mask
              FROM data_catalog_asset a JOIN data_catalog_dataset d ON d.id=a.dataset_id
              LEFT JOIN data_catalog_frame f ON f.id=a.frame_id WHERE a.id=%s''',(ident,)).fetchone()
    asset=CACHE.load(['asset-v2',ident],metadata)
    if asset is None:return None
    if semantic and (asset['family']!='CAMVID' or asset['kind']!='segmentation' or not asset['is_gt_mask']):return None
    path=safe_path(ROOT/'restored'/asset['dataset_key'],asset['path'])
    data=path.read_bytes()
    if len(data)!=asset['size_bytes'] or hashlib.sha256(data).hexdigest()!=asset['sha256']:raise ValueError('Cached asset hash mismatch')
    if semantic:return render_mask(data,asset['width'],asset['height']),'image/png'
    return data,asset['content_type']


def handle_request(handler):
    parsed=urllib.parse.urlsplit(handler.path);path=parsed.path
    if not path.startswith('/api/data-catalog/'):return False
    result=None
    if path=='/api/data-catalog/cache-status':result=CACHE.snapshot()
    elif path=='/api/data-catalog/datasets':result=CACHE.load(['datasets'],lambda:{'datasets':datasets()})
    else:
        match=re.fullmatch(r'/api/data-catalog/datasets/([a-z]+-\d+)(?:/(files|frames/\d+))?',path)
        asset_match=re.fullmatch(r'/api/data-catalog/assets/(\d+)(/semantic\.png)?',path)
        if match:
            if not match[2]:result=CACHE.load(['detail',match[1]],lambda:detail(match[1]))
            elif match[2]=='files':
                params=urllib.parse.parse_qs(parsed.query);offset=int(params.get('offset',['0'])[0]);limit=int(params.get('limit',['50'])[0])
                if not 0<=offset<=10_000_000 or not 1<=limit<=100:raise ValueError('Invalid file page')
                result=CACHE.load(['files',match[1],offset,limit],lambda:files(match[1],offset,limit))
            else:result=frame_detail(match[1],int(match[2].split('/')[1]))
        elif asset_match:
            asset=asset_bytes(int(asset_match[1]),semantic=bool(asset_match[2]))
            if asset is not None:handler.send(200,*asset);return True
    handler.send_json(200 if result is not None else 404,json.loads(json.dumps(result,default=str)) if result is not None else {'error':'not found'})
    return True
