# VESPA 실험 결과와 설정 선택

nuScenes mini의 `scene-0061`을 자동 라벨링할 때는 **TensorRT 배치 6, 이미지 특징 공유, 혼합 FP16, GPU 입력 마스크 재사용**을 사용한다. 로컬 전체 씬 러너에서는 **39프레임의 Grounding DINO 검출을 먼저 마치고 SAM을 실행**하는 순서를 골랐다. 같은 검출기를 프레임별로 번갈아 실행했을 때보다 **34.72초(3.30%)** 짧았고, 39프레임의 최종 3D 라벨과 트랙 ID가 모두 일치했다. 아래 수치는 사용한 RTX 5060 Ti 한 장과 이 씬에서 얻은 결과다. [전체 씬 비교 CSV](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/comparison.csv) · [코드·로그·그래프·라벨 묶음](vespa-experiment-bundle.zip)

## 왜 바꿨나

기존 서빙은 여섯 카메라 영상에서 열 가지 물체를 찾기 위해 같은 사진을 여러 번 처리했다. 사진 크기와 밝기를 모델에 맞추는 전처리를 먼저 재사용했고, 다음에는 사진에서 윤곽·질감 같은 특징을 추출하는 신경망 앞부분(백본)의 출력을 재사용했다. 백본 호출이 프레임당 60회에서 6회로 줄었다. 개별 클래스의 텍스트와 점수 임계값 0.3은 유지했다. 이후 실험에서는 중복 연산을 더 줄이면서 실제 사용자가 받는 3D 박스가 어떻게 달라지는지 확인했다. [최초 백본 비교](results/scene-0061-frame0-20261130-192805/report.md) · [검출 설정과 모델 리비전](results/tenclass-20261130-220557/backbone/manifest.json)

| 시점 | 입력과 변경 | 결과와 해석 |
|---|---|---|
| 최초 8종 서빙 | 같은 씬의 과거 AWS L4 및 로컬 실행 | L4 22분 43초·983박스, 로컬 26분 14초·985박스. 장치·캐시·코드 조건이 달라 이후 10종 실험의 배속 기준으로 쓰기 어렵다. |
| 11월 18일 | 10종 서빙에서 클래스 간 이미지 전처리 재사용 | 씬 전체 2,242.29 → 2,173.20초(3.08% 단축). Grounding 구간 1,213.79 → 1,122.07초. 두 실행에서 1,308개 박스와 트랙이 일치했다. |
| 11월 24일 비교 | 8종 기존판과 10종 및 후처리·수정용 캐시를 포함한 판 | scene-0061은 1,885.52 → 2,564.54초, 985 → 1,308박스. scene-1077은 1,666.36 → 2,024.00초, 397 → 511박스. 처리량과 결과 범위가 동시에 바뀌었다. |
| 11월 30일 | 10종 PyTorch 서빙에서 백본 재사용 | 첫 프레임 2D 검출 중앙값 26.88 → 19.76초. 45개 검출의 좌표와 점수 일치. API 기본값 `backbone`에 반영했다. |

[최초 L4 기록](../../docs/hybrid-deployment-plan-2026-11-11.md) · [로컬 작업 3번 기록](../../docs/troubleshooting-2026-11-11.md) · [11월 18일 전후 분석](../../docs/optimization-before-after-2026-11-19.md) · [11월 24일 원시 비교표](../../docs/evidence/vespa-one-frame-2026-11-30/artifacts/history-2026-11-24/comparison.csv)

## 첫 프레임에서 어떤 연산을 줄였나

같은 키프레임의 카메라 6장과 LiDAR 한 스윕을 썼다. 2D는 디코딩을 끝낸 이미지부터 검출 박스 반환까지 예열 후 3회 중앙값이다. 3D는 구성을 바꿀 때마다 새 프로세스에서 검출기를 예열하고 SAM, LiDAR 처리, 최종 저장까지 연속으로 실행한 1회 실측이다. PyTorch 기준도 이번 비교에서 다시 측정했다.

| 검출기 | 2D 중앙값 | 3D 저장까지 | 선택 이유와 비용 |
|---|---:|---:|---|
| PyTorch FP32, 백본 재사용 | 18.682초 | 33.050초 | 실제 API에 적용한 기준. TensorRT 엔진 빌드가 필요 없다. |
| TensorRT FP32, 카메라 배치 6 | 12.966초 | 28.950초 | 여섯 카메라를 묶어 GPU 호출을 줄인다. 입력 크기와 텍스트 길이에 맞춘 엔진을 준비한다. |
| 배치 6 + 이미지 특징 공유 | 8.670초 | 24.103초 | 이미지 특징을 GPU에서 한 번 구하고 열 개 클래스가 공유한다. 이미지 부분과 텍스트 조건을 적용하는 부분을 분리해 관리한다. |
| 특징 공유 + 혼합 FP16 | **6.694초** | **21.683초** | 가중치가 있는 선형 연산·합성곱을 16비트로 실행하고 좌표 예측 등은 FP32로 유지한다. 엔진 파일 합계는 특징 공유 FP32의 1.999 GiB에서 1.196 GiB로 줄었다. |

PyTorch 대비 선택한 검출기는 **2D에서 2.79배** 빨랐다. 네 방식 모두 45개 2D 검출과 24개 3D 박스를 냈고 대응된 3D 박스의 클래스·중심·크기·방향이 일치했다. 혼합 FP16에서는 점수 순서가 바뀌어 자동차와 버스의 트랙 ID 두 개가 서로 바뀌었다. 추적 ID까지 소비하는 편집기에서는 이 차이가 의미가 있다. [속도·원시 출력 오차·ID 대조](results/tenclass-20261130-220557/comparison.md) · [반복별 측정](results/tenclass-20261130-220557/analysis/runs.csv) · [FP16 변환 코드](tenclass/mixed_precision.py)

![검출기별 최종 3D 저장 시간](results/tenclass-20261130-220557/analysis/graphs/live-runner.png)

## 전처리는 어디까지 GPU로 옮겼나

혼합 FP16 기준에서 CPU의 이미지·텍스트 준비는 0.363초, GPU 엔진 실행은 6.240초였다. 여백 없는 6장에는 픽셀 유효 영역을 나타내는 45.76 MiB 마스크의 값이 전부 1이었다. 이 조건을 확인한 후 GPU에 만든 마스크를 재사용했다. 여백이 있으면 실제 입력 마스크를 쓴다. 이 마스크는 다음 단계에서 SAM이 물체마다 계산하는 윤곽과 용도가 다르다. [CPU·GPU 구간 실측](results/tenclass-20261130-220557/gt-preprocess/findings.md) · [마스크 재사용 코드](tenclass/trt_split.py)

| 같은 혼합 FP16 엔진의 전처리 | JPEG → 2D 중앙값 | 3D 저장 1회 | GT 일치 / 오검출 / 누락 |
|---|---:|---:|---:|
| 기존 CPU 전처리 | 6.823초 | 22.148초 | 17 / 3 / 16 |
| **GPU 입력 마스크 재사용** | **6.567초** | **22.309초** | **17 / 3 / 16** |
| NVIDIA DALI + TensorRT | 6.412초 | 23.234초 | 17 / 4 / 16 |
| Triton Ensemble + DALI + TensorRT | 6.446초 | 21.363초 | 17 / 4 / 16 |

이 표의 2D 시간은 메모리의 JPEG부터 측정해 디코딩을 포함한다. 마스크 재사용은 2D 구간을 0.256초 줄이면서 기존 2D·3D·트랙 ID를 보존했다. 3D 전체의 단일 측정은 0.161초 더 걸렸다. DALI는 JPEG 디코딩·리사이즈·정규화를 GPU로 옮겨 2D가 가장 빨랐고, 준비된 Triton 서버는 3D 단일 측정이 가장 빨랐다. 두 구성 모두 보행자 오검출이 1개 늘었다. 같은 33개 GT에서 정밀도가 85.0%에서 81.0%로 변했고 재현율은 51.5%였다. 여기서는 기존 출력 보존을 우선해 마스크 재사용을 골랐다. [3D·GT 비교와 그래프](results/tenclass-20261130-220557/prep-offload/report.md)

Triton에서 같은 6장 요청을 동시 1·2·4건으로 늘리자 처리량은 0.153·0.155·0.153 RPS, 요청 p95 응답 시간은 6.64·13.00·26.29초였다. 한 GPU에서 동시 요청을 늘렸을 때 대기가 늘었다. 두 Python 백엔드 사이에 큰 GPU 텐서를 넘기는 구성은 로컬 환경의 CUDA IPC 오류로 중단돼, 측정한 구성에서는 DALI와 TensorRT를 같은 GPU 백엔드에 두었다. FlashAttention/SDPA는 당시 Transformers 4.49.0 조합에서 활성화에 실패했고, INT8·INT4는 이번 비교에서 실행하지 않았다. [서버 부하 로그](results/tenclass-20261130-220557/prep-offload/server/load.json) · [검토한 기법과 실험 기록](../../docs/optimization-before-after-2026-11-19.md)

## 같은 씬 전체에서 왜 검출을 먼저 끝냈나

**프레임별 방식**은 한 프레임의 카메라 6장을 검출하고 SAM으로 분할한 후 다음 프레임으로 넘어간다. **선택한 방식**은 39프레임을 먼저 검출해 2D 박스를 보관하고 검출 엔진을 해제한다. 그다음 검출이 있는 카메라에 SAM을 적용하고, 윤곽 안에 들어오는 LiDAR 점을 모아 3D 박스를 만든다. 두 방식 모두 10종과 동일한 TensorRT 설정을 썼다. 각각 새 프로세스와 빈 VESPA 중간 캐시로 시작했으며, 시간은 러너가 데이터를 읽기 시작한 시점부터 3D 결과와 수정용 상태 저장까지다. Docker 기동과 데이터 업로드는 별도다. [실행 순서 코드](tenclass/scene_schedule.py) · [GPU 마스크와 LiDAR 조회](tenclass/scene_mask_projection.py)

| 같은 RTX 5060 Ti · 39프레임 · 카메라 234장 | 프레임별 검출 → SAM | 전체 검출 → SAM |
|---|---:|---:|
| 전체 시간 | 1,051.51초 (17분 32초) | **1,016.78초 (16분 57초)** |
| 영상 검출·분할 구간 | 764.44초 | 719.67초 |
| LiDAR 재투영 구간 | 9.18초 | 8.44초 |
| 관측된 장치 전체 최대 VRAM | 10.83 GiB | 10.42 GiB |
| 최종 3D 박스 | 1,306 | 1,306 |
| 평가 GT 일치 / 오검출 / 누락 | 852 / 361 / 1,458 | 852 / 361 / 1,458 |
| 단일 씬 10종 mAP / NDS | 15.55% / 19.77% | 15.55% / 19.77% |

39개 프레임을 각각 대조했다. **2D 검출, SAM 마스크 해시·순서·점수, 트랙 ID를 포함한 최종 3D 라벨에서 달라진 프레임은 각각 0개**였다. nuScenes 평가 필터를 적용한 GT는 2,310개, 평가 대상 예측은 1,213개였다. 같은 클래스에서 수평 중심거리가 2 m 미만이면 일치로 집계했다. mAP는 devkit의 네 거리 기준으로 계산했다. 처리 순서를 바꾼 두 실행은 같은 오검출과 누락도 그대로 갖고 있다. [평가 코드](tenclass/scene_schedule_report.py) · [프레임별 대조 결과](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/comparison.json) · [최종 라벨](results/tenclass-20261130-220557/scene-schedule/staged-01/labels.json)

![같은 씬에서 두 실행 순서의 시간·메모리·GT 비교](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/schedule-comparison.png)

**GPU 사용률과 대가.** 선택한 실행에서 Grounding DINO 구간은 장치 사용률 평균 98.14%, 중앙값 99%였다(약 2초 간격 122표본). SAM과 CPU 마스크 후처리를 함께 포함한 구간은 평균 21.21%, 중앙값 14%였다(215표본). 같은 카메라의 SAM 마스크 생성에는 DINO가 만든 박스가 필요하다. 다음 프레임의 DINO와 앞 프레임의 SAM을 겹치는 방식은 이번에 측정하지 않았다. 서버 전체의 사용률 표본만으로 두 모델을 동시에 실행했을 때의 속도는 알 수 없다. [구간별 원시 통계](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/gpu-utilization-by-phase.csv) · [GPU 전체 타임라인](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/gpu-timeline.png)

씬을 모아서 처리하려면 중간 결과를 보관해야 하고 첫 프레임의 SAM 결과도 전체 검출이 끝나야 나온다. 이 실행은 검출 입력 2.61 GiB를 준비한 뒤, 검출 엔진 해제 후 SAM 입력 233장에 2.73 GiB를 썼다. 1비트로 압축한 물체 마스크에는 404.8 MiB를 썼다. 윤곽 정리·3D 기하 계산·파일 저장에는 CPU도 참여한다. 표의 VRAM은 다른 프로세스를 포함한 장치 전체의 표본 최대다. **3.30%는 같은 씬에서 방식당 1회 관측한 차이**다. 순서와 VRAM 보관 방식을 함께 바꿨고 OS 디스크 캐시는 통제하지 않아, 차이 전체를 한 변경에 귀속하거나 다른 씬의 시간으로 일반화할 수 없다. [단계별 원시 로그](results/tenclass-20261130-220557/scene-schedule/staged-01/stage-events.jsonl) · [GPU 표본](results/tenclass-20261130-220557/execution-scene-order-staged/gpu.csv)

## 적용 범위와 재현 방법

- **일반 API 서버**는 PyTorch 백본 재사용을 기본으로 한다. [API의 기본 인자](../../ai-server/services/vespa_runner.py) · [HTTP 서빙과 3D 출력 검증](../../docs/evidence/vespa-one-frame-2026-11-30/README.md)
- **로컬 단일 프레임 러너**는 `trt-split-fp16`, **전체 씬 러너**는 같은 검출기와 `staged`를 기본으로 한다. [단일 프레임 코드](tenclass/integrated.py) · [씬 러너](tenclass/scene_schedule.py)
- 실험 환경은 RTX 5060 Ti, Grounding DINO 가중치 리비전 `12bdfa3120f3e7ec7b434d90674b3396eccf88eb`, TensorRT 11.4.0.106이다. GPU Docker 이미지, nuScenes mini 센서 원본, 모델 캐시, 입력 규격에 맞는 TensorRT 엔진이 로컬에 있어야 추론을 다시 실행할 수 있다. 볼륨 이름·마운트는 래퍼에, 컨테이너 안 데이터 경로와 이미지 식별자는 각 실행 기록에 있다. [실행 래퍼](tenclass/run_local.py) · [실측 명령과 이미지](results/tenclass-20261130-220557/execution-scene-order-staged/invocation.json) · [입력 명세](results/scene-0061-frame0-20261130-192805/vision-final/manifest.json)

저장소 루트의 PowerShell에서 아래 명령을 순서대로 실행한다. 기록용 레이블을 새로 만들기 때문에 기존 실측 폴더를 보존한다. 두 추론은 같은 GPU에서 순서대로 실행하며, 두 번째 추론의 기본 모드가 `staged`다. 마지막 명령은 저장된 두 결과를 GT와 대조한다.

```powershell
$image = "sha256:b61b44a541b251dca8ec2ed3608f086f1cda3c9abc7a291676d35b7c7e593178"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
python -B experiments/vespa-frame-opt/tenclass/run_local.py --image $image "interleaved-$stamp" /bench/tenclass/scene_schedule.py interleaved "interleaved-$stamp"
python -B experiments/vespa-frame-opt/tenclass/run_local.py --image $image "staged-$stamp" /bench/tenclass/scene_schedule.py "staged-$stamp"
python -B experiments/vespa-frame-opt/tenclass/run_local.py --cpu --image $image "eval-$stamp" /bench/tenclass/scene_schedule_report.py "interleaved-$stamp" "execution-interleaved-$stamp" "staged-$stamp" "execution-staged-$stamp"
```

엔진을 새로 준비할 때는 Grounding DINO를 텍스트 길이 4·5·7별 ONNX로 내보내고 각 그래프를 공통 이미지 부분과 텍스트별 부분으로 나눈다. 이어서 선택한 연산을 FP16으로 변환하고 `prefix`, `len4`, `len5`, `len7` 엔진을 대상 GPU에서 빌드한다. [ONNX 내보내기](tenclass/trt_ten.py) · [그래프 분리](tenclass/trt_split.py) · [혼합 정밀도 빌드](tenclass/mixed_precision.py) · [변환 기록](results/tenclass-20261130-220557/precision/)

## 자료 내려받기

공개용 파일의 3D 라벨로 nuScenes devkit 평가를 CPU에서 다시 실행해 저장된 비교 JSON의 모든 필드가 일치하는지 확인했다. GPU나 데이터셋이 없는 환경에서는 압축을 푼 폴더에서 `python -B verify_results.py`를 실행하면 파일별 SHA-256, 39프레임의 두 실행 결과, GPU 구간 통계를 확인할 수 있다.

- [전체 실험 묶음](vespa-experiment-bundle.zip)에는 이 폴더의 재현 코드, 실험 설정, 성공·실패 로그, GPU 시계열, 2D 원시 출력, 3D 라벨, GT 대조표와 그래프가 있다. [공개 파일별 SHA-256](published-files.sha256)은 묶음과 목록 자체를 제외한 파일을 검증한다.
- [전체 씬 비교 ZIP](results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/scene-results.zip)에는 두 실행의 3D 라벨·2D 검출·SAM 마스크 해시, 실행 명령, 표준 출력·오류, GPU 로그, 비교표가 있다. 개별 파일로도 볼 수 있다. [기존 라벨](results/tenclass-20261130-220557/scene-schedule/interleaved-01/labels.json) · [선택한 라벨](results/tenclass-20261130-220557/scene-schedule/staged-01/labels.json) · [프레임별 실행 로그](results/tenclass-20261130-220557/execution-scene-order-interleaved/) · [전체 검출 후 SAM 실행 로그](results/tenclass-20261130-220557/execution-scene-order-staged/)
- nuScenes 원본 JPEG·LiDAR, 원본 픽셀이 들어간 시각화·중간 상태·기존 압축 사본, 모델 가중치와 기기별 엔진 바이너리는 로컬에 둔다. 원본 실험의 체크섬 기록에는 로컬 전용 파일도 남아 있다. 다운로드한 결과는 해당 원본 없이 열어 두 스케줄의 라벨과 로그를 비교할 수 있다.
