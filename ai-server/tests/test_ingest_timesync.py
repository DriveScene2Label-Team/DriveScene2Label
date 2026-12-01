"""2 Hz keyframe selection and camera pairing (ingest/timesync.py)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.model import IngestError  # noqa: E402
from ingest.timesync import select_keyframes  # noqa: E402

LIDAR_20HZ = list(range(0, 2_000_000, 50_000))


def cams(stamps, channel="CAM_FRONT"):
    return {channel: [(t, Path(f"{channel}/{t}.jpg")) for t in stamps]}


def test_keyframes_every_500ms():
    images = cams(range(0, 2_000_000, 83_333))
    kfs = select_keyframes(LIDAR_20HZ, images)
    assert [k.timestamp_us for k in kfs] == [0, 500_000, 1_000_000, 1_500_000]
    assert [k.lidar_index for k in kfs] == [0, 10, 20, 30]


def test_nearest_camera_within_tolerance():
    near = select_keyframes([0], cams([30_000, 70_000]))
    assert near[0].images["CAM_FRONT"][0] == 30_000
    with pytest.raises(IngestError) as e:
        select_keyframes([0], cams([60_000]))
    assert e.value.code == "INGEST_NO_KEYFRAMES"


def test_drop_keyframe_missing_one_camera():
    images = {**cams(range(0, 2_000_000, 83_333), "CAM_FRONT"),
              **cams([t for t in range(0, 2_000_000, 83_333) if abs(t - 1_000_000) > 100_000], "CAM_BACK")}
    kfs = select_keyframes(LIDAR_20HZ, images)
    # 1.0 s has no CAM_BACK image; scans up to half a period later are tried (1.15 s matches); 1.5 s stays on the grid.
    assert [k.timestamp_us for k in kfs] == [0, 500_000, 1_150_000, 1_500_000]
    assert all(set(k.images) == {"CAM_FRONT", "CAM_BACK"} for k in kfs)


def test_gap_longer_than_half_period_drops_the_slot():
    images = {**cams(range(0, 2_000_000, 83_333), "CAM_FRONT"),
              **cams([t for t in range(0, 2_000_000, 83_333) if not 900_000 < t < 1_400_000], "CAM_BACK")}
    kfs = select_keyframes(LIDAR_20HZ, images)
    assert [k.timestamp_us for k in kfs] == [0, 500_000, 1_500_000]


def test_no_keyframes_left_raises():
    with pytest.raises(IngestError) as e:
        select_keyframes(LIDAR_20HZ, cams([5_000_000]))
    assert e.value.code == "INGEST_NO_KEYFRAMES"


def test_reference_times_need_not_be_sorted_input():
    kfs = select_keyframes([500_000, 0], cams([0, 500_000]))
    assert [k.timestamp_us for k in kfs] == [0, 500_000]


def test_too_short_scene_rejected():
    """VESPA accumulates acc_M frames on each side; fewer keyframes than 2 * acc_M + 1 = 5 index out of range."""
    with pytest.raises(IngestError) as e:
        select_keyframes(list(range(0, 1_600_000, 50_000)), cams(range(0, 1_600_000, 83_333)), min_keyframes=5)
    assert e.value.code == "INGEST_TOO_SHORT"
