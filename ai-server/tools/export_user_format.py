"""Export one nuScenes scene as a user upload folder, for round-trip tests of ingest/convert_folder.py.

  python tools/export_user_format.py --data-root /data/v1.0-mini --version v1.0-mini --scene scene-0061 \
      --out /tmp/user-0061 [--cameras CAM_FRONT ...] [--with-poses] [--copy]

Folder (docs/superpowers/specs/2026-12-01-sensor-input-design.md):
  rig.json                                cameras relative to LIDAR_TOP (the user's ego frame); no distortion
  images/<CHANNEL>/<timestamp_us>.jpg     every camera frame of the scene (about 12 Hz), symlinks unless --copy
  lidar/<timestamp_us>.bin                every LIDAR_TOP sweep (about 20 Hz), already in the LiDAR frame
  poses.json                              only with --with-poses: world <- LIDAR_TOP per sweep (nuScenes ego pose)

--no-lidar exports a camera-only folder (for ingest/convert_camera_only.py): no lidar/ or poses.json, "lidar": null,
and the rig frame is the nuScenes ego frame (origin on the ground), so cameras keep their nuScenes calibration.
"""
import argparse
import json
import os
import shutil
from pathlib import Path

import numpy as np

try:
    from ingest.model import pose_matrix, quaternion
except ImportError:  # run as a script from ai-server/tools
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ingest.model import pose_matrix, quaternion

LIDAR = "LIDAR_TOP"


def _link(src, dst, copy):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if copy:
        shutil.copyfile(src, dst)
    else:
        os.symlink(Path(src).resolve(), dst)


def export_user_format(data_root, version, scene, out, cameras=None, with_poses=False, copy=False, no_lidar=False):
    src, out = Path(data_root), Path(out)
    J = lambda n: json.loads((src / version / f"{n}.json").read_text())
    scene_row = next((s for s in J("scene") if s["name"] == scene), None)
    if scene_row is None:
        raise SystemExit(f"{scene} is not in {src / version}")
    samples = {s["token"] for s in J("sample") if s["scene_token"] == scene_row["token"]}
    sensors = {s["token"]: s for s in J("sensor")}
    calib = {c["token"]: c for c in J("calibrated_sensor")}
    ego = {e["token"]: e for e in J("ego_pose")}
    rows = {}
    for sd in J("sample_data"):
        if sd["sample_token"] not in samples:
            continue
        s = sensors[calib[sd["calibrated_sensor_token"]]["sensor_token"]]
        if s["channel"] == LIDAR or (s["modality"] == "camera" and (cameras is None or s["channel"] in cameras)):
            rows.setdefault(s["channel"], []).append(sd)
    if LIDAR not in rows:
        raise SystemExit(f"{scene} has no {LIDAR}")
    out.mkdir(parents=True, exist_ok=False)

    lidar_rows = sorted(rows.pop(LIDAR), key=lambda r: r["timestamp"])
    lidar_calib = calib[lidar_rows[0]["calibrated_sensor_token"]]
    ego_from_lidar = pose_matrix(lidar_calib["translation"], lidar_calib["rotation"])
    lidar_from_ego = np.eye(4) if no_lidar else np.linalg.inv(ego_from_lidar)
    rig = {"cameras": {}, "lidar": None if no_lidar else {"channel": LIDAR}, "camera_height_m": None}
    for channel, cam_rows in sorted(rows.items()):
        cam_rows.sort(key=lambda r: r["timestamp"])
        c = calib[cam_rows[0]["calibrated_sensor_token"]]
        m = lidar_from_ego @ pose_matrix(c["translation"], c["rotation"])
        rig["cameras"][channel] = {"K": c["camera_intrinsic"], "dist": None, "width": cam_rows[0]["width"],
                                   "height": cam_rows[0]["height"], "translation": m[:3, 3].tolist(),
                                   "rotation": quaternion(m[:3, :3])}
        if channel == "CAM_FRONT":
            rig["camera_height_m"] = float(c["translation"][2])  # nuScenes ego origin is on the ground
        for r in cam_rows:
            _link(src / r["filename"], out / "images" / channel / f"{r['timestamp']}.jpg", copy)
    if not no_lidar:
        for r in lidar_rows:
            _link(src / r["filename"], out / "lidar" / f"{r['timestamp']}.bin", copy)
    (out / "rig.json").write_text(json.dumps(rig, indent=2))
    if with_poses and not no_lidar:
        poses = []
        for r in lidar_rows:
            e = ego[r["ego_pose_token"]]
            m = pose_matrix(e["translation"], e["rotation"]) @ ego_from_lidar
            poses.append({"timestamp_us": r["timestamp"], "translation": m[:3, 3].tolist(),
                          "rotation": quaternion(m[:3, :3])})
        (out / "poses.json").write_text(json.dumps(poses))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cameras", nargs="*")
    ap.add_argument("--with-poses", action="store_true")
    ap.add_argument("--copy", action="store_true", help="copy files instead of symlinking them")
    ap.add_argument("--no-lidar", action="store_true", help="camera-only folder (rig frame = nuScenes ego)")
    a = ap.parse_args()
    print(export_user_format(a.data_root, a.version, a.scene, a.out, a.cameras, a.with_poses, a.copy, a.no_lidar))


if __name__ == "__main__":
    main()
