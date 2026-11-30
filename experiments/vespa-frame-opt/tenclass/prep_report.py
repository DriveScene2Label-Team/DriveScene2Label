"""Assemble the measured preprocessing, serving and GT comparison."""
import csv
import json
from pathlib import Path
from statistics import median
from zipfile import ZIP_DEFLATED,ZipFile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from analyze import quality2d,quality3d
from run_local import OUTPUT


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_csv(path,rows):
    with path.open("w",encoding="utf-8",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    root=OUTPUT/"prep-offload"
    order=["reference","mask","dali","triton"]
    labels=["HF reference","Cached GPU mask","DALI + TensorRT","Triton ensemble"]
    events={case:[json.loads(line) for line in (root/case/"events.jsonl").read_text().splitlines()] for case in order}
    baseline=read(root/"integrated/reference/boxes.json")
    gt=read(root/"gt/gt-summary.json")["cases"]
    rows=[]
    details={}
    for case in order:
        assert [r["repeat"] for r in events[case]]==[1,2,3]
        live=read(root/"integrated"/case/"summary.json")
        assert live["verified"] and live["sample_token"]=="ca9a282c9e77460f8360f564131a8af5"
        q2=[quality2d(a,b) for a,b in zip(events["reference"],events[case])]
        q3,pairs=quality3d(baseline,read(root/"integrated"/case/"boxes.json"))
        g=gt[case]["thresholds"]["2.0"]
        details[case]={"2d":q2,"3d":q3,"pairs":pairs}
        rows.append({"case":case,"jpeg_to_2d_median_s":median(r["seconds"] for r in events[case]),
                     "live_runner_s":live["seconds"],"count_2d":live["box_count_2d"],"count_3d":live["box_count"],
                     "gt":g["GT"],"eligible_predictions":g["predicted"],"TP":g["TP"],"FP":g["FP"],"FN":g["FN"],
                     "precision":g["precision"],"recall":g["recall"],"gt_center_error_m":g["mean_matched_xy_m"]})
    save_csv(root/"comparison.csv",rows)
    (root/"quality.json").write_text(json.dumps(details,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    fig,ax=plt.subplots(figsize=(8.2,3.5),layout="constrained")
    for offset,field,color,label in [(-.18,"jpeg_to_2d_median_s","#226c7f","JPEG to 2D · median of 3"),
                                     (.18,"live_runner_s","#8b593d","Live runner to final 3D · one run")]:
        bars=ax.barh([i+offset for i in range(4)],[r[field] for r in rows],height=.3,color=color,label=label)
        ax.bar_label(bars,fmt="%.2f",padding=4)
    ax.set_yticks(range(4),labels);ax.invert_yaxis()
    ax.set_xlim(0,max(r["live_runner_s"] for r in rows)*1.15)
    ax.set(xlabel="Wall time (seconds)",title="scene-0061 · 6 camera views · 10 classes · one LiDAR sweep")
    ax.legend(loc="upper center",bbox_to_anchor=(.5,-.18),ncol=2,frameon=False)
    fig.savefig(root/"latency.png",dpi=150);plt.close(fig)
    loads=read(root/"server/load.json")["rows"]
    assert [r["concurrency"] for r in loads]==[1,2,4] and all(r["requests"]==len(r["request_seconds"]) for r in loads)
    save_csv(root/"latency-rps.csv",[{k:v for k,v in r.items() if k!="request_seconds"} for r in loads])
    fig,(ax1,ax2)=plt.subplots(1,2,figsize=(9,3.8),layout="constrained")
    colors=["#2c7183","#5a6394","#965f47"]
    for r,c in zip(loads,colors):
        x=r["completed_rps"];low=r["p50_seconds"];high=r["p95_seconds"]
        ax1.plot([x,x],[low,high],color=c,alpha=.6)
        ax1.scatter(x,low,color=c,marker="o",s=48);ax1.scatter(x,high,facecolors="none",edgecolors=c,marker="s",s=60)
        ax1.annotate(f"C={r['concurrency']}",(x,(low+high)/2),xytext=(6,0),textcoords="offset points",fontsize=8)
    ax1.margins(x=.34,y=.12);ax1.grid(alpha=.18)
    ax1.set(xlabel="Completed frame requests per second",ylabel="Response latency (s)",title="● p50     □ p95")
    ax2.bar([str(r["concurrency"]) for r in loads],[r["completed_rps"] for r in loads],color=colors,width=.55)
    ax2.bar_label(ax2.containers[0],fmt="%.3f",padding=3)
    ax2.set(ylim=(0,max(r["completed_rps"] for r in loads)*1.18),xlabel="Concurrent frame requests",
            ylabel="Completed requests/s",title="Single GPU model instance")
    fig.suptitle("Triton HTTP · JPEG to 10-class 2D boxes · 12 requests per load")
    fig.savefig(root/"latency-rps.png",dpi=150);plt.close(fig)
    lines=["# 한 프레임의 GPU 전처리·서빙 실측","","RTX 5060 Ti 한 장에서 scene-0061 첫 프레임의 카메라 6장과 열 프롬프트를 사용했다. "
           "모든 경로가 동일한 특징 공유 TensorRT 혼합 FP16 엔진을 사용한다. 3D 생성에는 해당 프레임의 LiDAR 한 스윕을 사용했다.",
           "","| 설정 | JPEG→2D 중앙값(초) | 실제 3D 저장까지(초) | 2D / 3D 개수 | GT 일치 / 오검출 / 누락(2m) |",
           "|---|---:|---:|---:|---:|"]
    for l,r in zip(labels,rows):
        lines.append(f"| {l} | {r['jpeg_to_2d_median_s']:.3f} | {r['live_runner_s']:.3f} | {r['count_2d']} / {r['count_3d']} | {r['TP']} / {r['FP']} / {r['FN']} |")
    lines.extend(["","JPEG→2D는 디스크에서 미리 읽은 JPEG 바이트에서 시작한다. 세 로컬 경로는 각 1회 예열 후 측정 순서를 순환해 세 번씩 쟀다. "
                  "Triton 수치는 루프백 HTTP 직렬화·전송·응답 해석까지 포함한다. 3D는 검출기 예열 후 설정당 한 번씩 실제 러너를 호출했다. "
                  "DALI·Triton 통합 러너에서는 기존 SAM용 이미지 로딩에 더해 JPEG를 다시 읽는 시간도 포함한다. "
                  "Triton 서비스는 이미 준비된 상태다. 네 설정 모두 독립 리플레이와 통합 실행에서 각자의 3D 출력이 일치했다.",
                  "","마스크 전용 경로는 패딩 없는 입력 크기를 확인하고 GPU에서 값 1인 마스크를 재사용한다. 6장당 45.76 MiB 마스크의 CPU 생성과 전송이 생략된다. "
                  "DALI는 JPEG 디코더의 mixed 백엔드와 GPU 리사이즈·정규화를 사용하며 GPU 출력 메모리를 TensorRT 입력에 직접 바인딩한다. "
                  "현재 로컬 환경에서 두 Python 모델 프로세스 사이의 큰 GPU 텐서 전달은 CUDA IPC 오류가 발생했다. "
                  "실측한 Triton Ensemble은 첫 단계에서 JPEG 6장을 묶고 두 번째 GPU 단계에서 DALI와 TensorRT를 함께 실행한다. "
                  "서버 로그에서 DALI 픽셀 텐서와 TensorRT 입력 바인딩의 GPU 주소가 같은지 확인했다. 압축된 JPEG의 HTTP·프로세스 간 전송과 최종 응답 생성도 발생한다.",
                  "","기본 로컬 분리형 TensorRT 러너에는 마스크 재사용을 적용했다. 마스크 전용 설정은 기존 검출의 2D 박스·점수·순서 및 3D 박스·트랙 ID를 보존했다. "
                  "DALI와 Triton은 서로 동일한 최종 3D 출력을 냈으며 기존 24개와 형상이 같은 박스 외에 보행자 오검출 1개가 추가됐다. "
                  "이 한 프레임에서 누락 수는 네 방식 모두 16개였다. 단일 통합 측정값의 차이에는 SAM 초기화와 시스템 변동도 포함된다.",
                  "","![전처리별 지연](latency.png)","","## 초당 처리량과 응답 시간","",
                  "요청 1건은 여섯 JPEG의 10종 2D 검출이다. 각 동시성에서 같은 프레임을 12회 요청하고 반환값을 확인했다. "
                  "RPS는 완료 수를 전체 경과 시간으로 나눴다. p95는 이 12회에서 구한 표본 백분위수다.",
                  "","| 동시 요청 | 완료 RPS | p50(초) | p95(초) |","|---:|---:|---:|---:|"])
    for r in loads: lines.append(f"| {r['concurrency']} | {r['completed_rps']:.3f} | {r['p50_seconds']:.2f} | {r['p95_seconds']:.2f} |")
    lines.extend(["","![동시성별 latency와 RPS](latency-rps.png)","",
                  "[GT 클래스별 CSV](gt/gt-by-class-2m.csv) · [3D 박스 차이](quality.json) · [서버 부하 원시 기록](server/load.json)",
                  "", "## 실행 환경", "",
                  f"실험용 볼륨에 설치한 NVIDIA DALI 2.4.0, NVIDIA PyTriton 0.7.0의 Triton Server {read(root/'server/metadata.json')['version']}, "
                  "기존 TensorRT 11.4.0.106 엔진을 사용했다. Triton은 컨테이너 루프백에서만 실행했다. "
                  "로컬 실행용 모델 저장소는 ensemble, DALI와 TensorRT 직접 경로는 prep_offload.py, 루프백 서버와 부하 측정은 prep_server.py에 있다. "
                  "[NVIDIA DALI](https://docs.nvidia.com/deeplearning/dali/user-guide/docs/installation.html) · "
                  "[NVIDIA Triton Python backend](https://github.com/triton-inference-server/python_backend)"])
    (root/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    bundle=root/"preprocess-results.zip"
    source=Path(__file__).resolve().parent
    names=("prep_offload.py","prep_backends.py","prep_server.py","prep_checks.py","prep_report.py",
           "trt_split.py","trt_ten.py","trt_measure.py","integrated.py","downstream.py","gt_frame.py",
           "check_preprocess_mask.py","analyze.py","run_local.py")
    with ZipFile(bundle,"w",compression=ZIP_DEFLATED,compresslevel=4) as archive:
        for file in sorted(root.rglob("*")):
            if file.is_file() and file!=bundle and file.suffix not in (".pkl",".gz"):
                archive.write(file,file.relative_to(root).as_posix())
        for file in [*(source/name for name in names),*source.joinpath("ensemble").rglob("*"),
                     *(source.parent/name for name in ("capture_run.py","verify_http.py","vision_summary.py","replay_3d.py"))]:
            if file.is_file() and "__pycache__" not in file.parts:
                archive.write(file,"source/"+file.relative_to(source.parent).as_posix())
    with ZipFile(bundle) as archive:
        if archive.testzip(): raise ValueError("Incomplete benchmark archive")
    print(rows,flush=True)


if __name__=="__main__":
    main()
