"""Summarize a finished six-camera Grounding DINO paired experiment."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.optimize import linear_sum_assignment


CASES = ("preprocess_reuse", "backbone_reuse")
METRICS = ("seconds", "peak_allocated_mib", "peak_reserved_mib", "box_count",
           "model_forwards", "backbone_requests", "backbone_calls")


def iou(a, b):
    def area(x):
        return max(0, x["xmax"] - x["xmin"]) * max(0, x["ymax"] - x["ymin"])
    intersection = area({key: (max if key in ("xmin", "ymin") else min)(a[key], b[key])
                         for key in ("xmin", "ymin", "xmax", "ymax")})
    union = area(a) + area(b) - intersection
    return intersection / union if union else float(a == b)


def pair_boxes(left, right, threshold=0.5):
    """Match within camera/class, prioritizing number above IoU gate, then sum IoU."""
    pairs = []
    for label in sorted({b["label"] for b in left} | {b["label"] for b in right}):
        a = [i for i, box in enumerate(left) if box["label"] == label]
        b = [i for i, box in enumerate(right) if box["label"] == label]
        if not a or not b:
            continue
        matrix = np.array([[iou(left[i]["box"], right[j]["box"]) for j in b] for i in a])
        score = (min(len(a), len(b)) + 1) * (matrix >= threshold) + matrix
        rows, cols = linear_sum_assignment(-score)
        for x, y in zip(rows, cols):
            if matrix[x, y] >= threshold:
                i, j = a[x], b[y]
                pairs.append({"label": label, "baseline_index": i, "candidate_index": j,
                              "iou": float(matrix[x, y]), "score_delta": abs(left[i]["score"] - right[j]["score"])})
    return pairs


def save_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def draw(vision, runs, box_stats):
    colors = {CASES[0]: "#2f567e", CASES[1]: "#ba602e"}
    fig, axes = plt.subplots(1, 3, figsize=(12.4, 3.8), layout="constrained")
    for ax, field, title, unit in zip(axes[:2], ["seconds", "peak_allocated_mib"],
            ["Detector wall time", "Peak allocated GPU memory"], ["Seconds", "MiB"]):
        for mode in CASES:
            values = sorted((r["repeat"], r[field]) for r in runs if r["case"] == mode)
            ax.plot(*zip(*values), marker="o", label=mode, color=colors[mode], linewidth=2)
        ax.set(title=title, xlabel="Paired repeat", ylabel=unit, xticks=sorted({r["repeat"] for r in runs}))
        ax.set_ylim(bottom=0); ax.grid(axis="y", alpha=.2)
    ax = axes[2]
    repeats = sorted({b["repeat"] for b in box_stats})
    for k, marker, color in [("mean_iou", "o", "#2c7466"), ("min_iou", "x", "#a05272")]:
        values = [b[k] for b in box_stats]
        ax.plot(repeats, [np.nan if v is None else v for v in values], marker=marker, color=color, label=k)
    ax.set(title="Same-class box agreement", xlabel="Paired repeat", ylabel="2D IoU", xticks=repeats, ylim=(0, 1.05))
    ax.grid(axis="y", alpha=.2); ax.legend(fontsize=8)
    axes[0].legend(fontsize=8)
    fig.suptitle("One nuScenes keyframe · six camera views · FP32 Grounding DINO", fontsize=13)
    out = vision / "graphs"; out.mkdir(exist_ok=True)
    for ext in ("png", "svg"):
        fig.savefig(out / ("detector_pairs." + ext), dpi=170)
    plt.close(fig)


def main(vision):
    manifest = json.loads((vision / "manifest.json").read_text())
    status = json.loads((vision / "status.json").read_text())
    if status.get("execution") != "completed":
        raise ValueError("Experiment is not complete")
    rows = [json.loads(s) for s in (vision / "events.jsonl").read_text().splitlines() if s.strip()]
    n = manifest["repeats"]
    expected = {(i, m) for i in range(1, n + 1) for m in CASES}
    by = {(r["repeat"], r["case"]): r for r in rows}
    if len(rows) != 2 * n or set(by) != expected:
        raise ValueError("Unexpected or duplicate repeat/case keys")
    channels = [s["channel"] for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
    all_pairs, camera_stats, box_stats = [], [], []
    for rep in range(1, n + 1):
        pair_values = []
        base_count = cand_count = 0
        expected_order = CASES if rep % 2 == 1 else CASES[::-1]
        if tuple(r["case"] for r in rows if r["repeat"] == rep) != expected_order:
            raise ValueError("Unexpected experiment order")
        for m in CASES:
            row = by[rep, m]
            cams = row["cameras"]
            if (len(channels) != 6 or [c["camera_index"] for c in cams] != list(range(6))
                    or sum(len(c["boxes"]) for c in cams) != row["box_count"]):
                raise ValueError("Camera rows are incomplete")
        for idx, channel in enumerate(channels):
            left, right = [by[rep, m]["cameras"][idx]["boxes"] for m in CASES]
            matched = pair_boxes(left, right)
            pair_values.extend(matched)
            base_count += len(left); cand_count += len(right)
            camera_stats.append({"repeat": rep, "channel": channel, "baseline": len(left),
                "candidate": len(right), "matched": len(matched), "exact_ordered_boxes": left == right})
            all_pairs.extend(dict(repeat=rep, channel=channel, **p) for p in matched)
        values = [p["iou"] for p in pair_values]
        box_stats.append({"repeat": rep, "baseline_boxes": base_count, "candidate_boxes": cand_count,
            "matched": len(values), "baseline_unmatched": base_count-len(values),
            "candidate_unmatched": cand_count-len(values), "min_iou": min(values, default=None),
            "mean_iou": sum(values)/len(values) if values else None,
            "max_abs_score_delta": max((p["score_delta"] for p in pair_values), default=None),
            "all_six_exact_in_order": all(c["exact_ordered_boxes"] for c in camera_stats if c["repeat"] == rep)})
    runs = [{k: r[k] for k in ("repeat", "case", *METRICS)} for r in rows]
    save_csv(vision / "runs.csv", runs); save_csv(vision / "quality_by_camera.csv", camera_stats)
    save_csv(vision / "quality_by_repeat.csv", box_stats)
    save_json(vision / "box_matches.json", all_pairs)
    times = {m: median(by[i, m]["seconds"] for i in range(1, n + 1)) for m in CASES}
    summary = {"scope": manifest["scope"], "scene": manifest["scene"], "sample_token": manifest["sample_token"],
        "repeats": n, "median_seconds": times, "median_time_reduction_percent": 100*(1-times[CASES[1]]/times[CASES[0]]),
        "quality_gate": "Same camera and class; maximum eligible one-to-one matches at IoU >= 0.5, then total IoU",
        "quality": box_stats, "all_camera_lists_exact": all(c["exact_ordered_boxes"] for c in camera_stats)}
    save_json(vision / "summary.json", summary)
    draw(vision, runs, box_stats)
    print(json.dumps(summary, allow_nan=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vision", type=Path, help="Run subdirectory containing vision/events.jsonl")
    main(parser.parse_args().vision)
