"""Local catalog API: live RDS reads, verified images, native dataset upload jobs."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import sys
import urllib.parse

from catalog import ROOT, connect, load_json, sha256
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data_catalog'))
from catalog_api import handle_request
import upload_jobs

def kitti_receipt():
    return load_json(ROOT / 's3-roundtrip.json')

EDGES = [(0,1),(1,2),(2,3),(3,0),(4,5),(5,6),(6,7),(7,4),(0,4),(1,5),(2,6),(3,7)]


def corners(box, projection):
    h,w,length = box['dimensions_hwl']
    x,y,z = box['bottom_center_xyz']
    c,s = math.cos(box['rotation_y']),math.sin(box['rotation_y'])
    output=[]
    for height in (0,-h):
        for dx,dz in ((length/2,w/2),(length/2,-w/2),(-length/2,-w/2),(-length/2,w/2)):
            point=[c*dx+s*dz+x,y+height,-s*dx+c*dz+z,1]
            uvw=[sum(projection[i*4+j]*point[j] for j in range(4)) for i in range(3)]
            output.append({'xyz':point[:3], 'uv': [uvw[0]/uvw[2],uvw[1]/uvw[2]] if uvw[2] > 0.1 else None})
    return output


def get_dataset(conn):
    row=conn.execute('SELECT * FROM public.camera_dataset WHERE dataset_key=%s',(kitti_receipt()['dataset_key'],)).fetchone()
    if row is None:
        raise ValueError('Dataset not ingested')
    return row


def summary():
    with connect(readonly=True) as conn:
        ds=get_dataset(conn)
        frames=conn.execute('SELECT id,source_frame_id,image_width,image_height FROM public.camera_frame WHERE dataset_id=%s ORDER BY source_frame_id',(ds['id'],)).fetchall()
        counts=conn.execute('''SELECT a.annotation_kind,count(*) AS count FROM public.camera_annotation_gt a
            JOIN public.camera_frame f ON a.frame_id=f.id WHERE f.dataset_id=%s GROUP BY a.annotation_kind''',(ds['id'],)).fetchall()
        categories=conn.execute('''SELECT a.category,count(*) AS count FROM public.camera_annotation_gt a
            JOIN public.camera_frame f ON a.frame_id=f.id WHERE f.dataset_id=%s AND a.annotation_kind='BOX_3D'
            GROUP BY a.category ORDER BY count(*) DESC''',(ds['id'],)).fetchall()
        tls=conn.execute('SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone()
    return {'dataset_key':ds['dataset_key'],'dataset_id':ds['id'],'frames':frames,'counts':{r['annotation_kind']:r['count'] for r in counts},
            'categories':categories,'s3_bucket':ds['s3_bucket'],'s3_key':ds['s3_key'],
            'archive_bytes':ds['archive_bytes'],'archive_sha256':ds['archive_sha256'],'tls':tls,
            'metadata_source':'LIVE_RDS','image_source':'S3_RESTORED_SHA256_VERIFIED_CACHE',
            'annotation_origin':'GROUND_TRUTH','coordinate_frame':'KITTI_RECTIFIED_CAMERA',
            'selection':ds['selection_description']}


def frame_detail(source_id):
    with connect(readonly=True) as conn:
        ds=get_dataset(conn)
        frame=conn.execute('SELECT * FROM public.camera_frame WHERE dataset_id=%s AND source_frame_id=%s',(ds['id'],source_id)).fetchone()
        if frame is None:
            return None
        boxes=conn.execute('SELECT * FROM public.camera_annotation_gt WHERE frame_id=%s ORDER BY source_line',(frame['id'],)).fetchall()
        assets=conn.execute('SELECT kind,archive_member,sha256,size_bytes FROM public.camera_asset WHERE frame_id=%s ORDER BY kind',(frame['id'],)).fetchall()
    for box in boxes:
        if box['annotation_kind']=='BOX_3D':
            box['corners']=corners(box,frame['calibration']['P2'])
    return {**frame,'annotations':boxes,'assets':assets,'edges':EDGES,'image_url':f'/api/camera-catalog/images/{source_id}.png'}


class Handler(BaseHTTPRequestHandler):
    def send(self,status,body,content_type):
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def send_json(self,status,value):
        self.send(status,json.dumps(value,ensure_ascii=False,allow_nan=False).encode(),'application/json; charset=utf-8')

    def do_GET(self):
        if self.headers.get('Host') not in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'):
            return self.send_json(403,{'error':'localhost only'})
        path=urllib.parse.urlsplit(self.path).path
        if path.startswith('/api/camera-catalog/'):
            tail=path.removeprefix('/api/camera-catalog/')
            path=('/'+tail) if tail.startswith('images/') else ('/api/'+tail)
        try:
            if upload_jobs.handle(self):
                return
            if handle_request(self):
                return
            if path=='/':
                self.send_response(307)
                self.send_header('Location','http://127.0.0.1:5173/datasets')
                self.send_header('Content-Length','0')
                self.end_headers()
                return
            if path=='/api/summary':
                return self.send_json(200,summary())
            match=re.fullmatch(r'/api/frame/(\d{6})',path)
            if match:
                result=frame_detail(match[1])
                return self.send_json(200 if result else 404,result or {'error':'frame not found'})
            match=re.fullmatch(r'/images/(\d{6})\.png',path)
            if match:
                result=frame_detail(match[1])
                if result is None:
                    return self.send_json(404,{'error':'frame not found'})
                image_root = Path(kitti_receipt()['restored_directory']) / 'training/image_2'
                data=(image_root/f'{match[1]}.png').read_bytes()
                image_asset=next(a for a in result['assets'] if a['kind']=='image_2')
                if sha256(data)!=image_asset['sha256']:
                    raise ValueError('Cached image differs from RDS asset hash')
                return self.send(200,data,'image/png')
            return self.send_json(404,{'error':'not found'})
        except Exception as error:
            # Do not put database credentials or remote request URLs into HTTP errors.
            print(json.dumps({'event':'request_failed','path':path,'error_type':type(error).__name__}),flush=True)
            return self.send_json(503,{'error':'Data query failed. Check the local viewer log.'})

    def log_message(self,fmt,*args):
        print(json.dumps({'event':'http','message':fmt % args}),flush=True)

    def do_POST(self):
        if self.headers.get('Host') not in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'):
            return self.send_json(403,{'error':'localhost only'})
        if not upload_jobs.handle(self):
            self.send_json(404,{'error':'not found'})


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8088)
    args=parser.parse_args()
    upload_jobs.migrate()
    upload_jobs.initialize()
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    print(json.dumps({'event':'ready','url':f'http://127.0.0.1:{args.port}'}),flush=True)
    server.serve_forever()
