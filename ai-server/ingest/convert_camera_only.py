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
from pathlib import Path

import numpy as np

from .folder import read_folder
from .gpu_runner import load_depth, rig_poses, run_droid, run_unidepth
from .image_ops import prepare_image
from .lidar_io import write_bin
from .model import CameraCalib, IngestError
from .nuscenes_writer import DEFAULT_SCENE, LIDAR, CameraRecord, SceneRecords, SweepRecord, write_scene
from .pseudo_cloud import CloudSettings, keyframe_cloud
from .scale_check import scale_check
from .timesync import select_keyframes

MAX_FRAME_INTERVAL_US = 120_000   # 10 Hz plus 20 %; DROID-SLAM loses track on sparser frames
DEPTH_MODEL = "unidepth-v2-vitl14"


def _frame(channel, t, path, cam):
    return {"id": f"{channel}__{t}", "image": str(path), "K": np.asarray(cam.K).tolist(),
            "width": cam.width, "height": cam.height, "timestamp_us": int(t)}


def convert_camera_only(root, out_root, version="v1.0-user", scene_name=None, pose_camera=None,
                        settings=None, unidepth=run_unidepth, droid=run_droid, work_dir=None):
    root, out_root = Path(root), Path(out_root)
    settings = settings or CloudSettings()
    data = read_folder(root)
    scene = scene_name or DEFAULT_SCENE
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
    keyframes = select_keyframes(pose_ts, data.images)
    work = Path(work_dir) if work_dir else out_root.with_name(out_root.name + "_work")  # kept out of the upload

    # Images: every pose-camera frame (for DROID-SLAM) and every keyframe image (for VESPA), with matching K.
    cameras, scales = {}, {}

    def prepare(channel, t, src, dst):
        cam = data.rig.cameras[channel]
        K, scale = prepare_image(src, dst, cam)
        if channel not in cameras:
            cameras[channel] = CameraCalib(channel, K, None, int(round(cam.width * scale)),
                                           int(round(cam.height * scale)), cam.translation, cam.rotation)
            scales[channel] = scale

    pose_frames = []
    for t, src in pose_files:
        dst = work / "pose_frames" / f"{pose_cam}__{t}.jpg"
        prepare(pose_cam, t, src, dst)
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
                prepare(channel, t, src, out_root / rel)
            row[channel] = (t, rel)
        key_images.append(row)

    # Depth: one UniDepth pass over the pose-camera sequence and the other cameras' keyframe images.
    depth_frames = list(pose_frames) + [_frame(c, t, out_root / rel, cameras[c])
                                        for row in key_images for c, (t, rel) in row.items() if c != pose_cam]
    depth_paths = unidepth(depth_frames, work / "depth")
    cam_poses = droid(pose_frames, work / "depth", work / "droid_poses.json")
    pose_calib = cameras[pose_cam]

    sweeps, kf_cams, clouds, dropped = [], [], [], 0
    for k, row in zip(keyframes, key_images):
        times = {c: t for c, (t, _) in row.items()}
        rig_at = dict(zip([None] + sorted(times), rig_poses(cam_poses, pose_calib,
                                                            [k.timestamp_us] + [times[c] for c in sorted(times)])))
        if any(m is None for m in rig_at.values()):
            dropped += 1
            continue
        depths = {c: load_depth(depth_paths[f"{c}__{t}"]) for c, t in times.items()}
        cloud = keyframe_cloud(depths, cameras, {c: rig_at[c] for c in times}, rig_at[None], settings)
        rel = f"samples/{LIDAR}/{scene}__{LIDAR}__{k.timestamp_us}.bin"
        write_bin(cloud, out_root / rel)
        sweeps.append(SweepRecord(k.timestamp_us, rel, rig_at[None], True))
        kf_cams.append([CameraRecord(c, t, rel_img, cameras[c].width, cameras[c].height, cameras[c].K, rig_at[c])
                        for c, (t, rel_img) in sorted(row.items())])
        clouds.append(cloud)
    if not sweeps:
        raise IngestError("INGEST_NO_KEYFRAMES", "DROID-SLAM gave no pose for any keyframe")

    manifest = {"input_kind": "camera_only", "depth_source": DEPTH_MODEL, "pose_source": "droid-slam-rgbd",
                "pose_camera": pose_cam, "cameras": sorted(cameras), "image_scale": scales,
                "cloud": vars(settings), "keyframes_without_pose": dropped,
                "points_per_keyframe_median": int(np.median([len(c) for c in clouds])),
                "scale_check": scale_check(clouds, pose_calib, data.rig.camera_height_m), "source": str(root)}
    write_scene(out_root, version, SceneRecords(scene, "user", cameras, sweeps, kf_cams), manifest)
    manifest.update(keyframes=len(sweeps), sweeps=len(sweeps))
    return manifest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default="v1.0-user")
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
