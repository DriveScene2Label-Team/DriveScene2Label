"""LiDAR files -> nuScenes .bin rows: float32 N x 5 (x, y, z, intensity, ring).

Axes are expected as x forward, y left, z up, in metres; the rig's LiDAR frame is the ego frame, so no transform here.
Missing intensity or ring columns are 0 (VESPA only uses x, y, z).
"""
from pathlib import Path

import numpy as np

from .model import IngestError

_PCD_TYPES = {("F", 4): "<f4", ("F", 8): "<f8", ("I", 1): "<i1", ("I", 2): "<i2", ("I", 4): "<i4", ("I", 8): "<i8",
              ("U", 1): "<u1", ("U", 2): "<u2", ("U", 4): "<u4", ("U", 8): "<u8"}


def _fail(path, message):
    return IngestError("INGEST_LIDAR_FORMAT", f"{path}: {message}")


def _rows(xyz, intensity=None, ring=None):
    out = np.zeros((len(xyz), 5), dtype=np.float32)
    out[:, :3] = xyz
    if intensity is not None:
        out[:, 3] = intensity
    if ring is not None:
        out[:, 4] = ring
    return out


def _read_bin(path):
    raw = np.fromfile(path, dtype="<f4")
    size = raw.size * 4
    fits5, fits4 = size % 20 == 0, size % 16 == 0
    if fits5:
        five = raw.reshape(-1, 5)
        ring = five[:, 4]
        if not fits4 or (np.all(ring == np.round(ring)) and np.all((ring >= 0) & (ring <= 255))):
            return five.astype(np.float32, copy=True)
    if fits4:
        four = raw.reshape(-1, 4)
        return _rows(four[:, :3], four[:, 3])
    raise _fail(path, f"{size} bytes is neither N x 4 (KITTI) nor N x 5 (nuScenes) float32")


def _read_pcd(path):
    with open(path, "rb") as f:
        header = {}
        while True:
            line = f.readline()
            if not line:
                raise _fail(path, "PCD header has no DATA line")
            parts = line.decode("ascii", "replace").strip().split()
            if not parts or parts[0].startswith("#"):
                continue
            header[parts[0].upper()] = parts[1:]
            if parts[0].upper() == "DATA":
                break
        body = f.read()
    try:
        fields = header["FIELDS"]
        sizes = [int(s) for s in header["SIZE"]]
        types = header["TYPE"]
        counts = [int(c) for c in header.get("COUNT", ["1"] * len(fields))]
        points = int(header["POINTS"][0])
        mode = header["DATA"][0].lower()
        dtype = np.dtype([(f"{name}_{i}", _PCD_TYPES[(t, s)], (c,)) if c > 1 else (f"{name}_{i}", _PCD_TYPES[(t, s)])
                          for i, (name, s, t, c) in enumerate(zip(fields, sizes, types, counts))])
    except (KeyError, IndexError, ValueError) as error:
        raise _fail(path, f"unsupported PCD header ({error!r})") from error
    if mode == "binary":
        data = np.frombuffer(body, dtype=dtype, count=points)
    elif mode == "ascii":
        table = np.loadtxt(body.decode().splitlines(), dtype=np.float64, ndmin=2)
        data = np.zeros(points, dtype=dtype)
        col = 0
        for name, c in zip(dtype.names, counts):
            data[name] = table[:, col:col + c].reshape(data[name].shape)
            col += c
    else:
        raise _fail(path, f"PCD DATA {mode} is not supported (use ascii or binary)")
    named = {n.rsplit("_", 1)[0].lower(): n for n in dtype.names}
    if not {"x", "y", "z"} <= set(named):
        raise _fail(path, f"PCD needs x, y, z fields, has {fields}")
    xyz = np.stack([data[named[a]].astype(np.float64) for a in "xyz"], axis=1)
    intensity = next((data[named[k]] for k in ("intensity", "i", "reflectance") if k in named), None)
    ring = next((data[named[k]] for k in ("ring", "channel", "laser_id") if k in named), None)
    keep = np.all(np.isfinite(xyz), axis=1)
    return _rows(xyz[keep], None if intensity is None else intensity[keep], None if ring is None else ring[keep])


def _read_npy(path):
    arr = np.load(path)
    if arr.ndim != 2 or arr.shape[1] < 3:
        raise _fail(path, f"npy must be N x 3+ (x, y, z[, intensity[, ring]]), got {arr.shape}")
    return _rows(arr[:, :3], arr[:, 3] if arr.shape[1] > 3 else None, arr[:, 4] if arr.shape[1] > 4 else None)


def read_points(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".bin":
        return _read_bin(path)
    if suffix == ".pcd":
        return _read_pcd(path)
    if suffix == ".npy":
        return _read_npy(path)
    raise _fail(path, "LiDAR files must be .bin, .pcd or .npy")


def write_bin(points, path):
    points = np.asarray(points, dtype=np.float32)
    if points.ndim != 2 or points.shape[1] != 5:
        raise ValueError(f"expected N x 5 points, got {points.shape}")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    points.astype("<f4").tofile(path)
