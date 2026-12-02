"""Write the nuScenes metadata tables for one converted scene.

The caller has already written the image and .bin files at the relative paths given in the records. Tokens are
uuid5 of (scene, table, key), so converting the same input twice gives byte-identical tables.

Conventions (docs/superpowers/specs/2026-12-01-sensor-input-design.md):
- records are given in the LiDAR (rig) frame: poses are world <- LiDAR, cameras are calibrated against the LiDAR;
- the written ego frame is the LiDAR frame moved down to the ground (lidar_height_m), so LIDAR_TOP's calibration
  is [0, 0, h] with no rotation. VESPA's ground filter searches around z = -h in the LiDAR frame
  (src/pointcloud/remove_ground.py), so h must be the LiDAR's real height above the road;
- LIDAR_TOP sample_data chains every sweep (VESPA follows `next`); sweeps belong to the next keyframe's sample,
  as in nuScenes; sweeps before the first or after the last keyframe are not written;
- camera sample_data exist only at keyframes;
- annotation tables are empty and one map record covers the log (nuscenes-devkit links every log to a map); its
  file is a 1x1 PNG because Spring resolves every map and sample_data filename to an existing file;
- the version folder must be v1.0-mini or v1.0-trainval (Spring upload, VespaService and VESPA's loader).
"""
import json
import re
import struct
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .model import IngestError, quaternion

LIDAR = "LIDAR_TOP"
SCENE_NAME = re.compile(r"^scene-[0-9]{4}$")  # schemas/auto_label.py accepts only this form
DEFAULT_SCENE = "scene-0001"
VERSIONS = ("v1.0-mini", "v1.0-trainval")
DEFAULT_VERSION = "v1.0-trainval"


def _png_1x1():
    """A valid 1x1 grey PNG (signature, IHDR, IDAT, IEND with CRCs)."""
    chunk = lambda kind, data: (struct.pack(">I", len(data)) + kind + data
                                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x00")) + chunk(b"IEND", b""))


_BLANK_PNG = _png_1x1()
_NS = uuid.UUID("6f1d2c3e-6b0a-4e55-9d7e-1f6a2b3c4d5e")


@dataclass
class SweepRecord:
    timestamp_us: int
    bin_relpath: str
    ego_pose: np.ndarray      # world <- LiDAR at timestamp_us
    is_key_frame: bool


@dataclass
class CameraRecord:
    channel: str
    timestamp_us: int
    jpg_relpath: str
    width: int
    height: int
    K: np.ndarray
    ego_pose: np.ndarray      # world <- LiDAR at the image time


@dataclass
class SceneRecords:
    scene_name: str
    log_location: str
    cameras: dict             # channel -> CameraCalib whose K/width/height describe the written images
    sweeps: list              # SweepRecord in time order
    keyframe_cameras: list    # per keyframe (same order as the key sweeps): [CameraRecord]
    lidar_height_m: float = 0.0   # LiDAR (rig) origin above the ground


def _pose_row(token, timestamp, m):
    return {"token": token, "timestamp": int(timestamp),
            "rotation": quaternion(m[:3, :3]), "translation": [float(v) for v in m[:3, 3]]}


def write_scene(out_root, version, records, manifest):
    out_root, scene = Path(out_root), records.scene_name
    if version not in VERSIONS:
        raise IngestError("INGEST_VERSION", f"version {version!r} must be one of {VERSIONS} (Spring upload, VESPA)")
    if not SCENE_NAME.match(scene):
        raise IngestError("INGEST_SCENE_NAME", f"scene name {scene!r} must look like scene-0001 (auto-label API)")
    tok = lambda table, key: uuid.uuid5(_NS, f"{scene}/{table}/{key}").hex
    keys = [s for s in records.sweeps if s.is_key_frame]
    if not keys or len(keys) != len(records.keyframe_cameras):
        raise ValueError(f"{len(keys)} key sweeps but {len(records.keyframe_cameras)} keyframe camera sets")
    first, last = keys[0].timestamp_us, keys[-1].timestamp_us
    sweeps = [s for s in records.sweeps if first <= s.timestamp_us <= last]

    log_token, scene_token = tok("log", 0), tok("scene", 0)
    date = datetime.fromtimestamp(first / 1e6, tz=timezone.utc).strftime("%Y-%m-%d")
    log = [{"token": log_token, "logfile": scene, "vehicle": "user", "date_captured": date,
            "location": records.log_location}]
    map_file = f"maps/{scene}-blank.png"
    (out_root / "maps").mkdir(parents=True, exist_ok=True)
    (out_root / map_file).write_bytes(_BLANK_PNG)
    maps = [{"token": tok("map", 0), "log_tokens": [log_token], "category": "semantic_prior", "filename": map_file}]
    h = float(records.lidar_height_m)
    ego_from_lidar = np.eye(4)
    ego_from_lidar[2, 3] = h
    lidar_from_ego = np.linalg.inv(ego_from_lidar)

    channels = [LIDAR] + sorted(records.cameras)
    sensor = [{"token": tok("sensor", c), "channel": c, "modality": "lidar" if c == LIDAR else "camera"}
              for c in channels]
    calibrated = [{"token": tok("calib", LIDAR), "sensor_token": tok("sensor", LIDAR),
                   "translation": [0, 0, h] if h else [0, 0, 0], "rotation": [1, 0, 0, 0], "camera_intrinsic": []}]
    for c in sorted(records.cameras):
        m = ego_from_lidar @ records.cameras[c].ego_from_camera()
        cam = records.cameras[c]
        calibrated.append({"token": tok("calib", c), "sensor_token": tok("sensor", c),
                           "translation": [float(v) for v in m[:3, 3]],
                           "rotation": quaternion(m[:3, :3]),
                           "camera_intrinsic": np.asarray(cam.K, dtype=float).tolist()})

    sample_tokens = [tok("sample", k.timestamp_us) for k in keys]
    samples = [{"token": t, "timestamp": int(k.timestamp_us), "scene_token": scene_token,
                "prev": sample_tokens[i - 1] if i else "",
                "next": sample_tokens[i + 1] if i + 1 < len(keys) else ""}
               for i, (t, k) in enumerate(zip(sample_tokens, keys))]
    scene_rows = [{"token": scene_token, "log_token": log_token, "nbr_samples": len(samples),
                   "first_sample_token": sample_tokens[0], "last_sample_token": sample_tokens[-1],
                   "name": scene, "description": manifest.get("input_kind", "user upload")}]

    ego_pose, sample_data = [], []
    key_times = np.array([k.timestamp_us for k in keys], dtype=np.int64)
    lidar_tokens = [tok("sd", f"{LIDAR}/{s.timestamp_us}") for s in sweeps]
    for i, s in enumerate(sweeps):
        owner = sample_tokens[int(np.searchsorted(key_times, s.timestamp_us))]
        pose_token = tok("ego", f"{LIDAR}/{s.timestamp_us}")
        ego_pose.append(_pose_row(pose_token, s.timestamp_us, s.ego_pose @ lidar_from_ego))
        sample_data.append({"token": lidar_tokens[i], "sample_token": owner, "ego_pose_token": pose_token,
                            "calibrated_sensor_token": tok("calib", LIDAR), "timestamp": int(s.timestamp_us),
                            "fileformat": "pcd", "is_key_frame": bool(s.is_key_frame), "height": 0, "width": 0,
                            "filename": s.bin_relpath, "prev": lidar_tokens[i - 1] if i else "",
                            "next": lidar_tokens[i + 1] if i + 1 < len(sweeps) else ""})
    for c in sorted(records.cameras):
        recs = [next(r for r in kf if r.channel == c) for kf in records.keyframe_cameras]
        tokens = [tok("sd", f"{c}/{r.timestamp_us}") for r in recs]
        for i, (r, t) in enumerate(zip(recs, tokens)):
            pose_token = tok("ego", f"{c}/{r.timestamp_us}")
            ego_pose.append(_pose_row(pose_token, r.timestamp_us, r.ego_pose @ lidar_from_ego))
            sample_data.append({"token": t, "sample_token": sample_tokens[i], "ego_pose_token": pose_token,
                                "calibrated_sensor_token": tok("calib", c), "timestamp": int(r.timestamp_us),
                                "fileformat": Path(r.jpg_relpath).suffix.lower().lstrip("."), "is_key_frame": True, "height": int(r.height),
                                "width": int(r.width), "filename": r.jpg_relpath,
                                "prev": tokens[i - 1] if i else "", "next": tokens[i + 1] if i + 1 < len(recs) else ""})

    meta = out_root / version
    meta.mkdir(parents=True, exist_ok=True)
    tables = {"log": log, "map": maps, "scene": scene_rows, "sample": samples, "sensor": sensor,
              "calibrated_sensor": calibrated, "ego_pose": ego_pose, "sample_data": sample_data,
              "category": [], "instance": [], "visibility": [], "attribute": [], "sample_annotation": []}
    for name, rows in tables.items():
        (meta / f"{name}.json").write_text(json.dumps(rows, indent=0))
    (out_root / "ingest.json").write_text(json.dumps(dict(manifest, scene=scene, version=version, lidar_height_m=h,
                                                          keyframes=len(samples), sweeps=len(sweeps)), indent=2))
    return meta
