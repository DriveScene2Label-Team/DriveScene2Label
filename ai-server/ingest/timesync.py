"""Pick 2 Hz keyframes on the reference sensor clock and pair every camera with its nearest image.

The reference clock is the LiDAR (or, without LiDAR, the pose camera). Slots lie on a fixed grid (first
reference time + n / hz). A slot's keyframe is the first reference time in [slot, slot + half a period] at which
every camera has an image within tol_us; if there is none, the slot is dropped.
VESPA needs the same cameras in every keyframe (sensor_setup.SENSOR_CAMERA_SET_CHANGES).
"""
from dataclasses import dataclass

import numpy as np

from .model import IngestError


@dataclass
class Keyframe:
    lidar_index: int        # index into the time-sorted reference times
    timestamp_us: int
    images: dict            # channel -> (timestamp_us, Path)


def select_keyframes(lidar_ts, images, hz=2.0, tol_us=50_000, min_keyframes=1):
    ref = sorted(int(t) for t in lidar_ts)
    period = int(round(1_000_000 / hz))
    stamps = {c: np.array([t for t, _ in files], dtype=np.int64) for c, files in images.items()}
    def match(t):
        chosen = {}
        for channel, ts in stamps.items():
            if not len(ts):
                return None
            j = int(np.searchsorted(ts, t))
            best = min((k for k in (j - 1, j) if 0 <= k < len(ts)), key=lambda k: abs(int(ts[k]) - t))
            if abs(int(ts[best]) - t) > tol_us:
                return None
            chosen[channel] = images[channel][best]
        return chosen

    keyframes, dropped = [], 0
    if not ref:
        raise IngestError("INGEST_NO_KEYFRAMES", "No reference (LiDAR) timestamps.")
    j = 0
    for slot in range(ref[0], ref[-1] + 1, period):
        # Cameras drop frames (nuScenes mini has 200-250 ms gaps), so a slot takes the first reference time in
        # [slot, slot + period/2] at which every camera matches; slots stay on the fixed grid so they do not drift.
        while j < len(ref) and ref[j] < slot:
            j += 1
        k = j
        while k < len(ref) and ref[k] <= slot + period // 2:
            chosen = match(ref[k])
            if chosen is not None:
                keyframes.append(Keyframe(k, ref[k], chosen))
                j = k + 1
                break
            k += 1
        else:
            dropped += 1
    if not keyframes:
        raise IngestError("INGEST_NO_KEYFRAMES",
                          f"No keyframe has an image from every camera within {tol_us / 1000:.0f} ms "
                          f"({dropped} candidates dropped).")
    if len(keyframes) < min_keyframes:
        raise IngestError("INGEST_TOO_SHORT", f"{len(keyframes)} keyframes; VESPA needs at least {min_keyframes} "
                          "(it accumulates frames on both sides of each keyframe)")
    return keyframes
