"""nuScenes mini scene -> user folder -> converted nuScenes scene (tools/export_user_format.py, ingest/convert_folder.py).

Needs the real mini (NUSCENES_MINI_ROOT, default <project>/v1.0-mini); skipped without it.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

AI = Path(__file__).resolve().parents[1]
for p in (AI, AI / "services", AI / "tools"):
    sys.path.insert(0, str(p))
from export_user_format import export_user_format  # noqa: E402
from ingest.convert_folder import convert_folder  # noqa: E402
from ingest.model import pose_matrix  # noqa: E402
from ingest.odometry import ate_m  # noqa: E402
from sensor_setup import analyze, from_tables  # noqa: E402

MINI = Path(os.environ.get("NUSCENES_MINI_ROOT", AI.parent / "v1.0-mini"))
SCENE, VERSION = "scene-0061", "v1.0-user"
pytestmark = pytest.mark.skipif(not (MINI / "v1.0-mini" / "scene.json").exists(), reason="nuScenes mini not found")


def tables(root, version):
    J = lambda n: json.loads((Path(root) / version / f"{n}.json").read_text())
    return {n: {r["token"]: r for r in J(n)} for n in ("sample_data", "ego_pose", "calibrated_sensor", "sensor")}, J


def lidar_keyframes(root, version, scene_samples=None):
    """[(timestamp, world <- LiDAR, filename)] of the LIDAR_TOP keyframes, time order."""
    t, J = tables(root, version)
    chan = {c["token"]: t["sensor"][c["sensor_token"]]["channel"] for c in t["calibrated_sensor"].values()}
    rows = [sd for sd in t["sample_data"].values() if chan[sd["calibrated_sensor_token"]] == "LIDAR_TOP"
            and sd["is_key_frame"] and (scene_samples is None or sd["sample_token"] in scene_samples)]
    out = []
    for sd in sorted(rows, key=lambda r: r["timestamp"]):
        e = t["ego_pose"][sd["ego_pose_token"]]
        c = t["calibrated_sensor"][sd["calibrated_sensor_token"]]
        out.append((sd["timestamp"], pose_matrix(e["translation"], e["rotation"]) @
                    pose_matrix(c["translation"], c["rotation"]), sd["filename"]))
    return out


def mini_scene_samples():
    J = lambda n: json.loads((MINI / "v1.0-mini" / f"{n}.json").read_text())
    scene = next(s for s in J("scene") if s["name"] == SCENE)
    return {s["token"] for s in J("sample") if s["scene_token"] == scene["token"]}


@pytest.fixture(scope="module")
def converted(tmp_path_factory):
    base = tmp_path_factory.mktemp("rt")
    user = export_user_format(MINI, "v1.0-mini", SCENE, base / "user", with_poses=True)
    manifest = convert_folder(user, base / "out", VERSION, SCENE)
    return base / "out", manifest


def test_roundtrip_scene0061_loads(converted):
    out, manifest = converted
    setup = analyze(from_tables(out, VERSION, SCENE))
    assert len(setup["cameras"]) == 6 and len(setup["camera_pairs_left_right"]) == 6
    assert 37 <= manifest["keyframes"] <= 41 and manifest["pose_source"] == "poses.json"
    nuscenes = pytest.importorskip("nuscenes.nuscenes")
    nusc = nuscenes.NuScenes(VERSION, dataroot=str(out), verbose=False)
    assert len(nusc.sample) == manifest["keyframes"]
    assert (out / "ingest_overlay" / "CAM_FRONT.png").exists()


def test_roundtrip_with_gt_poses_matches_world(converted):
    out, _ = converted
    orig = {ts: (m, f) for ts, m, f in lidar_keyframes(MINI, "v1.0-mini", mini_scene_samples())}
    conv = lidar_keyframes(out, VERSION)
    worst, compared = 0.0, 0
    for ts, m, f in conv:
        if ts not in orig:
            continue  # our 2 Hz schedule may pick a neighbouring sweep
        om, of = orig[ts]
        p = np.fromfile(out / f, dtype=np.float32).reshape(-1, 5)[:, :3].astype(float)
        q = np.fromfile(MINI / of, dtype=np.float32).reshape(-1, 5)[:, :3].astype(float)
        assert p.shape == q.shape
        worst = max(worst, float(np.abs((p @ m[:3, :3].T + m[:3, 3]) - (q @ om[:3, :3].T + om[:3, 3])).max()))
        compared += 1
    assert compared >= 5 and worst < 0.01


def test_roundtrip_odometry_ate_recorded(tmp_path):
    pytest.importorskip("kiss_icp")
    user = export_user_format(MINI, "v1.0-mini", SCENE, tmp_path / "user", cameras=["CAM_FRONT"])
    manifest = convert_folder(user, tmp_path / "out", VERSION, SCENE, overlay=False)
    assert manifest["pose_source"] == "kiss-icp"
    orig = {ts: m for ts, m, _ in lidar_keyframes(MINI, "v1.0-mini", mini_scene_samples())}
    pairs = [(m, orig[ts]) for ts, m, _ in lidar_keyframes(tmp_path / "out", VERSION) if ts in orig]
    ate = ate_m([a for a, _ in pairs], [b for _, b in pairs])
    print(f"KISS-ICP ATE on {SCENE}: {ate:.3f} m over {len(pairs)} keyframes")
    assert ate < 2.0


def test_front_only_subset(tmp_path):
    user = export_user_format(MINI, "v1.0-mini", SCENE, tmp_path / "user", cameras=["CAM_FRONT"], with_poses=True)
    convert_folder(user, tmp_path / "out", VERSION, SCENE, overlay=False)
    setup = analyze(from_tables(tmp_path / "out", VERSION, SCENE))
    assert setup["cameras"] == ["CAM_FRONT"] and setup["camera_pairs_left_right"] == []


def test_eval_tool_near_zero_error_with_gt_poses(converted):
    import subprocess
    out, _ = converted
    proc = subprocess.run([sys.executable, str(AI / "tools" / "eval_converted.py"), "--data-root", str(MINI),
                           "--version", "v1.0-mini", "--scene", SCENE, "--converted", str(out)],
                          capture_output=True, text=True, check=True)
    report = json.loads(proc.stdout)
    assert report["input_kind"] == "lidar_camera" and report["ate_m"] < 0.01, report
    assert all(b["median"] is None or b["median"] < 0.05 for b in report["point_to_real_lidar_m"]), report
