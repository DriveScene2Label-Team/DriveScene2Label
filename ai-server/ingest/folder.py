"""Read the user input folder:

  rig.json, images/<CHANNEL>/<timestamp_us>.(jpg|jpeg|png), lidar/<timestamp_us>.(bin|pcd|npy), poses.json (optional)
"""
import json
from pathlib import Path

import numpy as np

from .model import CameraCalib, FolderInput, IngestError, Rig, pose_matrix

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
LIDAR_SUFFIXES = {".bin", ".pcd", ".npy"}


def _rig_error(message):
    return IngestError("INGEST_RIG_INVALID", f"rig.json: {message}")


def load_rig(path):
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise _rig_error(f"cannot read ({error})") from error
    cams = doc.get("cameras")
    if not isinstance(cams, dict) or not cams:
        raise _rig_error("needs at least one camera under 'cameras'")
    cameras = {}
    for channel, c in cams.items():
        try:
            K = np.asarray(c["K"], dtype=float)
            dist = None if c.get("dist") is None else np.asarray(c["dist"], dtype=float)
            width, height = int(c["width"]), int(c["height"])
            translation = [float(v) for v in c["translation"]]
            rotation = [float(v) for v in c["rotation"]]
        except (KeyError, TypeError, ValueError) as error:
            raise _rig_error(f"camera {channel}: {error!r}") from error
        if K.shape != (3, 3) or not K[0, 0] > 0 or not K[1, 1] > 0:
            raise _rig_error(f"camera {channel}: K must be 3x3 with fx, fy > 0")
        if width <= 0 or height <= 0:
            raise _rig_error(f"camera {channel}: width and height must be > 0")
        if dist is not None and dist.size not in (4, 5, 8, 12, 14):
            raise _rig_error(f"camera {channel}: dist must have 4, 5, 8, 12 or 14 OpenCV coefficients")
        if len(translation) != 3 or len(rotation) != 4 or not any(rotation):
            raise _rig_error(f"camera {channel}: translation [x,y,z] and rotation [w,x,y,z] required")
        cameras[channel] = CameraCalib(channel, K, dist, width, height, translation, rotation)
    lidar = doc.get("lidar")
    height, lidar_height = doc.get("camera_height_m"), doc.get("lidar_height_m")
    return Rig(cameras, (lidar or {}).get("channel", "LIDAR_TOP") if lidar else None,
               None if height is None else float(height), None if lidar_height is None else float(lidar_height))


def _stamped(folder, suffixes):
    files = []
    for p in sorted(folder.iterdir()):
        if p.name.startswith(".") or p.suffix.lower() not in suffixes:
            continue
        try:
            files.append((int(p.stem), p))
        except ValueError as error:
            raise IngestError("INGEST_BAD_TIMESTAMP",
                              f"{p}: file names must be the timestamp in microseconds") from error
    files.sort(key=lambda f: f[0])
    for (a, pa), (b, pb) in zip(files, files[1:]):
        if a == b:
            raise IngestError("INGEST_BAD_TIMESTAMP", f"{pa.name} and {pb.name} have the same timestamp")
    return files


def _poses(path):
    try:
        rows = json.loads(path.read_text())
        poses = [(int(r["timestamp_us"]), pose_matrix(r["translation"], r["rotation"])) for r in rows]
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise IngestError("INGEST_POSES_INVALID", f"poses.json: {error!r}") from error
    return sorted(poses, key=lambda p: p[0])


def read_folder(root):
    root = Path(root)
    rig = load_rig(root / "rig.json")
    image_root = root / "images"
    if not image_root.is_dir():
        raise IngestError("INGEST_IMAGES_MISSING", f"{image_root} does not exist")
    images = {}
    for folder in sorted(p for p in image_root.iterdir() if p.is_dir()):
        if folder.name not in rig.cameras:
            raise IngestError("INGEST_UNKNOWN_CAMERA",
                              f"images/{folder.name} has no calibration in rig.json (cameras: {sorted(rig.cameras)})")
        images[folder.name] = _stamped(folder, IMAGE_SUFFIXES)
    missing = sorted(c for c in rig.cameras if not images.get(c))
    if missing:
        raise IngestError("INGEST_IMAGES_MISSING", f"no images for cameras {missing}")
    lidar_dir = root / "lidar"
    if rig.lidar_channel:
        lidar = _stamped(lidar_dir, LIDAR_SUFFIXES) if lidar_dir.is_dir() else []
        if not lidar:
            raise IngestError("INGEST_LIDAR_MISSING", "rig.json declares a LiDAR but lidar/ has no scans")
    else:
        lidar = []
    poses_file = root / "poses.json"
    return FolderInput(root, rig, images, lidar, _poses(poses_file) if poses_file.exists() else None)
