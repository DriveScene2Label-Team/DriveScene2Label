"""Pick 2 Hz keyframes on the reference sensor clock and pair every camera with its nearest image.

The reference clock is the LiDAR (or, without LiDAR, the pose camera). Keyframe candidates are the first reference
time and then the first time >= 1/hz after the previous candidate, so the schedule stays regular even when a
candidate is dropped. A candidate is dropped when any camera has no image within tol_us: VESPA needs the same
cameras in every keyframe (sensor_setup.SENSOR_CAMERA_SET_CHANGES).
"""
from dataclasses import dataclass

import numpy as np

from .model import IngestError


@dataclass
class Keyframe:
    lidar_index: int        # index into the time-sorted reference times
    timestamp_us: int
    images: dict            # channel -> (timestamp_us, Path)


def select_keyframes(lidar_ts, images, hz=2.0, tol_us=50_000):
    ref = sorted(int(t) for t in lidar_ts)
    period = int(round(1_000_000 / hz))
    stamps = {c: np.array([t for t, _ in files], dtype=np.int64) for c, files in images.items()}
    keyframes, last, dropped = [], None, 0
    for i, t in enumerate(ref):
        if last is not None and t - last < period:
            continue
        last = t
        chosen = {}
        for channel, ts in stamps.items():
            if not len(ts):
                break
            j = int(np.searchsorted(ts, t))
            best = min((k for k in (j - 1, j) if 0 <= k < len(ts)), key=lambda k: abs(int(ts[k]) - t))
            if abs(int(ts[best]) - t) > tol_us:
                break
            chosen[channel] = images[channel][best]
        if len(chosen) == len(stamps):
            keyframes.append(Keyframe(i, t, chosen))
        else:
            dropped += 1
    if not keyframes:
        raise IngestError("INGEST_NO_KEYFRAMES",
                          f"No keyframe has an image from every camera within {tol_us / 1000:.0f} ms "
                          f"({dropped} candidates dropped).")
    return keyframes
