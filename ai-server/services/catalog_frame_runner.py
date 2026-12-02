"""Run VESPA's image segmentation stage on a native catalog frame."""
import argparse
from types import SimpleNamespace
import json
import os
from pathlib import Path
import sys
import time


def infer(args, state, resident):
    import cv2
    import numpy as np
    import torch
    import yaml
    from PIL import Image

    np.__dict__.setdefault("bool", np.bool_)
    np.__dict__.setdefault("int", int)
    if str(args.repo) not in sys.path:
        sys.path.insert(0, str(args.repo))
    from src.image import grounding_sam
    from grounding_runtime import configure_detection

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable")
    torch.set_num_threads(int(os.environ.get("VESPA_NUM_THREADS", "1")))
    config = yaml.safe_load((args.repo / "configs/vlm/p_final.yaml").read_text())["grounding_sam"]
    if not state:
        configure_detection(grounding_sam, "backbone")
    with Image.open(args.image) as image:
        if image.format != "PNG" or image.width * image.height > 16_000_000:
            raise ValueError("Unsupported native frame")
        bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    started = time.monotonic()
    with torch.inference_mode():
        reused = bool(state)
        detector = grounding_sam._VlmDetectorSingleton.get_model_instance(config["detector"])
        sam, processor = grounding_sam._SamSegmentatorSingleton.get_model_instance(config["segmentator"])
        # The long-lived worker parks CPU weights between requests so other GPU jobs can run.
        if reused:
            detector.model.to(detector.device)
            sam.to(detector.device)
        torch.cuda.synchronize()
        ready = time.monotonic()
        masks = grounding_sam._predict_image(bgr, detector, sam, processor, config)
    torch.cuda.synchronize()
    inferred = time.monotonic()
    labels = []
    for prediction in masks:
        mask = np.asarray(prediction.mask, dtype=bool)
        rows, cols = np.nonzero(mask)
        if not rows.size:
            continue
        label = {"name": prediction.label, "score": float(prediction.score),
                 "box": [int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1],
                 "maskPixels": int(rows.size)}
        labels.append(label)
    result = {"width": bgr.shape[1], "height": bgr.shape[0], "labels": labels,
              "useLidar": False, "modelLoadSeconds":ready-started, "inferenceSeconds":inferred-ready, "detector": config["detector"], "segmentator": config["segmentator"]}
    if args.gt:
        from catalog_frame_metrics import score_frame
        result["evaluation"] = score_frame(args.gt,labels,masks,bgr.shape[:2])
    offload_start = time.monotonic()
    if resident:
        detector.model.to("cpu")
        sam.to("cpu")
        torch.cuda.empty_cache()
        torch.cuda.synchronize()
        state["loaded"] = True
    result["modelCacheHit"] = reused
    result["modelOffloadSeconds"] = round(time.monotonic() - offload_start, 6) if resident else 0
    args.output.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--worker", action="store_true")
    for flag in ("image", "output", "gt"):
        parser.add_argument("--" + flag, type=Path)
    args = parser.parse_args()
    if not args.worker:
        if not args.image or not args.output:
            parser.error("--image and --output are required")
        infer(args, {}, False)
        return
    state = {}
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8") as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        for line in sys.stdin:
            try:
                request = json.loads(line)
                work = SimpleNamespace(repo=args.repo, image=Path(request["image"]), output=Path(request["output"]),
                                       gt=Path(request["gt"]) if request.get("gt") else None)
                infer(work, state, True)
            except Exception:
                import traceback
                traceback.print_exc(file=sys.stderr)
                print("FAILED", file=replies, flush=True)
                return
            print("OK", file=replies, flush=True)


if __name__ == "__main__":
    main()
