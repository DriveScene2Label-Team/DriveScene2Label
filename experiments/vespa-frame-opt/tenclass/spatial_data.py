"""Populate the inline world-box explorer using the measured one-frame matching CSV."""
import argparse
import csv
import json
import math
from pathlib import Path
import re


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def boxes(root, case):
    directory = root / "downstream" / case
    index = read(directory / "index.json")
    run = index["runs"][index["repeats"]["1"]]
    return read(directory / run["directory"] / "boxes.json")


def footprint(box):
    x, y = box["translation"][:2]
    width, length = box["size"][:2]
    w, qx, qy, qz = box["rotation"]
    yaw = math.atan2(2*(w*qz+qx*qy), 1-2*(qy*qy+qz*qz))
    return [round(v, 7) for v in (x,y,width,length,yaw)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("fragment", type=Path)
    parser.add_argument("cases", nargs=3)
    args = parser.parse_args()
    report = read(args.root / "analysis/summary.json")
    stats = report["cases"]
    ref = boxes(args.root, report["reference"])
    with (args.root / "analysis/matches-3d.csv").open(encoding="utf-8", newline="") as f:
        pairs = list(csv.DictReader(f))
    result = {"cases": [], "selected": min(args.cases, key=lambda k: stats[k]["detector_median_seconds"])}
    for key, label in zip(args.cases, ["② 배치 6 · FP32", "③ 배치 6 + 특징 공유 · FP32",
                                      "④ 혼합 FP16"]):
        right = boxes(args.root, key)
        q = stats[key]["quality_3d_by_repeat"]["1"]
        timing = stats[key]["detector_median_seconds"]
        rows = []
        for p in pairs:
            if p["case"] != key or p["repeat"] != "1":
                continue
            a, b = ref[int(p["reference_index"])], right[int(p["candidate_index"])]
            id_changed = a["track_id"] != b["track_id"]
            tracking = f"기준 #{a['track_id']} → 후보 #{b['track_id']}"
            name = f"{a['detection_name']} · {tracking}" if id_changed else f"{a['detection_name']} · #{a['track_id']}"
            delta, size, angle = (float(p[k]) for k in ("center_xyz_m","size_delta_m","yaw_deg"))
            detail = (f"{name} · 중심 거리 {delta:.3f} m · 최대 크기 차이 {size:.3f} m · "
                      f"방향 차이 {angle:.1f}° · 3D IoU {float(p['iou_3d']):.3f}")
            rows.append({"label":name,"detail":detail,"base":footprint(a),"test":footprint(b),
                         "sort":(1 if id_changed else 2, -delta, -angle, a["track_id"])})
        for side, indices, array, text in [("base", q["missing_indices"],ref,"기준에만 있음"),
                                            ("test",q["extra_indices"],right,"후보에만 있음")]:
            for i in indices:
                box = array[i]
                name = f"{box['detection_name']} #{box['track_id']} · {text}"
                rows.append({"base":None,"test":None,side:footprint(box),"label":name,"detail":name,
                             "sort":(0,0,0,i)})
        rows.sort(key=lambda row: row["sort"])
        id_changes = sum(row["sort"][0] == 1 for row in rows)
        for row in rows:
            del row["sort"]
        result["cases"].append({"key":key,"label":label, "items":rows,
                 "summary":f"검출 {timing:.2f}초 · 3D 매칭 {q['matched']}개 · 누락 {q['missing']} · 추가 {q['extra']} · 트랙 ID 변경 {id_changes}개"})
    raw = args.fragment.read_text(encoding="utf-8")
    embedded = json.dumps(result, ensure_ascii=False, separators=(",",":"),allow_nan=False).replace("<","\\u003c")
    pattern = r'(<script type="application/json" id="vespa-tenbox-data">).*?(</script>)'
    rendered, n = re.subn(pattern, lambda m:m[1]+embedded+m[2], raw, count=1, flags=re.S)
    if n != 1 or len(rendered.encode()) > 1000000:
        raise ValueError("Unexpected visualization template/size")
    args.fragment.write_text(rendered,encoding="utf-8")
    print(args.fragment)


if __name__ == "__main__":
    main()
