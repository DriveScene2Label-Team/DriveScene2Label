"""Camera-only user folder -> nuScenes-format scene whose LIDAR_TOP is a pseudo point cloud from monocular depth.

  cd ai-server && UNIDEPTH_PYTHON=... DROID_PYTHON=... DROID_SLAM_DIR=... \
      python -m ingest.convert_camera_only --input USER_DIR --out OUT_DIR [--scene NAME] [--pose-camera CAM_FRONT]
                                           [--stride 8 --max-depth 40 ...] [--work WORK_DIR] [--zip OUT.zip]

Steps: read folder -> refuse < 10 Hz pose camera (before any GPU work) -> 2 Hz keyframes on the pose camera clock
-> undistort/resize images -> UniDepth depth for every pose-camera frame and every keyframe image -> DROID-SLAM
RGB-D poses of the pose camera -> rig poses -> one pseudo LIDAR_TOP cloud per keyframe -> ground-plane scale check
-> nuScenes tables + ingest.json. The virtual LIDAR_TOP is the rig origin (identity calibration).

Known limits (docs/superpowers/specs/2026-12-01-sensor-input-design.md): far objects, moving/static decisions,
speed, and cross-camera merging are less reliable than with a real LiDAR.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

import numpy as np

from .folder import read_folder
from .gpu_runner import load_depth, rig_poses, run_droid, run_unidepth
from .image_ops import write_camera_image
from .lidar_io import write_bin
from .model import CameraCalib, IngestError
from .nuscenes_writer import DEFAULT_SCENE, DEFAULT_VERSION, LIDAR, CameraRecord, SceneRecords, SweepRecord, write_scene
from .pseudo_cloud import CloudSettings, keyframe_cloud
from .convert_folder import MIN_KEYFRAMES, ensure_new_output
from .scale_check import ground_height, scale_check
from .timesync import select_keyframes

MAX_FRAME_INTERVAL_US = 120_000   # 10 Hz plus 20 %; DROID-SLAM loses track on sparser frames
DEPTH_MODEL = "unidepth-v2-vitl14"


def _frame(channel, t, path, cam):
    return {"id": f"{channel}__{t}", "image": str(path), "K": np.asarray(cam.K).tolist(),
            "width": cam.width, "height": cam.height, "timestamp_us": int(t)}


def convert_camera_only(root, out_root, version=DEFAULT_VERSION, scene_name=None, pose_camera=None,
                        settings=None, unidepth=run_unidepth, droid=run_droid, work_dir=None):
    root, out_root = Path(root), Path(out_root)
    ensure_new_output(out_root)
    work = Path(work_dir) if work_dir else out_root.with_name(out_root.name + "_work")
    plan = prepare_camera_scene(root, out_root, work, scene_name or DEFAULT_SCENE, pose_camera)
    depths = unidepth(plan["depth_frames"], work / "depth")
    return finish_camera_scene(plan, out_root, work, depths, version, settings, droid)


def prepare_camera_scene(root, out_root, work, scene=DEFAULT_SCENE, pose_camera=None):
    """Prepare calibrated images and a JSON-serializable plan for the depth and trajectory stages."""
    data = read_folder(root)
    pose_cam = pose_camera or ("CAM_FRONT" if "CAM_FRONT" in data.rig.cameras else next(iter(data.rig.cameras)))
    if pose_cam not in data.rig.cameras:
        raise IngestError("INGEST_UNKNOWN_CAMERA", f"pose camera {pose_cam} is not in rig.json")
    pose_files = data.images[pose_cam]
    pose_ts = [t for t, _ in pose_files]
    interval = float(np.median(np.diff(pose_ts))) if len(pose_ts) > 1 else float("inf")
    if len(pose_ts) < 10 or interval > MAX_FRAME_INTERVAL_US:
        raise IngestError("INGEST_FRAME_RATE_LOW",
                          f"{pose_cam} has {len(pose_ts)} frames, median interval {interval / 1000:.0f} ms; "
                          f"camera-only conversion needs >= 10 Hz (<= {MAX_FRAME_INTERVAL_US // 1000} ms)")
    keyframes = select_keyframes(pose_ts, data.images, min_keyframes=MIN_KEYFRAMES)

    # Images: every pose-camera frame (for DROID-SLAM) and every keyframe image (for VESPA), with matching K.
    cameras, scales = {}, {}

    pose_frames = []
    for t, src in pose_files:
        dst = work / "pose_frames" / f"{pose_cam}__{t}.jpg"
        write_camera_image(src, dst, data.rig.cameras[pose_cam], cameras, scales)
        pose_frames.append(_frame(pose_cam, t, dst, cameras[pose_cam]))
    key_images = []
    for k in keyframes:
        row = {}
        for channel, (t, src) in sorted(k.images.items()):
            rel = f"samples/{channel}/{scene}__{channel}__{t}.jpg"
            if channel == pose_cam:
                (out_root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(work / "pose_frames" / f"{pose_cam}__{t}.jpg", out_root / rel)
            else:
                write_camera_image(src, out_root / rel, data.rig.cameras[channel], cameras, scales)
            row[channel] = (t, rel)
        key_images.append(row)

    # Depth: one UniDepth pass over the pose-camera sequence and the other cameras' keyframe images.
    depth_frames = list(pose_frames) + [_frame(c, t, out_root / rel, cameras[c])
                                        for row in key_images for c, (t, rel) in row.items() if c != pose_cam]
    return {"scene": scene, "pose_camera": pose_cam, "camera_height_m": data.rig.camera_height_m,
            "pose_frames": pose_frames, "depth_frames": depth_frames,
            "key_times": [k.timestamp_us for k in keyframes], "key_images": key_images,
            "cameras": {channel: {**vars(cam), "K": cam.K.tolist()} for channel, cam in cameras.items()},
            "image_scale": scales}


def finish_camera_scene(plan, out_root, work, depth_paths, version=DEFAULT_VERSION, settings=None, droid=run_droid):
    """Run trajectory estimation and write nuScenes tables/clouds using the prepared image and depth files."""
    settings = settings or CloudSettings()
    scene, pose_cam, camera_height = plan["scene"], plan["pose_camera"], plan["camera_height_m"]
    cameras = {name: CameraCalib(**{**values, "K": np.asarray(values["K"])}) for name, values in plan["cameras"].items()}
    cam_poses = droid(plan["pose_frames"], work / "depth", work / "droid_poses.json")
    pose_calib = cameras[pose_cam]

    # Rig poses at every keyframe and image time. DROID-SLAM's world is its first camera frame (y down, z forward);
    # re-anchor on the first keyframe's rig frame so WORLD is z-up like the rig (boxes, yaw, velocity).
    kept, anchor, dropped = [], None, 0
    for timestamp, row in zip(plan["key_times"], plan["key_images"]):
        names = sorted(row)
        poses = rig_poses(cam_poses, pose_calib, [timestamp] + [row[c][0] for c in names])
        if any(m is None for m in poses):
            dropped += 1
            continue
        anchor = np.linalg.inv(poses[0]) if anchor is None else anchor
        kept.append((timestamp, row, anchor @ poses[0], {c: anchor @ m for c, m in zip(names, poses[1:])}))
    if len(kept) < MIN_KEYFRAMES:
        raise IngestError("INGEST_NO_KEYFRAMES" if not kept else "INGEST_TOO_SHORT",
                          f"DROID-SLAM gave poses for {len(kept)} keyframes; VESPA needs {MIN_KEYFRAMES}")

    sweeps, kf_cams, clouds = [], [], []
    for timestamp, row, key_pose, cam_pose in kept:
        depths = {c: load_depth(depth_paths[f"{c}__{t}"]) for c, (t, _) in row.items()}
        cloud = keyframe_cloud(depths, cameras, cam_pose, key_pose, settings)
        rel = f"samples/{LIDAR}/{scene}__{LIDAR}__{timestamp}.bin"
        write_bin(cloud, out_root / rel)
        sweeps.append(SweepRecord(timestamp, rel, key_pose, True))
        kf_cams.append([CameraRecord(c, t, rel_img, cameras[c].width, cameras[c].height, cameras[c].K, cam_pose[c])
                        for c, (t, rel_img) in sorted(row.items())])
        clouds.append(cloud)

    # The virtual LIDAR_TOP is the rig origin; VESPA needs its height above the road (see nuscenes_writer).
    if camera_height is not None:
        height, height_source = camera_height - float(pose_calib.translation[2]), "camera_height_m"
    else:
        found = [h for h in (ground_height(c[:, :3]) for c in clouds[::max(1, len(clouds) // 10)]) if h is not None]
        if not found:
            raise IngestError("INGEST_GROUND_UNKNOWN",
                              "no road plane in the pseudo LiDAR; set camera_height_m in rig.json")
        height, height_source = float(np.median(found)), "estimated-from-depth"
    check = scale_check(clouds, pose_calib, camera_height)
    if check is not None and not check["ok"]:
        print(f"warning: depth scale looks off: road {check['ground_height_median_m']} m below {pose_cam}, "
              f"rig says {check['expected_m']} m (ratio {check['ratio']})", file=sys.stderr, flush=True)

    manifest = {"input_kind": "camera_only", "depth_source": DEPTH_MODEL, "pose_source": "droid-slam-rgbd",
                "pose_camera": pose_cam, "cameras": sorted(cameras), "image_scale": plan["image_scale"],
                "cloud": vars(settings), "keyframes_without_pose": dropped,
                "points_per_keyframe_median": int(np.median([len(c) for c in clouds])),
                "scale_check": check, "lidar_height_source": height_source}
    write_scene(out_root, version, SceneRecords(scene, "user", cameras, sweeps, kf_cams, round(height, 3)), manifest)
    manifest.update(keyframes=len(sweeps), sweeps=len(sweeps), lidar_height_m=round(height, 3))
    return manifest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default=DEFAULT_VERSION, choices=("v1.0-mini", "v1.0-trainval"))
    ap.add_argument("--scene")
    ap.add_argument("--pose-camera")
    ap.add_argument("--work", help="intermediate files (pose frames, depth, poses); default <OUT>_work next to OUT")
    d = CloudSettings()
    for name in ("stride", "edge_radius"):
        ap.add_argument(f"--{name.replace('_', '-')}", type=int, default=getattr(d, name))
    for name in ("min_depth", "max_depth", "edge_rel", "conf_drop"):
        ap.add_argument(f"--{name.replace('_', '-')}", type=float, default=getattr(d, name))
    ap.add_argument("--zip")
    a = ap.parse_args()
    settings = CloudSettings(a.stride, a.min_depth, a.max_depth, a.edge_radius, a.edge_rel, a.conf_drop)
    try:
        manifest = convert_camera_only(a.input, a.out, a.version, a.scene, a.pose_camera, settings, work_dir=a.work)
    except IngestError as error:
        raise SystemExit(f"{error.code}: {error}")
    if a.zip:
        from .convert_folder import zip_folder
        zip_folder(a.out, a.zip)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
