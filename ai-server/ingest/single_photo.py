"""Prepare one camera-local nuScenes keyframe from an independent photo and UniDepth V2."""
import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image
import torch

from .a2d2 import OPTICAL_TO_FLU
from .gpu.unidepth_infer import load_model
from .lidar_io import write_bin
from .model import CameraCalib, quaternion
from .nuscenes_writer import CameraRecord, SceneRecords, SweepRecord, write_scene
from .pseudo_cloud import CloudSettings, keyframe_cloud
from .scale_check import ground_height


def kitti_intrinsics(calibration):
    fields = {line.split(":", 1)[0]: line.split(":", 1)[1] for line in calibration.read_text().splitlines() if ":" in line}
    projection = np.asarray(fields["P2"].split(), dtype=float).reshape(3, 4)
    intrinsic = projection[:, :3]
    if not np.isfinite(intrinsic).all() or min(intrinsic[0, 0], intrinsic[1, 1]) <= 0:
        raise ValueError("Invalid KITTI P2 calibration")
    return intrinsic


def convert(root, image_path, work, calibration=None):
    model, device = load_model("unidepth-v2-vitl14")
    if device.type != "cuda":
        raise RuntimeError("Single-photo depth requires the GPU")
    with Image.open(image_path) as source:
        image = source.convert("RGB")
    width, height = image.size
    rgb = torch.from_numpy(np.asarray(image).copy()).permute(2, 0, 1).to(device)
    k = kitti_intrinsics(calibration) if calibration else None
    with torch.inference_mode():
        if k is None:
            prediction = model.infer(rgb)
            k = prediction["intrinsics"].squeeze().float().cpu().numpy()
        else:
            from unidepth.utils.camera import Pinhole
            camera = Pinhole(K=torch.tensor(k, device=device, dtype=torch.float32).unsqueeze(0))
            prediction = model.infer(rgb, camera)
    depth = prediction["depth"].squeeze().float().cpu().numpy()
    if depth.shape != (height, width) or k.shape != (3, 3) or not np.isfinite(k).all():
        raise ValueError("Unexpected depth or intrinsic dimensions")
    cam = "CAM_FRONT"
    camera = CameraCalib(cam, k, None, width, height, [0, 0, 0], quaternion(OPTICAL_TO_FLU))
    identity = np.eye(4)
    # Preserve enough road and small-object points at native CamVid/KITTI resolutions.
    stride = max(2, min(8, min(height, width) // 160))
    cloud = keyframe_cloud({cam: (depth, None)}, {cam: camera}, {cam: identity}, identity, CloudSettings(stride=stride))
    road_height = ground_height(cloud)
    if road_height is None:
        raise ValueError("A ground plane could not be estimated from this image")
    output = work / "converted"
    pixels = "samples/CAM_FRONT/frame.png"
    scan = "samples/LIDAR_TOP/depth.bin"
    (output / pixels).parent.mkdir(parents=True, exist_ok=True)
    image.save(output / pixels)
    write_bin(cloud, output / scan)
    # A single observation uses a local reference frame and has no measured trajectory or velocity.
    stamp = 1
    record = SceneRecords("scene-0001", "local", {cam: camera}, [SweepRecord(stamp, scan, identity, True)],
                          [[CameraRecord(cam, stamp, pixels, width, height, k, identity)]], float(road_height))
    source = "kitti-P2" if calibration else "unidepth-estimated"
    manifest = dict(input_kind="camera_only", depth_source="UniDepth-V2", pose_source="single-frame-local",
                    camera_intrinsics_source=source, velocity_measured=False)
    write_scene(output, "v1.0-trainval", record, manifest)
    meta = dict(sourceCamera=dict(Resolution=[width, height], Distortion=[0]*5, CamMatrixOriginal=k.tolist()),
                sources={str(stamp): image_path.relative_to(root).as_posix()}, sweeps=1, maxGapSeconds=0,
                depthPoints=int(len(cloud)), intrinsicsSource=source, **manifest)
    (work / "source.json").write_text(json.dumps(meta, allow_nan=False))


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "image", "work"):
        args.add_argument(name, type=Path)
    args.add_argument("--calibration", type=Path)
    options = args.parse_args()
    convert(options.root, options.image, options.work, options.calibration)
