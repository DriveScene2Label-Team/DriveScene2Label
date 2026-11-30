"""Measure six real BGR views and reuse the installed detector pipeline's postprocess."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import time
import numpy as np
import torch
from trt_ten import OUT,SCRATCH,NAMES,OUTPUT_NAMES,config,processors,load_views,image_batch,tokens,bucket_map,digest,save


class FullRuntime:
    def __init__(self,lengths,precision):
        import tensorrt as trt
        self.log=trt.Logger(trt.Logger.WARNING)
        self.runtime=trt.Runtime(self.log)
        self.engines={}
        self.contexts={}
        self.buffers={}
        self.metadata={}
        self.stream=torch.cuda.Stream()
        suffix="model.engine" if precision=="fp32" else "model-fp16.engine"
        for n in lengths:
            path=SCRATCH/f"len{n}"/suffix
            engine=self.runtime.deserialize_cuda_engine(path.read_bytes())
            if engine is None:
                raise RuntimeError(f"Could not load {path}")
            names=[engine.get_tensor_name(i) for i in range(engine.num_io_tensors)]
            if set(names)!=set(NAMES+OUTPUT_NAMES):
                raise ValueError(names)
            shapes={k:tuple(engine.get_tensor_shape(k)) for k in names}
            dtypes={k:np.dtype(trt.nptype(engine.get_tensor_dtype(k))) for k in names}
            if not all(s[0]==6 for s in shapes.values()) or shapes["input_ids"]!=(6,n):
                raise ValueError(shapes)
            if any(dtypes[k]!=np.float32 for k in ("pixel_values",*OUTPUT_NAMES)):
                raise ValueError(f"Unexpected engine I/O dtype: {dtypes}")
            self.engines[n]=engine
            self.metadata[n]={"path":str(path),"sha256":digest(path),"io_shapes":shapes,
                         "io_dtypes":{k:v.name for k,v in dtypes.items()},
                         "context_bytes":engine.device_memory_size_v2}
        # The same CUDA stream serializes the three contexts, so their scratch lifetimes never overlap.
        max_bytes=max(e.device_memory_size_v2 for e in self.engines.values())
        self.workspace=torch.empty(max_bytes+512,dtype=torch.uint8,device="cuda")
        address=(self.workspace.data_ptr()+511)//512*512
        self.images={}
        for n,eng in self.engines.items():
            ctx=eng.create_execution_context(trt.ExecutionContextAllocationStrategy.USER_MANAGED)
            if ctx is None: raise RuntimeError("Could not create static execution context")
            ctx.set_device_memory(address,max_bytes)
            self.contexts[n]=ctx
            b={}
            for k in NAMES+OUTPUT_NAMES:
                shape=self.metadata[n]["io_shapes"][k]
                dtype=torch.from_numpy(np.empty((),self.metadata[n]["io_dtypes"][k])).dtype
                if k in NAMES[3:] and k in self.images:
                    b[k]=self.images[k]
                    if tuple(b[k].shape)!=shape or b[k].dtype!=dtype: raise ValueError(k)
                else:
                    b[k]=torch.empty(shape,dtype=dtype,device="cuda")
                    if k in NAMES[3:]: self.images[k]=b[k]
                if not ctx.set_tensor_address(k,b[k].data_ptr()):
                    raise RuntimeError(f"Failed to register {k}")
            self.buffers[n]=b

    def begin(self,images):
        self.events=[]
        with torch.cuda.stream(self.stream):
            for n,dev in self.images.items():
                dev.copy_(images[n])

    def predict(self,length,text):
        ctx=self.contexts[length]
        b=self.buffers[length]
        with torch.cuda.stream(self.stream):
            for n,v in text.items():
                b[n].copy_(v)
            start=torch.cuda.Event(enable_timing=True)
            end=torch.cuda.Event(enable_timing=True)
            start.record(self.stream)
            if not ctx.execute_async_v3(self.stream.cuda_stream):
                raise RuntimeError(f"TensorRT execute L{length} failed")
            end.record(self.stream)
            self.events.append((start,end))
            return {n:b[n].cpu() for n in OUTPUT_NAMES}

    def engine_seconds(self):
        return sum(a.elapsed_time(b) for a,b in self.events)/1000


def materialize(raw,post,sizes,threshold):
    # Use the published pipeline code including int truncation, nonzero, stable descending sort and threshold.
    groups=[]
    for i,size in enumerate(sizes):
        chunks=[{"candidate_label":name,"target_size":size,"is_last":j==len(raw)-1,
                 **{n:v[i:i+1] for n,v in preds.items()}} for j,(name,preds) in enumerate(raw)]
        groups.append(post.postprocess(chunks,threshold=threshold))
    return groups


def measure(precision,mode):
    from transformers.pipelines.zero_shot_object_detection import ZeroShotObjectDetectionPipeline
    m=config()
    case=("trt-split-" if mode=="split" else "trt-")+precision
    out=OUT/case
    out.mkdir(parents=True,exist_ok=True)
    views,sensors=load_views(m)
    tok,proc=processors(m)
    groups,mapping=bucket_map(tok,m["classes"])
    # Verify the current preprocessor against the original, separately archived car inputs.
    archive=Path("/archive/experiments/20261118T054437Z-resume/six-cameras")
    old=json.loads((archive/"comparison.json").read_text())["cases"]
    by_camera={r["camera"]:i for i,r in enumerate(old)}
    checked={}
    source={**image_batch(proc,views),**tokens(tok,"car.")}
    for i,sensor in enumerate(sensors):
        j=by_camera[sensor["channel"]]
        assert old[j]["image_sha256"]==sensor["sha256"]
        with np.load(archive/str(j)/"inputs.npz") as prev:
            checked[sensor["channel"]]={k:np.array_equal(v[i:i+1].numpy(),prev[k]) for k,v in source.items()}
        if not all(checked[sensor["channel"]].values()):
            raise ValueError(f"Archived inputs differ: {sensor['channel']}, {checked}")
    del source
    if mode=="split":
        from trt_split import SplitRuntime
        runtime=SplitRuntime(tuple(groups),precision)
    else:
        runtime=FullRuntime(tuple(groups),precision)
    post=ZeroShotObjectDetectionPipeline.__new__(ZeroShotObjectDetectionPipeline)
    post.framework="pt"
    post.image_processor=proc
    meta=dict(case=case,scope="one frame, six camera BGR arrays, ten separate prompts, GT-free 2D output",
        sample_token=m["sample_token"],scene=m["scene"],threshold=m["threshold"],prompts=m["classes"],
        model=m["model"],model_commit=m["model_commit"],camera_order=[s["channel"] for s in sensors],
        image_sha256=[s["sha256"] for s in sensors],tokenization=mapping,adapter_sha256=digest(Path(__file__)),
        docker_image=os.environ.get("BENCH_IMAGE_ID"),warmups=1,repeats=3,precision=precision,
        gpu=torch.cuda.get_device_name(),pytorch=torch.__version__,runtime=getattr(runtime,"metadata",{}),
        original_car_tensor_parity_by_camera=checked,
        timing="preloaded BGR arrays through per-image RGB conversion and HF image preprocessing, ten independently tokenized prompts, H2D, native engine forwards, D2H, installed per-image HF pipeline postprocessing and sorted boxes; raw artifact serialization outside timer",
        engine_timing="CUDA event duration around enqueue only, sum of sequential engine operations")
    save(out/"manifest.json",meta)
    rows=[]
    warmhash=None
    with torch.inference_mode(),(out/"events.jsonl").open("w") as events:
        for rep in range(4):
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
            t=time.perf_counter()
            images=image_batch(proc,views)
            sizes=[torch.tensor([[im.shape[0],im.shape[1]]],dtype=torch.int32) for im in views]
            texts=[(name+".",tokens(tok,name+".")) for name in m["classes"]]
            prep=time.perf_counter()-t
            runtime.begin(images)
            raw=[]
            for prompt,txt in texts:
                raw.append((prompt,runtime.predict(txt["input_ids"].shape[1],txt)))
            torch.cuda.synchronize()
            mid=time.perf_counter()
            boxes=materialize(raw,post,sizes,m["threshold"])
            duration=time.perf_counter()-t
            engine=runtime.engine_seconds()
            allocated=torch.cuda.max_memory_allocated()/2**20
            reserved=torch.cuda.max_memory_reserved()/2**20
            rd=out/"raw"/("warmup" if rep==0 else f"repeat-{rep}")
            rd.mkdir(parents=True,exist_ok=True)
            rawhash={}
            for idx,(prompt,preds) in enumerate(raw):
                arrays={key:v.numpy() for key,v in preds.items()}
                name=f"{idx:02d}-{m['classes'][idx].replace(' ','_')}.npz"
                np.savez_compressed(rd/name,**arrays)
                rawhash[prompt]={k:hashlib.sha256(a.tobytes()).hexdigest() for k,a in arrays.items()}
            if rep==0: warmhash=rawhash
            cameras=[{"camera_index":i,"channel":s["channel"],"count":len(boxes[i]),"boxes":boxes[i]} for i,s in enumerate(sensors)]
            row=dict(case=case,repeat=rep,seconds=duration,engine_seconds=engine,preprocessing_seconds=prep,
                     binding_forward_transfer_seconds=mid-t-prep,postprocessing_seconds=duration-(mid-t),
                     peak_allocated_mib=allocated,peak_reserved_mib=reserved,
                     box_count=sum(len(b) for b in boxes),cameras=cameras,raw_sha256=rawhash,
                     raw_directory=str(rd.relative_to(out)),same_raw_as_warmup=rawhash==warmhash)
            if not rep:
                save(out/"warmup.json",row)
            else:
                rows.append(row)
                events.write(json.dumps(row,allow_nan=False)+"\n")
                events.flush()
            print(case,rep,round(duration,3),round(engine,3),row["box_count"],row["same_raw_as_warmup"],flush=True)
    save(out/"runtime-summary.json",dict(case=case,repeats=3,median_seconds=statistics.median(r["seconds"] for r in rows),
        median_engine_seconds=statistics.median(r["engine_seconds"] for r in rows),
        boxes=[r["box_count"] for r in rows],raw_repeats_equal=all(r["same_raw_as_warmup"] for r in rows)))
