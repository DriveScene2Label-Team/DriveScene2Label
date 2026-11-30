"""Measure a converted scene (ingest/) against the nuScenes scene it was exported from.

  python tools/eval_converted.py --data-root ../v1.0-mini --version v1.0-mini --scene scene-0061 \
      --converted OUT_DIR [--converted-version v1.0-trainval] [--result RUN.json] [--reference REF_RUN.json] [--out eval.json]

Prints and writes (eval.json):
- ego pose ATE of the converted keyframes vs nuScenes (after aligning the first keyframe; DROID-SLAM's world is its
  first camera frame, KISS-ICP's the first scan);
- pseudo/real point distance: for each converted keyframe cloud, the distance of every point to the nearest real
  LiDAR point (nearest sweep, world), median per range bin from the ego;
- with --result: recall/precision of a VESPA 8class result on the converted scene; with --reference also of the
  original-data run. Rule as vespa-unidepth-experiment/compare.py (GT within 50 m with >= 1 LiDAR point, same class,
  BEV centre within 2 m) except the one-to-one matching is greedy by distance (no scipy needed).
"""
import argparse
import json
from pathlib import Path

import numpy as np

try:
    from ingest.model import IngestError, pose_matrix
    from ingest.odometry import interpolate_poses
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ingest.model import IngestError, pose_matrix
    from ingest.odometry import interpolate_poses

CLASSES = {"vehicle.car": "car", "vehicle.truck": "truck", "vehicle.bus.bendy": "bus", "vehicle.bus.rigid": "bus",
           "vehicle.trailer": "trailer", "vehicle.construction": "construction_vehicle",
           "human.pedestrian.adult": "pedestrian", "human.pedestrian.child": "pedestrian",
           "human.pedestrian.construction_worker": "pedestrian", "human.pedestrian.police_officer": "pedestrian",
           "vehicle.motorcycle": "motorcycle", "vehicle.bicycle": "bicycle", "movable_object.barrier": "barrier",
           "movable_object.trafficcone": "traffic_cone"}
RANGE_BINS = [0, 10, 20, 30, 40, 60]


def align(converted_first, truth_first):
    """Transform from the converted world to the nuScenes world that maps the first keyframe pose onto the truth."""
    return truth_first @ np.linalg.inv(converted_first)


def match_samples(converted, truth, tol_us=50_000):
    """{converted token: timestamp} x {truth token: timestamp} -> nearest truth token within tol_us."""
    tt = sorted(truth.items(), key=lambda kv: kv[1])
    times = np.array([t for _, t in tt])
    out = {}
    for token, t in converted.items():
        j = int(np.argmin(np.abs(times - t)))
        if abs(int(times[j]) - t) <= tol_us:
            out[token] = tt[j][0]
    return out


def score(results, gt, ego, radius=50.0, match_m=2.0):
    """results: truth sample token -> boxes (WORLD); gt: token -> [(class, centre)]; ego: token -> ego centre."""
    tot, hit, pred = {}, {}, {}
    for token, boxes in results.items():
        e = ego[token]
        near = [b for b in boxes if np.hypot(b["translation"][0] - e[0], b["translation"][1] - e[1]) <= radius]
        for b in near:
            pred[b["detection_name"]] = pred.get(b["detection_name"], 0) + 1
        for c in {g[0] for g in gt.get(token, [])}:
            G = np.array([g[1][:2] for g in gt[token] if g[0] == c], dtype=float)
            tot[c] = tot.get(c, 0) + len(G)
            B = np.array([b["translation"][:2] for b in near if b["detection_name"] == c], dtype=float)
            if not len(B):
                continue
            D = np.linalg.norm(G[:, None] - B[None], axis=2)
            used_g, used_b, n = set(), set(), 0
            for i, j in sorted(np.ndindex(*D.shape), key=lambda ij: D[ij]):
                if D[i, j] > match_m:
                    break
                if i not in used_g and j not in used_b:
                    used_g.add(i), used_b.add(j)
                    n += 1
            hit[c] = hit.get(c, 0) + n
    return tot, hit, pred


class Tables:
    def __init__(self, root, version):
        J = lambda n: json.loads((Path(root) / version / f"{n}.json").read_text())
        self.root, self.J = Path(root), J
        self.sensor = {s["token"]: s["channel"] for s in J("sensor")}
        self.calib = {c["token"]: c for c in J("calibrated_sensor")}
        self.ego = {e["token"]: e for e in J("ego_pose")}
        self.sample_data = J("sample_data")

    def lidar(self, samples=None, key_only=True, frame="lidar"):
        """[(timestamp, sample token, world <- frame, file)] of LIDAR_TOP, time order; frame "lidar" or "ego"."""
        out = []
        for sd in self.sample_data:
            c = self.calib[sd["calibrated_sensor_token"]]
            if self.sensor[c["sensor_token"]] != "LIDAR_TOP" or (key_only and not sd["is_key_frame"]):
                continue
            if samples is not None and sd["sample_token"] not in samples:
                continue
            e = self.ego[sd["ego_pose_token"]]
            world_from_ego = pose_matrix(e["translation"], e["rotation"])
            out.append((sd["timestamp"], sd["sample_token"],
                        world_from_ego if frame == "ego" else world_from_ego @ pose_matrix(c["translation"], c["rotation"]),
                        self.root / sd["filename"]))
        return sorted(out, key=lambda r: r[0])


def points(path):
    return np.fromfile(path, dtype=np.float32).reshape(-1, 5)[:, :3].astype(float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--converted", required=True)
    ap.add_argument("--converted-version", default="v1.0-trainval")
    ap.add_argument("--result")
    ap.add_argument("--reference")
    ap.add_argument("--out")
    a = ap.parse_args()
    from sklearn.neighbors import NearestNeighbors

    truth = Tables(a.data_root, a.version)
    scene = next(s for s in truth.J("scene") if s["name"] == a.scene)
    samples = {s["token"] for s in truth.J("sample") if s["scene_token"] == scene["token"]}
    manifest_path = Path(a.converted) / "ingest.json"
    kind = json.loads(manifest_path.read_text()).get("input_kind") if manifest_path.exists() else None
    # Converted ego frame: the LiDAR for lidar_camera, the nuScenes ego for camera_only (tools/export_user_format.py).
    t_key = truth.lidar(samples, frame="ego" if kind == "camera_only" else "lidar")
    t_all = truth.lidar(samples, key_only=False)
    conv = Tables(a.converted, a.converted_version)
    c_key = conv.lidar()
    pairs = match_samples({tok: t for t, tok, _, _ in c_key}, {tok: t for t, tok, _, _ in t_key})
    t_by_token = {tok: (t, m) for t, tok, m, _ in t_key}
    # Ground-truth pose at each converted keyframe time, interpolated over every 20 Hz sweep (converted keyframes
    # sit on camera times, which differ from the nuScenes LiDAR keyframes).
    frame = "ego" if kind == "camera_only" else "lidar"
    track = [(t, m) for t, _, m, _ in truth.lidar(samples, key_only=False, frame=frame)]
    matched = []
    for t, tok, m, f in c_key:
        try:
            (g,) = interpolate_poses(track, [t])
        except IngestError:
            continue
        matched.append((m, g, f, t))
    if not matched:
        raise SystemExit("no converted keyframe lies within the nuScenes scene's time range")
    T = align(matched[0][0], matched[0][1])
    err = [np.linalg.norm((T @ c)[:3, 3] - g[:3, 3]) for c, g, _, _ in matched]
    report = {"scene": a.scene, "input_kind": kind, "keyframes_compared": len(matched),
              "keyframes_matched_for_detection": len(pairs),
              "ate_m": round(float(np.sqrt(np.mean(np.square(err)))), 3), "max_pose_error_m": round(float(max(err)), 3)}

    all_t = np.array([r[0] for r in t_all])
    dists, ranges = [], []
    for c, _, f, t in matched[::4]:
        _, _, m_real, f_real = t_all[int(np.argmin(np.abs(all_t - t)))]
        real = points(f_real)
        real = real[np.linalg.norm(real, axis=1) > 2.5] @ m_real[:3, :3].T + m_real[:3, 3]
        p = points(f)
        world = p @ (T @ c)[:3, :3].T + (T @ c)[:3, 3]
        d, _ = NearestNeighbors(n_neighbors=1).fit(real).kneighbors(world)
        dists.append(d[:, 0]), ranges.append(np.linalg.norm(p[:, :2], axis=1))
    d, r = np.concatenate(dists), np.concatenate(ranges)
    report["point_to_real_lidar_m"] = [
        {"range_m": f"{lo}-{hi}", "points": int(((r >= lo) & (r < hi)).sum()),
         "median": round(float(np.median(d[(r >= lo) & (r < hi)])), 3) if ((r >= lo) & (r < hi)).any() else None}
        for lo, hi in zip(RANGE_BINS[:-1], RANGE_BINS[1:])]

    if a.result or a.reference:
        cats = {c["token"]: c["name"] for c in truth.J("category")}
        inst = {i["token"]: cats[i["category_token"]] for i in truth.J("instance")}
        ego = {tok: m[:3, 3] for tok, (_, m) in t_by_token.items()}
        gt = {}
        for ann in truth.J("sample_annotation"):
            c = CLASSES.get(inst[ann["instance_token"]])
            if c and ann["num_lidar_pts"] >= 1 and ann["sample_token"] in ego:
                gt.setdefault(ann["sample_token"], []).append((c, ann["translation"]))
        runs = {}
        if a.result:
            res = json.loads(Path(a.result).read_text())["results"]
            moved = {}
            for tok, boxes in res.items():
                if tok in pairs:
                    moved[pairs[tok]] = [dict(b, translation=(T[:3, :3] @ np.asarray(b["translation"]) + T[:3, 3]).tolist())
                                         for b in boxes]
            runs["converted"] = moved
        if a.reference:
            ref = json.loads(Path(a.reference).read_text())["results"]
            runs["reference"] = {tok: ref[tok] for tok in set(pairs.values()) if tok in ref}
        report["detection"] = {}
        for name, res in runs.items():
            tot, hit, pred = score(res, gt, ego)
            report["detection"][name] = {c: {"gt": tot[c], "recall": round(hit.get(c, 0) / tot[c], 3),
                                             "precision": round(hit.get(c, 0) / pred[c], 3) if pred.get(c) else None}
                                         for c in sorted(tot)}
    text = json.dumps(report, indent=2)
    print(text)
    if a.out:
        Path(a.out).write_text(text)


if __name__ == "__main__":
    main()
