"""Score one saved VESPA run against the original nuScenes annotations, without rerunning inference."""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from math import dist, hypot
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai-server"))
from tools.eval_converted import CLASSES, Tables


def gt_velocity(ann, annotations, samples):
    before = annotations.get(ann["prev"], ann)
    after = annotations.get(ann["next"], ann)
    seconds = (samples[after["sample_token"]]["timestamp"] - samples[before["sample_token"]]["timestamp"]) / 1e6
    limit = 3 if before is not ann and after is not ann else 1.5
    if 0 < seconds <= limit:
        return [(b - a) / seconds for a, b in zip(before["translation"][:2], after["translation"][:2])]


def evaluate(root, run, scene_name, include_frames=False):
    data = Tables(root, "v1.0-mini")
    scene, = [s for s in data.J("scene") if s["name"] == scene_name]
    samples = {s["token"]: s for s in data.J("sample")}
    tokens = {k for k, s in samples.items() if s["scene_token"] == scene["token"]}
    positions = {token: m[:2, 3] for _, token, m, _ in data.lidar(tokens, frame="ego")}
    result_file, = run.glob("outs/vlm/*/#out_labels/*_" + scene_name + "_8class.json")
    raw = result_file.read_bytes()
    results = json.loads(raw)["results"]
    if set(results) != tokens or set(positions) != tokens:
        raise ValueError("Prediction and GT must cover exactly the selected scene")
    categories = {c["token"]: CLASSES.get(c["name"]) for c in data.J("category")}
    instances = {i["token"]: categories[i["category_token"]] for i in data.J("instance")}
    annotations = {a["token"]: a for a in data.J("sample_annotation")}
    gt = defaultdict(list)
    for a in annotations.values():
        token = a["sample_token"]
        cls = instances[a["instance_token"]]
        if token in tokens and cls and a["num_lidar_pts"] and dist(a["translation"][:2], positions[token]) <= 50:
            gt[token, cls].append(a)
    counts = defaultdict(lambda: [0, 0, 0])
    centre, velocity_error, gt_speeds, predicted_speeds = [], [], [], []
    frame_metrics = []
    for token in sorted(results, key=lambda key: samples[key]["timestamp"]):
        predictions = results[token]
        frame_gt, frame_pred = 0, 0
        first_center, first_speed = len(centre), len(gt_speeds)
        for cls in sorted(set(CLASSES.values())):
            truth = gt[token, cls]
            found = [p for p in predictions if p["detection_name"] == cls and dist(p["translation"][:2], positions[token]) <= 50]
            counts[cls][0] += len(truth)
            counts[cls][1] += len(found)
            frame_gt += len(truth)
            frame_pred += len(found)
            pairs = sorted((dist(a["translation"][:2], b["translation"][:2]), i, j)
                           for i, a in enumerate(truth) for j, b in enumerate(found))
            used_gt, used_pred = set(), set()
            for error, i, j in pairs:
                if error > 2:
                    break
                if i in used_gt or j in used_pred:
                    continue
                used_gt.add(i)
                used_pred.add(j)
                centre.append(error)
                speed = gt_velocity(truth[i], annotations, samples)
                if speed is not None and found[j].get("velocity") is not None:
                    predicted_velocity = found[j]["velocity"][:2]
                    velocity_error.append(dist(speed, predicted_velocity))
                    gt_speeds.append(hypot(*speed))
                    predicted_speeds.append(hypot(*predicted_velocity))
            counts[cls][2] += len(used_gt)
        if include_frames:
            center_errors = centre[first_center:]
            velocities = velocity_error[first_speed:]
            matched = len(center_errors)
            frame_metrics.append(dict(sample_token=token, timestamp_us=samples[token]["timestamp"],
                gt=frame_gt, predictions_total=len(predictions), predictions_evaluated=frame_pred,
                tp=matched, fp=frame_pred-matched, fn=frame_gt-matched,
                mean_bev_error_m=mean(center_errors) if matched else None,
                gt_mean_speed_mps=mean(gt_speeds[first_speed:]) if velocities else None,
                predicted_mean_speed_mps=mean(predicted_speeds[first_speed:]) if velocities else None,
                mean_velocity_vector_error_mps=mean(velocities) if velocities else None))
    g, p, t = map(sum, zip(*counts.values()))
    speed_errors = [abs(p - g) for p, g in zip(predicted_speeds, gt_speeds)]
    report = dict(scene=scene_name, frames=len(tokens), run_id=run.name, sha256=hashlib.sha256(raw).hexdigest(),
                  source_url="https://www.nuscenes.org/nuscenes", gt=g, predictions_evaluated=p,
                  predictions_total=sum(map(len, results.values())), tp=t, fp=p-t, fn=g-t,
                  precision=t/p if p else None, recall=t/g if g else None, miss_rate=(g-t)/g if g else None,
                  matched_center_mae_m=mean(centre) if centre else None, matched_velocities=len(velocity_error),
                  gt_mean_speed_mps=mean(gt_speeds) if gt_speeds else None,
                  predicted_mean_speed_mps=mean(predicted_speeds) if predicted_speeds else None,
                  mean_absolute_speed_error_mps=mean(speed_errors) if speed_errors else None,
                  speed_wape=sum(speed_errors)/sum(gt_speeds) if sum(gt_speeds)>0 else None,
                  mean_velocity_vector_error_mps=mean(velocity_error) if velocity_error else None,
                  by_class={k:dict(gt=v[0],predicted=v[1],matched=v[2]) for k,v in sorted(counts.items())})
    events = [json.loads(line) for line in (run/"stage-events.jsonl").read_text().splitlines()]
    times = [datetime.fromisoformat(e["at"]) for e in events]
    if times:
        report.update(first_stage_at=min(times).isoformat(), last_stage_at=max(times).isoformat())
        wall = (max(times)-min(times)).total_seconds()
        report.update(measured_stage_window_seconds=wall, stage_window_fps=len(tokens)/wall if wall else None)
    if include_frames:
        report["frame_metrics"] = frame_metrics
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("--scene", default="scene-0061")
    parser.add_argument("--per-frame", action="store_true", help="also emit GT counts and motion errors for each sample")
    opts = parser.parse_args()
    print(json.dumps(evaluate(opts.root, opts.run, opts.scene, opts.per_frame), allow_nan=False))
