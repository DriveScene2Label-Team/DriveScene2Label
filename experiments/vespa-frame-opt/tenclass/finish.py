"""Write the one-frame comparison report and bundle the measured artifacts."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def hash_file(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def changed_tracks(root, case):
    with (root/"analysis/matches-3d.csv").open(encoding="utf-8",newline="") as stream:
        return [(r["class"],r["reference_track"],r["candidate_track"]) for r in csv.DictReader(stream)
                if r["case"]==case and r["repeat"]=="1" and r["reference_track"]!=r["candidate_track"]]


def front_ranks(root, case):
    rows = [json.loads(s) for s in (root/case/"events.jsonl").read_text().splitlines()]
    views = next(row["cameras"] for row in rows if row["repeat"]==1)
    return next(view["boxes"] for view in views if view["channel"]=="CAM_FRONT")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("cases", nargs=4, metavar="CASE")
    args = parser.parse_args()
    root = args.root.resolve()
    source_dir = Path(__file__).resolve().parent
    cases = read(root / "analysis/summary.json")["cases"]
    chosen = {k: cases[k] for k in args.cases}
    labels = dict(zip(args.cases, ["① PyTorch 백본 재사용 FP32", "② TensorRT 카메라 배치 6 FP32",
                                   "③ TensorRT 배치 6 + 이미지 특징 공유 FP32", "④ 혼합 FP16"]))
    medians = {k: v["detector_median_seconds"] for k, v in chosen.items()}
    baseline = medians[args.cases[0]]
    winner = min(args.cases[1:3], key=medians.get)
    env = read(root / "backbone/manifest.json")
    live = read(root / "analysis/live-summary.json")
    lines = ["# VESPA 한 프레임 TensorRT 비교", "",
             "2026년 11월 30일 · nuScenes mini scene-0061 · 첫 키프레임 · 카메라 6장 · LiDAR 한 스윕", "",
             f"기준은 {env['device']}에서 실행한 기존 PyTorch 백본 재사용 경로다. "
             f"가중치는 {env['model']}의 `{env['model_commit']}`이며, "
             f"모든 후보에서 10개 프롬프트를 독립 실행하고 점수 임계값을 {env['threshold']}으로 고정했다.", "",
             f"이 프레임에서 가장 빠른 설정은 **{labels[min(medians,key=medians.get)]}**였다. "
             f"기존 설정에서 최종 3D 저장까지 {live[args.cases[0]]['integrated_seconds']:.2f}초가 걸렸고, "
             f"이 설정에서는 {live[min(medians,key=medians.get)]['integrated_seconds']:.2f}초가 걸렸다.", "",
             "## 속도와 최종 출력", "",
             "| 설정 | 검출 3회(초) | 중앙값(초) | 기준 대비 배속 | 후속 처리(초)¹ | 3D 박스 수 |",
             "|---|---:|---:|---:|---:|---:|"]
    for k, v in chosen.items():
        times = ", ".join(f"{x:.3f}" for x in v["detector_seconds"])
        stages = ", ".join(f"{x:.3f}" for x in v["downstream_seconds"])
        counts = ", ".join(str(x) for x in sorted(set(v["box_counts_3d"])))
        lines.append(f"| {labels[k]} | {times} | {medians[k]:.3f} | {baseline/medians[k]:.2f}× | {stages} | {counts} |")
    lines.extend(["", "검출 시간은 디코딩된 여섯 BGR 이미지에서 시작해 열 프롬프트의 픽셀 박스 반환까지 측정했다. "
                  "각 설정을 한 프레임 예열한 뒤 세 번 측정했다. 엔진 빌드와 모델 로딩은 검출 시간에서 제외했다.", "",
                  "¹ 후속 처리는 각 후보가 생성한 2D 결과로 시작한 독립 프로세스의 실제 rigid 러너 시간이다. "
                  "SAM·DINOv2 로딩과 추론, LiDAR 처리, 병합 및 3D 출력이 포함된다. 한 설정 안에서 "
                  "검출 세 번의 입력 박스가 같으면 한 번만 후속 처리했다. 두 구간의 합은 분리 측정한 값의 합산 추정치다.", "",
                  f"혼합 FP16은 두 FP32 TensorRT 후보 중 검출 중앙값이 더 짧은 **{labels[winner]}**에 적용했다.",
                  "", "![설정별 시간](analysis/graphs/latency.png)", "",
                  "## 검출부터 최종 3D까지 실제 러너에서 측정한 시간", "",
                  "같은 프레임을 설정마다 새 프로세스에서 한 번 실행했다. 검출기를 미리 준비하고 한 프레임 예열한 "
                  "뒤 실제 검출·SAM·LiDAR·rigid 출력을 연속 실행했다. 각 통합 실행의 2D·3D 결과를 해당 후보의 "
                  "독립 실행 결과와 대조했다. 개별 통합 측정값에는 SAM·DINOv2의 초기화가 포함된다.", "",
                  "| 설정 | 통합 실행 1회(초) | 최종 3D(개) | TensorRT 엔진 파일 합계(GiB) |",
                  "|---|---:|---:|---:|"])
    for k in chosen:
        item = live[k]
        storage = f"{item['engine_bytes']/2**30:.3f}" if item["engine_bytes"] else "해당 없음"
        lines.append(f"| {labels[k]} | {item['integrated_seconds']:.3f} | {item['box_count']} | {storage} |")
    lines.extend(["", "![실제 러너와 엔진 크기](analysis/graphs/live-runner.png)", "",
                  "## 기존 출력과의 차이", "",
                  "| 설정 | 2D 매칭 / 누락 / 추가 | 최소 2D IoU | 최대 점수 차이 | 3D 매칭 / 누락 / 추가 | 최대 중심 거리(m) | 최대 크기 차이(m) | 최대 방향 차이(°) |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for k, v in chosen.items():
        q = v["quality_2d_by_repeat"]["1"]
        b = v["quality_3d_by_repeat"]["1"]
        lines.append(f"| {labels[k]} | {q['matched']}/{q['missing']}/{q['extra']} | {q['min_iou']:.5f} "
                     f"| {q['max_score_delta']:.5f} | {b['matched']}/{b['missing']}/{b['extra']} "
                     f"| {b['max_center_xyz_m']:.4f} | {b['max_size_delta_m']:.4f} | {b['max_yaw_deg']:.2f} |")
    before, after = (front_ranks(root,k) for k in (args.cases[0],args.cases[-1]))
    rank_changes = [f"{i}위 {a['label'].rstrip('.')} {a['score']:.5f} → {b['label'].rstrip('.')} {b['score']:.5f}"
                    for i,(a,b) in enumerate(zip(before,after),1) if a["label"]!=b["label"]]
    track_changes = changed_tracks(root,args.cases[-1])
    if rank_changes:
        lines.extend(["","전방 카메라에서 검출 순위가 바뀌었다. " + " / ".join(rank_changes)])
    if track_changes:
        lines.extend(["","위치·클래스로 최종 3D 박스를 대응시켰을 때 ④에서 바뀐 트랙 ID 조합은 "
                          + ", ".join(f"{cls} {a}→{b}" for cls,a,b in track_changes) + " 순으로 확인됐다."])
    lines.extend(["", "표는 첫 검출 반복을 사용한다. 전체 반복의 매칭은 분석 JSON과 CSV에 기록했다. "
                  "동일한 개수라도 클래스별 대응과 중심·크기·각도 차이를 별도로 비교했다. "
                  "한 프레임의 기존 출력 재현성을 평가한 결과로, 전체 데이터셋의 정답 기준 성능은 측정 범위 밖이다.",
                  "", "![월드 좌표 3D 비교](analysis/graphs/world-overlays.png)", "",
                  "## 실행 구조와 재현 자료", "",
                  "- ②는 카메라 6장을 한 배치로 처리하고, 길이가 4·5·7토큰인 프롬프트에 맞춰 정적 엔진을 선택한다. "
                  "각 클래스의 텍스트 조건은 독립적으로 적용한다.",
                  "- ③은 카메라 배치의 이미지 특징을 GPU에 보관해 클래스 간에 공유한다. "
                  "④는 선택된 FP32 구조의 가중치가 있는 합성곱·선형 연산을 명시적인 FP16으로 변환한다. "
                  "FP16 변환 내역과 엔진 내부 텐서 타입은 [정밀도 기록](precision/)에 있다.",
                  "- [환경과 입력](backbone/manifest.json) · [분석 JSON](analysis/summary.json) · "
                  "[반복별 측정 CSV](analysis/runs.csv) · [실제 후속 처리와 최종 3D 파일](downstream/).",
                  "- 원시 로그는 각 execution 디렉터리의 stdout.log, stderr.log 및 gpu.csv에 있다. "
                  "재현용 소스와 원시 결과는 비교 자료 ZIP에 함께 들어 있다.", ""])
    (root / "comparison.md").write_text("\n".join(lines), encoding="utf-8")
    bundle = root / "vespa-one-frame-comparison.zip"
    checks = root / "checksums.json"
    artifacts = [p for p in sorted(root.rglob("*")) if p.is_file() and p not in (bundle, checks)]
    checks.write_text(json.dumps({p.relative_to(root).as_posix():hash_file(p) for p in artifacts},
                                 indent=2) + "\n", encoding="utf-8")
    with ZipFile(bundle, "w", compression=ZIP_DEFLATED, compresslevel=3, allowZip64=True) as archive:
        for p in artifacts + [checks]:
            archive.write(p, p.relative_to(root).as_posix())
        for p in sorted(source_dir.glob("*.py")) + [source_dir.parent / n for n in
                    ("verify_serving.py", "capture_run.py", "replay_3d.py", "verify_http.py", "vision_summary.py")]:
            archive.write(p, "source/" + p.relative_to(source_dir.parent).as_posix())
    with ZipFile(bundle) as archive:
        damaged = archive.testzip()
        if damaged:
            raise OSError(f"Invalid member: {damaged}")
    print(bundle, bundle.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
