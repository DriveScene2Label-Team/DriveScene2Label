"""Verify the published hashes, both scene outputs, and GPU statistics using only Python."""
import csv
import hashlib
import json
from pathlib import Path
from statistics import mean, median


ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "results/tenclass-20261130-220557"
SCENE = RUNS / "scene-schedule"


def verify_hashes():
    lines = (ROOT / "published-files.sha256").read_text(encoding="utf-8").splitlines()
    for line in lines:
        expected, name = line.split("  ", 1)
        actual = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"SHA-256 mismatch: {name}")
    return len(lines)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_scene():
    baseline = SCENE / "interleaved-01"
    candidate = SCENE / "staged-01"
    labels = read_json(candidate / "labels.json")
    frames = set(labels["results"])
    for name in ("detections.json", "mask-hashes.json"):
        output = read_json(candidate / name)
        if set(output) != frames or output != read_json(baseline / name):
            raise ValueError(f"Frame outputs differ: {name}")
    if labels != read_json(baseline / "labels.json"):
        raise ValueError("Final 3D labels or track IDs differ")
    if len(frames) != 39 or len(labels["track_frames"]) != 39:
        raise ValueError("Incomplete scene")
    count = sum(len(boxes) for boxes in labels["results"].values())
    if count != 1306:
        raise ValueError(f"Unexpected 3D box count: {count}")
    return len(frames), count


def verify_gpu():
    with (RUNS / "execution-scene-order-staged/gpu.csv").open(encoding="utf-8") as source:
        samples = list(csv.DictReader(source))
    table = SCENE / "interleaved-01-vs-staged-01/gpu-utilization-by-phase.csv"
    with table.open(encoding="utf-8") as source:
        for phase in csv.DictReader(source):
            values = [int(row["utilization_pct"]) for row in samples if row["utilization_pct"]
                      and phase["start_utc"] <= row["utc"] <= phase["end_utc"]]
            measured = (len(values), round(mean(values), 3), median(values), min(values), max(values),
                        sum(value >= 90 for value in values))
            reported = tuple(float(phase[key]) for key in (
                "samples", "mean_percent", "median_percent", "min_percent", "max_percent",
                "samples_at_least_90_percent"))
            if measured != reported:
                raise ValueError(f"GPU samples differ from report: {phase['phase']}")


if __name__ == "__main__":
    files = verify_hashes()
    frames, boxes = verify_scene()
    verify_gpu()
    print(f"Verified {files} file hashes, {frames} frames, {boxes} 3D boxes, and GPU phase statistics.")
