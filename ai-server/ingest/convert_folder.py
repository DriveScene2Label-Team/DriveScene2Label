"""User folder with LiDAR + cameras -> nuScenes-format scene for VESPA and the Spring importer.

  cd ai-server && python -m ingest.convert_folder --input USER_DIR --out OUT_DIR [--version v1.0-user]
                                                  [--scene NAME] [--no-overlay] [--zip OUT.zip]

Steps: read the folder -> 2 Hz keyframes on the LiDAR clock -> every sweep to .bin -> ego poses (poses.json,
interpolated, or KISS-ICP) -> keyframe images undistorted/resized with matching K -> nuScenes tables + ingest.json
-> overlay PNGs (LiDAR points drawn on the first keyframe of each camera, to check the calibration by eye).
"""
import argparse
import json
import zipfile
from pathlib import Path

import cv2
import numpy as np

from .folder import read_folder
from .image_ops import prepare_image
from .lidar_io import read_points, write_bin
from .model import CameraCalib, IngestError
from .nuscenes_writer import DEFAULT_SCENE, LIDAR, CameraRecord, SceneRecords, SweepRecord, write_scene
from .odometry import interpolate_poses, lidar_odometry
from .timesync import select_keyframes

CLAMP_US = 50_000


def draw_overlay(image_path, points_ego, cam, K, out_path, max_depth=60.0):
    """Project ego-frame points into the image (no motion compensation) and draw them coloured by depth."""
    img = cv2.imread(str(image_path))
    cam_from_ego = np.linalg.inv(cam.ego_from_camera())
    p = points_ego[:, :3] @ cam_from_ego[:3, :3].T + cam_from_ego[:3, 3]
    p = p[(p[:, 2] > 1.0) & (p[:, 2] < max_depth)]
    uv = (p @ np.asarray(K).T)[:, :2] / p[:, 2:3]
    h, w = img.shape[:2]
    ok = (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
    colors = cv2.applyColorMap((255 * (1 - p[ok, 2] / max_depth)).astype(np.uint8).reshape(-1, 1), cv2.COLORMAP_JET)
    for (u, v), c in zip(uv[ok].astype(int), colors[:, 0]):
        cv2.circle(img, (int(u), int(v)), 2, tuple(int(x) for x in c), -1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return int(ok.sum())


def convert_folder(root, out_root, version="v1.0-user", scene_name=None, overlay=True):
    root, out_root = Path(root), Path(out_root)
    data = read_folder(root)
    if not data.rig.lidar_channel:
        raise IngestError("INGEST_LIDAR_MISSING",
                          "rig.json has no LiDAR; use ingest.convert_camera_only for camera-only data")
    scene = scene_name or DEFAULT_SCENE
    lidar_ts = [t for t, _ in data.lidar]
    keyframes = select_keyframes(lidar_ts, data.images)

    scans = [read_points(p) for _, p in data.lidar]
    if data.poses:
        poses, pose_source = interpolate_poses(data.poses, lidar_ts, clamp_us=CLAMP_US), "poses.json"
    else:
        poses, pose_source = lidar_odometry(scans, lidar_ts), "kiss-icp"
    pose_track = list(zip(lidar_ts, poses))

    first, last = keyframes[0].lidar_index, keyframes[-1].lidar_index
    key_index = {k.lidar_index for k in keyframes}
    sweeps = []
    for i in range(first, last + 1):
        t = lidar_ts[i]
        rel = f"{'samples' if i in key_index else 'sweeps'}/{LIDAR}/{scene}__{LIDAR}__{t}.bin"
        write_bin(scans[i], out_root / rel)
        sweeps.append(SweepRecord(t, rel, poses[i], i in key_index))

    cameras, scales, kf_cams = {}, {}, []
    for k in keyframes:
        recs = []
        for channel, (t, path) in sorted(k.images.items()):
            cam = data.rig.cameras[channel]
            rel = f"samples/{channel}/{scene}__{channel}__{t}.jpg"
            K, scale = prepare_image(path, out_root / rel, cam)
            if channel not in cameras:
                w, h = int(round(cam.width * scale)), int(round(cam.height * scale))
                cameras[channel] = CameraCalib(channel, K, None, w, h, cam.translation, cam.rotation)
                scales[channel] = scale
            (ego,) = interpolate_poses(pose_track, [t], clamp_us=CLAMP_US)
            c = cameras[channel]
            recs.append(CameraRecord(channel, t, rel, c.width, c.height, c.K, ego))
        kf_cams.append(recs)

    manifest = {"input_kind": "lidar_camera", "pose_source": pose_source, "cameras": sorted(cameras),
                "image_scale": scales, "source": str(root)}
    write_scene(out_root, version, SceneRecords(scene, "user", cameras, sweeps, kf_cams), manifest)
    manifest.update(keyframes=len(keyframes), sweeps=len(sweeps))
    if overlay:
        k0 = keyframes[0]
        manifest["overlay_points"] = {
            r.channel: draw_overlay(out_root / r.jpg_relpath, scans[k0.lidar_index], cameras[r.channel],
                                    cameras[r.channel].K, out_root / "ingest_overlay" / f"{r.channel}.png")
            for r in kf_cams[0]}
    return manifest


def zip_folder(folder, zip_path):
    folder = Path(folder)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as z:  # JPG/bin barely compress
        for p in sorted(folder.rglob("*")):
            if p.is_file() and "ingest_overlay" not in p.parts:
                z.write(p, p.relative_to(folder).as_posix())


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default="v1.0-user")
    ap.add_argument("--scene")
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--zip")
    a = ap.parse_args()
    try:
        manifest = convert_folder(a.input, a.out, a.version, a.scene, overlay=not a.no_overlay)
    except IngestError as error:
        raise SystemExit(f"{error.code}: {error}")
    if a.zip:
        zip_folder(a.out, a.zip)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
