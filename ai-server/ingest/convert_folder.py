"""User folder with LiDAR + cameras -> nuScenes-format scene for VESPA and the Spring importer.

  cd ai-server && python -m ingest.convert_folder --input USER_DIR --out OUT_DIR [--version v1.0-trainval]
                                                  [--scene scene-0001] [--no-overlay] [--zip OUT.zip]
  (version v1.0-trainval by default; Spring and VESPA accept only v1.0-mini / v1.0-trainval)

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
from .nuscenes_writer import DEFAULT_SCENE, DEFAULT_VERSION, LIDAR, CameraRecord, SceneRecords, SweepRecord, write_scene
from .odometry import interpolate_poses, lidar_odometry
from .scale_check import ground_height
from .timesync import select_keyframes

CLAMP_US = 50_000
MIN_KEYFRAMES = 5   # VESPA accumulates acc_M (5) frames on each side; fewer keyframes index out of range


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


def ensure_new_output(out_root):
    """Refuse a non-empty output folder: old files would be zipped and uploaded with the new scene."""
    out_root = Path(out_root)
    if out_root.exists() and any(out_root.iterdir()):
        raise IngestError("INGEST_OUT_EXISTS", f"{out_root} is not empty; choose a new output folder")


def lidar_height(scans, keyframes, given):
    """(height of the LiDAR above the road, source): rig.json value, else the median ground plane under the
    LiDAR in up to 10 keyframe scans (points farther than 2.5 m, i.e. not the vehicle body)."""
    if given is not None:
        return float(given), "rig.json"
    step = max(1, len(keyframes) // 10)
    heights = []
    for k in keyframes[::step]:
        p = scans[k.lidar_index][:, :3].astype(float)
        h = ground_height(p[np.linalg.norm(p[:, :2], axis=1) > 2.5])
        if h is not None:
            heights.append(h)
    if not heights:
        raise IngestError("INGEST_GROUND_UNKNOWN",
                          "no road plane found below the LiDAR; set lidar_height_m (metres above the road) in rig.json")
    return round(float(np.median(heights)), 3), "estimated"


def convert_folder(root, out_root, version=DEFAULT_VERSION, scene_name=None, overlay=True):
    root, out_root = Path(root), Path(out_root)
    ensure_new_output(out_root)
    data = read_folder(root)
    if not data.rig.lidar_channel:
        raise IngestError("INGEST_LIDAR_MISSING",
                          "rig.json has no LiDAR; use ingest.convert_camera_only for camera-only data")
    scene = scene_name or DEFAULT_SCENE
    lidar = data.lidar
    if data.poses:  # scans outside the given poses cannot be placed; drop them before choosing keyframes
        lo, hi = data.poses[0][0] - CLAMP_US, data.poses[-1][0] + CLAMP_US
        lidar = [(t, p) for t, p in lidar if lo <= t <= hi]
    lidar_ts = [t for t, _ in lidar]
    keyframes = select_keyframes(lidar_ts, data.images, min_keyframes=MIN_KEYFRAMES)

    scans = [read_points(p) for _, p in lidar]
    if data.poses:
        poses, pose_source = interpolate_poses(data.poses, lidar_ts, clamp_us=CLAMP_US), "poses.json"
    else:
        poses, pose_source = lidar_odometry(scans, lidar_ts), "kiss-icp"
    pose_track = list(zip(lidar_ts, poses))
    height, height_source = lidar_height(scans, keyframes, data.rig.lidar_height_m)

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
                "image_scale": scales, "lidar_height_source": height_source}
    write_scene(out_root, version, SceneRecords(scene, "user", cameras, sweeps, kf_cams, height), manifest)
    manifest["lidar_height_m"] = height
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
    ap.add_argument("--version", default=DEFAULT_VERSION, choices=("v1.0-mini", "v1.0-trainval"))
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
