"""Single-frame, six-camera preprocessing comparison on the split mixed-FP16 engines."""
import argparse
import json
from pathlib import Path
import site
import time

import cv2
import numpy as np
import torch

import trt_split
from integrated import run as integrated_run
from trt_measure import materialize
from trt_ten import OUT, config, processors, bucket_map, tokens, image_batch, split_image_batch, load_views, save

RESULT = OUT/"prep-offload"
SHAPE = (900,1600,3)
RESIZED = (750,1333)
PACKAGES = Path("/scratch/prep-packages")


def enable_extra_packages():
    # Preserve the versions of numpy, torch and Transformers used by the detector.
    site.addsitedir(str(PACKAGES))
    import nvidia
    extra = str(PACKAGES/"nvidia")
    if extra not in nvidia.__path__:
        nvidia.__path__ = list(nvidia.__path__)+[extra]


def encoded_views(paths):
    return [np.frombuffer(p.read_bytes(),dtype=np.uint8) for p in paths]


def decode(encoded):
    return [cv2.imdecode(jpeg,cv2.IMREAD_COLOR) for jpeg in encoded]


class DaliImages:
    def __init__(self,processor):
        enable_extra_packages()
        from nvidia.dali import fn, types, pipeline_def
        if processor.resample!=2 or not (processor.do_normalize and processor.do_resize and processor.do_rescale):
            raise ValueError("Unsupported Grounding DINO processor")
        if processor.size!={"shortest_edge":800,"longest_edge":1333} or processor.pad_size is not None:
            raise ValueError("Unsupported resize or padding contract")
        scale = processor.rescale_factor
        @pipeline_def(batch_size=6,num_threads=2,device_id=0,exec_dynamic=False,prefetch_queue_depth=1)
        def make_pipeline():
            encoded = fn.external_source(name="jpeg",device="cpu",dtype=types.UINT8,ndim=1)
            shape = fn.peek_image_shape(encoded)
            rgb = fn.decoders.image(encoded,device="mixed",output_type=types.RGB,adjust_orientation=False)
            resized = fn.resize(rgb,device="gpu",resize_y=RESIZED[0],resize_x=RESIZED[1],
                                interp_type=types.INTERP_LINEAR,antialias=True,dtype=types.UINT8)
            batch = fn.crop_mirror_normalize(resized,device="gpu",dtype=types.FLOAT,output_layout="CHW",
                                             mean=[v/scale for v in processor.image_mean],
                                             std=[v/scale for v in processor.image_std])
            return batch,shape
        self.pipeline=make_pipeline()
        self.pipeline.build()

    def prepare(self,encoded):
        if len(encoded)!=6:
            raise ValueError("This static engine takes exactly six JPEGs")
        self.pipeline.feed_input("jpeg",encoded)
        output,shapes=self.pipeline.run()
        if any(tuple(s)!=SHAPE for s in shapes.as_array()):
            raise ValueError("The unpadded static graph expects six 900x1600 RGB views")
        return torch.from_dlpack(output.as_tensor())


class Detector:
    def __init__(self,manifest):
        from transformers.pipelines.zero_shot_object_detection import ZeroShotObjectDetectionPipeline
        self.manifest=manifest
        self.tok,self.processor=processors(manifest)
        groups,_=bucket_map(self.tok,manifest["classes"])
        trt_split.AUDIT=RESULT/"runtime"
        self.runtime=trt_split.SplitRuntime(tuple(groups),"fp16")
        self.post=ZeroShotObjectDetectionPipeline.__new__(ZeroShotObjectDetectionPipeline)
        self.post.framework="pt"
        self.post.image_processor=self.processor
        self.sizes=[torch.tensor([list(SHAPE[:2])],dtype=torch.int32) for _ in range(6)]

    def infer(self,images,unpadded):
        texts=[(label+".",tokens(self.tok,label+".")) for label in self.manifest["classes"]]
        self.runtime.begin(images,unpadded=unpadded)
        raw=[(label,self.runtime.predict(text["input_ids"].shape[1],text)) for label,text in texts]
        return materialize(raw,self.post,self.sizes,self.manifest["threshold"])

    def prepare_cpu(self,views,mode):
        if len(views)!=6 or any(im.shape!=SHAPE or im.dtype!=np.uint8 for im in views):
            raise ValueError("Unexpected camera geometry or dtype")
        if mode=="reference":
            return image_batch(self.processor,views)
        data,unpadded=split_image_batch(self.processor,views,(6,3,*RESIZED))
        if not unpadded:
            raise ValueError("Unpadded pixels do not match this engine")
        return data


class Direct:
    def __init__(self,detector, mode):
        self.detector=detector
        self.mode=mode
        self.dali=DaliImages(detector.processor) if mode=="dali" else None

    def predict(self,encoded=None,views=None):
        with torch.inference_mode(),torch.cuda.stream(self.detector.runtime.stream):
            if self.dali:
                images={"pixel_values":self.dali.prepare(encoded)}
            else:
                images=self.detector.prepare_cpu(views if views is not None else decode(encoded),self.mode)
            boxes=self.detector.infer(images, self.mode!="reference")
            return boxes


def record_case(mode,rows):
    case=RESULT/mode
    case.mkdir(parents=True,exist_ok=True)
    (case/"events.jsonl").write_text("".join(json.dumps(r,allow_nan=False)+"\n" for r in rows))


def benchmark(modes):
    manifest=config()
    views,sensors=load_views(manifest)
    paths=[Path(manifest["dataset"])/s["file"] for s in sensors]
    data=encoded_views(paths)
    assert all(np.array_equal(a,b) for a,b in zip(views,decode(data)))
    detector=Detector(manifest)
    arms={mode:Direct(detector,mode) for mode in modes}
    if "dali" in arms:
        with torch.inference_mode(),torch.cuda.stream(detector.runtime.stream):
            gpu=arms["dali"].dali.prepare(data).cpu()
            host=image_batch(detector.processor,views)["pixel_values"]
            err=(gpu-host).abs()
            save(RESULT/"dali"/"pixels.json",{"shape":list(gpu.shape),"max_abs":err.max().item(),
                        "mean_abs":err.mean().item(),"exact_fraction":(gpu==host).float().mean().item()})
            del gpu,host,err
    rows={mode:[] for mode in modes}
    for rep in range(4):
        offset=max(0,rep-1)%len(modes)
        for mode in modes[offset:]+modes[:offset]:
            # Only reset the mask provenance between configurations. In steady state the
            # two optimized modes keep the same valid mask even across frame boundaries.
            torch.cuda.synchronize()
            t,cpu=time.perf_counter(),time.process_time()
            boxes=arms[mode].predict(encoded=data)
            torch.cuda.synchronize()
            seconds,cpu_seconds=time.perf_counter()-t,time.process_time()-cpu
            row={"case":mode,"repeat":rep,"seconds":seconds,"cpu_seconds":cpu_seconds,
                 "engine_seconds":detector.runtime.engine_seconds(),
                 "box_count":sum(map(len,boxes)),"cameras":[{"camera_index":i,"channel":s["channel"],
                 "boxes":b,"count":len(b)} for i,(b,s) in enumerate(zip(boxes,sensors))]}
            print(mode,rep,round(seconds,4),row["box_count"],flush=True)
            if rep:
                rows[mode].append(row)
                record_case(mode,rows[mode])
            else:
                save(RESULT/mode/"warmup.json",row)


def live(mode):
    directory=RESULT/"integrated"/mode
    directory.mkdir(parents=True,exist_ok=True)
    def factory(_,manifest):
        if mode=="triton":
            from prep_server import Client
            client=Client()
            detector=client
        else:
            detector=Detector(manifest)
            arm=Direct(detector,mode)
        paths=[Path(manifest["dataset"])/s["file"] for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
        def predict(views):
            if mode=="triton": return client.predict(encoded_views(paths))
            if mode=="dali": return arm.predict(encoded=encoded_views(paths))
            return arm.predict(views=views)
        return detector,predict
    integrated_run(mode,directory,root=RESULT,predictor_factory=factory)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["bench","live"])
    p.add_argument("modes",nargs="+",choices=["reference","mask","dali","triton"])
    a=p.parse_args()
    if a.action=="bench": benchmark(a.modes)
    else:
        if len(a.modes)!=1: p.error("Run each live case in a fresh process")
        live(a.modes[0])
