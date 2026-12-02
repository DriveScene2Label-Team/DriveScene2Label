"""Evaluate post-inference masks and boxes against the selected native frame."""
import json
from statistics import mean


def iou(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - intersection
    return intersection / union if union > 0 else 0


def box_metrics(truth, predictions, classes, ignored=()):
    gt = [(name, box) for name, box in truth if name in classes]
    pred = [p for p in predictions if p["name"] in classes]
    pairs = sorted(((iou(box, p["box"]), i, j) for i, (name,box) in enumerate(gt)
                    for j,p in enumerate(pred) if name == p["name"]), reverse=True)
    used_g, used_p, matched = set(), set(), []
    for overlap,i,j in pairs:
        if overlap < 0.5:
            break
        if i not in used_g and j not in used_p:
            used_g.add(i)
            used_p.add(j)
            matched.append(overlap)
    # This is a frame diagnostic with an explicit IoU rule, not the official KITTI benchmark.
    excluded = sum(j not in used_p and any(iou(p["box"], box) >= 0.5 for box in ignored) for j,p in enumerate(pred))
    n = len(pred) - excluded
    return dict(metric="same_class_box_iou_0.5", evaluatedClasses=sorted(classes), gt=len(gt), predictions=n,
                tp=len(matched), fp=n-len(matched), fn=len(gt)-len(matched), ignoredPredictions=excluded,
                precision=len(matched)/n if n else None, recall=len(matched)/len(gt) if gt else None,
                missRate=1-len(matched)/len(gt) if gt else None, meanMatchedIoU=mean(matched) if matched else None)


def score_frame(path, predictions, masks, shape):
    if path.suffix == ".png":
        from PIL import Image
        import numpy as np
        with Image.open(path) as image:
            truth = np.asarray(image)
        if truth.shape != shape:
            raise ValueError("GT mask dimensions differ from the camera image")
        valid = truth != 11
        classes = {}
        for class_id, label in ((8,"car"), (9,"pedestrian")):
            target = (truth == class_id)
            predicted = np.zeros(shape, dtype=bool)
            for p in masks:
                if str(p.label).strip().lower().rstrip(".") == label:
                    predicted |= np.asarray(p.mask, dtype=bool)
            predicted &= valid
            intersection = int((target & predicted).sum())
            union = int((target | predicted).sum())
            classes[label] = dict(gtPixels=int(target.sum()), predictedPixels=int(predicted.sum()),
                                  intersection=intersection, union=union, iou=intersection/union if union else None)
        values = [row["iou"] for row in classes.values() if row["iou"] is not None]
        return dict(metric="semantic_iou_car_pedestrian", classes=classes, validPixels=int(valid.sum()),
                    meanIoU=mean(values) if values else None)
    if path.suffix == ".txt":
        truth, ignored = [], []
        for line in path.read_text().splitlines():
            fields = line.split()
            if not fields:
                continue
            box = list(map(float, fields[4:8]))
            if fields[0] == "DontCare":
                ignored.append(box)
            else:
                truth.append((fields[0].lower(), box))
        return box_metrics(truth, predictions, {"car","pedestrian","truck"}, ignored)
    raise ValueError("Unknown GT format")


def kitti_center_metrics(calibration, annotations, world_boxes):
    """Class-matched centers within 2 m in BEV, in the rectified color-camera frame."""
    import numpy as np
    classes = {"car", "truck", "pedestrian", "bicycle"}
    p = next(line for line in calibration.read_text().splitlines() if line.startswith("P2:"))
    matrix = np.asarray(p.split()[1:], dtype=float).reshape(3, 4)
    offset = np.linalg.solve(matrix[:, :3], matrix[:, 3])
    truth = []
    for line in annotations.read_text().splitlines():
        fields = line.split()
        if len(fields) < 15 or fields[0].lower() not in classes:
            continue
        height = float(fields[8])
        x, y, z = np.asarray(fields[11:14], dtype=float) + offset
        if height > 0 and z > 0:
            truth.append((fields[0].lower(), np.asarray([z, -x, -(y - height / 2)])))
    predictions = [(box["detection_name"], np.asarray(box["translation"])) for box in world_boxes
                   if box["detection_name"] in classes]
    distances = sorted((float(np.linalg.norm((g - p)[:2])), i, j, float(np.linalg.norm(g - p)))
                       for i, (name, g) in enumerate(truth) for j, (label, p) in enumerate(predictions) if name == label)
    matched_gt, matched_pred, errors = set(), set(), []
    for distance, i, j, error in distances:
        if distance > 2:
            break
        if i not in matched_gt and j not in matched_pred:
            matched_gt.add(i)
            matched_pred.add(j)
            errors.append(error)
    return dict(metric="same_class_bev_center_2m", evaluatedClasses=sorted(classes), gt=len(truth),
                predictions=len(predictions), tp=len(errors), fp=len(predictions)-len(errors), fn=len(truth)-len(errors),
                precision=len(errors)/len(predictions) if predictions else None,
                recall=len(errors)/len(truth) if truth else None, meanCenterErrorM=mean(errors) if errors else None)
