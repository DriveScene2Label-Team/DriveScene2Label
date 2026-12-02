import json
import sys
from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from main import app
from services.vespa_service import VespaService, VespaError
from schemas.auto_label import AutoLabelRequest
import clip_core

# Stand-in for VESPA's cached nuScenes instance: the devkit API the runner's sensor check uses, read from the JSON.
FAKE_NUSCENES = """import json
from pathlib import Path
class _Fake:
    def __init__(self, version, root):
        meta = Path(root) / version
        self.scene = json.loads((meta / 'scene.json').read_text())
        self.tables = {n: {r['token']: r for r in json.loads((meta / f'{n}.json').read_text())}
                       for n in ('sample', 'sample_data', 'calibrated_sensor')}
    def get(self, table, token):
        return self.tables[table][token]
class _NuscenesSingleton:
    @staticmethod
    def get_nuscenes_instance(version, root):
        return _Fake(version, root)
"""
# Yaw (deg) of each camera's optical axis and focal length (px, 1600 px wide), as in nuScenes: about 65 deg FOV,
# CAM_BACK about 90 deg.
YAW={'CAM_FRONT_LEFT':55,'CAM_FRONT':0,'CAM_FRONT_RIGHT':-55,'CAM_BACK_RIGHT':-110,'CAM_BACK':180,'CAM_BACK_LEFT':110}
FOCAL={'CAM_BACK':800.}

def _camera_quaternion(yaw_deg):
    """Quaternion [w,x,y,z] of a camera (z forward, x right, y down) looking along yaw in the ego frame."""
    import math
    import numpy as np
    y=math.radians(yaw_deg)
    fwd=np.array([math.cos(y),math.sin(y),0.]); right=np.array([math.sin(y),-math.cos(y),0.]); down=np.array([0.,0.,-1.])
    R=np.stack([right,down,fwd],axis=1)  # camera axes in ego coordinates
    w=math.sqrt(max(0.,1+R[0,0]+R[1,1]+R[2,2]))/2
    if w>1e-6:
        return [w,(R[2,1]-R[1,2])/(4*w),(R[0,2]-R[2,0])/(4*w),(R[1,0]-R[0,1])/(4*w)]
    i=int(np.argmax(np.diag(R))); j,k=(i+1)%3,(i+2)%3
    s=math.sqrt(max(0.,1+R[i,i]-R[j,j]-R[k,k]))*2; q=[0.,0.,0.,0.]
    q[0]=(R[k,j]-R[j,k])/s; q[i+1]=s/4; q[j+1]=(R[j,i]+R[i,j])/s; q[k+1]=(R[k,i]+R[i,k])/s
    return q

def write_sensor_tables(meta,cameras,lidar=('LIDAR_TOP',),samples=('sample-a','sample-empty'),drop=None):
    """nuScenes-format scene/sample/sample_data/calibrated_sensor/sensor tables with these sensors in every keyframe.
    drop={sample_token: channel} removes one sensor from one keyframe."""
    channels=[(c,'camera') for c in cameras]+[(l,'lidar') for l in lidar]
    sensor=[{'token':f's-{c}','channel':c,'modality':m} for c,m in channels]
    calib=[{'token':f'c-{c}','sensor_token':f's-{c}','translation':[0,0,1.5],
            'rotation':_camera_quaternion(YAW[c]) if m=='camera' else [1,0,0,0],
            'camera_intrinsic':[[FOCAL.get(c,1266.),0,800],[0,FOCAL.get(c,1266.),450],[0,0,1]] if m=='camera' else []} for c,m in channels]
    rows=[]
    for s in samples:
        for c,m in channels:
            if drop and drop.get(s)==c: continue
            rows.append({'token':f'{s}-{c}','sample_token':s,'calibrated_sensor_token':f'c-{c}','is_key_frame':True,
                         'width':1600 if m=='camera' else 0,'height':900 if m=='camera' else 0})
    for name,value in {'scene':[{'name':'scene-0061','token':'scene-token','first_sample_token':samples[0]}],
                       'sample':[{'token':t,'scene_token':'scene-token','next':samples[i+1] if i+1<len(samples) else '',
                                  'data':{r['calibrated_sensor_token'][2:]:r['token'] for r in rows if r['sample_token']==t}}
                                 for i,t in enumerate(samples)],
                       'sample_data':[dict(r,sensor_modality=dict(channels)[r['calibrated_sensor_token'][2:]],
                                           channel=r['calibrated_sensor_token'][2:]) for r in rows],
                       'calibrated_sensor':calib,'sensor':sensor}.items():
        (meta/f'{name}.json').write_text(json.dumps(value))

@pytest.fixture
def service(tmp_path,monkeypatch):
    monkeypatch.setenv('VESPA_RIGID_ENABLED','false')  # Legacy subprocess fixture has no tracklet implementation.
    repo=tmp_path/'repo'; (repo/'configs/vlm').mkdir(parents=True)
    (repo/'configs/vlm/p_final.yaml').write_text('type: vlm\ndata:\n  dataset: nuscenes\ngrounding_sam:\n  class_names: [car]\nremove_ground:\n  acc_M: 5\n')
    (repo/'main_pseudo_union.py').write_text("from pathlib import Path\nEXP_PSEUDO_OUT_PATH=Path('outs')\ndef get_out_dir(config,module):\n p=EXP_PSEUDO_OUT_PATH/config['type']/config['exp_name']/module\n p.mkdir(parents=True,exist_ok=True)\n return p\n")
    (repo/'main_pseudo_vlm.py').write_text("""import os,time
from main_pseudo_union import get_out_dir
from src.image import unused_stage
from stage_timing import VESPA_STAGES

# The runner instruments each upstream stage before it calls our synthetic process_scene.
globals().update(dict.fromkeys(VESPA_STAGES, unused_stage))

def process_scene(scene,infos,config,args):
 mode=os.environ.get('TEST_VESPA_MODE','ok')
 if mode=='timeout': time.sleep(5)
 if mode=='exit': raise RuntimeError('synthetic failure')
 get_out_dir(config,'01_remove_ground').joinpath('test.npz').write_text('not returned')
 import json; get_out_dir(config,'seen').joinpath('merge.json').write_text(json.dumps(config.get('multicam_object_merge')))
 get_out_dir(config,'seen').joinpath('remove_ground.json').write_text(json.dumps(config.get('remove_ground')))
 results={}
 for mapping,cls in [('1class','vehicle'),('3class','pedestrian'),('8class','car')]:
  box={'sample_token':'sample-a','translation':[1,2,3],'size':[2,4,1],'rotation':[1,0,0,0],
       'velocity':[0,0],'detection_name':cls,'detection_score':1.0,'attribute_name':''}
  if mode=='bad-box': box['sample_token']='other'
  token='unexpected' if mode=='bad-coverage' else 'sample-a'
  results[mapping]={token:[box],'sample-empty':[]}
 return results,'mini_train'
""")
    for package in ('src','src/image','src/labeling','src/data'):
        p=repo/package; p.mkdir(exist_ok=True); (p/'__init__.py').write_text('')
    (repo/'src/image/__init__.py').write_text('''def unused_stage(*args, **kwargs):
    raise AssertionError("Synthetic process_scene must not run a real detection stage")
''')
    (repo/'src/image/grounding_sam.py').write_text('''from . import unused_stage
_vlm_detection = _sam_segmentation = _refine_masks = _non_max_suppression = unused_stage
class _VlmDetectorSingleton:
    get_model_instance = staticmethod(unused_stage)
class _SamSegmentatorSingleton:
    get_model_instance = staticmethod(unused_stage)
''')
    (repo/'src/image/appearance_embedding.py').write_text('''from . import unused_stage
class _ImgEmbedderSingleton:
    get_model_instance = staticmethod(unused_stage)
''')
    (repo/'src/labeling/prior_info.py').write_text('def get_common_object_infos_sam(classes): return {}\n')
    (repo/'src/labeling/submission.py').write_text('def _get_annotation_dict(box,token): return box\n')
    (repo/'src/data/nuscenes.py').write_text(FAKE_NUSCENES)
    data=tmp_path/'data/v1.0-mini'; data.mkdir(parents=True)
    write_sensor_tables(data,['CAM_FRONT','CAM_BACK'])
    for key,value in {'VESPA_ROOT':repo,'VESPA_PYTHON':sys.executable,'VESPA_DATA_ROOT':data.parent,
        'VESPA_DATASET_VERSION':'v1.0-mini','VESPA_OUTPUT_ROOT':tmp_path/'runs','VESPA_TIMEOUT_SECONDS':'10'}.items():
        monkeypatch.setenv(key,str(value))
    return VespaService()

def test_selected_samples_limit_results_and_artifact(service):
    import hashlib
    request=AutoLabelRequest(scene_name='scene-0061', selected_sample_tokens=['sample-empty'])
    result=service.generate(request)
    artifact=(service.output_root/result.artifact_path).read_bytes()
    assert result.results == json.loads(artifact)['results'] == {'sample-empty': []}
    assert hashlib.sha256(artifact).hexdigest() == result.result_checksum
    with pytest.raises(VespaError) as error:
        service.generate(request.model_copy(update={'selected_sample_tokens':['another-scene']}))
    assert error.value.code == 'INVALID_SAMPLE_SELECTION'

@pytest.mark.parametrize('mode',[1,3,8])
def test_subprocess_json(service,mode):
    assert service.python==Path(sys.executable).absolute()
    result=service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=mode))
    assert result.mapping_name==f'{mode}class'
    assert result.results['sample-empty']==[]
    assert result.coordinate_frame=='WORLD'
    assert len(result.result_checksum)==64
    assert (service.output_root/result.artifact_path).is_file()
    assert '#out_labels' in result.artifact_path
    second=service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=mode))
    assert second.run_id!=result.run_id

@pytest.mark.parametrize('mode,code',[('exit','VESPA_EXECUTION_FAILED'),('bad-box','VESPA_INVALID_RESULT'),('bad-coverage','VESPA_INVALID_RESULT'),('timeout','VESPA_TIMEOUT')])
def test_errors(service,monkeypatch,mode,code):
    monkeypatch.setenv('TEST_VESPA_MODE',mode)
    if mode=='timeout': service.timeout=1
    with pytest.raises(VespaError) as caught:
        service.generate(AutoLabelRequest(scene_name='scene-0061'))
    assert caught.value.code==code
    assert service.lock.acquire(blocking=False)
    service.lock.release()


def test_busy_unknown_and_unconfigured(service):
    service.lock.acquire()
    with pytest.raises(VespaError) as caught: service.generate(AutoLabelRequest(scene_name='scene-0061'))
    assert caught.value.status_code==409
    service.lock.release()
    with pytest.raises(VespaError) as caught: service.generate(AutoLabelRequest(scene_name='scene-9999'))
    assert caught.value.status_code==404
    service.python=Path('/no-python')
    with pytest.raises(VespaError) as caught: service.generate(AutoLabelRequest(scene_name='scene-0061'))
    assert caught.value.status_code==503

def test_postprocess_source_is_confined_and_requires_cache(service, tmp_path):
    from uuid import uuid4
    run = service.output_root / str(uuid4())
    run.mkdir(parents=True)
    (run / 'result.json').write_text('{}')
    relative = str((run / 'result.json').relative_to(service.output_root))
    with pytest.raises(VespaError): service._source_run(relative)
    (run / 'rigid-manifest.json').write_text('{}')
    (run / 'rigid-state.pkl.gz').write_bytes(b'fixture')
    assert service._source_run(relative) == run
    for path in ('../result.json', str(run / 'result.json'), 'invalid/result.json', 'a\\b'):
        with pytest.raises(VespaError): service._source_run(path)


def test_api(service):
    with patch.object(clip_core,'load_model',return_value=(object(),None,None)):
        with TestClient(app) as client:
            app.state.vespa_service=service
            r=client.post('/auto-label',json={'scene_name':'scene-0061','class_mode':8,'job_id':7,'execution_token':'00000000-0000-0000-0000-000000000001'})
            assert r.status_code==200,r.text
            assert r.json()['job_id']==7
            events = service.output_root / r.json()['run_id'] / 'stage-events.jsonl'
            assert {json.loads(line)['job_id'] for line in events.read_text().splitlines()} == {7}
            assert r.json()['results']['sample-empty']==[]
            for body in [{'scene_name':'../bad'},{'scene_name':'scene-0061','class_mode':2},{'scene_name':'scene-0061','job_id':1}]:
                assert client.post('/auto-label',json=body).status_code==422


def test_missing_output(service,monkeypatch):
    service.num_threads=2
    import services.vespa_service as module
    class CompletedWithoutOutput:
        def __init__(self,*args,**kwargs):
            for key in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS"):
                assert kwargs["env"][key]=="2"
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def wait(self,timeout=None): return 0
    monkeypatch.setattr(module.subprocess,"Popen",CompletedWithoutOutput)
    with pytest.raises(VespaError) as caught:
        service.generate(AutoLabelRequest(scene_name="scene-0061"))
    assert caught.value.code=="VESPA_INVALID_RESULT"


@pytest.mark.parametrize('cameras,pairs',[
    (['CAM_FRONT'],[]),
    (['CAM_FRONT','CAM_BACK'],[]),
    (['CAM_FRONT_LEFT','CAM_FRONT'],[['CAM_FRONT_LEFT','CAM_FRONT']]),
    (list(YAW),[['CAM_BACK','CAM_BACK_LEFT'],['CAM_BACK_LEFT','CAM_FRONT_LEFT'],['CAM_BACK_RIGHT','CAM_BACK'],
                ['CAM_FRONT','CAM_FRONT_RIGHT'],['CAM_FRONT_LEFT','CAM_FRONT'],['CAM_FRONT_RIGHT','CAM_BACK_RIGHT']])])
def test_cameras_detected_and_pairs_given_to_vespa(service,cameras,pairs):
    write_sensor_tables(service.data_root/'v1.0-mini',cameras)
    result=service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=8))
    run=service.output_root/result.artifact_path.split('/')[0]
    seen=json.loads((run/'outs/vlm/p_final/seen/merge.json').read_text())
    assert sorted(seen['camera_pairs_left_right'])==sorted(pairs)
    setup=json.loads((run/'sensor-setup.json').read_text())
    assert sorted(setup['cameras'])==sorted(cameras) and setup['lidar']=='LIDAR_TOP'


@pytest.mark.parametrize('tables,code',[
    ({'cameras':['CAM_FRONT'],'lidar':()},'SENSOR_LIDAR_REQUIRED'),
    ({'cameras':['CAM_FRONT'],'drop':{'sample-empty':'LIDAR_TOP'}},'SENSOR_LIDAR_REQUIRED'),
    ({'cameras':['CAM_FRONT'],'lidar':('LIDAR_TOP','LIDAR_FRONT')},'SENSOR_LIDAR_UNSUPPORTED'),
    ({'cameras':[]},'SENSOR_CAMERA_REQUIRED'),
    ({'cameras':['CAM_FRONT','CAM_BACK'],'drop':{'sample-empty':'CAM_BACK'}},'SENSOR_CAMERA_SET_CHANGES')])
def test_unsupported_sensors_are_422_before_vespa(service,tables,code):
    write_sensor_tables(service.data_root/'v1.0-mini',**tables)
    with pytest.raises(VespaError) as caught:
        service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=8))
    assert (caught.value.status_code,caught.value.code)==(422,code)
    assert not list(service.output_root.glob('*/outs/vlm/p_final/seen'))  # process_scene never ran
    assert service.lock.acquire(blocking=False)
    service.lock.release()


def test_camera_only_sets_acc_m_and_meta(service):
    (service.data_root/'ingest.json').write_text(json.dumps({'input_kind':'camera_only','scene':'scene-0061',
        'depth_source':'unidepth-v2-vitl14','pose_source':'droid-slam-rgbd'}))
    result=service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=8))
    run=service.output_root/result.artifact_path.split('/')[0]
    assert json.loads((run/'outs/vlm/p_final/seen/remove_ground.json').read_text())=={'acc_M':2}
    assert result.meta['use_lidar'] is False
    setup=json.loads((run/'sensor-setup.json').read_text())
    assert setup['ingest']['depth_source']=='unidepth-v2-vitl14' and setup['ingest']['acc_M']==2


def test_no_manifest_keeps_defaults(service):
    result=service.generate(AutoLabelRequest(scene_name='scene-0061',class_mode=8))
    run=service.output_root/result.artifact_path.split('/')[0]
    assert json.loads((run/'outs/vlm/p_final/seen/remove_ground.json').read_text())=={'acc_M':5}
    assert result.meta['use_lidar'] is True
    assert 'ingest' not in json.loads((run/'sensor-setup.json').read_text())
