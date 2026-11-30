"""Compare static FP32 Grounding DINO TensorRT engines on six cached camera inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

ARCHIVE = Path('/archive/experiments')
ORIGINAL = ARCHIVE / '20261117T181902Z-runtime/legacy_bool_or'
SIX = ARCHIVE / '20261118T054437Z-resume/six-cameras'
B1_ENGINE = ARCHIVE / '20261118T053959Z-resume/model.engine'
OUTPUT = Path('/out')
WORK = Path('/scratch')
TOOLS = Path('/project/tools')
sys.path.insert(0, str(TOOLS))
CASES = (1, 2, 3, 6)


def save(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text())


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(4 << 20), b''):
            h.update(block)
    return h.hexdigest()


def load_group(start, batch):
    import numpy as np
    arrays = []
    for index in range(start, start + batch):
        with np.load(SIX / str(index) / 'inputs.npz') as data:
            arrays.append(dict(data))
    return {name: np.concatenate([row[name] for row in arrays], axis=0) for name in arrays[0]}


def export(batch):
    import torch
    from transformers import AutoModelForZeroShotObjectDetection
    from probe_grounding_runtime import register_boolean_or
    source = read(ORIGINAL / 'manifest.json')
    model = AutoModelForZeroShotObjectDetection.from_pretrained(
        source['model'], revision=source['model_commit'], local_files_only=True).eval().cuda()
    if any(p.dtype != torch.float32 for p in model.parameters() if p.is_floating_point()):
        raise RuntimeError('Model parameter dtype differs from FP32.')
    names = source['input_names']
    group = load_group(0, batch)
    inputs = tuple(torch.from_numpy(group[n]).cuda() for n in names)
    class Wrapper(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.inner = model

        def forward(self, *values):
            outputs = self.inner(**dict(zip(names, values)), return_dict=True)
            return outputs.logits, outputs.pred_boxes

    register_boolean_or()
    dst = WORK / f'b{batch}'
    dst.mkdir(exist_ok=True, parents=True)
    with torch.no_grad():
        torch.onnx.export(Wrapper().eval(), inputs, str(dst / 'model.onnx'), input_names=names,
                          output_names=source['output_names'], opset_version=18, dynamo=False,
                          external_data=True)
    import onnx
    onnx.checker.check_model(str(dst / 'model.onnx'))
    save(OUTPUT / f'b{batch}' / 'export.json', {'model': source['model'], 'revision': source['model_commit'],
         'onnx_sha256': digest(dst / 'model.onnx'), 'parameter_dtype':'float32',
         'input_shapes': {n:list(x.shape) for n,x in group.items()}})


def build(batch):
    import torch
    import tensorrt as trt
    dst = WORK / f'b{batch}'
    logger = trt.Logger(trt.Logger.WARNING)
    builder = trt.Builder(logger)
    network = builder.create_network(0)
    parser = trt.OnnxParser(network, logger)
    if not parser.parse_from_file(str(dst / 'model.onnx')):
        raise ValueError([str(parser.get_error(i)) for i in range(parser.num_errors)])
    config = builder.create_builder_config()
    workspace = int(os.environ.get('TRT_WORKSPACE_GIB','2'))
    if workspace not in (2,4):
        raise ValueError('Unsupported workspace budget')
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, workspace << 30)
    if hasattr(trt.BuilderFlag, 'TF32'):
        config.clear_flag(trt.BuilderFlag.TF32)
    start = time.perf_counter()
    blob = builder.build_serialized_network(network, config)
    if blob is None:
        raise RuntimeError('TensorRT engine build failed; see parser/builder log.')
    elapsed = time.perf_counter() - start
    path = dst / 'model.engine'
    with path.open('wb') as stream:
        stream.write(blob)
    save(OUTPUT / f'b{batch}' / 'build.json', {'build_seconds':elapsed, 'engine_bytes':path.stat().st_size,
         'engine_sha256':digest(path),'workspace_bytes':workspace<<30, 'tensorrt':trt.__version__})


def compare(reference, actual):
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    from probe_grounding_runtime import compare_arrays
    def detect(data):
        logits = data['logits'][0].max(axis=-1)
        score = 1 / (1 + np.exp(-np.clip(logits, -80, 80)))
        mask = score > .3
        box = data['pred_boxes'][0][mask]
        return score[mask], np.concatenate((box[:,:2]-box[:,2:]/2, box[:,:2]+box[:,2:]/2), axis=1)
    ls, left = detect(reference)
    rs, right = detect(actual)
    intersect = np.maximum(0, np.minimum(left[:,None,2:],right[:,2:])-np.maximum(left[:,None,:2],right[:,:2])).prod(axis=-1)
    size_l = (left[:,2:]-left[:,:2]).prod(axis=-1)
    size_r = (right[:,2:]-right[:,:2]).prod(axis=-1)
    union = size_l[:,None]+size_r-intersect
    overlap = np.divide(intersect,union,out=np.zeros_like(intersect),where=union>0)
    li, ri = linear_sum_assignment(-overlap)
    matches = [(int(l),int(r)) for l,r in zip(li,ri) if overlap[l,r] >= .5]
    return {'matched':len(matches),'missing':len(left)-len(matches),'extra':len(right)-len(matches),
            'ious':[float(overlap[l,r]) for l,r in matches],
            'score_deltas':[float(abs(ls[l]-rs[r])) for l,r in matches],
            'reference_scores':ls.tolist(),'candidate_scores':rs.tolist(),
            'reference_boxes':left.tolist(),'candidate_boxes':right.tolist(),
            'raw_parity':compare_arrays(reference,actual)}


def measure(batch, repeats):
    import numpy as np
    import torch
    import tensorrt as trt
    path = B1_ENGINE if batch == 1 else WORK / f'b{batch}' / 'model.engine'
    src = read(SIX / 'comparison.json')
    runtime = trt.Runtime(trt.Logger(trt.Logger.WARNING))
    engine = runtime.deserialize_cuda_engine(path.read_bytes())
    if engine is None:
        raise RuntimeError('Engine deserialization failed')
    context = engine.create_execution_context()
    if context is None:
        raise RuntimeError('Execution context allocation failed')
    names = [engine.get_tensor_name(i) for i in range(engine.num_io_tensors)]
    inputs = [n for n in names if engine.get_tensor_mode(n) == trt.TensorIOMode.INPUT]
    outputs = [n for n in names if n not in inputs]
    shapes = {n:tuple(context.get_tensor_shape(n)) for n in names}
    dtypes = {n:np.dtype(trt.nptype(engine.get_tensor_dtype(n))) for n in names}
    if any(s[0] != batch for s in shapes.values()) or any(dtypes[n] != np.float32 for n in ['pixel_values',*outputs]):
        raise ValueError(f'Wrong native batch or precision: {shapes}, {dtypes}')
    fingerprint = digest(path)
    if batch == 1 and fingerprint != src['engine_sha256']:
        raise ValueError('Reference engine SHA differs from recorded original')
    dtype_map = {n:dtypes[n].name for n in names}
    if batch > 1 and dtype_map != read(OUTPUT / 'b1' / 'engine.json')['io_dtypes']:
        raise ValueError('Binding dtype changed from B1')
    save(OUTPUT / f'b{batch}' / 'engine.json', {'native_batch':batch,'engine_sha256':fingerprint,'io_shapes':shapes,
         'io_dtypes':dtype_map,'tensorrt':trt.__version__,'device':torch.cuda.get_device_name(),
         'context_device_bytes':getattr(engine,'device_memory_size_v2',None)})
    chunks = []
    for start in range(0,6,batch):
        group = load_group(start,batch)
        fed = {n:group[n].astype(dtypes[n],copy=False) for n in inputs}
        if not all(np.array_equal(fed[n],group[n]) and fed[n].shape==shapes[n] for n in inputs):
            raise ValueError('Input conversion changed data')
        chunks.append(fed)
    buffers = {n:torch.empty(shapes[n],dtype=torch.from_numpy(np.empty(0,dtype=dtypes[n])).dtype,device='cuda') for n in names}
    for n in names:
        context.set_tensor_address(n,buffers[n].data_ptr())
    stream = torch.cuda.Stream()
    case = f'trt_b{batch}'
    batch_dir = OUTPUT / f'b{batch}'
    raw_dir = batch_dir / 'raw'
    raw_dir.mkdir(exist_ok=True)
    warmup_hashes = None
    for rep in range(-1, repeats):
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        signals=[]
        t = time.perf_counter()
        with torch.cuda.stream(stream):
            for group in chunks:
                for n in inputs:
                    buffers[n].copy_(torch.from_numpy(group[n]))
                if not context.execute_async_v3(stream.cuda_stream):
                    raise RuntimeError('TensorRT inference failed')
                values = {n:buffers[n].cpu().numpy() for n in outputs}
                signals.append(values)
        torch.cuda.synchronize()
        elapsed = time.perf_counter()-t
        hashes = {name:[hashlib.sha256(block[name].tobytes()).hexdigest() for block in signals] for name in outputs}
        if rep == -1:
            warmup_hashes = hashes
        rows = []
        for i in range(6):
            actual = {n:v[i%batch:i%batch+1] for n,v in signals[i//batch].items()}
            if rep == -1:
                np.savez_compressed(raw_dir / f'camera{i}.npz',**actual)
                with np.load(SIX / str(i) / 'reference.npz') as base:
                    py = compare(base,actual)
                ref = raw_dir / f'camera{i}.npz' if batch==1 else OUTPUT / 'b1' / 'raw' / f'camera{i}.npz'
                with np.load(ref) as base1:
                    b1 = compare(base1,actual)
                rows.append({'camera':src['cases'][i]['camera'],'image_sha256':src['cases'][i]['image_sha256'],
                             'pytorch':py,'current_trt_b1':b1})
        if rep == -1:
            save(batch_dir / 'camera_quality.json',rows)
            scores=[x['pytorch'] for x in rows]
            quality={k:sum(x[k] for x in scores) for k in ['matched','missing','extra']}
            quality.update(min_iou=min((v for x in scores for v in x['ious']),default=None),
                           max_score_delta=max((v for x in scores for v in x['score_deltas']),default=None),
                           raw_parity=all(x['raw_parity']['passed'] for x in scores))
            save(batch_dir/'quality.json',quality)
            continue
        counts = sum(int(np.count_nonzero(x['logits'].max(axis=-1) > np.log(.3/.7))) for x in signals)
        event={'case':case,'repeat':rep+1,'seconds':elapsed,'peak_allocated_mib':torch.cuda.max_memory_allocated()/2**20,
               'peak_reserved_mib':torch.cuda.max_memory_reserved()/2**20,'box_count':counts,
               'same_raw_as_warmup':hashes==warmup_hashes, 'raw_sha256':hashes}
        with (batch_dir/'runs.jsonl').open('a') as f:
            f.write(json.dumps(event)+'\n')
        print(event,flush=True)


def driver(repeats, retry_b6=False):
    OUTPUT.mkdir(exist_ok=True,parents=True)
    manifest = {'scope':'one scene-0061 frame, six distinct cameras, car. only, FP32',
        'warmups':1,'repeats':repeats, 'cases':list(CASES),'source_sha256':digest(Path(__file__)),
        'threshold':.3,'iou_match_threshold':.5,'model_revision':read(ORIGINAL/'manifest.json')['model_commit'],
        'image':os.environ.get('BENCH_IMAGE_ID'),'prior_engine_sha256':read(SIX/'comparison.json')['engine_sha256'],
        'boundary':'all 6 cameras; prepared host inputs -> device -> TensorRT -> host arrays',
        'torch_peaks':'PyTorch CUDA allocator only; excludes TensorRT native/context memory. See engine.json and external GPU sampling.'}
    if retry_b6:
        import shutil
        first=OUTPUT/'b6'/'attempt1_2g'
        first.mkdir(exist_ok=False)
        for name in ('export.log','build.log','export.json'):
            shutil.copy2(OUTPUT/'b6'/name,first/name)
        statuses=read(OUTPUT/'stages.json')
        save(first/'stages.json',statuses['trt_b6'])
        save(OUTPUT/'b6'/'retry.json',{'workspace_gib':4,'reason':'2 GiB pool could not provide tactic workspace of 3,107,151,680 bytes','source_sha256':manifest['source_sha256'],'new_onnx_export':True})
        batches=(6,)
        os.environ['TRT_WORKSPACE_GIB']='4'
    else:
        save(OUTPUT/'manifest.json',manifest)
        statuses={}
        batches=CASES
    for batch in batches:
        directory=OUTPUT/f'b{batch}'
        directory.mkdir(exist_ok=retry_b6)
        stages={}
        for phase in (['measure'] if batch==1 else ['export','build','measure']):
            print(f'B{batch} {phase} started',flush=True)
            cmd=[sys.executable,__file__,'--phase',phase,'--batch',str(batch),'--repeats',str(repeats)]
            start=time.perf_counter()
            start_unix=time.time()
            with (directory/f'{phase}.log').open('wb') as log:
                try:
                    res=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=900)
                    rc=res.returncode
                except subprocess.TimeoutExpired:
                    rc=124
            stages[phase]={'returncode':rc,'seconds':time.perf_counter()-start,'started_unix':start_unix}
            statuses[f'trt_b{batch}']=stages
            save(OUTPUT/'stages.json',statuses)
            print(f'B{batch} {phase} finished {stages[phase]}',flush=True)
            if rc: break
        paths=sorted(OUTPUT.glob('b*/runs.jsonl'))
        (OUTPUT/'runs.jsonl').write_text(''.join(p.read_text() for p in paths))
        save(OUTPUT/'quality.json',{f'trt_{p.parent.name}':read(p) for p in OUTPUT.glob('b*/quality.json')})
        if batch==1 and stages['measure']['returncode']:
            break
    return int(any(s.get('measure',{}).get('returncode',1) for s in statuses.values()))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase',choices=('driver','export','build','measure'),default='driver')
    parser.add_argument('--batch',type=int,choices=CASES,default=1)
    parser.add_argument('--repeats',type=int,default=3)
    parser.add_argument('--retry-b6',action='store_true',help='Preserve failed 2 GiB attempt; retry last case with 4 GiB workspace')
    args=parser.parse_args()
    if args.phase=='driver': return driver(args.repeats,args.retry_b6)
    import torch
    torch.set_num_threads(1)
    torch.manual_seed(42)
    torch.cuda.manual_seed_all(42)
    torch.backends.cuda.matmul.allow_tf32=False
    torch.backends.cudnn.allow_tf32=read(ORIGINAL/'manifest.json')['cudnn_tf32']
    if args.phase=='export': export(args.batch)
    if args.phase=='build': build(args.batch)
    if args.phase=='measure': measure(args.batch,args.repeats)
    return 0

if __name__=='__main__':
    raise SystemExit(main())
