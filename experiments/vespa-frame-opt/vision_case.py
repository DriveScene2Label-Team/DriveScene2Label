"""Isolate vision feature reuse within one camera and one sequential detector call."""
from collections import Counter
from contextlib import contextmanager
import time
import torch
from grounding_probe import reuse_image_preprocessing

CASES=("preprocess_reuse","backbone_reuse")

@contextmanager
def per_camera(backbone, enable, counts):
    original=backbone.forward
    was_local="forward" in vars(backbone)
    saved=None
    def measured(*args, **kwargs):
        nonlocal saved
        counts["backbone_requests"]+=1
        if enable and saved is not None:
            return list(saved[0]), list(saved[1])
        counts["backbone_calls"]+=1
        output=original(*args,**kwargs)
        if enable:
            # Grounding DINO appends one scale to the position list in each forward.
            saved=(tuple(output[0]),tuple(output[1]))
        return output
    backbone.forward=measured
    try:
        yield
    finally:
        if was_local:
            backbone.forward=original
        else:
            del backbone.forward

def compare_vision_backbone(detector, images, class_names, threshold, *, repeats=2, on_run=None):
    if len(images)!=6 or repeats<1 or detector.model.training:
        raise ValueError("Expected six camera images, eval mode and at least one repeat")
    device=next(detector.model.parameters()).device
    backbone=detector.model.model.backbone
    labels=[name+"." for name in class_names]
    def run(case,views):
        counts=Counter()
        per_view=[]
        def count_forward(mod,args):
            counts["model_forwards"]+=1
        handle=detector.model.register_forward_pre_hook(count_forward)
        try:
            torch.cuda.synchronize(device)
            torch.cuda.reset_peak_memory_stats(device)
            start=time.perf_counter()
            with torch.no_grad(),reuse_image_preprocessing(detector):
                for index,image in enumerate(views):
                    before=time.perf_counter()
                    with per_camera(backbone,case==CASES[1],counts):
                        boxes=detector(image,candidate_labels=labels,threshold=threshold)
                    torch.cuda.synchronize(device)
                    per_view.append({"camera_index":index,"seconds":time.perf_counter()-before,"boxes":boxes})
            torch.cuda.synchronize(device)
            duration=time.perf_counter()-start
            expected_forwards=len(views)*len(labels)
            expected_backbone=len(views) if case==CASES[1] else expected_forwards
            if counts["model_forwards"]!=expected_forwards or counts["backbone_calls"]!=expected_backbone:
                raise RuntimeError(f"Unexpected detector computation: {dict(counts)}")
            return {"case":case,"seconds":duration,"peak_allocated_mib":torch.cuda.max_memory_allocated(device)/1048576,
                    "peak_reserved_mib":torch.cuda.max_memory_reserved(device)/1048576,"box_count":sum(len(v["boxes"]) for v in per_view),
                    **counts,"cameras":per_view}
        finally:
            handle.remove()
    warmup={case:run(case,images[:1])["seconds"] for case in CASES}
    rows=[]
    for rep in range(repeats):
        for case in (CASES if rep%2==0 else CASES[::-1]):
            result=run(case,images)
            result["repeat"]=rep+1
            if on_run:
                on_run(result)
            rows.append(result)
    return {"warmup_seconds":warmup,"cases":list(CASES),"runs":rows}
