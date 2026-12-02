"""Run VESPA's image segmentation stage on a native catalog frame."""
import argparse
import json
import os
from pathlib import Path
import sys
import zipfile


def projected_ranges(path, shape):
    import numpy as np
    arrays = []
    with zipfile.ZipFile(path) as archive:
        for name in ("row.npy", "col.npy", "distance.npy"):
            entry = archive.getinfo(name)
            if entry.file_size > 16 * 1024**2:
                raise ValueError("LiDAR array exceeds the frame size limit")
            with archive.open(entry) as stream:
                version = np.lib.format.read_magic(stream)
                if version not in ((1, 0), (2, 0)):
                    raise ValueError("Unsupported LiDAR array version")
                reader = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
                dimensions, _, dtype = reader(stream)
                if (len(dimensions) != 1 or dimensions[0] < 0 or dtype.kind not in "iuf"
                        or dimensions[0] * dtype.itemsize != entry.file_size - stream.tell()):
                    raise ValueError("Invalid projected LiDAR array")
                arrays.append(np.frombuffer(stream.read(), dtype=dtype))
    row, col, distance = arrays
    if row.ndim != 1 or row.shape != col.shape or row.shape != distance.shape:
        raise ValueError("Invalid A2D2 projected point arrays")
    # A2D2's supplied pixel coordinates refer to the original, distorted image.
    row, col = np.floor(row + 0.5), np.floor(col + 0.5)
    valid = ((row >= 0) & (row < shape[0]) & (col >= 0) & (col < shape[1])
             & np.isfinite(distance) & (distance > 0))
    return row[valid].astype(int), col[valid].astype(int), distance[valid]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("repo", "image", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--lidar", type=Path)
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
    ranges = projected_ranges(args.lidar, bgr.shape) if args.lidar else None
    with torch.inference_mode():
        detector = grounding_sam._VlmDetectorSingleton.get_model_instance(config["detector"])
        sam, processor = grounding_sam._SamSegmentatorSingleton.get_model_instance(config["segmentator"])
        masks = grounding_sam._predict_image(bgr, detector, sam, processor, config)
    labels = []
    for prediction in masks:
        mask = np.asarray(prediction.mask, dtype=bool)
        rows, cols = np.nonzero(mask)
        if not rows.size:
            continue
        label = {"name": prediction.label, "score": float(prediction.score),
                 "box": [int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1],
                 "maskPixels": int(rows.size)}
        if ranges is not None:
            row, col, distance = ranges
            selected = distance[mask[row, col]]
            label.update(lidarPoints=int(selected.size),
                         medianRangeM=round(float(np.median(selected)), 3) if selected.size else None)
        labels.append(label)
    result = {"width": bgr.shape[1], "height": bgr.shape[0], "labels": labels,
              "useLidar": ranges is not None, "detector": config["detector"], "segmentator": config["segmentator"]}
    args.output.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
