"""Regenerate the serving smoke-test comparison from its saved summary.json."""

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def draw(summary_path, output):
    runs = json.loads(summary_path.read_text(encoding="utf-8-sig"))["runs"]
    if [r["case"] for r in runs] != ["reuse", "backbone"] or not all(r["verified"] for r in runs):
        raise ValueError("Expected one verified measurement each for reuse and backbone")
    if runs[0]["box_count"] != runs[1]["box_count"]:
        raise ValueError("Both measurements must have the same detection count")

    figure, axes = plt.subplots(1, 2, figsize=(8.3, 3.35))
    figure.subplots_adjust(top=.77, bottom=.20, wspace=.38)
    labels = ["Preprocessing\nreuse", "Backbone\nreuse"]
    colors = ["#38596f", "#ad552f"]
    figure.suptitle("Serving adapter on one keyframe · six cameras", x=.08, y=.98,
                    ha="left", fontsize=14, fontweight="bold")
    panels = [("seconds", "Detector elapsed time", "Seconds"),
              ("feature_extractions", "Image feature extractions", "Calls")]
    for axis, (key, title, unit) in zip(axes, panels):
        values = [row[key] for row in runs]
        bars = axis.bar(labels, values, color=colors, width=.58)
        numbers = [f"{v:.2f} s" if key == "seconds" else str(v) for v in values]
        axis.bar_label(bars, labels=numbers, padding=3, fontsize=10)
        axis.set_ylim(0, max(values) * 1.19)
        axis.set_title(title, loc="left", fontsize=11)
        axis.set_ylabel(unit)
        axis.set_axisbelow(True)
        axis.grid(axis="y", alpha=.2)
        axis.spines[["top", "right"]].set_visible(False)
    count = runs[0]["box_count"]
    figure.text(.08, .018,
                f"One measured run per mode, after warmup. Both returned the same {count} ordered detections.",
                fontsize=8, color="#45596b")
    output.mkdir(parents=True, exist_ok=True)
    for extension in ("png", "svg"):
        figure.savefig(output / f"serving-comparison.{extension}", dpi=160,
                       bbox_inches="tight", pad_inches=.15)
    plt.close(figure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--out", type=Path, help="Default: graphs next to the summary")
    args = parser.parse_args()
    draw(args.summary, args.out or args.summary.parent / "graphs")