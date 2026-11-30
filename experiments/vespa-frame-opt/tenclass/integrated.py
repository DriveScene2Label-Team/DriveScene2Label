"""Run a warm live detector inside the real, otherwise cold, one-frame rigid VESPA runner."""
import argparse
import copy
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import torch

from downstream import events, input_hash, payload
from trt_ten import OLD,OUT,config,load_views,read,save,tokens,processors,image_batch,split_image_batch,bucket_map
from verify_http import make_fixture

CASES=("backbone","trt-fp32","trt-split-fp32","trt-fp16","trt-split-fp16")
DEFAULT_CASE = "trt-split-fp16"


def sha(array):
    return hashlib.sha256(array.tobytes()).hexdigest()


def trt_predictor(case,manifest):
    from trt_measure import FullRuntime,materialize
    from transformers.pipelines.zero_shot_object_detection import ZeroShotObjectDetectionPipeline
    tok,processor=processors(manifest)
    groups,_=bucket_map(tok,manifest["classes"])
    precision=case.split("-")[-1]
    if "-split-" in case:
        from trt_split import SplitRuntime
        runtime=SplitRuntime(tuple(groups),precision)
    else:
        runtime=FullRuntime(tuple(groups),precision)
    post=ZeroShotObjectDetectionPipeline.__new__(ZeroShotObjectDetectionPipeline)
    post.framework="pt"
    post.image_processor=processor
    def predict(views, *, prepared=None):
        with torch.inference_mode():
            if prepared is not None:
                if "-split-" not in case:
                    raise ValueError("Prepared inputs require the split detector")
                images,unpadded=prepared
            elif "-split-" in case:
                shape=runtime.prefix.inputs["pixel_values"][0]
                images,unpadded=split_image_batch(processor,views,shape)
            else:
                images=image_batch(processor,views)
            sizes=[torch.tensor([[im.shape[0],im.shape[1]]],dtype=torch.int32) for im in views]
            texts=[(name+".",tokens(tok,name+".")) for name in manifest["classes"]]
            if "-split-" in case:
                runtime.begin(images,unpadded=unpadded)
            else:
                runtime.begin(images)
            raw=[(label,runtime.predict(text["input_ids"].shape[1],text)) for label,text in texts]
            return materialize(raw,post,sizes,manifest["threshold"])
    return runtime,predict


def run(case,directory, *, root=OUT, predictor_factory=trt_predictor):
    sys.path[:0]=["/project/services","/opt/vespa"]
    for name,value in {"bool":np.bool_,"int":int,"atan2":np.arctan2,"concat":np.concatenate}.items():
        np.__dict__.setdefault(name,value)
    import main_pseudo_vlm as vlm
    import src.image.grounding_sam as sam
    import vespa_runner
    from grounding_runtime import configure_detection
    from rigid_cache import checksum
    m=config()
    sample=m["sample_token"]
    rows=events(root,case)
    if sorted(rows)!=[1,2,3]:
        raise ValueError("Incomplete detector reference")
    ref_2d=payload(rows[1])
    if any(payload(r)!=ref_2d for r in rows.values()):
        raise ValueError("The three saved 2D inputs differ; select a replay explicitly")
    replay=root/"downstream"/case
    idx=read(replay/"index.json")
    key=idx["repeats"]["1"]
    if key!=input_hash(ref_2d): raise ValueError("Replay did not use the expected detector output")
    ref_3d=read(replay/idx["runs"][key]["directory"]/"boxes.json")
    views,sensors=load_views(m)
    names=[s["channel"] for s in sensors]
    bgr=[sha(im) for im in views]
    if len(set(bgr))!=6: raise ValueError("Ambiguous BGR images")
    index_for_hash={h:i for i,h in enumerate(bgr)}
    original=sam._vlm_detection
    os.chdir("/opt/vespa")
    t=time.perf_counter()
    if case=="backbone":
        detector=sam._VlmDetectorSingleton.get_model_instance(m["model"])
        if detector.model.config._commit_hash!=m["model_commit"]:
            raise ValueError("Unexpected baseline checkpoint")
        namespace=SimpleNamespace(_vlm_detection=original)
        configure_detection(namespace,"backbone")
        def predict(warm_views):
            return [namespace._vlm_detection(im,detector,m["classes"],m["threshold"]) for im in warm_views]
    else:
        detector,predict=predictor_factory(case,m)
    torch.cuda.synchronize()
    load_s=time.perf_counter()-t
    t=time.perf_counter()
    warm=predict(views)
    torch.cuda.synchronize()
    warm_s=time.perf_counter()-t
    warm_match=warm==ref_2d
    del views,warm
    print(f"[{case}] prepared detector in {load_s:.3f}s; full warm-up {warm_s:.3f}s",flush=True)

    captured=[]
    frame_indices={}
    served={}
    history=[]
    batch_results=None
    calls=0
    original_loader=vlm.load_dataset_scene
    def observed_loader(*args,**kwargs):
        scene=original_loader(*args,**kwargs)
        frame,=scene.frames
        if frame.sample_token!=sample or set(frame.camera_imgs)!=set(names):
            raise ValueError("Unexpected live scene or sensor set")
        for i,channel in enumerate(names):
            value=frame.camera_imgs[channel]
            if sha(value)!=bgr[i]: raise ValueError("Runner decoded different pixels")
            captured.append(value)
            frame_indices[id(value)]=i
        return scene

    def observed_detect(frame,model,class_names,threshold):
        nonlocal batch_results,calls
        if list(class_names)!=m["classes"] or threshold!=m["threshold"] or len(captured)!=6:
            raise ValueError("Invalid live detection configuration")
        i=frame_indices.get(id(frame))
        if i is None: i=index_for_hash[sha(frame)]
        if i in served: raise ValueError("Duplicate camera")
        history.append(names[i])
        if case=="backbone":
            calls+=1
            answer=original(frame,model,class_names,threshold)
        else:
            if batch_results is None:
                calls+=1
                batch_results=predict(captured)
            answer=batch_results[i]
        served[i]=copy.deepcopy(answer)
        return answer

    with tempfile.TemporaryDirectory(prefix="vespa-integrated-fixture-") as tmp:
        fixture,repo,_=make_fixture(Path(tmp),m)
        path=Path(tempfile.mkdtemp(prefix="runner-",dir=directory))
        argv=["--repo",str(repo),"--config",str(repo/"configs/vlm/p_final.yaml"),"--scene",m["scene"],
              "--data-root",str(fixture),"--dataset-version","v1.0-mini","--output-root",str(path),
              "--class-mode","8","--rigid","--experiment-seed","42","--job-id","6130",
              "--grounding-preprocess","backbone" if case=="backbone" else "baseline"]
        with ExitStack() as scope:
            scope.enter_context(patch.object(vlm,"load_dataset_scene",observed_loader))
            scope.enter_context(patch.object(sam,"_vlm_detection",observed_detect))
            if case!="backbone":
                scope.enter_context(patch.object(sam._VlmDetectorSingleton,"get_model_instance",staticmethod(lambda *_:detector)))
            scope.enter_context(patch.object(sys,"argv",[vespa_runner.__file__,*argv]))
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
            t=time.perf_counter()
            vespa_runner.main()
            torch.cuda.synchronize()
            seconds=time.perf_counter()-t
            alloc=torch.cuda.max_memory_allocated()/2**20
            reserved=torch.cuda.max_memory_reserved()/2**20
    p,=list((path/"outs").glob("**/#out_labels/*.json"))
    boxes_file=read(p)
    if set(boxes_file["results"])!={sample} or boxes_file.get("track_frames")!=[sample]:
        raise ValueError("Incorrect output frame")
    boxes=boxes_file["results"][sample]
    if sorted(served)!=list(range(6)) or calls!=(6 if case=="backbone" else 1):
        raise ValueError("Unexpected camera or detector call count")
    actual=[served[i] for i in range(6)]
    source_match=[a==b for a,b in zip(actual,ref_2d)]
    stages={}
    stage_counts={}
    for line in (path/"stage-events.jsonl").read_text().splitlines():
        event=json.loads(line)
        if event["event"]=="completed":
            k=event["stage"]
            stages[k]=stages.get(k,0)+event["wall_seconds"]
            stage_counts[k]=stage_counts.get(k,0)+1
    if stage_counts.get("grounding_dino_detection")!=6 or not stage_counts.get("result_json_write"):
        raise ValueError("Incomplete runner instrumentation")
    cache_ok=checksum(path/"rigid-state.pkl.gz")==read(path/"rigid-manifest.json")["sha256"]
    okay=all(source_match) and boxes==ref_3d and cache_ok and warm_match
    save(directory/"boxes.json",boxes)
    save(directory/"detections.json",[{"camera":c,"camera_index":i,"boxes":a} for i,(c,a) in enumerate(zip(names,actual))])
    rec=dict(case=case,scene=m["scene"],sample_token=sample,seconds=seconds,verified_2d=all(source_match),
        verified_3d=boxes==ref_3d,warmup_verified_2d=warm_match,verified=okay,box_count=len(boxes),
        box_count_2d=sum(map(len,actual)),box_counts_by_camera=[len(a) for a in actual],
        warmup_seconds=warm_s,detector_init_seconds=load_s,repeat=1,stage_seconds=stages,stage_calls=stage_counts,
        camera_callback_order=history,detector_calls=calls,replay_input_sha256=key,live_output_sha256=input_hash(actual),
        camera_bgr_sha256=dict(zip(names,bgr)),sensor_jpeg_sha256={s["channel"]:s["sha256"] for s in sensors},
        rigid_cache_checksum_valid=cache_ok,peak_allocated_mib=alloc,peak_reserved_mib=reserved,
        runner_result=str(p.relative_to(directory)),source_runner_sha256=hashlib.sha256(Path(vespa_runner.__file__).read_bytes()).hexdigest(),
        timing="One wall-clock CUDA-synchronized actual rigid runner call in a fresh process. All detectors initialized and warmed on all six BGR views once before the clock. Runner independently reads the fixture's six JPEGs and LiDAR sweep after the clock starts. Includes loading SAM and appearance DINOv2 on first use, live detector output, SAM, LiDAR and 3D result/rigid cache writes. Stage timers are nested, and must not be summed. The import of upstream modules, construction of the single-sweep fixture, and separate warmup JPEG decode/verification are outside.",
        detector_scope="Native PyTorch backbone mode processes each camera during the VESPA loop." if case=="backbone" else
          "At the first actual VESPA detector callback, the six runner-loaded arrays are inferred live using ten independent text prompts; the remaining callbacks return that frame's corresponding camera result.")
    save(directory/"summary.json",rec)
    print(case,"wall",seconds,"boxes",len(boxes),"exact2d",rec["verified_2d"],"exact3d",rec["verified_3d"],flush=True)
    if not okay: raise ValueError("Integrated detector or geometry differs; audit saved.")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--case",choices=CASES,help=f"Detector configuration (default: {DEFAULT_CASE})")
    mode.add_argument("--cases",nargs="+",choices=CASES)
    a=p.parse_args()
    if a.cases:
        if len(set(a.cases))!=len(a.cases): p.error("Duplicate case")
        for case in a.cases:
            subprocess.run([sys.executable,"-u",__file__,"--case",case],check=True)
    elif a.case:
        d=OUT/"integrated"/a.case
        d.mkdir(parents=True,exist_ok=True)
        run(a.case,d)
    else:
        # Keep demo runs separate from the per-case benchmark used in the report.
        demo_root = OUT / "demo"
        demo_root.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix=DEFAULT_CASE + "-", dir=demo_root))
        print(f"One-frame demo output: {directory}", flush=True)
        run(DEFAULT_CASE, directory)
