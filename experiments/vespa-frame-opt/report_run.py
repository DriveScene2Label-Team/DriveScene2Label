"""Write the Korean summary from the selected final run and check input identity."""
import argparse
import csv
from pathlib import Path
from statistics import median
import json

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--replay",default="replay-3d")
    args=p.parse_args()
    root=args.root
    v=root/"vision-final"
    trt=root/"trt"
    replay=root/args.replay
    manifest=read(v/"manifest.json")
    dino=read(v/"summary.json")
    sensor_view=read(root/"input"/"sensor-input.json")
    samples={r["channel"]:r["sha256"] for r in manifest["sensors"] if r["channel"].startswith("CAM_")}
    stages=read(trt/"stages.json")
    base,candidate=(dino["median_seconds"][k] for k in ("preprocess_reuse","backbone_reuse"))
    rows=[json.loads(s) for s in (v/"events.jsonl").read_text().splitlines()]
    allocation={k:median(r["peak_allocated_mib"] for r in rows if r["case"]==k) for k in dino["median_seconds"]}
    q=dino["quality"]
    assert len(samples)==6 and manifest["sample_token"]==sensor_view["sample_token"]
    lines=[
        "# VESPA 단일 키프레임 최적화 실험",
        "",
        f"nuScenes mini의 {manifest['scene']} 첫 키프레임을 사용했다. 카메라 여섯 장과 LIDAR_TOP 한 스윕({sensor_view['lidar_rows']:,}개 포인트)이 입력이다. 샘플 토큰은 \x60{manifest['sample_token']}\x60이다.",
        "",
        f"측정 장비는 {manifest['gpu']}이다. Grounding DINO 가중치는 FP32이며 모델 리비전은 \x60{manifest['model_commit']}\x60이다. 단일 프레임에서 검출 재현성과 실행 비용을 비교했다.",
        "",
        "## Grounding DINO 10개 클래스",
        "",
        f"여섯 카메라의 검출 시간 중앙값이 **{base:.2f}초 → {candidate:.2f}초**로 줄었다. 절감 시간은 {base-candidate:.2f}초({dino['median_time_reduction_percent']:.2f}%)다. 각 방식을 한 장으로 예열한 뒤 같은 입력으로 세 번 측정했고 실행 순서를 교차했다. 모델 로딩과 JPEG 디코딩은 측정 경계 밖이다.",
        "",
        "| 방식 | 6장 검출 시간 중앙값 | 백본 실행 | 전체 모델 호출 | PyTorch 최대 할당 메모리 중앙값 |",
        "|---|---:|---:|---:|---:|",
    ]
    for key,desc in [("preprocess_reuse","이미지 전처리 재사용"),("backbone_reuse","전처리와 백본 출력 재사용")]:
        items=[r for r in rows if r["case"]==key]
        lines.append(f"| {desc} | {median(r['seconds'] for r in items):.2f}초 | {items[0]['backbone_calls']}회 | {items[0]['model_forwards']}회 | {allocation[key]:,.2f} MiB |")
    lines+=["",
        f"기준 검출은 프레임당 {q[0]['baseline_boxes']}개다. 3회 전체의 같은 클래스·카메라 박스 매칭 수는 {sum(x['matched'] for x in q)}개, 누락 {sum(x['baseline_unmatched'] for x in q)}개, 추가 {sum(x['candidate_unmatched'] for x in q)}개였다. 최소 IoU {min(x['min_iou'] for x in q):.6f}, 최대 절대 점수 차이 {max(x['max_abs_score_delta'] for x in q):.6f}.",
        "",
        "[검출 비교 그래프](vision-final/graphs/detector_pairs.png) · [카메라별 검출 그림](vision-final/graphs/detections-six-cameras.png) · [GPU 시계열](vision-final/graphs/device-telemetry.png) · [반복별 CSV](vision-final/runs.csv) · [원시 박스와 측정 로그](vision-final/events.jsonl)",
        "",
        "## TensorRT 카메라 배치",
        "",
        "여섯 카메라에 한 프롬프트 \x60car.\x60를 사용했다. 준비된 호스트 입력을 GPU로 복사한 시점부터 추론 결과를 호스트로 다시 가져오는 구간을 측정했다. 표의 배치는 한 번의 엔진 호출로 처리한 카메라 수다. 배치별 1회 예열 후 3회의 중앙값을 사용했다. 엔진 빌드와 이미지 전처리는 별도다.",
        "",
        "| 배치 | 6장 시간 중앙값 | 6장당 엔진 호출 | PyTorch 기준 매칭·누락·추가 | 최소 IoU | 최대 점수 차이 | 원시 출력 허용오차 통과 |",
        "|---|---:|---:|---|---:|---:|---|"]
    times={}
    for b in (1,2,3,6):
        sub=trt/f"b{b}"
        if not (sub/"quality.json").exists() or not (sub/"runs.jsonl").exists() or stages.get(f"trt_b{b}",{}).get("measure",{}).get("returncode")!=0:
            failed=[k for k,info in stages.get(f"trt_b{b}",{}).items() if info["returncode"]]
            lines.append(f"| {b} | 실측 미완료 ({', '.join(failed) or '미실행'}) | — | — | — | — | — |")
            continue
        c=read(sub/"quality.json")
        cameras=read(sub/"camera_quality.json")
        assert {x["camera"]:x["image_sha256"] for x in cameras}==samples, "Different source images"
        events=[json.loads(s) for s in (sub/"runs.jsonl").read_text().splitlines()]
        assert len(events)==3 and {r["repeat"] for r in events}=={1,2,3}
        times[b]=median(r["seconds"] for r in events)
        lines.append(f"| {b} | {times[b]:.3f}초 | {6//b}회 | {c['matched']} · {c['missing']} · {c['extra']} | {c['min_iou']:.6f} | {c['max_score_delta']:.6f} | {'통과' if c['raw_parity'] else '미통과'} |")
    if times:
        best=min(times,key=times.get)
        lines+=["",f"실측한 구성 중 배치 {best}의 중앙값이 가장 짧았다. 모든 성공한 구성에서 입력 JPEG 6개의 SHA-256이 위 10클래스 실험의 카메라별 SHA-256과 일치했다."]
    lines+=["","점수 임계값은 0.3, 검출 매칭 IoU 기준은 0.5이다. 원시 출력 비교는 logits 및 정규화된 3D 이전의 2D 박스 텐서에 rtol 1e-4, atol 1e-5를 적용했다. PyTorch allocator 수치는 TensorRT 내부 메모리를 포함하지 않는다. 장치 전체 메모리와 사용률은 별도 GPU 시계열에 있다.",
        "","[배치별 원시 시간](trt/runs.jsonl) · [출력 비교](trt/quality.json) · [빌드 단계와 종료 코드](trt/stages.json)",
        "","## 같은 프레임의 SAM과 LiDAR 3D 결과",""]
    if (replay/"summary.json").exists():
        rec=read(replay/"summary.json")
        first=rec["runs"]["preprocess_reuse-1"]
        assert rec["frame_count"]==1 and rec["lidar_sweeps"]==1 and rec["sample_token"]==manifest["sample_token"]
        lines.append(f"저장된 2D 검출에서 시작해 SAM 마스크, LiDAR 재투영, 객체 병합과 박스 생성을 실행했다. 고유한 2D 입력 {rec['downstream_executions']}개를 재생했고 기준 입력에서 **3D 박스 {first['box_count']}개**가 나왔다. 모든 반복의 입력이 같을 때는 같은 3D 실행 결과를 연결했다. 박스는 월드 좌표계의 중심, 폭·길이·높이와 회전을 포함한다. 시간 방향 추적 및 속도 품질은 평가 범위 밖이다.")
        lines+=["",f"[3D 박스](./{args.replay}/preprocess_reuse-1/boxes.json) · [단계별 실측과 연결 기록](./{args.replay}/summary.json)"]
    else:
        lines.append("3D 박스 재생이 완료되지 않았다. 실행 및 오류 로그는 replay 실행 폴더에 보관했다.")
    lines+=["","## 저장된 자료","",
        "[원본 입력 그림](input/sensor-input.png) · [데이터·가중치·설정 버전](vision-final/manifest.json) · [최종 실행 명령](dino-final-execution/invocation.json)",
        "",
        "결과 폴더의 vision-final이 최종 검출 측정이다. vision은 위치 임베딩 목록을 캐시하는 방식을 수정하기 전의 예비 측정으로 원본 로그를 함께 보관했다. 각 execution 폴더에는 표준 출력, 오류, 실제 실행 명령, GPU 샘플이 있다. ZIP의 scripts 폴더에 실행·분석 코드를 넣었다.",
        "",
        "이 수치는 키프레임 하나의 측정값이다. 전체 씬 처리 시간, 전체 nuScenes의 정확도, INT8·FP16 성능은 이번 결과로 추정할 수 없다.",
    ]
    car=read(root/"torch-car"/"summary.json")["cases"]
    top=min((k for k in car if k.startswith("trt_")),key=lambda k:car[k]["median_seconds"])
    t=car[top]
    ref=car["torch_fp32_b1"]["median_seconds"]
    sc=read(root/"serving-smoke"/"summary.json")
    act=read(root/"serving-runner"/"runner-check.json")
    assert act["verified"] and act["track_ids_valid"] and act["rigid_cache_sha256_valid"]
    assert all(v["verified"] for v in sc["runs"])
    actual={r["case"]:r for r in sc["runs"]}
    lines+=["","## 서빙 코드 적용 및 검증","",
        "원본 로컬 VESPA 러너와 일반·hybrid Compose의 기본 검출 모드를 "+chr(96)+"backbone"+chr(96)+"으로 바꿨다. 각 카메라의 픽셀에서 얻은 특징을 그 카메라의 클래스 프롬프트들이 공유한다. 다음 카메라에 들어가면 다시 계산하며, 기존 "+chr(96)+"baseline"+chr(96)+" 및 "+chr(96)+"reuse"+chr(96)+" 모드도 선택할 수 있다.",
        "",f"실제 서빙 모델로 확인한 여섯 카메라의 검출 시간(각 1회)은 {actual['reuse']['seconds']:.2f}초 → {actual['backbone']['seconds']:.2f}초다. 두 방식 모두 45개 검출값 전체가 일치했다. 실제 rigid 서빙 러너를 단일 프레임으로 끝까지 실행한 시간은 {act['runner_seconds']:.2f}초였다. 최종 3D 박스 {act['3d_box_count']}개의 순서·중심·크기·회전이 기준과 정확히 일치했고 트랙 ID와 상태 캐시 해시도 검증했다.",
        "",f"같은 자동차 프롬프트와 준비된 여섯 입력에서는 PyTorch FP32 {ref:.3f}초, TensorRT {top.upper().replace('TRT_B','배치 ')} {t['median_seconds']:.3f}초로 {t['speedup_vs_torch_median']:.2f}배 차이였다. 두 구현 모두 호스트→GPU→호스트 구간을 쟀으며 호스트 버퍼 할당 위치는 구현별로 다르다. 배치 6 엔진 빌드는 작업공간 2GiB로 실패한 뒤 4GiB로 성공했다. 검증 범위가 자동차 한 종류여서 10종 서빙에는 위의 백본 재사용을 적용했다.",
        "","[실제 서빙 모델 원시 검출](serving-smoke/events.jsonl) · [3D 러너 검증 결과](serving-runner/runner-check.json) · [자동차 전용 동일 입력 비교](torch-car/graphs/car_latency.png) · [배치 6 최초 빌드 로그](trt/b6/attempt1_2g/build.log)"]
    tests=root/"serving-tests-final"/"all-after-fix"
    test_out=(tests/"stdout.log").read_text(encoding="utf-8-sig").strip().splitlines()[-1]
    lines+=["","## API 회귀 검증","",
        "작업 ID를 생략할 때 서버가 선택형 정수 인수에 문자열 None을 보내던 문제를 수정했다. 실제 러너가 계측하는 단계에 맞게 API 테스트용 VESPA 모형도 갱신했다.",
        "",f"검출·상주 워커·런타임·HTTP 래퍼 테스트의 마지막 실행 결과는 {test_out}이다. [테스트 출력](serving-tests-final/all-after-fix/stdout.log)"]
    http_file=root/"serving-http"/"summary.json"
    if http_file.exists():
        endpoint=read(http_file)
        if endpoint["passed"]:
            lines+=["",f"격리 환경에서 실제 HTTP POST /auto-label 요청을 보낸 결과 상태 코드 {endpoint['status']}을 받았다. 6개 카메라의 2D 박스 {endpoint['boxes_2d']}개와 최종 3D 박스 {endpoint['boxes_3d']}개가 기준 결과와 일치했고 반환된 파일의 체크섬도 확인했다. [HTTP 검증 기록](serving-http/summary.json)"]
    lines+=["","## 그래프 파일",""]
    for folder,label in [(v,"10개 클래스 검출"),(trt,"TensorRT 배치"),(replay,"3D 단계"),(root/"torch-car","같은 입력의 PyTorch와 TensorRT 비교"),(root/"serving-smoke","실제 서빙 검출"),(root/"serving-runner","실제 3D 서빙 러너")]:
        graph_dir=folder/"graphs"
        if not graph_dir.is_dir():
            continue
        stems=sorted({p.stem for p in graph_dir.iterdir() if p.suffix in (".png",".svg")})
        for stem in stems:
            files=[p for p in [graph_dir/(stem+".png"),graph_dir/(stem+".svg")] if p.is_file()]
            links=" · ".join(f"[{p.suffix[1:].upper()}]({p.relative_to(root).as_posix()})" for p in files)
            lines.append(f"- {label} / {stem} · {links}")
    (root/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
if __name__=="__main__":
    main()
