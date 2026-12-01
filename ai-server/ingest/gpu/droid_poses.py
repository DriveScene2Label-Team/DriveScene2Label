"""DROID-SLAM RGB-D camera poses for one camera's frame sequence. Runs in the DROID environment (see README.md).

  DROID_SLAM_DIR=/path/to/DROID-SLAM python droid_poses.py --images frames.json --depth-dir DEPTH_DIR --out poses.json
                                                           [--weights droid.pth]

frames.json: [{"id", "image", "K", "width", "height", "timestamp_us"}] of ONE camera in time order (>= 10 Hz).
Depth (DEPTH_DIR/<id>.npz from unidepth_infer.py) gives DROID-SLAM the metric scale. Output rows:
{"id", "timestamp_us", "T_world_cam"} with T_world_cam 4x4 (camera -> world, world = first camera frame).

Follows DROID-SLAM's demo.py input handling: images resized to about 384 x 512 pixels and cropped to a multiple of 8,
K scaled the same way; depth resized with nearest neighbour. `Droid.terminate` returns camera-to-world poses
[tx, ty, tz, qx, qy, qz, qw] for every frame of the stream.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np
import torch

MAX_DEPTH = 80.0


def droid_args(weights, image_size, frames=1024):
    # The trajectory filler temporarily appends up to 16 poses to the keyframe buffer.
    buffer = int(os.environ.get("DROID_BUFFER", min(frames + 16, 1024)))
    if buffer <= 16:
        raise ValueError("DROID_BUFFER must exceed the 16 temporary filler poses")
    return argparse.Namespace(
        weights=weights, buffer=buffer, image_size=image_size, disable_vis=True, stereo=False, upsample=False,
        beta=0.3, filter_thresh=2.4, warmup=8, keyframe_thresh=4.0, frontend_thresh=16.0, frontend_window=25,
        frontend_radius=2, frontend_nms=1, backend_thresh=22.0, backend_radius=2, backend_nms=3)


def stream(frames, depth_dir, with_depth):
    for i, f in enumerate(frames):
        image = cv2.imread(f["image"])
        h0, w0 = image.shape[:2]
        h1 = int(h0 * np.sqrt((384 * 512) / (h0 * w0)))
        w1 = int(w0 * np.sqrt((384 * 512) / (h0 * w0)))
        image = cv2.resize(image, (w1, h1))[:h1 - h1 % 8, :w1 - w1 % 8]
        K = np.asarray(f["K"], dtype=float)
        intrinsics = torch.as_tensor([K[0, 0] * w1 / w0, K[1, 1] * h1 / h0, K[0, 2] * w1 / w0, K[1, 2] * h1 / h0])
        image_t = torch.as_tensor(image).permute(2, 0, 1)[None]
        if not with_depth:
            yield i, image_t, intrinsics
            continue
        with np.load(Path(depth_dir) / f"{f['id']}.npz") as z:
            depth = z["depth"].astype(np.float32)
        depth = cv2.resize(depth, (w1, h1), interpolation=cv2.INTER_NEAREST)[:h1 - h1 % 8, :w1 - w1 % 8]
        depth[~np.isfinite(depth) | (depth > MAX_DEPTH)] = 0.0  # 0 = no depth for DROID-SLAM
        yield i, image_t, torch.as_tensor(depth), intrinsics


def to_matrix(row):
    tx, ty, tz, qx, qy, qz, qw = (float(v) for v in row)
    n = np.sqrt(qw * qw + qx * qx + qy * qy + qz * qz)
    w, x, y, z = qw / n, qx / n, qy / n, qz / n
    m = np.eye(4)
    m[:3, :3] = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                 [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                 [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    m[:3, 3] = [tx, ty, tz]
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True)
    ap.add_argument("--depth-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--weights")
    a = ap.parse_args()
    root = os.environ.get("DROID_SLAM_DIR")
    if not root:
        raise SystemExit("DROID_SLAM_DIR must point at the DROID-SLAM checkout")
    sys.path.insert(0, str(Path(root) / "droid_slam"))
    from droid import Droid

    torch.multiprocessing.set_start_method("spawn", force=True)
    frames = json.loads(Path(a.images).read_text())
    if len(frames) < 10:
        raise SystemExit(f"DROID-SLAM needs a frame sequence, got {len(frames)} frames")
    weights = a.weights or str(Path(root) / "droid.pth")
    droid = None
    for t, image, depth, intrinsics in stream(frames, a.depth_dir, with_depth=True):
        if droid is None:
            args = droid_args(weights, list(image.shape[2:]), len(frames))
            print(f"DROID-SLAM: input frames={len(frames)}, buffer={args.buffer}", flush=True)
            droid = Droid(args)
        droid.track(t, image, depth, intrinsics=intrinsics)
    traj = droid.terminate(stream(frames, a.depth_dir, with_depth=False))
    if len(traj) != len(frames):
        raise SystemExit(f"DROID-SLAM returned {len(traj)} poses for {len(frames)} frames")
    rows = [{"id": f["id"], "timestamp_us": f["timestamp_us"], "T_world_cam": to_matrix(r).tolist()}
            for f, r in zip(frames, traj)]
    Path(a.out).write_text(json.dumps(rows))
    print(f"poses: {len(rows)} frames", flush=True)


if __name__ == "__main__":
    main()
