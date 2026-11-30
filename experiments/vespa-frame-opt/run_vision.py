"""Run the 10-class detector comparison on one registered nuScenes sample."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import os
import sys
import time
import traceback

def save(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=False, parents=True)
    config_path = Path('/opt/vespa/configs/vlm/p_final.yaml')
    metadata = args.data_root / 'v1.0-mini'
    table = lambda name: json.loads((metadata / (name + '.json')).read_text())
    scene, = [row for row in table('scene') if row['name'] == 'scene-0061']
    token = scene['first_sample_token']
    sensors = []
    channels = ['CAM_FRONT', 'CAM_FRONT_LEFT', 'CAM_FRONT_RIGHT', 'CAM_BACK', 'CAM_BACK_LEFT', 'CAM_BACK_RIGHT', 'LIDAR_TOP']
    for row in table('sample_data'):
        if row['sample_token'] != token or not row['is_key_frame']:
            continue
        channel = Path(row['filename']).parent.name
        if channel not in channels:
            continue
        path = args.data_root / row['filename']
        if not path.resolve(strict=True).is_relative_to(args.data_root.resolve()):
            raise ValueError('Invalid sensor path')
        sensors.append({'channel':channel, 'file':row['filename'], 'sha256':sha(path), 'timestamp':row['timestamp'],
                        'token':row['token'], 'bytes':path.stat().st_size})
    assert sorted(x['channel'] for x in sensors) == sorted(channels), 'Incomplete synchronized sensor input'
    sensors.sort(key=lambda x:channels.index(x['channel']))
    manifest = {'started_at':datetime.now(timezone.utc).isoformat(),'scene':scene['name'],'sample_token':token,
                'sensors':sensors,'dataset':str(args.data_root),'config_sha256':sha(config_path),
                'repeats':args.repeats,'image_id':os.environ.get('BENCH_IMAGE_ID'),'seed':42,
                'scope':'Ten-class FP32 detector for the six cameras. LIDAR_TOP is recorded here for the separate single-frame 3D stage.'}
    save(args.output/'manifest.json',manifest)
    try:
        import torch
        import transformers
        import yaml
        from PIL import Image
        import random
        import numpy as np
        sys.path.insert(0,'/project/services')
        from vision_case import compare_vision_backbone
        random.seed(42)
        np.random.seed(42)
        torch.manual_seed(42)
        torch.set_num_threads(1)
        cfg=yaml.safe_load(config_path.read_text())['grounding_sam']
        manifest.update(torch=torch.__version__,transformers=transformers.__version__,cuda=torch.version.cuda,
                        gpu=torch.cuda.get_device_name(),model=cfg['detector'],classes=cfg['class_names'],
                        threshold=cfg['det_threshold'],source_sha256={p.name:sha(p) for p in
                        (Path(__file__),Path(__file__).with_name('vision_case.py'),Path('/project/services/grounding_probe.py'))})
        save(args.output/'manifest.json',manifest)
        images=[]
        for row in sensors[:-1]:
            with Image.open(args.data_root/row['file']) as image:
                images.append(image.convert('RGB'))
        started=time.perf_counter()
        detector=transformers.pipeline(task='zero-shot-object-detection',model=cfg['detector'],device=0)
        torch.cuda.synchronize()
        manifest.update(model_load_seconds=time.perf_counter()-started,model_commit=detector.model.config._commit_hash, model_dtype=str(next(detector.model.parameters()).dtype), matmul_tf32=torch.backends.cuda.matmul.allow_tf32, cudnn_tf32=torch.backends.cudnn.allow_tf32)
        save(args.output/'manifest.json',manifest)
        with (args.output/'events.jsonl').open('x',encoding='utf-8') as events:
            def record(row):
                row=dict(row, at=datetime.now(timezone.utc).isoformat())
                events.write(json.dumps(row,allow_nan=False)+'\n')
                events.flush()
                print('Finished',row.get('case'),row.get('repeat'),row.get('seconds'),flush=True)
            result=compare_vision_backbone(detector,images,cfg['class_names'],cfg['det_threshold'],
                                           repeats=args.repeats,on_run=record)
        save(args.output/'comparison.json',result)
        save(args.output/'status.json',{'execution':'completed'})
    except BaseException as exc:
        save(args.output/'status.json',{'execution':'failed','exception':str(exc),'traceback':traceback.format_exc()})
        raise
if __name__=='__main__':
    main()
