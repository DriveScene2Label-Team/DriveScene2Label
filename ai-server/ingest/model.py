"""Shared types for the ingest pipeline."""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class IngestError(ValueError):
    """A stable error code the caller can show or map to HTTP 422."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def rotation_matrix(q):
    """Quaternion [w, x, y, z] -> 3x3 rotation matrix (normalised first)."""
    w, x, y, z = (float(v) for v in q)
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n == 0:
        raise ValueError("zero quaternion")
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def quaternion(R):
    """3x3 rotation matrix -> quaternion [w, x, y, z] with w >= 0."""
    R = np.asarray(R, dtype=float)
    t = np.trace(R)
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        q = [0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    q = np.array(q)
    q /= np.linalg.norm(q)
    return (q if q[0] >= 0 else -q).tolist()


def pose_matrix(translation, rotation):
    """4x4 homogeneous transform from translation [x, y, z] and quaternion [w, x, y, z]."""
    m = np.eye(4)
    m[:3, :3] = rotation_matrix(rotation)
    m[:3, 3] = np.asarray(translation, dtype=float)
    return m


@dataclass
class CameraCalib:
    """Pinhole camera; translation/rotation map the camera frame (x right, y down, z forward) into the ego frame."""
    channel: str
    K: np.ndarray
    dist: np.ndarray | None
    width: int
    height: int
    translation: list
    rotation: list

    def ego_from_camera(self):
        return pose_matrix(self.translation, self.rotation)


@dataclass
class Rig:
    cameras: dict
    lidar_channel: str | None
    camera_height_m: float | None
    lidar_height_m: float | None = None   # LiDAR (rig origin) height above the road; estimated when missing


@dataclass
class FolderInput:
    root: Path
    rig: Rig
    images: dict          # channel -> [(timestamp_us, Path)] in time order
    lidar: list           # [(timestamp_us, Path)] in time order; [] without LiDAR
    poses: list | None    # [(timestamp_us, 4x4 world <- LiDAR)] in time order
