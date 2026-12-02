"""Camera images for VESPA: undistorted pinhole JPGs whose K matches the written pixels.

VESPA projects LiDAR with the calibration K and the real image size (no fixed resolution), so any change to the
pixels (undistortion, resizing) is mirrored in K here.
"""
from pathlib import Path

import cv2
import numpy as np

from .model import CameraCalib, IngestError


def read_image(path):
    # Python opens Unicode paths consistently on Windows, including OneDrive folders.
    try:
        data = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def write_image(path, image, options=()):
    ok, data = cv2.imencode(Path(path).suffix, image, list(options))
    if not ok:
        raise IngestError("INGEST_IMAGE_WRITE", f"cannot encode {path}")
    try:
        data.tofile(path)
    except OSError as error:
        raise IngestError("INGEST_IMAGE_WRITE", f"cannot write {path}") from error


def prepare_image(src, dst, cam, max_long_side=1920):
    """Write dst (JPG, quality 95) and return (K for dst, scale applied)."""
    img = read_image(src)
    if img is None:
        raise IngestError("INGEST_IMAGE_UNREADABLE", f"{src} is not a readable image")
    h, w = img.shape[:2]
    if (w, h) != (cam.width, cam.height):
        raise IngestError("INGEST_IMAGE_SIZE",
                          f"{src} is {w}x{h} but rig.json says {cam.channel} is {cam.width}x{cam.height}")
    K = np.array(cam.K, dtype=float)
    if cam.dist is not None and np.any(np.asarray(cam.dist) != 0):
        new_K, _ = cv2.getOptimalNewCameraMatrix(K, np.asarray(cam.dist, dtype=float), (w, h), 0, (w, h))
        img = cv2.undistort(img, K, np.asarray(cam.dist, dtype=float), None, new_K)
        K = new_K
    scale = 1.0
    if max(w, h) > max_long_side:
        scale = max_long_side / max(w, h)
        size = (int(round(w * scale)), int(round(h * scale)))
        sx, sy = size[0] / w, size[1] / h
        img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
        K = K.copy()
        # Pixel centres: u' + 0.5 = (u + 0.5) * s  ->  cx' = (cx + 0.5) * s - 0.5
        K[0, 0] *= sx
        K[1, 1] *= sy
        K[0, 2] = (K[0, 2] + 0.5) * sx - 0.5
        K[1, 2] = (K[1, 2] + 0.5) * sy - 0.5
        scale = sx
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    write_image(dst, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return K, scale


def write_camera_image(src, dst, cam, cameras, scales):
    """Write one image and register the output calibration and scale once per camera."""
    K, scale = prepare_image(src, dst, cam)
    if cam.channel not in cameras:
        width = int(round(cam.width * scale))
        height = int(round(cam.height * scale))
        cameras[cam.channel] = CameraCalib(cam.channel, K, None, width, height, cam.translation, cam.rotation)
        scales[cam.channel] = scale
