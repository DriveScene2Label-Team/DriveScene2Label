"""External adapter executed in VESPA's environment. Does not edit upstream files."""
import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from stage_timing import StageTimer, VESPA_STAGES


def photo_ground_config(scene, config, timer):
    """Recenter the search band only when the projected road misses the visible scan."""
    import numpy as np

    points = scene.frames[0].lidar[:, :3]
    radius = config["ground_filter_xyradius_threshold"]
    near = points[np.isfinite(points).all(axis=1) & (np.linalg.norm(points[:, :2], axis=1) <= radius)]
    if len(near) < 3:
        raise ValueError("Insufficient nearby points for single-photo plane fitting")
    ground_z = -np.linalg.inv(scene.ego_to_lidar)[2, 3]
    low, high = config["ground_filter_zmin_threshold"], config["ground_filter_zmax_threshold"]
    z = near[:, 2]
    count = np.count_nonzero((z >= ground_z + low) & (z <= ground_z + high))
    if count >= 3:
        return config

    # A pitched camera may only see road well ahead of the camera origin.
    # Use the lower decile instead of a single noisy minimum. Keep sensor poses intact.
    visible_z = float(np.percentile(z, 10))
    candidates = near[(z >= visible_z + low) & (z <= visible_z + high)]
    if visible_z >= 0 or len(candidates) < 3 or np.linalg.matrix_rank(
            candidates[:, :2] - candidates[0, :2]) < 2:
        raise ValueError("Insufficient visible ground for single-photo plane fitting")
    timer.emit("photo_ground", "adjusted", candidates_before=int(count),
               candidates_after=len(candidates), ground_z=float(ground_z), visible_z=visible_z)
    shift = visible_z - ground_z
    return dict(config, ground_filter_zmin_threshold=low + shift, ground_filter_zmax_threshold=high + shift)


def bound_ground_window(remove_ground, timer, single_photo=False):
    def run(scene, config, out_dir):
        # Upstream shifts the entire odd-sized window inward at either end.
        # It therefore needs 2*M+1 real scans even at the first frame.
        frame_count = len(scene.frames)
        requested = config["acc_M"]
        radius = min(requested, max(0, (frame_count - 1) // 2))
        if radius != requested:
            timer.emit("lidar_accumulation", "adjusted", frames=frame_count,
                       requested_radius=requested, effective_radius=radius)
            config = dict(config, acc_M=radius)
        if single_photo and frame_count == 1:
            config = photo_ground_config(scene, config, timer)
        return remove_ground(scene, config, out_dir)
    return run


def parking_refiner(real_lidar, output_root, timer):
    from parking_axis import parking_enabled, refine_scene
    if not parking_enabled(real_lidar):
        return None

    def refine(scene, tracks):
        with timer.stage("parking_axis"):
            corrected, changes = refine_scene(scene, tracks)
            report = {"version": 2, "axis_period_degrees": 180, "changes": changes}
            (Path(output_root) / "parking-axis.json").write_text(json.dumps(report, allow_nan=False))
            timer.emit("parking_axis", "summary", adjusted_before_filter=len(changes))
            return corrected

    return refine


def main():
    p = argparse.ArgumentParser()
    for name in ("repo", "config", "scene", "output-root", "data-root", "dataset-version"):
        p.add_argument("--"+name, required=True)
    p.add_argument("--class-mode", type=int, choices=(1,3,8), required=True)
    p.add_argument("--rigid", action="store_true")
    p.add_argument("--source-run", type=Path)
    p.add_argument("--references", type=Path)
    p.add_argument("--selected-samples", type=Path)
    p.add_argument("--job-id", type=int)
    p.add_argument("--grounding-preprocess", choices=("baseline", "reuse", "backbone"),
                   default=os.environ.get("VESPA_GROUNDING_PREPROCESS", "backbone"))
    p.add_argument("--experiment-seed", type=int)
    p.add_argument("--detector-trace", action="store_true")
    a = p.parse_args()
    timer = StageTimer(a.output_root, a.scene, a.job_id)
    sys.path.insert(0, str(Path(a.repo).resolve()))
    with timer.stage("runtime_import"):
        import yaml
        import numpy as np
        # Scope compatibility to this subprocess; leave upstream files intact.
        np.__dict__.setdefault("bool", np.bool_)
        np.__dict__.setdefault("concat", np.concatenate)
        np.__dict__.setdefault("atan2", np.arctan2)
        np.__dict__.setdefault("int", int)
        import main_pseudo_union
        import main_pseudo_vlm
        from src.labeling.submission import _get_annotation_dict
        from src.labeling.prior_info import get_common_object_infos_sam
    # Install before the rigid module imports these functions. Algorithms/arguments stay unchanged.
    tokens = set(json.loads(a.selected_samples.read_text())) if a.selected_samples else None
    selection = None
    if tokens and not a.source_run:
        from selected_frames import SelectedFrames
        selection = SelectedFrames(tokens, timer)
        main_pseudo_vlm.remove_ground = selection.remove_ground(main_pseudo_vlm.remove_ground)
        main_pseudo_vlm.estimate_velocity_by_appearance_tracking = selection.velocity(main_pseudo_vlm.estimate_velocity_by_appearance_tracking)
    from sensor_setup import apply_ingest_manifest, read_ingest_manifest
    manifest = read_ingest_manifest(a.data_root, a.scene)
    single_photo = bool(manifest and manifest.get("input_kind") == "camera_only"
                        and manifest.get("pose_source") == "single-frame-local")
    main_pseudo_vlm.remove_ground = bound_ground_window(main_pseudo_vlm.remove_ground, timer, single_photo)
    timer.instrument(main_pseudo_vlm, VESPA_STAGES)
    import src.image.grounding_sam as grounding_sam
    import src.image.appearance_embedding as appearance_embedding
    import torch
    if a.experiment_seed is not None:
        import random
        random.seed(a.experiment_seed)
        np.random.seed(a.experiment_seed)
        torch.manual_seed(a.experiment_seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(a.experiment_seed)
        timer.emit("experiment_seed", "configured", seed=a.experiment_seed)
    if a.grounding_preprocess != "baseline" or a.detector_trace:
        from grounding_runtime import configure_detection
        configure_detection(grounding_sam, a.grounding_preprocess,
                            Path(a.output_root)/"detector-results.jsonl" if a.detector_trace else None)
    timer.emit("grounding_preprocessing", "configured", mode=a.grounding_preprocess)
    # SAM is only used for inference. Upstream calls its model directly with autograd enabled.
    # Keep the change scoped to this child process; preserve weights, precision and mask operations.
    grounding_sam._sam_segmentation = torch.inference_mode()(grounding_sam._sam_segmentation)
    timer.emit("sam_inference_mode", "enabled")
    engine_dir = os.environ.get("VESPA_TRT_ENGINE_DIR")
    if engine_dir and a.grounding_preprocess == "backbone":
        from grounding_trt import configure
        configure(main_pseudo_vlm, grounding_sam, engine_dir, timer,
                  Path(a.output_root) / "detector-results.jsonl" if a.detector_trace else None)
    timer.instrument(grounding_sam, {
        "_vlm_detection": "grounding_dino_detection",
        "_sam_segmentation": "sam_inference_postprocess",
        "_refine_masks": "mask_refinement",
        "_non_max_suppression": "mask_nms",
    })
    # The singleton caches remain intact; first access includes model loading, later accesses are cache hits.
    for owner, name in ((grounding_sam._VlmDetectorSingleton, "detector_model_get"),
                        (grounding_sam._SamSegmentatorSingleton, "sam_model_get"),
                        (appearance_embedding._ImgEmbedderSingleton, "dinov2_model_get")):
        owner.get_model_instance = staticmethod(timer.wrap(name, owner.get_model_instance))

    path = Path(a.config)
    config = yaml.safe_load(path.read_text())
    if config["type"] != "vlm" or config["data"]["dataset"] != "nuscenes":
        raise ValueError("Expected nuScenes VLM configuration")
    config["exp_name"] = path.stem
    config["data"]["root_path"] = a.data_root
    config["data"]["dataset_version"] = a.dataset_version
    main_pseudo_union.EXP_PSEUDO_OUT_PATH = Path(a.output_root).resolve() / "outs"
    # Data converted by ai-server/ingest (camera-only pseudo LiDAR) needs acc_M=2 and is reported as use_lidar=False.
    ingest_info = apply_ingest_manifest(config, manifest)
    if not a.source_run:  # a rigid re-run reuses the source run's cached scene and config
        with timer.stage("sensor_setup"):
            configure_sensors(config, a, ingest_info)
    with timer.stage("class_prior_preparation"):
        infos = get_common_object_infos_sam(config["grounding_sam"]["class_names"])
    tracks = None
    if a.rigid:
        remote = Path(__file__).resolve().parents[1] / "vespa-remote"
        import src
        src.__path__.append(str(remote / "src"))
        sys.path.insert(0, str(remote))
        import main_pseudo_vlm_scene_ver2 as rigid
        if selection:
            rigid.build_tracklets = selection.tracklets(rigid.build_tracklets)
        timer.instrument(rigid, {"build_tracklets": "tracklet_build", "propagate": "reference_propagation"})
        from rigid_cache import save, load, references
        save = timer.wrap("rigid_cache_save", save)
        load = timer.wrap("rigid_cache_load", load)
        scope = {"scene": a.scene, "root": str(Path(a.data_root).resolve()), "version": a.dataset_version, "class_mode": a.class_mode}
        if a.source_run:
            scene, tracklets, cached_config = load(a.source_run, scope)
            refs = references(scene, tracklets, json.loads(a.references.read_text()))
            annotations, split, tracks = rigid.finish_scene_rigid(scene, tracklets, cached_config, refs,
                prepared=lambda corrected, tracklets: save(Path(a.output_root), corrected, tracklets, cached_config, scope))
        else:
            annotations, split, tracks = rigid.process_scene_rigid(a.scene, infos, config, {},
                refine=parking_refiner(ingest_info["use_lidar"], a.output_root, timer),
                prepared=lambda scene, tracklets: save(Path(a.output_root), scene, tracklets, config, scope))
    else:
        annotations, split = main_pseudo_vlm.process_scene(a.scene, infos, config, SimpleNamespace(visualize=False))
    mapping = f"{a.class_mode}class"
    payload = {"split": split, "mapping_name": mapping,
        "meta": {"use_camera": True, "use_lidar": ingest_info["use_lidar"], "use_radar": False, "use_map": False,
                 "use_external": False},
        "results": {token: [_get_annotation_dict(box, token) for box in boxes]
                    for token, boxes in annotations[mapping].items() if tokens is None or token in tokens}}
    if tracks is not None:
        for token, boxes in payload["results"].items():
            ids = tracks["track_ids"][token]
            if len(ids) != len(boxes):
                raise ValueError("Track/box mapping mismatch")
            for box, tid in zip(boxes, ids):
                box["track_id"] = tid
        payload["track_frames"] = [token for token in tracks["frames"] if tokens is None or token in tokens]
    output = main_pseudo_union.get_out_dir(config, "#out_labels") / f"vlm_{config['exp_name']}_{a.scene}_{mapping}.json"
    with timer.stage("result_json_write"):
        output.write_text(json.dumps(payload, indent=2, allow_nan=False))

SENSOR_SETUP_EXIT = 3  # VespaService maps this exit code + sensor-setup.json to a 422 with the error code


def configure_sensors(config, a, ingest_info=None):
    """Checks the scene's cameras/LiDAR and sets the neighbouring-camera pairs (services/sensor_setup.py).

    Uses VESPA's cached nuScenes instance, so process_scene() does not load the metadata again."""
    from sensor_setup import SensorSetupError, analyze, apply_to_config, from_nuscenes
    from src.data.nuscenes import _NuscenesSingleton
    out = Path(a.output_root) / "sensor-setup.json"
    try:
        nusc = _NuscenesSingleton.get_nuscenes_instance(a.dataset_version, a.data_root)
        setup = analyze(from_nuscenes(nusc, a.scene))
    except SensorSetupError as error:
        out.write_text(json.dumps({"error": error.code, "message": str(error)}))
        print(f"sensor setup refused: {error.code}: {error}", flush=True)
        sys.exit(SENSOR_SETUP_EXIT)
    before = apply_to_config(config, setup)
    setup["config_pairs_replaced"] = before
    if ingest_info and ingest_info.get("input_kind"):
        setup["ingest"] = ingest_info
    out.write_text(json.dumps(setup, indent=2))
    print(f"sensor setup: cameras {setup['cameras']} | pairs {setup['camera_pairs_left_right']}", flush=True)


if __name__ == "__main__":
    main()
