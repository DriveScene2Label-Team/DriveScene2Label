"""Subprocess runners for the GPU models, tested with fake model scripts (ingest/gpu_runner.py)."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.gpu_runner import load_depth, rig_poses, run_droid, run_unidepth  # noqa: E402
from ingest.model import CameraCalib, IngestError, pose_matrix  # noqa: E402

FAKE_UNIDEPTH = """
import argparse, json, numpy as np
ap = argparse.ArgumentParser(); ap.add_argument('--list'); ap.add_argument('--out'); ap.add_argument('--model')
a = ap.parse_args()
for f in json.load(open(a.list)):
    K = np.array(f['K']); h, w = f['height'], f['width']
    np.savez(f"{a.out}/{f['id']}.npz", depth=np.full((h, w), K[0, 0] / 100, np.float16))
"""
FAKE_DROID = """
import argparse, json, numpy as np
ap = argparse.ArgumentParser()
for k in ('--images', '--depth-dir', '--out', '--weights'): ap.add_argument(k)
a = ap.parse_args()
frames = json.load(open(a.images))
rows = []
for i, f in enumerate(frames):
    m = np.eye(4); m[0, 3] = i
    rows.append({'id': f['id'], 'timestamp_us': f['timestamp_us'], 'T_world_cam': m.tolist()})
json.dump(rows, open(a.out, 'w'))
"""


def script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    return p


FRAMES = [{"id": f"f{i}", "image": f"img{i}.jpg", "K": [[200.0, 0, 5], [0, 200.0, 5], [0, 0, 1]],
           "width": 10, "height": 8, "timestamp_us": i * 100_000} for i in range(3)]


def test_run_unidepth_reads_npz(tmp_path):
    paths = run_unidepth(FRAMES, tmp_path / "depth", python=sys.executable,
                         script=script(tmp_path, "u.py", FAKE_UNIDEPTH))
    assert set(paths) == {"f0", "f1", "f2"}
    depth, conf = load_depth(paths["f1"])
    assert depth.shape == (8, 10) and depth.dtype == np.float32 and np.allclose(depth, 2.0) and conf is None


def test_run_droid_parses_poses(tmp_path):
    poses = run_droid(FRAMES, tmp_path / "depth", tmp_path / "poses.json", python=sys.executable,
                      script=script(tmp_path, "d.py", FAKE_DROID))
    assert [t for t, _ in poses] == [0, 100_000, 200_000]
    assert np.allclose(poses[2][1][:3, 3], [2, 0, 0])


def test_subprocess_failure_raises(tmp_path):
    bad = script(tmp_path, "bad.py", "import sys\nprint('cuda out of memory', file=sys.stderr)\nsys.exit(1)\n")
    with pytest.raises(IngestError) as e:
        run_unidepth(FRAMES, tmp_path / "depth", python=sys.executable, script=bad)
    assert e.value.code == "INGEST_GPU_FAILED" and "cuda out of memory" in str(e.value)


def test_missing_env_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("UNIDEPTH_PYTHON", raising=False)
    monkeypatch.delenv("DROID_PYTHON", raising=False)
    with pytest.raises(IngestError) as e:
        run_unidepth(FRAMES, tmp_path / "depth")
    assert e.value.code == "INGEST_GPU_ENV_MISSING"
    with pytest.raises(IngestError) as e:
        run_droid(FRAMES, tmp_path / "depth", tmp_path / "p.json")
    assert e.value.code == "INGEST_GPU_ENV_MISSING"


CAM = CameraCalib("CAM_FRONT", np.eye(3), None, 10, 8, [1.7, 0, 1.5], [1, 0, 0, 0])


def test_rig_poses_interpolate_and_drop():
    cam_poses = [(0, pose_matrix([0, 0, 0], [1, 0, 0, 0])), (1_000_000, pose_matrix([2, 0, 0], [1, 0, 0, 0]))]
    mid, outside = rig_poses(cam_poses, CAM, [500_000, 1_500_000])
    assert np.allclose(mid[:3, 3], [1 - 1.7, 0, -1.5]) and outside is None


def test_rig_pose_removes_camera_extrinsic():
    (m,) = rig_poses([(0, np.eye(4))], CAM, [0])
    assert np.allclose(m[:3, 3], [-1.7, 0, -1.5])


def test_depth_recomputed_when_frame_changes(tmp_path):
    fake = script(tmp_path, "u.py", FAKE_UNIDEPTH)
    run_unidepth(FRAMES, tmp_path / "depth", python=sys.executable, script=fake)
    changed = [dict(f, K=[[400.0, 0, 5], [0, 400.0, 5], [0, 0, 1]]) for f in FRAMES]
    paths = run_unidepth(changed, tmp_path / "depth", python=sys.executable, script=fake)
    depth, _ = load_depth(paths["f0"])
    assert np.allclose(depth, 4.0)   # not the cached 2.0 from the first K
