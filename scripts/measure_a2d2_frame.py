"""Compare a saved VESPA keyframe with original A2D2 box centers in the sensor frame."""
import argparse
import json
from math import dist, hypot
from pathlib import Path
from statistics import mean

import numpy as np


def evaluate(cache, image_path, annotations):
    sample = cache["samples"][image_path]
    scan_from_world = np.linalg.inv(sample["worldFromScan"])
    classes = {"Car": "car", "Pedestrian": "pedestrian", "Truck": "truck",
               "Bus": "bus", "Bicycle": "bicycle"}
    truth = [(classes[obj["class"]], obj["center"]) for obj in annotations.values()
             if obj["class"] in classes and hypot(*obj["center"][:2]) <= 50]
    predicted = []
    for box in sample["boxes"]:
        center = (scan_from_world @ [*box["translation"], 1])[:3].tolist()
        if box["detection_name"] in classes.values() and hypot(*center[:2]) <= 50:
            predicted.append((box["detection_name"], center))
    pairs = sorted((dist(gc[:2], pc[:2]), i, j)
                   for i, (g, gc) in enumerate(truth)
                   for j, (p, pc) in enumerate(predicted) if p == g)
    used_gt, used_pred, matched = set(), set(), []
    for error, i, j in pairs:
        if error > 2:
            break
        if i in used_gt or j in used_pred:
            continue
        used_gt.add(i)
        used_pred.add(j)
        matched.append(dict(category=truth[i][0], gt_center_m=truth[i][1],
                            predicted_center_m=predicted[j][1], bev_error_m=error,
                            center_3d_error_m=dist(truth[i][1], predicted[j][1])))
    n = len(matched)
    return dict(metric="same_class_bev_center_2m_within_50m", image=image_path,
                source_url="https://a2d2-dataset.github.io/", run_id=cache["scene3d"]["runId"],
                evaluated_classes=sorted(classes.values()), gt=len(truth),
                predictions=len(predicted), tp=n, fp=len(predicted)-n, fn=len(truth)-n,
                precision=n/len(predicted) if predicted else None,
                recall=n/len(truth) if truth else None,
                miss_rate=1-n/len(truth) if truth else None,
                mean_bev_error_m=mean(r["bev_error_m"] for r in matched) if matched else None,
                mean_center_3d_error_m=mean(r["center_3d_error_m"] for r in matched) if matched else None,
                matches=matched)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="native scene.json created by the worker")
    parser.add_argument("image_path", help="image path relative to the original archive root")
    parser.add_argument("annotations", type=Path, help="original label3D frame JSON")
    args = parser.parse_args()
    print(json.dumps(evaluate(json.loads(args.cache.read_text()), args.image_path,
                              json.loads(args.annotations.read_text())), allow_nan=False))
