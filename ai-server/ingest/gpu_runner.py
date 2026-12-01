"""Run the GPU models (ingest/gpu/*.py) in their own Python environments and read their files back.

UniDepth and DROID-SLAM need CUDA builds that conflict with the ai-server and VESPA environments, so each runs as a
subprocess of its own interpreter (UNIDEPTH_PYTHON, DROID_PYTHON). Files are the contract:

  frames.json  [{"id", "image", "K", "width", "height", "timestamp_us"}]
  <depth_dir>/<id>.npz   depth float16 H x W in metres, optional conf
  poses.json   [{"id", "timestamp_us", "T_world_cam": 4x4}] for the frames DROID-SLAM returns
"""
import hashlib
import json
import os
import subprocess
from pathlib import Path

import numpy as np

from .model import IngestError
from .odometry import interpolate_poses

GPU_DIR = Path(__file__).resolve().parent / "gpu"
DEFAULT_DEPTH_MODEL = "unidepth-v2-vitl14"


def _python(python, env_name):
    python = python or os.environ.get(env_name)
    if not python:
        raise IngestError("INGEST_GPU_ENV_MISSING",
                          f"{env_name} is not set; point it at the Python of the environment from ingest/gpu/README.md")
    return python


def _run(cmd, what):
    proc = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-20:])
        raise IngestError("INGEST_GPU_FAILED", f"{what} exited with {proc.returncode}:\n{tail}")
    return proc


def run_unidepth(frames, out_dir, python=None, script=None, model=DEFAULT_DEPTH_MODEL):
    """Depth for every frame. Returns id -> npz path (load with load_depth; ~5 MB each, so not kept in memory)."""
    python = _python(python, "UNIDEPTH_PYTHON")
    def infer_batch(listing, output):
        _run([python, script or GPU_DIR / "unidepth_infer.py", "--list", listing, "--out", output, "--model", model],
             "UniDepth")
    return depth_files(frames, out_dir, model, infer_batch)


def depth_files(frames, out_dir, model, infer_batch):
    """Share the on-disk cache between the single-run and resident-model adapters."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Resume after a crash, but only for frames whose image and K are unchanged (the same id can come back with a
    # new calibration or a re-exported image).
    sig_file = out_dir / "signatures.json"
    known = json.loads(sig_file.read_text()) if sig_file.exists() else {}
    sigs = {f["id"]: _signature(f, model) for f in frames}
    todo = [f for f in frames if known.get(f["id"]) != sigs[f["id"]] or not (out_dir / f"{f['id']}.npz").exists()]
    if todo:
        # A failed retry can leave some new files. Invalidate their old signatures before replacing them.
        for f in todo:
            known.pop(f["id"], None)
        _save_signatures(sig_file, known)
        for f in todo:
            (out_dir / f"{f['id']}.npz").unlink(missing_ok=True)
        listing = out_dir / "frames.json"
        listing.write_text(json.dumps(todo))
        infer_batch(listing, out_dir)
    paths = {f["id"]: out_dir / f"{f['id']}.npz" for f in frames}
    missing = [i for i, p in paths.items() if not p.exists()]
    if missing:
        raise IngestError("INGEST_GPU_FAILED", f"UniDepth wrote no depth for {missing[:5]}")
    if todo:
        _save_signatures(sig_file, {**known, **sigs})
    return paths


def _save_signatures(path, signatures):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(signatures))
    temp.replace(path)


def _signature(frame, model):
    image = Path(frame["image"])
    digest = hashlib.sha1(image.read_bytes()).hexdigest() if image.exists() else None
    values = [frame["K"], frame["width"], frame["height"], digest]
    if model != DEFAULT_DEPTH_MODEL:  # Existing cache entries used the default weights.
        values.append(model)
    return json.dumps(values)


def load_depth(path):
    with np.load(path) as z:
        depth = z["depth"].astype(np.float32)
        conf = z["conf"].astype(np.float32) if "conf" in z.files else None
    return depth, conf


def run_droid(frames, depth_dir, out_json, python=None, script=None, weights=None):
    """DROID-SLAM RGB-D poses of the pose camera. Returns [(timestamp_us, T_world_cam)] in time order."""
    python = _python(python, "DROID_PYTHON")
    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    listing = out_json.with_name(out_json.stem + "_frames.json")
    listing.write_text(json.dumps(frames))
    cmd = [python, script or GPU_DIR / "droid_poses.py", "--images", listing, "--depth-dir", depth_dir, "--out", out_json]
    weights = weights or os.environ.get("DROID_WEIGHTS")
    if weights:
        cmd += ["--weights", weights]
    _run(cmd, "DROID-SLAM")
    rows = json.loads(out_json.read_text())
    return sorted(((int(r["timestamp_us"]), np.asarray(r["T_world_cam"], dtype=float)) for r in rows),
                  key=lambda p: p[0])


def rig_poses(cam_poses, cam, timestamps_us):
    """world <- rig at each time from world <- camera poses; None where the time is outside the camera poses."""
    rig_from_cam_inv = np.linalg.inv(cam.ego_from_camera())
    track = [(t, m @ rig_from_cam_inv) for t, m in cam_poses]
    out = []
    for t in timestamps_us:
        try:
            (m,) = interpolate_poses(track, [t])
        except IngestError:
            m = None
        out.append(m)
    return out
