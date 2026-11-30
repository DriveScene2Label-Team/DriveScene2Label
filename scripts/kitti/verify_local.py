"""Verify real localhost HTTP responses and image bytes against live RDS metadata."""
import hashlib
import json
import requests
from prepare import ROOT, save_json

BASE='http://127.0.0.1:8088'


def main():
    response=requests.get(BASE+'/api/summary',timeout=30)
    response.raise_for_status()
    summary=response.json()
    assert summary['tls']['ssl'] is True
    assert len(summary['frames'])==50
    assert summary['counts']=={'BOX_3D':204,'IGNORE_2D':145}
    checked=[]
    for source_id in ('000000','000001','000049'):
        response=requests.get(BASE+'/api/frame/'+source_id,timeout=30)
        response.raise_for_status()
        frame=response.json()
        response=requests.get(BASE+frame['image_url'],timeout=30)
        response.raise_for_status()
        assert response.headers['Content-Type']=='image/png'
        asset=next(a for a in frame['assets'] if a['kind']=='image_2')
        assert hashlib.sha256(response.content).hexdigest()==asset['sha256']
        boxes=[a for a in frame['annotations'] if a['annotation_kind']=='BOX_3D']
        assert all(len(a['corners'])==8 for a in boxes)
        checked.append({'frame':source_id,'boxes_3d':len(boxes),'image_sha256_matches_rds':True})
    assert requests.get(BASE+'/api/frame/999999',timeout=30).status_code==404
    assert requests.get(BASE+'/api/summary',headers={'Host':'example.invalid'},timeout=30).status_code==403
    result={'url':BASE,'tls':summary['tls'],'frames_checked':checked,
            'unknown_frame_404':True,'non_local_host_403':True}
    save_json(ROOT/'local-verification.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':
    main()
