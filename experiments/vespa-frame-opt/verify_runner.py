"""Scope the production VESPA runner to one real nuScenes frame and verify its default detector/rigid path."""
import argparse
import json
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

from replay_3d import SAMPLE, compare, digest, save


def run(vision, reference3d, output):
    import cv2
    import numpy as np
    import torch
    import yaml

    # Same NumPy compatibility for importing upstream modules before run_job wires the loader.
    for key, value in {"bool":np.bool_, "int":int, "atan2":np.arctan2, "concat":np.concatenate}.items():
        np.__dict__.setdefault(key, value)
    services = Path("/project/services")
    repo = Path("/opt/vespa")
    sys.path[:0] = [str(services),str(repo)]
    import os
    os.chdir(repo)
    import vespa_runner
    import main_pseudo_vlm as vlm
    from src.data.nuscenes import _NuscenesSingleton

    manifest = json.loads((vision/"manifest.json").read_text())
    assert manifest["sample_token"] == SAMPLE
    root=Path(manifest["dataset"])
    source_cfg=repo/"configs/vlm/p_final.yaml"
    assert digest(source_cfg.read_bytes()) == manifest["config_sha256"]
    cfg=yaml.safe_load(source_cfg.read_text())
    cfg["remove_ground"]["acc_M"]=0
    cfg_path=output/"frame.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    argv=["--repo",str(repo),"--config",str(cfg_path),"--scene",manifest["scene"],"--data-root",str(root),
          "--output-root",str(output),"--dataset-version","v1.0-mini","--class-mode","8","--rigid",
          "--detector-trace","--experiment-seed","42"]
    opts=vespa_runner.parse_args(argv)
    if opts.grounding_preprocess != "backbone":
        raise ValueError(f"Runner default resolved to {opts.grounding_preprocess!r}; expected backbone")
    if os.environ.get("VESPA_GROUNDING_PREPROCESS") is not None:
        raise ValueError("Unset VESPA_GROUNDING_PREPROCESS to validate the runner default")
    sensors={s["channel"]:s for s in manifest["sensors"]}
    for s in sensors.values():
        assert digest((root/s["file"]).read_bytes()) == s["sha256"]
    # BGR hash is exactly what serving's detector trace computes for each six-camera input.
    camera_for_hash={digest(cv2.imread(str(root/s["file"])).tobytes()):s["channel"]
                     for s in manifest["sensors"] if s["channel"].startswith("CAM_")}
    if len(camera_for_hash)!=6: raise ValueError("Camera input ambiguity")
    nusc=_NuscenesSingleton.get_nuscenes_instance("v1.0-mini",str(root))
    original_get=nusc.get
    lidar_token=sensors["LIDAR_TOP"]["token"]
    lidar=original_get("sample_data",lidar_token)
    dt=(original_get("sample_data",lidar["next"])["timestamp"]-lidar["timestamp"])/1e6
    def one_scan(table,token):
        r=original_get(table,token)
        return dict(r,next="") if (table,token)==("sample_data",lidar_token) else r
    original_load=vlm.load_dataset_scene
    def first_frame(config, name):
        with patch.object(nusc,"get",one_scan):
            scene=original_load(config,name)
        frame,=scene.frames
        assert frame.sample_token == SAMPLE
        scene.dt_lidar=dt
        return scene
    torch.set_num_threads(1)
    save(output/"invocation.json",{"argv":argv,"resolved_mode":opts.grounding_preprocess,
         "source_config_sha256":digest(source_cfg.read_bytes()), "source_scripts":{
         p:digest((services/p).read_bytes()) for p in ["vespa_runner.py","grounding_runtime.py","grounding_probe.py"]},
         "scope":"Real isolated Python runner with rigid tracking/cache. One LiDAR sweep, one evaluation frame, six cameras."})
    t=time.perf_counter()
    with patch.object(vlm,"load_dataset_scene",first_frame):
        result_path=vespa_runner.run_job(opts)
    torch.cuda.synchronize()
    elapsed=time.perf_counter()-t
    result=json.loads(result_path.read_text())
    if set(result["results"]) != {SAMPLE}: raise ValueError("Wrong frame in runner output")
    actual=result["results"][SAMPLE]
    rows=[json.loads(line) for line in (vision/"events.jsonl").read_text().splitlines() if line.strip()]
    ref,=[r for r in rows if r["case"]=="preprocess_reuse" and r["repeat"]==1]
    cams=[s["channel"] for s in manifest["sensors"] if s["channel"].startswith("CAM_")]
    raw_by_camera={cams[v["camera_index"]]:v["boxes"] for v in ref["cameras"]}
    trace=[json.loads(line) for line in (output/"detector-results.jsonl").read_text().splitlines() if line.strip()]
    checked={}
    for r in trace:
        cam=camera_for_hash[r["image_sha256"]]
        if cam in checked: raise ValueError("Duplicated camera in detector trace")
        checked[cam] = {"exact_in_order":r["boxes"]==raw_by_camera[cam],"count":len(r["boxes"]),
                        "mode":r["mode"],"ordered_prompts_exact":r["classes"]==manifest["classes"],
                        "threshold_exact":r["threshold"]==manifest["threshold"]}
    prior=json.loads((reference3d/"preprocess_reuse-1"/"boxes.json").read_text())
    expected=[{k:v for k,v in box.items() if k!="yaw_rad"} for box in prior]
    geometry=[{k:v for k,v in box.items() if k!="track_id"} for box in actual]
    geometry_check=compare(expected,geometry)
    track_ids=[b["track_id"] for b in actual]
    valid_tracks=(result["track_frames"]==[SAMPLE] and len(track_ids)==len(set(track_ids)))
    cache_metadata=json.loads((output/"rigid-manifest.json").read_text())
    cache_path=output/"rigid-state.pkl.gz"
    from rigid_cache import checksum
    cache_valid=cache_path.is_file() and checksum(cache_path)==cache_metadata["sha256"]
    stages=[json.loads(line) for line in (output/"stage-events.jsonl").read_text().splitlines() if line.strip()]
    stage_counts={}
    for event in stages:
        if event.get("event")=="completed":
            name=event["stage"]
            stage_counts[name]=stage_counts.get(name,0)+1
    ok=(len(checked)==6 and all(c["exact_in_order"] and c["mode"]=="backbone" and c["ordered_prompts_exact"]
                               and c["threshold_exact"] for c in checked.values()) and geometry_check["ordered_boxes_exact"]
        and valid_tracks and cache_valid and stage_counts.get("grounding_dino_detection")==6)
    save(output/"runner-check.json",{"verified":ok,"runner_seconds":elapsed,"detector_cameras":checked,
         "3d_box_count":len(actual),"3d_comparison_to_replay":geometry_check,"track_ids_valid":valid_tracks,
         "rigid_cache_bytes":cache_path.stat().st_size,"rigid_cache_sha256_valid":cache_valid,
         "result":str(result_path),"stages_completed":stage_counts})
    print("Verified" if ok else "Mismatch", "actual rigid runner", round(elapsed,3),len(actual),flush=True)
    if not ok:
        raise ValueError("Runner output failed checks. See runner-check.json")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vision",type=Path,required=True)
    p.add_argument("--reference-3d",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    try:
        run(args.vision.resolve(),args.reference_3d.resolve(),args.output.resolve())
    except BaseException:
        save(args.output/"status.json",{"status":"failed","traceback":traceback.format_exc()})
        raise
    save(args.output/"status.json",{"status":"completed"})