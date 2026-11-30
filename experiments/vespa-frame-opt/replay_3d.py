"""Replay saved six-camera FP32 detections through single-sweep VESPA in its pinned image."""
import argparse
import contextlib
import copy
import hashlib
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SAMPLE = 'ca9a282c9e77460f8360f564131a8af5'


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def yaw(box):
    w, x, y, z = box['rotation']
    return math.atan2(2 * (w*z + x*y), 1 - 2*(y*y + z*z))


def compare(reference, other):
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    matched = []
    for cls in sorted({b['detection_name'] for b in reference + other}):
        a = [b for b in reference if b['detection_name'] == cls]
        b = [b for b in other if b['detection_name'] == cls]
        if not a or not b:
            continue
        dist = np.array([[math.dist(i['translation'], j['translation']) for j in b] for i in a])
        # Maximize the number of <=2m matches, then minimize distance.
        row, col = linear_sum_assignment(np.where(dist <= 2, dist, 10*(len(a)+len(b)+1)))
        for i, j in zip(row, col):
            if dist[i,j] <= 2:
                matched.append((a[i], b[j]))
    return {'matched':len(matched), 'missing':len(reference)-len(matched), 'extra':len(other)-len(matched),
            'max_center_delta_m':max((math.dist(a['translation'], b['translation']) for a,b in matched), default=None),
            'max_abs_size_delta_m':max((max(abs(x-y) for x,y in zip(a['size'],b['size'])) for a,b in matched), default=None),
            'max_yaw_delta_deg':max((abs(math.degrees(math.remainder(yaw(a)-yaw(b), 2*math.pi))) for a,b in matched), default=None),
            'ordered_boxes_exact': reference == other}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--vision', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--check-inputs-only', action='store_true', help='Check sensor alignment, pixels and repeat identity on CPU')
    args = parser.parse_args()
    manifest = json.loads((args.vision / 'manifest.json').read_text())
    if manifest['sample_token'] != SAMPLE or manifest['scene'] != 'scene-0061':
        raise ValueError('Unexpected sample')
    events = [json.loads(line) for line in (args.vision / 'events.jsonl').read_text().splitlines() if line.strip()]
    inputs = {}
    for row in events:
        key = (row['case'], row['repeat'])
        data = row['cameras']
        if key in inputs or sorted(v['camera_index'] for v in data) != list(range(6)):
            raise ValueError('Duplicate row or incomplete camera coverage')
        inputs[key] = {manifest['sensors'][v['camera_index']]['channel']:v['boxes'] for v in data}
    cases = ('preprocess_reuse','backbone_reuse')
    expected = {(case, i) for case in cases for i in range(1, manifest['repeats']+1)}
    if set(inputs) != expected:
        raise ValueError('Incomplete FP32 case/repeat set')
    args.output.mkdir(parents=True, exist_ok=False)
    import cv2
    import numpy as np
    import torch
    import yaml
    from PIL import Image
    for name, replacement in {'bool':np.bool_, 'int':int, 'atan2':np.arctan2, 'concat':np.concatenate}.items():
        np.__dict__.setdefault(name, replacement)
    repo = Path('/opt/vespa')
    os.chdir(repo)
    sys.path.insert(0, str(repo))
    import main_pseudo_union as union
    import main_pseudo_vlm as vlm
    import src.image.grounding_sam as sam
    from src.data.nuscenes import _NuscenesSingleton
    from src.labeling.submission import _get_annotation_dict
    from src.labeling.prior_info import get_common_object_infos_sam
    cfgpath = repo / 'configs/vlm/p_final.yaml'
    if digest(cfgpath.read_bytes()) != manifest['config_sha256']:
        raise ValueError('Config changed after detector run')
    cfg = yaml.safe_load(cfgpath.read_text())
    root = Path(manifest['dataset'])
    cfg['exp_name'] = 'one_frame'
    cfg['data'].update(root_path=str(root), dataset_version='v1.0-mini')
    cfg['remove_ground']['acc_M'] = 0
    sensors = {s['channel']:s for s in manifest['sensors']}
    for s in sensors.values():
        if digest((root / s['file']).read_bytes()) != s['sha256']:
            raise ValueError('Sensor changed: ' + s['channel'])
    # Limit only the loader's LiDAR traversal. Calibration, poses and LiDAR filtering remain upstream.
    nusc = _NuscenesSingleton.get_nuscenes_instance('v1.0-mini', str(root))
    original_get = nusc.get
    lidar_token = sensors['LIDAR_TOP']['token']
    lidar = original_get('sample_data', lidar_token)
    dt = (original_get('sample_data', lidar['next'])['timestamp'] - lidar['timestamp']) / 1e6
    def single_get(table, token):
        record = original_get(table, token)
        return dict(record, next='') if table == 'sample_data' and token == lidar_token else record
    with patch.object(nusc, 'get', single_get):
        scene = vlm.load_dataset_scene(cfg['data'], manifest['scene'])
    scene.dt_lidar = dt
    frame, = scene.frames
    if frame.sample_token != SAMPLE or set(frame.camera_imgs) != set(sensors) - {'LIDAR_TOP'}:
        raise ValueError('Frame alignment failed')
    pixels, channel_by_id = {}, {}
    for channel, bgr in frame.camera_imgs.items():
        with Image.open(root / sensors[channel]['file']) as im:
            canonical = np.asarray(im.convert('RGB'))
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        pixels[channel] = {'opencv_rgb_sha256':digest(rgb.tobytes()), 'pil_rgb_sha256':digest(canonical.tobytes()),
                           'different_channels':int(np.count_nonzero(rgb != canonical))}
        # Use exactly the detector input for SAM and appearance embedding, even on different JPEG backends.
        frame.camera_imgs[channel] = cv2.cvtColor(canonical, cv2.COLOR_RGB2BGR)
        channel_by_id[id(frame.camera_imgs[channel])] = channel
    save(args.output / 'pixel-comparison.json', pixels)
    print('Loaded aligned frame; LiDAR points', len(frame.lidar), flush=True)
    if args.check_inputs_only:
        identities = {digest(json.dumps(b,sort_keys=True,separators=(',',':')).encode()) for b in inputs.values()}
        print(json.dumps({'single_frame':frame.sample_token, 'lidar_shape':list(frame.lidar.shape),
                          'pixels':pixels, 'distinct_downstream_inputs':len(identities),
                          'cases_repeats':len(inputs)}), flush=True)
        return
    torch.set_num_threads(1)
    infos = get_common_object_infos_sam(cfg['grounding_sam']['class_names'])
    original_seg = sam._sam_segmentation
    geometry = {}
    summaries = {}
    for (case, rep), boxes in sorted(inputs.items(), key=lambda x: (cases.index(x[0][0]),x[0][1])):
        key = digest(json.dumps(boxes, sort_keys=True, separators=(',',':'), allow_nan=False).encode())
        name = f'{case}-{rep}'
        if key in geometry:
            summaries[name] = {'input_sha256':key,'shared_with':geometry[key][0]}
            continue
        path = args.output / name
        path.mkdir()
        random.seed(42)
        np.random.seed(42)
        torch.manual_seed(42)
        calls = []
        def replay(img, model, class_names, threshold):
            channel = channel_by_id[id(img)]
            calls.append(channel)
            if list(class_names) != manifest['classes'] or threshold != manifest['threshold']:
                raise ValueError('Saved detector settings differ')
            return copy.deepcopy(boxes[channel])
        # A unique on-disk cache for each differing input prevents stale stages from being reused.
        union.EXP_PSEUDO_OUT_PATH = path / 'stages'
        started = time.perf_counter()
        stage_seconds = {}
        def timed(original, event):
            def wrapped(*args, **kwargs):
                t = time.perf_counter()
                out = original(*args, **kwargs)
                torch.cuda.synchronize()
                stage_seconds[event] = time.perf_counter() - t
                print(name, event, round(stage_seconds[event],3), flush=True)
                return out
            return wrapped
        stage_names = ['remove_ground','generate_segmentation_masks','reproject_lidar_to_segmentation',
                       'denoise_object_clusters','appearance_embed_mask_based','merge_multicamera_objects',
                       'estimate_velocity_by_appearance_tracking','estimate_yaw_from_tracking_and_shape',
                       'inflate_bboxes_to_common_size','filter_objects','assign_pseudo_class_labels_from_sam_label',
                       'get_scene_pseudo_annotations_by_mapping']
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(vlm, 'load_dataset_scene', lambda *_: scene))
            stack.enter_context(patch.object(sam._VlmDetectorSingleton, 'get_model_instance', lambda *_: None))
            stack.enter_context(patch.object(sam, '_vlm_detection', replay))
            stack.enter_context(patch.object(sam, '_sam_segmentation', torch.inference_mode()(original_seg)))
            for stage in stage_names:
                stack.enter_context(patch.object(vlm, stage, timed(getattr(vlm, stage), stage)))
            annotations, _ = vlm.process_scene(scene.name, infos, cfg, SimpleNamespace(visualize=False))
        if sorted(calls) != sorted(boxes):
            raise ValueError('Camera replay coverage mismatch')
        result = [_get_annotation_dict(box, SAMPLE) for box in annotations['8class'][SAMPLE]]
        save(path / 'boxes.json', [{'yaw_rad':yaw(box), **box} for box in result])
        geometry[key] = (name, result)
        summaries[name] = {'input_sha256':key, 'shared_with':None, 'box_count':len(result),
                           'seconds':time.perf_counter()-started, 'stage_seconds':stage_seconds}
    base = geometry[summaries['preprocess_reuse-1']['input_sha256']][1]
    for row in summaries.values():
        boxes = geometry[row['input_sha256']][1]
        row.update(box_count=len(boxes), comparison_to_preprocess_repeat1=compare(base, boxes))
    save(args.output / 'summary.json', {'sample_token':SAMPLE, 'scene':scene.name, 'lidar_sweeps':1,
         'camera_count':6, 'frame_count':1, 'scope':'Single-frame geometry, no adjacent-frame velocity or tracking evidence.',
         'coordinate_frame':'WORLD', 'size_order':'width,length,height', 'downstream_executions':len(geometry),
         'source_events_sha256':digest((args.vision/'events.jsonl').read_bytes()), 'runs':summaries})
    print('Completed', len(geometry), 'distinct downstream execution(s)', flush=True)


if __name__ == '__main__':
    main()