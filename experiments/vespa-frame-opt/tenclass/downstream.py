"""Run the real single-frame rigid VESPA downstream independently per detector case.

The parent uses no CUDA. Each distinct repeat input within a case starts a new
Python process; identical repeats within that case point to its measured run.
"""
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH))
from replay_3d import SAMPLE, digest
from verify_http import make_fixture


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def input_hash(cameras):
    serialized = json.dumps(cameras, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def event_path(root, case, override=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", case):
        raise ValueError("Invalid case name")
    if override:
        return override
    paths = [root / case / "events.jsonl", root / "events.jsonl"]
    for path in paths:
        if path.is_file():
            return path
    raise FileNotFoundError(f"Expected {paths[0]} or {paths[1]}")


def events(root, case, override=None):
    found = {}
    for line in event_path(root, case, override).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row["case"] != case or row.get("repeat", 0) < 1:
            continue
        rep = row["repeat"]
        views = sorted(row["cameras"], key=lambda view: view["camera_index"])
        if rep in found or [v["camera_index"] for v in views] != list(range(6)):
            raise ValueError(f"Duplicate repeat or incomplete six-camera data for {case} {rep}")
        for view in views:
            for box in view["boxes"]:
                xy = box["box"]
                if (not isinstance(box["label"], str) or not math.isfinite(box["score"]) or
                    not all(math.isfinite(xy[k]) for k in ("xmin", "ymin", "xmax", "ymax")) or
                    xy["xmax"] < xy["xmin"] or xy["ymax"] < xy["ymin"]):
                    raise ValueError(f"Invalid detector box in {case} {rep}")
        found[rep] = dict(row, cameras=views)
    return found


def payload(row):
    # Camera times and telemetry are deliberately outside the downstream identity.
    return [view["boxes"] for view in row["cameras"]]


def perform(args):
    import cv2
    import numpy as np
    import torch
    from PIL import Image

    services = args.services.resolve()
    sys.path[:0] = [str(services), "/opt/vespa"]
    for key, value in {"bool":np.bool_, "int":int, "atan2":np.arctan2, "concat":np.concatenate}.items():
        np.__dict__.setdefault(key, value)
    import vespa_runner
    import src.image.grounding_sam as sam
    from rigid_cache import checksum

    path = args.worker
    manifest = read(args.meta / "manifest.json")
    if manifest["sample_token"] != SAMPLE or manifest["scene"] != "scene-0061":
        raise ValueError("Unexpected scene/sample")
    views = read(path / "replay-input.json")
    sensors = [s for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
    if len(sensors) != 6 or len(views) != 6 or len(manifest["classes"]) != 10:
        raise ValueError("Expected six views and ten prompts")
    if args.data_root:
        manifest["dataset"] = str(args.data_root)
    data = Path(manifest["dataset"])
    boxes = {}
    rgb_hashes = {}
    for sensor, detections in zip(sensors, views):
        image = data / sensor["file"]
        bgr = cv2.imread(str(image))
        with Image.open(image) as opened:
            pil = np.asarray(opened.convert("RGB"))
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if not np.array_equal(rgb, pil):
            raise ValueError(f"Camera input pixels differ for {sensor['channel']}")
        boxes[digest(bgr.tobytes())] = (sensor["channel"], detections)
        rgb_hashes[sensor["channel"]] = digest(rgb.tobytes())
    if len(boxes) != 6:
        raise ValueError("Camera hashes are ambiguous")
    calls = []
    def replay(frame, detector, class_names, threshold):
        channel, detections = boxes[digest(frame.tobytes())]
        if list(class_names) != manifest["classes"] or threshold != manifest["threshold"] or channel in calls:
            raise ValueError(f"Replay configuration mismatch for {channel}")
        calls.append(channel)
        return copy.deepcopy(detections)

    os.chdir("/opt/vespa")
    torch.set_num_threads(1)
    with tempfile.TemporaryDirectory(prefix="vespa-one-frame-") as folder:
        fixture, repo, _ = make_fixture(Path(folder), manifest)
        argv = ["--repo", str(repo), "--config", str(repo / "configs/vlm/p_final.yaml"), "--scene", manifest["scene"],
                "--data-root", str(fixture), "--output-root", str(path), "--dataset-version", "v1.0-mini",
                "--class-mode", "8", "--rigid", "--experiment-seed", "42", "--grounding-preprocess", "baseline"]
        torch.cuda.synchronize()
        t = time.perf_counter()
        with patch.object(sam._VlmDetectorSingleton, "get_model_instance", staticmethod(lambda *_: None)), \
             patch.object(sam, "_vlm_detection", replay):
            if hasattr(vespa_runner, "run_job"):
                result_file = vespa_runner.run_job(vespa_runner.parse_args(argv))
            else:
                with patch.object(sys, "argv", [vespa_runner.__file__, *argv]):
                    vespa_runner.main()
                result_file, = list((path / "outs").glob("**/#out_labels/*.json"))
        torch.cuda.synchronize()
        elapsed = time.perf_counter() - t
    result = read(result_file)
    annotations = result["results"][SAMPLE]
    ids = [b["track_id"] for b in annotations]
    cache_path = path / "rigid-state.pkl.gz"
    if (sorted(calls) != sorted(rgb_hashes) or set(result["results"]) != {SAMPLE}
            or result.get("track_frames") != [SAMPLE] or len(ids) != len(set(ids))
            or checksum(cache_path) != read(path / "rigid-manifest.json")["sha256"]):
        raise ValueError("Coverage, tracking or cache check failed")
    stages = {}
    for line in (path / "stage-events.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record["event"] == "completed":
            stages.setdefault(record["stage"], []).append(record["wall_seconds"])
    if len(stages.get("grounding_dino_detection", [])) != 6 or not stages.get("result_json_write"):
        raise ValueError("Incomplete stage trace")
    save(path / "boxes.json", annotations)
    save(path / "summary.json", {"case":args.case, "sample_token":SAMPLE, "scene":"scene-0061",
         "input_sha256":input_hash(views), "seconds":elapsed, "box_count":len(annotations),
         "stage_seconds":{k:sum(v) for k,v in stages.items()}, "stage_calls":{k:len(v) for k,v in stages.items()},
         "rgb_sha256":rgb_hashes, "source_config_sha256":manifest["config_sha256"],
         "source_sha256":{p:digest((services / p).read_bytes()) for p in ("vespa_runner.py", "stage_timing.py")},
         "pid":os.getpid(), "seed":42, "data":"nuScenes v1.0-mini; one real keyframe and one LiDAR sweep; acc_M=0",
         "timing":"Cold rigid runner from run_job through CUDA synchronization. Excludes fixture construction and detector inference. Nested stage timings overlap; grounding_dino_detection is replay lookup.",
         "track_ids_unique":True, "rigid_cache_sha256_verified":True, "result":str(result_file.relative_to(path))})
    print(f"Completed independent {args.case} downstream: {len(annotations)} boxes, {elapsed:.3f}s", flush=True)


def orchestrate(args):
    rows = events(args.root, args.case, args.events)
    if set(rows) != set(range(1, args.expected_repeats + 1)):
        raise ValueError(f"Expected {args.expected_repeats} completed repeats in {args.case}, found {sorted(rows)}")
    directory = args.root / "downstream" / args.case
    directory.mkdir(parents=True, exist_ok=True)
    runs = {}
    repeat_map = {}
    for rep, row in sorted(rows.items()):
        boxes = payload(row)
        key = input_hash(boxes)
        if key not in runs:
            path = Path(tempfile.mkdtemp(prefix=f"rep-{rep}-", dir=directory))
            save(path / "replay-input.json", boxes)
            command = [sys.executable, "-B", str(Path(__file__).resolve()), "--root", str(args.root), "--case", args.case,
                       "--meta", str(args.meta), "--services", str(args.services), "--worker", str(path)]
            if args.data_root:
                command.extend(["--data-root", str(args.data_root)])
            print(f"Starting {args.case} repeat {rep}, log {path / 'worker.log'}", flush=True)
            with (path / "worker.log").open("w") as log:
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
            summary = read(path / "summary.json")
            if summary["case"] != args.case or summary["input_sha256"] != key:
                raise ValueError("Invalid downstream output")
            runs[key] = {"directory":path.name, "representative_repeat":rep,
                         "box_count":summary["box_count"], "seconds":summary["seconds"]}
        repeat_map[str(rep)] = key
    save(directory / "index.json", {"case":args.case, "sample_token":SAMPLE, "runs":runs, "repeats":repeat_map,
         "scope":"Independent process per detector case and per distinct output within that case. Identical repeats map to the representative cold execution."})
    print(f"Completed {args.case}: {len(runs)} independent downstream run(s)", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=lambda p:Path(p).resolve(), required=True)
    parser.add_argument("--meta", type=lambda p:Path(p).resolve(), required=True, help="Prior vision-final folder")
    parser.add_argument("--case", required=True)
    parser.add_argument("--events", type=lambda p:Path(p).resolve())
    parser.add_argument("--data-root", type=lambda p:Path(p).resolve())
    parser.add_argument("--services", type=lambda p:Path(p).resolve(), default=Path("/project/services"))
    parser.add_argument("--expected-repeats", type=int, default=3)
    parser.add_argument("--worker", type=lambda p:Path(p).resolve(), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        perform(args)
    else:
        orchestrate(args)
