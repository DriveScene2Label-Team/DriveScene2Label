"""Sensor setup of one nuScenes-format scene for VESPA: which cameras it has, which of them are neighbours, and
whether VESPA's loader can use its LiDAR.

VESPA itself reads whatever cameras a keyframe has, so one to six cameras need no VESPA change. Two things do:
- `multicam_object_merge.camera_pairs_left_right` in p_final.yaml lists the six nuScenes camera pairs. It is
  replaced by pairs computed from each camera's viewing direction and horizontal field of view.
- The loader takes the calibrations from the scene's first keyframe and reads LiDAR only as `LIDAR_TOP`
  (src/data/nuscenes.py). A scene whose camera set changes between keyframes, or that has no `LIDAR_TOP`, or more
  than one LiDAR (the loader keeps whichever comes last as the reference), is refused before any GPU work.

Plain numpy, no VESPA import: the runner passes VESPA's cached nuScenes instance (`from_nuscenes`) so the
metadata is not loaded twice; tests and tools use `from_tables` on the JSON files.
"""
import json
import math
from pathlib import Path

import numpy as np

LIDAR = "LIDAR_TOP"


class SensorSetupError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _rotation(q):
    """nuScenes quaternion [w, x, y, z] -> 3x3 rotation matrix."""
    w, x, y, z = (float(v) for v in q)
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _wrap(angle):
    return (angle + math.pi) % (2 * math.pi) - math.pi


def camera_view(rotation, intrinsic, width):
    """(yaw of the optical axis in the ego frame, counter-clockwise = left; horizontal field of view), radians."""
    axis = _rotation(rotation)[:, 2]
    K = np.asarray(intrinsic, dtype=float)
    if K.shape != (3, 3) or not K[0, 0] > 0 or not width or width <= 0:
        raise ValueError("camera intrinsic must be 3x3 with fx > 0 and the image width known")
    return math.atan2(axis[1], axis[0]), 2 * math.atan(width / (2 * K[0, 0]))


def neighbour_pairs(views):
    """[left, right] for every two cameras whose horizontal fields of view overlap. views: {channel: (yaw, fov)}."""
    names = sorted(views)
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            (ya, fa), (yb, fb) = views[a], views[b]
            diff = _wrap(ya - yb)  # > 0: a is to the left of b
            if abs(diff) < (fa + fb) / 2:
                pairs.append([a, b] if diff > 0 else [b, a])
    return pairs


def analyze(keyframes):
    """keyframes: per keyframe in time order, {channel: {"modality", "rotation", "intrinsic", "width"}}.

    Returns the setup VESPA will use, or raises SensorSetupError with a stable code."""
    if not keyframes:
        raise SensorSetupError("SENSOR_SCENE_EMPTY", "The scene has no keyframes.")
    cams = [frozenset(c for c, s in kf.items() if s["modality"] == "camera") for kf in keyframes]
    lidars = [frozenset(c for c, s in kf.items() if s["modality"] == "lidar") for kf in keyframes]
    if not cams[0]:
        raise SensorSetupError("SENSOR_CAMERA_REQUIRED", "The scene has no camera images in its keyframes.")
    changed = next((i for i, c in enumerate(cams) if c != cams[0]), None)
    if changed is not None:
        raise SensorSetupError("SENSOR_CAMERA_SET_CHANGES",
            f"Keyframe {changed} has cameras {sorted(cams[changed])} but the first has {sorted(cams[0])}; "
            "VESPA needs the same cameras in every keyframe.")
    missing = next((i for i, l in enumerate(lidars) if LIDAR not in l), None)
    if missing is not None:
        raise SensorSetupError("SENSOR_LIDAR_REQUIRED",
            f"Keyframe {missing} has no {LIDAR}; this VESPA setup needs {LIDAR} in every keyframe.")
    others = sorted(set().union(*lidars) - {LIDAR})
    if others:
        raise SensorSetupError("SENSOR_LIDAR_UNSUPPORTED",
            f"Only {LIDAR} is supported; the scene also has {others}.")
    first = keyframes[0]
    try:
        views = {c: camera_view(first[c]["rotation"], first[c]["intrinsic"], first[c]["width"]) for c in cams[0]}
    except (ValueError, TypeError, KeyError) as error:
        raise SensorSetupError("SENSOR_CALIBRATION_INVALID", f"Camera calibration is unusable: {error}") from error
    # Clockwise from the left side (yaw 90 deg): FRONT_LEFT, FRONT, FRONT_RIGHT, BACK_RIGHT, BACK, BACK_LEFT for nuScenes.
    order = sorted(views, key=lambda c: -((views[c][0] - math.pi / 2) % (2 * math.pi)))
    return {"keyframes": len(keyframes), "lidar": LIDAR, "cameras": order,
            "camera_pairs_left_right": neighbour_pairs(views),
            "camera_yaw_fov_deg": {c: [round(math.degrees(views[c][0]), 1), round(math.degrees(views[c][1]), 1)]
                                   for c in order}}


def from_nuscenes(nusc, scene_name):
    """Keyframes of a scene from a nuscenes-devkit NuScenes instance (VESPA's cached one)."""
    scene = next((s for s in nusc.scene if s["name"] == scene_name), None)
    if scene is None:
        raise SensorSetupError("SENSOR_SCENE_EMPTY", f"{scene_name} is not in the dataset.")
    frames, token = [], scene["first_sample_token"]
    while token:
        sample = nusc.get("sample", token)
        frame = {}
        for channel, sd_token in sample["data"].items():
            sd = nusc.get("sample_data", sd_token)
            calib = nusc.get("calibrated_sensor", sd["calibrated_sensor_token"])
            frame[channel] = {"modality": sd["sensor_modality"], "rotation": calib["rotation"],
                              "intrinsic": calib.get("camera_intrinsic"), "width": sd.get("width")}
        frames.append(frame)
        token = sample["next"]
    return frames


def from_tables(data_root, version, scene_name):
    """Same keyframes from the JSON files, without nuscenes-devkit (tests, tools)."""
    meta = Path(data_root) / version
    J = lambda name: json.loads((meta / f"{name}.json").read_text())
    scene = next((s for s in J("scene") if s["name"] == scene_name), None)
    if scene is None:
        raise SensorSetupError("SENSOR_SCENE_EMPTY", f"{scene_name} is not in the dataset.")
    samples = {s["token"]: s for s in J("sample")}
    calib = {c["token"]: c for c in J("calibrated_sensor")}
    sensors = {s["token"]: s for s in J("sensor")}
    by_sample = {}
    for sd in J("sample_data"):
        if sd["is_key_frame"]:
            by_sample.setdefault(sd["sample_token"], []).append(sd)
    frames, token = [], scene["first_sample_token"]
    while token:
        frame = {}
        for sd in by_sample.get(token, []):
            c = calib[sd["calibrated_sensor_token"]]
            sensor = sensors[c["sensor_token"]]
            frame[sensor["channel"]] = {"modality": sensor["modality"], "rotation": c["rotation"],
                                        "intrinsic": c.get("camera_intrinsic"), "width": sd.get("width")}
        frames.append(frame)
        token = samples[token]["next"]
    return frames


def apply_to_config(config, setup):
    """VESPA config for this setup: only the neighbouring-camera pairs change. Returns the replaced pairs."""
    merge = config.setdefault("multicam_object_merge", {})
    before = merge.get("camera_pairs_left_right")
    merge["camera_pairs_left_right"] = [list(p) for p in setup["camera_pairs_left_right"]]
    return before


CAMERA_ONLY_ACC_M = 2  # pseudo LiDAR exists only at 2 Hz keyframes: acc_M 5 would accumulate +-2.5 s instead of +-0.25 s


def read_ingest_manifest(data_root, scene_name):
    """<data_root>/ingest.json written by ai-server/ingest for this scene, or None (plain nuScenes data)."""
    path = Path(data_root) / "ingest.json"
    if not path.is_file():
        return None
    try:
        manifest = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return manifest if manifest.get("scene") == scene_name else None


def apply_ingest_manifest(config, manifest):
    """VESPA config changes for converted data; returns what the run records (sensor-setup.json, result meta)."""
    if not manifest:
        return {"use_lidar": True}
    info = {"input_kind": manifest.get("input_kind")}
    if manifest.get("input_kind") == "camera_only":
        config.setdefault("remove_ground", {})["acc_M"] = CAMERA_ONLY_ACC_M
        info.update(depth_source=manifest.get("depth_source"), pose_source=manifest.get("pose_source"),
                    acc_M=CAMERA_ONLY_ACC_M, use_lidar=False)
    else:
        info["use_lidar"] = True
    return info
