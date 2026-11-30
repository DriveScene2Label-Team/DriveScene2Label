"""Compare both scene schedules and evaluate the resulting boxes against nuScenes GT."""
import argparse
import csv
import json
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from nuscenes import NuScenes
from nuscenes.eval.common.data_classes import EvalBoxes
from nuscenes.eval.common.loaders import add_center_dist, filter_eval_boxes, load_gt
from nuscenes.eval.detection.config import config_factory
from nuscenes.eval.detection.data_classes import DetectionBox
from nuscenes.eval.detection.evaluate import DetectionEval
from nuscenes.utils.splits import create_splits_scenes

from gt_frame import compare
from trt_ten import OLD, OUT, read, save


def evaluate_scene(nusc, payload, gt, cfg):
    predictions = EvalBoxes.deserialize(payload["results"], DetectionBox)
    predictions = filter_eval_boxes(nusc, add_center_dist(nusc, predictions), cfg.class_range, verbose=False)
    evaluator = DetectionEval.__new__(DetectionEval)
    evaluator.gt_boxes, evaluator.pred_boxes, evaluator.cfg, evaluator.verbose = gt, predictions, cfg, False
    official, _ = evaluator.evaluate()
    counts = dict(TP=0, FP=0, FN=0)
    for token in gt.sample_tokens:
        summary, _, _ = compare(gt[token], predictions[token], 2.0, cfg.class_names)
        for k in counts:
            counts[k] += summary[k]
    return dict(**counts, mAP=official.mean_ap, NDS=official.nd_score)


def load_case(run_dir, capture, gt, cfg, nusc):
    timing = read(run_dir / "summary.json")
    payload = read(run_dir / "labels.json")
    if set(payload["results"]) != set(gt.sample_tokens):
        raise ValueError("Scene coverage differs from GT")
    if read(capture / "invocation.json").get("returncode") != 0:
        raise ValueError("Incomplete Docker benchmark")
    with (capture / "gpu.csv").open(encoding="utf-8") as f:
        peak = max(float(r["used_mib"]) for r in csv.DictReader(f) if r["used_mib"])
    spans = Counter()
    for line in (run_dir / "stage-events.jsonl").read_text().splitlines():
        event = json.loads(line)
        if event["event"] == "completed":
            spans[event["stage"]] += event["wall_seconds"]
    return dict(**timing, sampled_device_peak_mib=peak, ground_seconds=spans["ground_removal"],
                vision_seconds=spans["image_detection_segmentation"], projection_seconds=spans["lidar_reprojection"],
                sam_seconds=spans["sam_inference_postprocess"], appearance_seconds=spans["dinov2_features"],
                rigid_save_seconds=spans["rigid_cache_save"], **evaluate_scene(nusc, payload, gt, cfg))


def changed_frames(a, b):
    if set(a) != set(b):
        raise ValueError("Sample tokens differ")
    return [k for k in a if a[k] != b[k]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("baseline_capture")
    parser.add_argument("candidate")
    parser.add_argument("candidate_capture")
    args = parser.parse_args()
    root = OUT / "scene-schedule"
    a, b = root / args.baseline, root / args.candidate
    m = read(OLD / "vision-final/manifest.json")
    nusc = NuScenes(version="v1.0-mini", dataroot=m["dataset"], verbose=False)
    scene, = [s for s in nusc.scene if s["name"] == m["scene"]]
    tokens = [s["token"] for s in nusc.sample if s["scene_token"] == scene["token"]]
    split, = [k for k in ("mini_train", "mini_val") if m["scene"] in create_splits_scenes()[k]]
    all_gt = load_gt(nusc, split, DetectionBox, verbose=False)
    gt = EvalBoxes()
    for token in tokens:
        gt.add_boxes(token, all_gt[token])
    cfg = config_factory("detection_cvpr_2019")
    gt = filter_eval_boxes(nusc, add_center_dist(nusc, gt), cfg.class_range, verbose=False)
    rows = [load_case(a, OUT / args.baseline_capture, gt, cfg, nusc),
            load_case(b, OUT / args.candidate_capture, gt, cfg, nusc)]
    pa, pb = read(a / "labels.json"), read(b / "labels.json")
    audit = dict(gt_count=sum(len(gt[t]) for t in tokens), sample_count=len(tokens), cases=rows,
                 differing_2d_frames=changed_frames(read(a / "detections.json"), read(b / "detections.json")),
                 differing_mask_frames=changed_frames(read(a / "mask-hashes.json"), read(b / "mask-hashes.json")),
                 differing_3d_frames=changed_frames(pa["results"], pb["results"]),
                 track_frame_order_equal=pa["track_frames"] == pb["track_frames"])
    dest = root / (args.baseline + "-vs-" + args.candidate)
    dest.mkdir(parents=True, exist_ok=True)
    save(dest / "comparison.json", audit)
    fields = ["mode", "frames", "views", "seconds", "ground_seconds", "vision_seconds", "projection_seconds",
              "sam_seconds", "appearance_seconds", "rigid_save_seconds", "sampled_device_peak_mib", "boxes_3d",
              "TP", "FP", "FN", "mAP", "NDS"]
    with (dest / "comparison.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    fig, axes = plt.subplots(1, 2, figsize=(8.4, 3.6), layout="constrained")
    for ax, field, factor, unit in zip(axes, ["seconds", "sampled_device_peak_mib"],
                                       [60, 1024], ["Scene time (min)", "Sampled device peak (GiB)"]):
        vals = [r[field] / factor for r in rows]
        bars = ax.bar(["Interleaved", "Scene staged"], vals, color=["#566378", "#137b73"], width=.55)
        ax.bar_label(bars, fmt="%.2f", padding=4)
        ax.set_ylim(0, max(vals)*1.2)
        ax.set_ylabel(unit)
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle("scene-0061 · 39 keyframes · 6 cameras · 10 prompts")
    fig.savefig(dest / "schedule-comparison.png", dpi=165)
    plt.close(fig)
    fig, (load, memory) = plt.subplots(2, 1, figsize=(9, 5), sharex=True, layout="constrained")
    for case_dir, capture, title, color in [(a, args.baseline_capture, "Interleaved", "#566378"),
                                             (b, args.candidate_capture, "Scene staged", "#137b73")]:
        with (case_dir / "stage-events.jsonl").open() as f:
            start = datetime.fromisoformat(json.loads(next(f))["at"])
        with (OUT / capture / "gpu.csv").open(newline="", encoding="utf-8") as f:
            samples = [s for s in csv.DictReader(f) if s["used_mib"]]
        minutes = [(datetime.fromisoformat(s["utc"])-start).total_seconds()/60 for s in samples]
        load.plot(minutes, [float(s["utilization_pct"]) for s in samples], color=color,
                  alpha=.65, linewidth=.8, label=title)
        memory.plot(minutes, [float(s["used_mib"])/1024 for s in samples], color=color, linewidth=1.3)
    load.set(ylabel="Device GPU use (%)", ylim=(-3, 104))
    load.legend(ncol=2, loc="upper right")
    memory.set(ylabel="Device VRAM (GiB)", xlabel="Minutes from runner start", ylim=(0, 16))
    for ax in (load, memory):
        ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(dest / "gpu-timeline.png", dpi=160)
    plt.close(fig)
    baseline, staged = rows
    delta = staged["seconds"] - baseline["seconds"]
    lines = [
        "# scene-0061 전체 씬의 실행 순서 비교",
        "",
        "RTX 5060 Ti 한 장에서 39개 키프레임, 카메라 234장과 10개 클래스에 동일한 TensorRT 배치 6·이미지 특징 공유·혼합 FP16·GPU 입력 마스크 재사용을 적용했다. 각 실행은 새로운 프로세스와 빈 VESPA 중간 캐시에서 시작했다. VESPA 러너의 데이터 로딩부터 3D 결과와 수정용 상태 저장까지 측정했으며 앞선 Docker 시작과 공통 Python 모듈 import는 제외했다.",
        "",
        "| 처리 순서 | 전체 시간 | 장치 VRAM 표본 최대 | 3D 박스 | GT 일치 / 오검출 / 누락 | 10종 mAP |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, r in zip(["프레임별 검출·SAM", "씬 전체 검출 후 SAM"], rows):
        lines.append(f"| {name} | {r['seconds']/60:.2f}분 | {r['sampled_device_peak_mib']/1024:.2f} GiB | "
                     f"{r['boxes_3d']} | {r['TP']} / {r['FP']} / {r['FN']} | {r['mAP']:.2%} |")
    lines += [
        "",
        f"씬 전체를 먼저 검출한 방식은 프레임별 실행보다 {abs(delta):.1f}초 "
        + ("더 걸렸다." if delta >= 0 else "덜 걸렸다.")
        + " 각 방식 한 번의 관측값이다. 카메라 처리 순서와 VRAM 활용을 함께 바꿨고, 공용 디스크 캐시와 GPU의 다른 작업은 통제하지 않았다.",
        "",
        f"새 방식은 검출 전에 {staged['staged_detector_frames']}개 프레임의 전처리된 카메라 입력 "
        f"{staged['scene_detector_inputs_mib']/1024:.2f} GiB를 GPU에 올렸다. "
        f"검출 엔진을 해제한 뒤 유효한 검출이 있는 카메라 {staged['staged_cameras']}장의 SAM 입력 "
        f"{staged['scene_sam_inputs_mib']/1024:.2f} GiB를 GPU에 준비했다. "
        f"기존 윤곽 정리 후 이진 마스크를 GPU에서 침식하고 1비트로 압축해 총 {staged['packed_gpu_masks_mib']:.1f} MiB를 보관했다. "
        "LiDAR 점의 카메라 좌표는 기존 코드로 계산하고 해당 위치가 물체 안인지 GPU에서 조회했다. "
        "기존 CPU 윤곽 정리·3D 박스 계산·캐시 파일 기록도 실행했다. VRAM 사용량은 다른 프로세스를 포함한 장치 전체의 약 2초 간격 표본이다.",
        "",
        f"두 방식의 39개 프레임 중 2D 검출이 다른 프레임 {len(audit['differing_2d_frames'])}개, "
        f"SAM 마스크·순서·점수가 다른 프레임 {len(audit['differing_mask_frames'])}개, "
        f"트랙 ID를 포함한 최종 3D 결과가 다른 프레임 {len(audit['differing_3d_frames'])}개였다. "
        f"GT {audit['gt_count']}개를 nuScenes 평가 필터와 클래스별 수평 중심거리 2 m 미만 기준으로 대조했다. "
        "mAP는 nuScenes의 4개 거리 기준을 적용한 단일 씬 진단 수치다.",
        "", "![씬 전체 측정값](schedule-comparison.png)", "",
        "![두 방식의 GPU 사용률과 VRAM](gpu-timeline.png)", "",
        f"[기존 3D 라벨](../{args.baseline}/labels.json) · [새 방식 3D 라벨](../{args.candidate}/labels.json) · "
        "[상세 비교](comparison.json) · [측정 표](comparison.csv)",
        "", "## 같은 씬 재실행", "",
        "프로젝트 루트에서 아래 PowerShell 명령을 실행하면 로컬 전체 씬 러너가 기본값인 staged 모드를 사용한다. "
        "프레임별 방식을 실행할 때는 스크립트 경로 다음에 interleaved를 명시한다. 이름은 실행마다 새로 만든다.",
        "", "```powershell", '$runLabel = "scene-" + (Get-Date -Format "yyyyMMdd-HHmmss")',
        f"python -B experiments/vespa-frame-opt/tenclass/run_local.py --image {staged['image']} $runLabel /bench/tenclass/scene_schedule.py $runLabel",
        "```",
    ]
    (dest / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with zipfile.ZipFile(dest / "scene-results.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in ("report.md", "comparison.json", "comparison.csv", "schedule-comparison.png", "gpu-timeline.png"):
            archive.write(dest / name, "comparison/" + name)
        for run_dir, capture_dir in ((a, OUT / args.baseline_capture), (b, OUT / args.candidate_capture)):
            for name in ("summary.json", "stage-events.jsonl", "detections.json", "mask-hashes.json", "labels.json"):
                archive.write(run_dir / name, run_dir.name + "/" + name)
            for name in ("gpu.csv", "invocation.json", "stdout.log", "stderr.log"):
                archive.write(capture_dir / name, run_dir.name + "/logs/" + name)
    with zipfile.ZipFile(dest / "scene-results.zip") as archive:
        if archive.testzip() is not None:
            raise IOError("Failed ZIP validation")
    print(dest, [(r["mode"], r["seconds"], r["boxes_3d"], r["mAP"]) for r in rows])


if __name__ == "__main__":
    main()
