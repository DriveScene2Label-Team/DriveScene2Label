"""Bounded, reproducible A2D2 and CamVid subsets. Original file bytes are preserved."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import mimetypes
from pathlib import Path
import time
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from common import ROOT, digest, json_bytes, read, safe_path, save

A2D2 = 'https://audi-autonomous-driving-dataset.s3.eu-central-1.amazonaws.com/'
CAMVID_COMMIT = 'bb68b64e72cb004b3ed927fee0f5624dd8097498'
CAMVID = f'https://raw.githubusercontent.com/alexgkendall/SegNet-Tutorial/{CAMVID_COMMIT}/'
LIMIT = 1_000_000_000


def session():
    s = requests.Session()
    s.mount('https://', HTTPAdapter(max_retries=Retry(total=3, backoff_factor=.5, status_forcelist=[429,500,502,503,504])))
    return s


def listing(prefix, limit=100):
    with session() as s:
        r = s.get(A2D2, params={'list-type':'2','prefix':prefix,'max-keys':limit}, timeout=(10,40))
        r.raise_for_status()
    ns = {'s':'http://s3.amazonaws.com/doc/2006-03-01/'}
    root = ET.fromstring(r.content)
    return [{'key':c.findtext('s:Key',namespaces=ns), 'size':int(c.findtext('s:Size',namespaces=ns)),
             'etag':c.findtext('s:ETag',namespaces=ns)} for c in root.findall('s:Contents',ns)]


def a2d2_spec(count):
    sequence = '20180807_145028'
    base = f'camera_lidar_semantic_bboxes/{sequence}/'
    images = [x for x in listing(base+'camera/cam_front_center/',count*2+2) if x['key'].endswith('.png')][:count]
    if len(images) != count: raise ValueError('Insufficient A2D2 images')
    files, frames = [], []
    for image in images:
        source_id = Path(image['key']).stem.rsplit('_',1)[1]
        stamp = Path(image['key']).name.split('_')[0]
        paths = [(image['key'],'camera',image),
                 (image['key'].replace('.png','.json'),'camera_metadata',None),
                 (base+f'lidar/cam_front_center/{stamp}_lidar_frontcenter_{source_id}.npz','lidar',None),
                 (base+f'label3D/cam_front_center/{stamp}_label3D_frontcenter_{source_id}.json','boxes_3d',None)]
        for path,kind,source in paths:
            files.append({'path':path,'url':A2D2+path,'kind':kind,'frame_source_id':source_id,
                          'sensor':'cam_front_center', 'expected_size':source['size'] if source else None,
                          'etag':source['etag'] if source else None})
        frames.append({'source_id':source_id,'sequence':sequence,'timestamp_us':None,'metadata':{'selection':'sparse annotated frames; no invented timing'}})
    for path,kind in [('cams_lidars.json','calibration'),('LICENSE.txt','license'),('README.txt','documentation')]:
        files.append({'path':path,'url':A2D2+path,'kind':kind,'frame_source_id':None,'sensor':None})
    return {'dataset_key':f'a2d2-front-center-first-{count:03d}','family':'A2D2','name':'A2D2 · 카메라 + LiDAR',
            'source_version':'AWS extracted distribution / 20180807_145028','source_split':'annotated subset',
            'description':f'앞쪽 중앙 카메라 {count}장과 대응 LiDAR·원본 3D 박스. 적재 확인용 부분집합입니다.',
            'source_url':'https://a2d2-dataset.github.io/','license':'CC BY-ND 4.0',
            'license_url':'https://creativecommons.org/licenses/by-nd/4.0/',
            'modalities':['camera','lidar'],'label_types':['BOX_3D'],'files':files,'frames':frames}


def camvid_spec(count):
    with session() as s:
        r=s.get(f'https://api.github.com/repos/alexgkendall/SegNet-Tutorial/git/trees/{CAMVID_COMMIT}',params={'recursive':1},timeout=(10,40))
        r.raise_for_status(); tree={x['path']:x for x in r.json()['tree'] if x['type']=='blob'}
    images=sorted(p for p in tree if p.startswith('CamVid/train/') and p.endswith('.png'))[:count]
    if len(images)!=count:raise ValueError('Insufficient CamVid images')
    files,frames=[],[]
    for path in images:
        source_id=Path(path).stem
        for name,kind in [(path,'camera'),(path.replace('/train/','/trainannot/'),'segmentation')]:
            item=tree[name]
            files.append({'path':name,'url':CAMVID+name,'kind':kind,'frame_source_id':source_id,'sensor':'front',
                          'expected_size':item['size'],'git_blob_sha1':item['sha']})
        frames.append({'source_id':source_id,'sequence':source_id.split('_')[0],'timestamp_us':None,'metadata':{'variant':'SegNet tutorial resized images','class_ids':'0..11'}})
    files.append({'path':'README.md','url':CAMVID+'README.md','kind':'documentation','frame_source_id':None,'sensor':None,
                  'expected_size':tree['README.md']['size'],'git_blob_sha1':tree['README.md']['sha']})
    return {'dataset_key':f'camvid-segnet-train-first-{count:03d}','family':'CAMVID','name':'CamVid · 카메라',
            'source_version':CAMVID_COMMIT,'source_split':'train / SegNet tutorial',
            'description':f'주행 이미지 {count}장과 픽셀 분할 정답. LiDAR·3D 박스·카메라 보정값은 포함되지 않습니다.',
            'source_url':'https://github.com/alexgkendall/SegNet-Tutorial','license':'CamVid / SegNet tutorial; source attribution retained',
            'license_url':'http://mi.eng.cam.ac.uk/research/projects/VideoRec/CamVid/',
            'modalities':['camera'],'label_types':['SEMANTIC_MASK'],'files':files,'frames':frames}


def download(spec, workers):
    directory=ROOT/'datasets'/spec['dataset_key']
    previous=ROOT/'manifests'/f'{spec["dataset_key"]}.json'
    verified={a['path']:a for a in read(previous)['files']} if previous.exists() else {}
    def fetch(item):
        path=safe_path(directory,item['path']); path.parent.mkdir(parents=True,exist_ok=True)
        cached=verified.get(item['path'])
        reusable=path.exists() and (item.get('git_blob_sha1') or (cached and digest(path)==cached['sha256']))
        if reusable:data=path.read_bytes()
        else:
            headers={'Accept-Encoding':'identity'}
            if item.get('etag'):headers['If-Match']=item['etag']
            with session() as s, s.get(item['url'],headers=headers,stream=True,timeout=(10,60)) as r:
                r.raise_for_status()
                limit=min(32*1024*1024,item.get('expected_size') or 32*1024*1024)
                data=bytearray()
                for chunk in r.iter_content(1024*1024):
                    data.extend(chunk)
                    if len(data)>limit:raise ValueError('Source asset exceeds bounded size')
        if item.get('expected_size') is not None and len(data)!=item['expected_size']:raise ValueError('Source size mismatch')
        if item.get('git_blob_sha1'):
            git_hash=hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()
            if git_hash!=item['git_blob_sha1']:raise ValueError('Pinned Git source hash mismatch')
        path.write_bytes(data)
        return {k:v for k,v in item.items() if k not in ('expected_size','etag','git_blob_sha1')} | {
            'sha256':digest(path),'size_bytes':len(data),'content_type':mimetypes.guess_type(path.name)[0] or 'application/octet-stream'}
    with ThreadPoolExecutor(max_workers=workers) as pool: spec['files']=list(pool.map(fetch,spec['files']))
    for frame in spec['frames']:
        camera=next(a for a in spec['files'] if a['frame_source_id']==frame['source_id'] and a['kind']=='camera')
        with Image.open(safe_path(directory,camera['path'])) as image:
            frame['width'],frame['height']=image.size; image.verify()
        frame['annotations']=[]
        box=next((a for a in spec['files'] if a['frame_source_id']==frame['source_id'] and a['kind']=='boxes_3d'),None)
        if box:
            for key,payload in read(safe_path(directory,box['path'])).items():
                frame['annotations'].append({'source_id':key,'kind':'BOX_3D','category':payload['class'],
                    'coordinate_frame':'A2D2_NATIVE','origin':'GROUND_TRUTH','payload':payload})
        mask=next((a for a in spec['files'] if a['frame_source_id']==frame['source_id'] and a['kind']=='segmentation'),None)
        if mask:
            with Image.open(safe_path(directory,mask['path'])) as image:
                if image.size!=(frame['width'],frame['height']):raise ValueError('Mask/image dimension mismatch')
                classes=sorted(set(image.getdata()))
                if any(not isinstance(x,int) or not 0<=x<=11 for x in classes):raise ValueError('Unexpected CamVid class IDs')
            frame['annotations'].append({'source_id':'semantic-mask','kind':'SEMANTIC_MASK','category':None,
                'coordinate_frame':'IMAGE_PIXELS','origin':'GROUND_TRUTH','payload':{'asset_path':mask['path'],'class_ids':classes}})
    return spec


def pack(spec, shard_bytes=16*1024*1024):
    directory=ROOT/'datasets'/spec['dataset_key']
    groups=[]; group=[]; size=0
    for item in sorted(spec['files'],key=lambda x:x['path']):
        if group and size+item['size_bytes']>shard_bytes:groups.append(group);group=[];size=0
        group.append(item);size+=item['size_bytes']
    if group:groups.append(group)
    archives=[]
    for i,items in enumerate(groups):
        name=f'part-{i:04d}.zip'; target=ROOT/'archives'/spec['dataset_key']/name;target.parent.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_STORED) as archive:
            for item in items:
                info=zipfile.ZipInfo(item['path'],date_time=(2026,1,1,0,0,0));info.external_attr=0o600<<16
                archive.writestr(info,safe_path(directory,item['path']).read_bytes());item['archive']=name
        checksum=digest(target)
        archives.append({'name':name,'sha256':checksum,'size_bytes':target.stat().st_size,
                         's3_key':f'datasets/catalog/{spec["dataset_key"]}/{checksum}/{name}'})
    spec['archives']=archives;spec['format_version']=1
    save(ROOT/'manifests'/f'{spec["dataset_key"]}.json',spec)
    return spec


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--a2d2-count',type=int,default=16);parser.add_argument('--camvid-count',type=int,default=24);parser.add_argument('--workers',type=int,default=6)
    args=parser.parse_args()
    if not 1<=args.a2d2_count<=20 or not 1<=args.camvid_count<=50 or not 1<=args.workers<=8:raise ValueError('Bounded sample limits exceeded')
    started=time.perf_counter(); specs=[a2d2_spec(args.a2d2_count),camvid_spec(args.camvid_count)]
    # 32 MiB ceiling per source file guarantees this selection stays under 1 GB only after exact HEAD sizing.
    total=0
    with session() as s:
        for spec in specs:
            for item in spec['files']:
                if item.get('expected_size') is None:
                    response=s.head(item['url'],timeout=(10,30));response.raise_for_status();item['expected_size']=int(response.headers['Content-Length'])
                total+=item['expected_size']
    if total>LIMIT:raise ValueError('Selection exceeds the approved 1 GB source limit')
    output=[]
    for spec in specs:
        spec=pack(download(spec,args.workers));output.append({'dataset_key':spec['dataset_key'],'frames':len(spec['frames']),'files':len(spec['files']),'bytes':sum(a['size_bytes'] for a in spec['archives'])})
        print(json_bytes({'event':'prepared',**output[-1]}).decode(),flush=True)
    save(ROOT/'prepared.json',{'datasets':output,'source_bytes':total,'wall_seconds':time.perf_counter()-started,'workers':args.workers})


if __name__=='__main__':main()
