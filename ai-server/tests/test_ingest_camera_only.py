"""Camera-only folder -> pseudo-LiDAR nuScenes scene (ingest/convert_camera_only.py).

The GPU models are replaced: depth = the nearest real LiDAR sweep projected into the image (holes filled with the
nearest depth), poses = nuScenes ground-truth camera poses. With those, the converted pseudo LiDAR must land on the
real LiDAR in world coordinates, which checks every transform of the pipeline without a GPU.
"""
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

AI = Path(__file__).resolve().parents[1]
for p in (AI, AI / "services", AI / "tools"):
    sys.path.insert(0, str(p))
from export_user_format import export_user_format  # noqa: E402
from ingest.convert_camera_only import convert_camera_only  # noqa: E402
from ingest.model import IngestError, pose_matrix  # noqa: E402
from sensor_setup import analyze, from_tables  # noqa: E402

MINI = Path(os.environ.get("NUSCENES_MINI_ROOT", AI.parent / "v1.0-mini"))
SCENE, VERSION = "scene-0061", "v1.0-user"
HAVE_MINI = (MINI / "v1.0-mini" / "scene.json").exists()


class Mini:
    """Ground truth of the mini scene: camera poses and LiDAR sweeps by (channel, timestamp)."""

    def __init__(self):
        J = lambda n: json.loads((MINI / "v1.0-mini" / f"{n}.json").read_text())
        scene = next(s for s in J("scene") if s["name"] == SCENE)
        samples = {s["token"] for s in J("sample") if s["scene_token"] == scene["token"]}
        sensors = {s["token"]: s["channel"] for s in J("sensor")}
        calib = {c["token"]: c for c in J("calibrated_sensor")}
        ego = {e["token"]: e for e in J("ego_pose")}
        self.cam, lidar = {}, []
        for sd in J("sample_data"):
            if sd["sample_token"] not in samples:
                continue
            c = calib[sd["calibrated_sensor_token"]]
            ch = sensors[c["sensor_token"]]
            e = ego[sd["ego_pose_token"]]
            world_from_sensor = pose_matrix(e["translation"], e["rotation"]) @ pose_matrix(c["translation"], c["rotation"])
            if ch == "LIDAR_TOP":
                lidar.append((sd["timestamp"], world_from_sensor, MINI / sd["filename"], sd["is_key_frame"]))
            elif ch.startswith("CAM"):
                self.cam[(ch, sd["timestamp"])] = world_from_sensor
        self.lidar = sorted(lidar, key=lambda r: r[0])
        self.lidar_ts = np.array([r[0] for r in self.lidar])

    def nearest_lidar(self, t):
        return self.lidar[int(np.argmin(np.abs(self.lidar_ts - t)))]

    def world_points(self, t):
        _, m, f, _ = self.nearest_lidar(t)
        p = np.fromfile(f, dtype=np.float32).reshape(-1, 5)[:, :3].astype(float)
        p = p[np.linalg.norm(p, axis=1) > 2.5]
        return p @ m[:3, :3].T + m[:3, 3]


def frame_key(f):
    channel, ts = f["id"].rsplit("__", 1)
    return channel, int(ts)


def fake_unidepth(mini, calls):
    def run(frames, out_dir, **_):
        calls.append(len(frames))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = {}
        for f in frames:
            channel, ts = frame_key(f)
            cam_from_world = np.linalg.inv(mini.cam[(channel, ts)])
            p = mini.world_points(ts) @ cam_from_world[:3, :3].T + cam_from_world[:3, 3]
            p = p[p[:, 2] > 1.0]
            uv = (p @ np.asarray(f["K"]).T)[:, :2] / p[:, 2:3]
            u, v = np.round(uv[:, 0]).astype(int), np.round(uv[:, 1]).astype(int)
            ok = (u >= 0) & (u < f["width"]) & (v >= 0) & (v < f["height"])
            inv = np.zeros((f["height"], f["width"]), np.float32)
            order = np.argsort(-p[ok, 2])  # nearest written last
            inv[v[ok][order], u[ok][order]] = 1.0 / p[ok, 2][order]
            inv = cv2.dilate(inv, np.ones((9, 9), np.uint8))  # max inverse depth = nearest surface
            depth = np.where(inv > 0, 1.0 / np.maximum(inv, 1e-6), 0).astype(np.float16)
            paths[f["id"]] = out_dir / f"{f['id']}.npz"
            np.savez(paths[f["id"]], depth=depth)
        return paths
    return run


def fake_droid(mini):
    def run(frames, depth_dir, out_json, **_):
        return [(int(f["timestamp_us"]), mini.cam[frame_key(f)]) for f in frames]
    return run


@pytest.fixture(scope="module")
def converted(tmp_path_factory):
    if not HAVE_MINI:
        pytest.skip("nuScenes mini not found")
    mini = Mini()
    base = tmp_path_factory.mktemp("cam")
    user = export_user_format(MINI, "v1.0-mini", SCENE, base / "user", no_lidar=True)
    calls = []
    manifest = convert_camera_only(user, base / "out", VERSION, SCENE, unidepth=fake_unidepth(mini, calls),
                                   droid=fake_droid(mini), work_dir=base / "work")
    return base / "out", manifest, mini, calls


def test_low_frame_rate_rejected_before_gpu(tmp_path):
    (tmp_path / "images" / "CAM_FRONT").mkdir(parents=True)
    for i in range(10):
        cv2.imwrite(str(tmp_path / "images" / "CAM_FRONT" / f"{i * 500_000}.jpg"), np.zeros((9, 16, 3), np.uint8))
    (tmp_path / "rig.json").write_text(json.dumps({"cameras": {"CAM_FRONT": {
        "K": [[10, 0, 8], [0, 10, 4.5], [0, 0, 1]], "dist": None, "width": 16, "height": 9,
        "translation": [0, 0, 1.5], "rotation": [0.5, -0.5, 0.5, -0.5]}}, "lidar": None, "camera_height_m": 1.5}))
    calls = []
    with pytest.raises(IngestError) as e:
        convert_camera_only(tmp_path, tmp_path / "out", unidepth=fake_unidepth(None, calls), droid=None)
    assert e.value.code == "INGEST_FRAME_RATE_LOW" and calls == []


def test_roundtrip_camera_only_loads(converted):
    out, manifest, _, calls = converted
    setup = analyze(from_tables(out, VERSION, SCENE))
    assert len(setup["cameras"]) == 6 and setup["lidar"] == "LIDAR_TOP"
    assert 37 <= manifest["keyframes"] <= 41 and calls and calls[0] > 200   # all 12 Hz pose-camera frames
    nuscenes = pytest.importorskip("nuscenes.nuscenes")
    nusc = nuscenes.NuScenes(VERSION, dataroot=str(out), verbose=False)
    assert len(nusc.sample) == manifest["keyframes"]
    ingest = json.loads((out / "ingest.json").read_text())
    assert ingest["input_kind"] == "camera_only" and ingest["pose_camera"] == "CAM_FRONT"


def test_pseudo_points_match_real_lidar_world(converted):
    from sklearn.neighbors import NearestNeighbors
    out, _, mini, _ = converted
    J = lambda n: json.loads((out / VERSION / f"{n}.json").read_text())
    ego = {e["token"]: e for e in J("ego_pose")}
    key_lidar = [sd for sd in J("sample_data") if sd["fileformat"] == "pcd"]
    medians = []
    for sd in key_lidar[::8]:
        e = ego[sd["ego_pose_token"]]
        m = pose_matrix(e["translation"], e["rotation"])
        p = np.fromfile(out / sd["filename"], dtype=np.float32).reshape(-1, 5)[:, :3].astype(float)
        world = p @ m[:3, :3].T + m[:3, 3]
        d, _ = NearestNeighbors(n_neighbors=1).fit(mini.world_points(sd["timestamp"])).kneighbors(world)
        medians.append(float(np.median(d)))
    assert len(medians) >= 4 and max(medians) < 0.3, medians


def test_scale_check_recorded(converted):
    _, manifest, _, _ = converted
    check = manifest["scale_check"]
    assert check is not None and 0.8 <= check["ratio"] <= 1.25, check


def test_eval_tool_reports_near_zero_error_with_ground_truth_inputs(converted):
    """eval_converted must compare like frames: camera-only rig = nuScenes ego, so GT poses give ATE ~0."""
    import subprocess
    out, _, _, _ = converted
    proc = subprocess.run([sys.executable, str(AI / "tools" / "eval_converted.py"), "--data-root", str(MINI),
                           "--version", "v1.0-mini", "--scene", SCENE, "--converted", str(out)],
                          capture_output=True, text=True, check=True)
    report = json.loads(proc.stdout)
    assert report["ate_m"] < 0.05, report
    near = next(b for b in report["point_to_real_lidar_m"] if b["range_m"] == "10-20")
    assert near["median"] < 0.3, report
