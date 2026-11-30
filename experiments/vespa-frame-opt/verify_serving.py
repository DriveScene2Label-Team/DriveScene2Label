"""GPU smoke test of the serving adapter, using the same upstream singleton and BGR images as VESPA.

Example: python verify_serving.py --vision /out/vision-final --output /out/serving-smoke
"""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import random
import sys
import time
import traceback


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def run(args):
    import numpy as np
    np.__dict__.setdefault("bool", np.bool_)
    import cv2
    import torch
    import transformers
    import yaml
    from PIL import Image

    sys.path.insert(0, str(args.repo))
    sys.path.insert(0, str(args.services))
    from src.image import grounding_sam
    import grounding_runtime
    from grounding_runtime import configure_detection

    manifest = json.loads((args.vision / "manifest.json").read_text())
    raw = (args.vision / "events.jsonl").read_bytes()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    base = [row for row in rows if row["case"] == "preprocess_reuse" and row["repeat"] == 1]
    if len(base) != 1 or manifest["sample_token"] != "ca9a282c9e77460f8360f564131a8af5":
        raise ValueError("Missing unique frame-zero reference")
    reference = {camera["camera_index"]: camera["boxes"] for camera in base[0]["cameras"]}
    camera_sensors = [s for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
    if sorted(reference) != list(range(6)) or len(camera_sensors) != 6:
        raise ValueError("Expected six reference camera outputs")
    config = args.repo / "configs/vlm/p_final.yaml"
    if sha(config.read_bytes()) != manifest["config_sha256"]:
        raise ValueError("Config differs from reference")
    cfg = yaml.safe_load(config.read_text())["grounding_sam"]
    if (cfg["class_names"], cfg["det_threshold"], cfg["detector"]) != (
        manifest["classes"], manifest["threshold"], manifest["model"]
    ) or len(cfg["class_names"]) != 10:
        raise ValueError("Detector, prompts or threshold differs from reference")
    root = Path(manifest["dataset"])
    images = []
    for row in camera_sensors:
        path = root / row["file"]
        if sha(path.read_bytes()) != row["sha256"]:
            raise ValueError(f"Unexpected file: {row['channel']}")
        bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
        with Image.open(path) as im:
            if not np.array_equal(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), np.asarray(im.convert("RGB"))):
                raise ValueError(f"Decoded BGR input does not match reference: {row['channel']}")
        images.append(bgr)

    random.seed(manifest["seed"])
    np.random.seed(manifest["seed"])
    torch.manual_seed(manifest["seed"])
    torch.set_num_threads(1)
    if (torch.__version__, transformers.__version__) != (manifest["torch"], manifest["transformers"]):
        raise ValueError("PyTorch or Transformers version differs from reference")
    t = time.perf_counter()
    detector = grounding_sam._VlmDetectorSingleton.get_model_instance(cfg["detector"])
    if detector is not grounding_sam._VlmDetectorSingleton.get_model_instance(cfg["detector"]):
        raise ValueError("Upstream detector singleton not reused")
    gpu = next(detector.model.parameters()).device
    dtype = str(next(detector.model.parameters()).dtype)
    if gpu.type != "cuda" or detector.model.training or dtype != manifest["model_dtype"] or (
        detector.model.config._commit_hash != manifest["model_commit"]
    ):
        raise ValueError("Serving model, precision, device or eval state differs from reference")
    torch.cuda.synchronize(gpu)
    model_seconds = time.perf_counter()-t
    backbone = detector.model.model.backbone
    original = grounding_sam._vlm_detection
    report = {"sample_token":manifest["sample_token"], "model":cfg["detector"], "model_commit":manifest["model_commit"],
              "device":torch.cuda.get_device_name(gpu), "dtype":dtype, "torch":torch.__version__, "transformers":transformers.__version__,
              "model_load_seconds":model_seconds, "source_events_sha256":sha(raw),
              "serving_adapter":str(Path(grounding_runtime.__file__).resolve()),
              "source_hashes":{p.name:sha(p.read_bytes()) for p in
                              [args.services/"grounding_runtime.py", args.services/"grounding_probe.py", args.services/"vespa_runner.py"]},
              "config_sha256":sha(config.read_bytes()), "gpu_container_image":os.environ.get("BENCH_IMAGE_ID"),
              "classes":cfg["class_names"],"threshold":cfg["det_threshold"],"runs":[]}
    save(args.output/"manifest.json",report)
    with (args.output/"events.jsonl").open("x") as log:
        for mode in ([args.mode] if args.candidate_only else ["reuse", args.mode]):
            grounding_sam._vlm_detection = original
            configure_detection(grounding_sam, mode)
            try:
                def invoke(frame):
                    return grounding_sam._vlm_detection(frame,detector,cfg["class_names"],cfg["det_threshold"])
                t = time.perf_counter()
                warm_images = images if args.warm_full_frame else images[:1]
                warm = [invoke(img) for img in warm_images]
                torch.cuda.synchronize(gpu)
                warmup_seconds=time.perf_counter()-t
                if any(boxes != reference[i] for i, boxes in enumerate(warm)):
                    save(args.output/f"{mode}-warmup-mismatch.json",{"expected":reference,"actual":warm})
                    raise ValueError(f"{mode}: warmup differs from reference")
                # Count executions below the cached wrapper, rather than calls to the wrapper itself.
                # The layer count is checked independently for the old and new serving configurations.
                for rep in range(1,args.repeats+1):
                    counts = Counter()
                    def hook(key):
                        def count(_module, _args):
                            counts[key]+=1
                        return count
                    frames = []
                    torch.cuda.reset_peak_memory_stats(gpu)
                    with ExitStack() as stack:
                        for key,module in (("model_forwards",detector.model),("backbone_requests",backbone),
                                           ("feature_extractions",backbone.conv_encoder)):
                            stack.callback(module.register_forward_pre_hook(hook(key)).remove)
                        torch.cuda.synchronize(gpu)
                        t = time.perf_counter()
                        for i,img in enumerate(images):
                            t_cam=time.perf_counter()
                            before=counts.copy()
                            boxes=invoke(img)
                            torch.cuda.synchronize(gpu)
                            frames.append({"channel":camera_sensors[i]["channel"], "camera_index":i,
                                           "seconds":time.perf_counter()-t_cam, "count":len(boxes),
                                           "calls":dict(counts-before),"exact_in_order":boxes==reference[i],"boxes":boxes})
                        seconds=time.perf_counter()-t
                    expected_calls=10 if mode=="reuse" else 1
                    verified=all(v["exact_in_order"] and v["calls"].get("model_forwards")==10 and
                                 v["calls"].get("feature_extractions")==expected_calls for v in frames)
                    row={"case":mode,"repeat":rep,"seconds":seconds,"warmup_seconds":warmup_seconds,
                         **dict(counts),"box_count":sum(v["count"] for v in frames),
                         "peak_allocated_mib":torch.cuda.max_memory_allocated(gpu)/1048576,
                         "peak_reserved_mib":torch.cuda.max_memory_reserved(gpu)/1048576,
                         "verified":verified,"cameras":frames}
                    log.write(json.dumps(row,allow_nan=False)+"\n")
                    log.flush()
                    print(mode,rep,seconds,dict(counts),row["box_count"],verified,flush=True)
                    report["runs"].append({k:v for k,v in row.items() if k!="cameras"})
                    if not verified:
                        raise ValueError(f"{mode}: serving forward counts or ordered boxes failed")
            finally:
                grounding_sam._vlm_detection=original
    save(args.output/"summary.json",report)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vision",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--mode",default="backbone")
    p.add_argument("--candidate-only", action="store_true")
    p.add_argument("--warm-full-frame", action="store_true")
    p.add_argument("--repo",type=Path,default=Path("/opt/vespa"))
    p.add_argument("--services",type=Path,default=Path("/project/services"))
    p.add_argument("--repeats",type=int,default=1)
    args=p.parse_args()
    if args.mode=="reuse" or args.repeats<1:
        p.error("A distinct candidate mode and at least one repeat are required")
    args.output.mkdir(parents=True,exist_ok=False)
    try:
        run(args)
    except BaseException:
        save(args.output/"status.json",{"status":"failed","traceback":traceback.format_exc()})
        raise
    save(args.output/"status.json",{"status":"completed"})


if __name__=="__main__":
    main()
