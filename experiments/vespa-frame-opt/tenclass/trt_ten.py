"""Static six-camera Grounding DINO export with a checked text-mask layout per length."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import torch
sys.path.insert(0,"/project/tools")
OUT=Path("/out")
OLD=Path("/old")
SCRATCH=Path("/scratch")
NAMES=("input_ids","token_type_ids","attention_mask","pixel_values","pixel_mask")
OUTPUT_NAMES=("logits","pred_boxes")
LENGTHS=(4,5,7)

def read(p):
    return json.loads(p.read_text())

def save(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(p.suffix+".tmp")
    tmp.write_text(json.dumps(x,indent=2,allow_nan=False)+"\n")
    tmp.replace(p)

def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def config():
    m=read(OLD/"vision-final/manifest.json")
    assert m["sample_token"]=="ca9a282c9e77460f8360f564131a8af5" and len(m["classes"])==10
    torch.set_num_threads(1)
    torch.manual_seed(m["seed"])
    torch.backends.cuda.matmul.allow_tf32=m["matmul_tf32"]
    torch.backends.cudnn.allow_tf32=m["cudnn_tf32"]
    return m

def processors(m):
    from transformers import AutoTokenizer,AutoImageProcessor
    kw=dict(revision=m["model_commit"],local_files_only=True)
    return AutoTokenizer.from_pretrained(m["model"],**kw),AutoImageProcessor.from_pretrained(m["model"],**kw)

def load_views(m):
    import cv2
    sensors=[s for s in m["sensors"] if s["channel"].startswith("CAM_")]
    assert len(sensors)==len({s["sha256"] for s in sensors})==6
    views=[]
    for s in sensors:
        p=Path(m["dataset"])/s["file"]
        assert digest(p)==s["sha256"]
        im=cv2.imread(str(p),cv2.IMREAD_COLOR)
        assert im.shape==(900,1600,3)
        views.append(im)
    return views,sensors

def image_batch(proc,views):
    from PIL import Image
    import cv2
    rows=[proc(Image.fromarray(cv2.cvtColor(im,cv2.COLOR_BGR2RGB)),return_tensors="pt") for im in views]
    return {n:torch.cat([r[n] for r in rows],dim=0) for n in NAMES[3:]}


def split_image_batch(proc,views,expected_shape):
    """Omit the mask only for six individually resized, unpadded Grounding DINO images."""
    from PIL import Image
    import cv2
    if (type(proc).__name__!="GroundingDinoImageProcessor" or not proc.do_pad
            or getattr(proc,"pad_size",None) is not None or len(views)!=expected_shape[0]):
        return image_batch(proc,views),False
    rows=[proc(Image.fromarray(cv2.cvtColor(im,cv2.COLOR_BGR2RGB)),do_pad=False,
               return_tensors="pt")["pixel_values"] for im in views]
    if not all(tuple(p.shape[1:])==tuple(expected_shape[1:]) for p in rows):
        return image_batch(proc,views),False
    return {"pixel_values":torch.cat(rows)},True

def tokens(tok,prompt):
    row=tok(prompt,return_tensors="pt")
    return {n:row[n].repeat(6,1).contiguous() for n in NAMES[:3]}

def bucket_map(tok,classes):
    from transformers.models.grounding_dino.modeling_grounding_dino import generate_masks_with_special_tokens_and_transfer_map,SPECIAL_TOKENS
    refs,groups,mapping={},{},{}
    for label in classes:
        ids=tokens(tok,label+".")["input_ids"]
        n=ids.shape[1]
        mask,pos=generate_masks_with_special_tokens_and_transfer_map(ids)
        layout=[(i,v) for i,v in enumerate(ids[0].tolist()) if v in SPECIAL_TOKENS]
        if n not in refs:
            refs[n]=(mask,pos,layout)
            groups[n]=[]
        assert torch.equal(mask,refs[n][0]) and torch.equal(pos,refs[n][1]) and layout==refs[n][2]
        groups[n].append(label)
        mapping[label]=dict(ids=ids[0].tolist(),length=n,special_layout=layout,
            text_mask_sha256=hashlib.sha256(mask.numpy().tobytes()).hexdigest(),
            position_ids_sha256=hashlib.sha256(pos.numpy().tobytes()).hexdigest())
    assert set(groups)==set(LENGTHS)
    return groups,mapping

def export(length):
    import onnx
    from probe_grounding_runtime import register_boolean_or
    from transformers import AutoModelForZeroShotObjectDetection
    m=config()
    tok,proc=processors(m)
    groups,mapping=bucket_map(tok,m["classes"])
    prompt=groups[length][0]+"."
    views,_=load_views(m)
    inp={**tokens(tok,prompt),**image_batch(proc,views)}
    model=AutoModelForZeroShotObjectDetection.from_pretrained(m["model"],revision=m["model_commit"],local_files_only=True).eval().cuda()
    assert {p.dtype for p in model.parameters() if p.is_floating_point()}=={torch.float32}
    class Wrapper(torch.nn.Module):
        def __init__(self,inner):
            super().__init__()
            self.inner=inner
        def forward(self,*values):
            res=self.inner(**dict(zip(NAMES,values)),return_dict=True)
            return res.logits,res.pred_boxes
    register_boolean_or()
    dst=SCRATCH/f"len{length}"
    dst.mkdir(parents=True,exist_ok=True)
    path=dst/"model.onnx"
    with torch.no_grad():
        torch.onnx.export(Wrapper(model).eval(),tuple(inp[n].cuda() for n in NAMES),str(path),
            input_names=list(NAMES),output_names=list(OUTPUT_NAMES),opset_version=18,dynamo=False,external_data=True)
    onnx.checker.check_model(str(path))
    meta=dict(length=length,model=m["model"],model_commit=m["model_commit"],representative=prompt,
              tokenization=mapping,classes=groups[length],onnx_sha256=digest(path),
              input_shapes={n:list(t.shape) for n,t in inp.items()},script_sha256=digest(Path(__file__)))
    save(dst/"export.json",meta)
    save(OUT/"trt-fp32"/dst.name/"export.json",meta)

def build(length):
    import tensorrt as trt
    config()
    dst=SCRATCH/f"len{length}"
    onnx=dst/"model.onnx"
    meta=read(dst/"export.json")
    assert digest(onnx)==meta["onnx_sha256"]
    log=trt.Logger(trt.Logger.WARNING)
    builder=trt.Builder(log)
    graph=builder.create_network(0)
    parser=trt.OnnxParser(graph,log)
    if not parser.parse_from_file(str(onnx)):
        raise ValueError([str(parser.get_error(i)) for i in range(parser.num_errors)])
    cfg=builder.create_builder_config()
    cfg.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE,4<<30)
    cfg.clear_flag(trt.BuilderFlag.TF32)
    cache_path=SCRATCH/"tenclass-fp32.timingcache"
    cache=cfg.create_timing_cache(cache_path.read_bytes() if cache_path.exists() else b"")
    cfg.set_timing_cache(cache,False)
    start=time.perf_counter()
    blob=builder.build_serialized_network(graph,cfg)
    secs=time.perf_counter()-start
    if blob is None:
        raise RuntimeError("TensorRT builder returned no engine.")
    tmp=dst/"model.engine.tmp"
    with tmp.open("wb") as f:
        f.write(blob)
    path=dst/"model.engine"
    tmp.replace(path)
    cache_path.write_bytes(bytes(cfg.get_timing_cache().serialize()))
    info=dict(length=length,tensorrt=trt.__version__,device=torch.cuda.get_device_name(),build_seconds=secs,
              onnx_sha256=meta["onnx_sha256"],engine_sha256=digest(path),engine_bytes=path.stat().st_size,
              workspace_gib=4,builder_tf32=False)
    save(dst/"build.json",info)
    save(OUT/"trt-fp32"/dst.name/"build.json",info)

def driver():
    out=OUT/"trt-fp32"
    out.mkdir(parents=True,exist_ok=True)
    stages={}
    for phase,nums in (("export",LENGTHS),("build",LENGTHS),("measure",[None])):
        for n in nums:
            case=f"len{n}" if n else "six-camera"
            d=out/case
            d.mkdir(parents=True,exist_ok=True)
            step=f"{phase}-{case}"
            if n and (d/f"{phase}.json").exists() and (SCRATCH/case/("model.engine" if phase=="build" else "model.onnx")).is_file():
                print("Reusing completed",step,flush=True)
                continue
            cmd=[sys.executable,"-u",__file__,phase]
            if n: cmd.extend(["--length",str(n)])
            print("Starting",step,flush=True)
            start=time.time()
            with (d/f"{phase}-{int(start)}.log").open("wb") as log:
                rc=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT).returncode
            stages[step]=dict(returncode=rc,start_unix=start,seconds=time.time()-start)
            save(out/"latest-stages.json",stages)
            if rc: raise RuntimeError(f"{step} failed; see {d}")
            print("Completed",step,stages[step],flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase",choices=("full","export","build","measure"))
    p.add_argument("--length",type=int,choices=LENGTHS)
    p.add_argument("--precision",choices=("fp32","fp16"),default="fp32")
    p.add_argument("--mode",choices=("full","split"),default="full")
    a=p.parse_args()
    if a.phase=="full": driver()
    elif a.phase=="measure":
        from trt_measure import measure
        measure(a.precision,a.mode)
    elif a.length is None: p.error("provide a token length")
    else: (export if a.phase=="export" else build)(a.length)
