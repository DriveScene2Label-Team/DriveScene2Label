"""Run VESPA's image segmentation stage on a native catalog frame."""
import argparse
import json
import os
from pathlib import Path
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("repo", "image", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--gt", type=Path)
    args = parser.parse_args()

    import cv2
    import numpy as np
    import torch
    import yaml
    from PIL import Image

    np.__dict__.setdefault("bool", np.bool_)
    np.__dict__.setdefault("int", int)
    sys.path.insert(0, str(args.repo))
    from src.image import grounding_sam
    from grounding_runtime import configure_detection

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable")
    torch.set_num_threads(int(os.environ.get("VESPA_NUM_THREADS", "1")))
    config = yaml.safe_load((args.repo / "configs/vlm/p_final.yaml").read_text())["grounding_sam"]
    configure_detection(grounding_sam, "backbone")
    with Image.open(args.image) as image:
        if image.format != "PNG" or image.width * image.height > 16_000_000:
            raise ValueError("Unsupported native frame")
        bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    started = time.monotonic()
    with torch.inference_mode():
        detector = grounding_sam._VlmDetectorSingleton.get_model_instance(config["detector"])
        sam, processor = grounding_sam._SamSegmentatorSingleton.get_model_instance(config["segmentator"])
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
    args.output.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
