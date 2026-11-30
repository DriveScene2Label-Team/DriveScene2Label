# VESPA 10종 자동 라벨링의 검출 시간 단축

2026년 11월 30일 · nuScenes mini · scene-0061 첫 키프레임

**로컬 서빙의 기본 검출 모드로 `backbone`을 선택했다.** 카메라 6장에 10종 프롬프트를 적용할 때 Grounding DINO의 검출 시간 중앙값은 26.879초에서 19.757초로 **7.121초(26.49%)** 줄었다. 세 번 모두 기존 검출 45개의 클래스·점수·픽셀 좌표·순서가 일치했다. 실제 HTTP 요청에서도 최종 3D 박스 24개가 기준 결과와 같은 순서와 형상으로 반환됐다. [반복별 측정](artifacts/vision-final/runs.csv) · [HTTP 결과](artifacts/serving-http/summary.json)

## 어떤 연산을 줄였나

11월 24일에는 기존 8종과 개선된 10종 VESPA를 동일한 두 씬에서 각각 한 번 실행했다. scene-0061(39프레임)의 전체 시간은 1,885.5초에서 2,564.5초로, scene-1077(41프레임)은 1,666.4초에서 2,024.0초로 늘었다. 첫 씬에서 검출·분할만 1,455.7초에서 2,095.0초로 늘었다. 새 버전은 방호벽과 교통 콘을 검출하고, 시간에 따른 객체 연결과 rigid 상태 캐시 저장까지 수행했다. 여러 기능이 함께 달라져 각 기능의 기여분은 이 비교만으로 분리하기 어렵다. [이전 씬별 단계 측정](artifacts/history-2026-11-24/comparison.csv)

이번에는 두 경로 모두 **같은 10종**을 검출하게 고정했다. 기존 `reuse` 경로는 한 이미지의 전처리를 재사용하지만, 프롬프트마다 같은 픽셀을 백본에 다시 넣는다. 카메라 6장 × 프롬프트 10개로 이미지 특징을 60번 추출한다. 가설은 이미지에만 의존하는 이 연산을 카메라당 한 번으로 줄여도 각 프롬프트의 검출 결과는 같다는 것이다. `backbone`은 한 이미지에서 얻은 특징과 위치 임베딩을 그 이미지의 열 프롬프트에만 전달한다. 카메라 이미지 한 장의 검출 호출이 끝나면 캐시의 수명도 끝난다. 텍스트와 이미지를 결합하는 이후 연산은 각 프롬프트마다 실행한다. [서빙 구현](../../../ai-server/services/grounding_runtime.py)

## 실험 조건과 10종 검출 결과

입력은 `scene-0061`의 첫 샘플 `ca9a282c9e77460f8360f564131a8af5`에 속한 카메라 6장과 LiDAR 1스윕(34,688점)이다. 2D 검출에는 카메라만 썼다. GPU는 RTX 5060 Ti, PyTorch는 2.14.1+cu130, Transformers는 4.49.0이다. Grounding DINO base의 같은 가중치와 FP32, 프롬프트당 배치 1, 점수 임계값 0.3을 유지했다. 각 경로를 이미지 한 장으로 예열하고, 여섯 장 전체를 세 번 측정하며 두 경로의 실행 순서를 교차했다. 검출 시간에는 모델 로딩과 JPEG 디코딩을 제외했다. [센서·가중치·프롬프트 목록](artifacts/vision-final/manifest.json)

| 같은 10종에 적용한 설정 | 6장 검출 1·2·3회(초) | 중앙값(초) | 전체 모델 / 백본 실연산 | 박스/회 | PyTorch 할당 / 예약 최대(MiB) |
|---|---|---:|---:|---:|---:|
| 기존 `reuse` | 26.662 · 26.879 · 27.222 | 26.879 | 60 / 60 | 45 | 2,207.22 / 2,496 |
| **채택 `backbone`** | 19.757 · 19.623 · 20.103 | **19.757** | **60 / 6** | 45 | 2,207.22 / 2,496 |

최적화로 이미지 특징 추출을 54회 줄였다. 여섯 카메라에서 반복마다 45/45개가 일치했고 누락·추가는 0개, 최소 IoU는 1.0, 최대 점수 차이는 0이었다. 이는 기존 모델의 출력 재현성을 측정한 값이다. 10종 비교 전체에서 GPU 메모리 관측 최대는 3,096 MiB였다. 장치 전체 메모리는 2초 간격 표본이라 짧은 피크를 놓칠 수 있다. PyTorch 할당·예약 최대는 각 검출 구간에서 allocator가 기록했으며 두 설정 모두 세 번 같은 값이었다. [정합성 결과](artifacts/vision-final/summary.json) · [장치 전체 시계열](artifacts/dino-final-execution/gpu.csv)

![카메라 6장의 10종 검출 시간과 반복별 결과](artifacts/vision-final/graphs/detector_pairs.png)

## 차량 한 종류에서는 어떤 배치가 빨랐나

별도 실험에서는 프롬프트를 `car.` 하나로 고정하고, TensorRT 한 번에 입력할 카메라 수를 바꿨다. 같은 여섯 개의 전처리된 입력으로 호스트→GPU 복사, 추론, GPU→호스트 복사까지 동기화해 측정했다. 각 설정은 자체 GPU 프로세스에서 1회 예열 후 3회 연속 측정했다. 엔진 빌드·이미지 전처리·최종 박스 후처리는 타이머 밖이다. 호스트 출력 버퍼는 PyTorch에서 측정 전, TensorRT에서는 측정 중에 준비했다. [동일 입력 비교](artifacts/torch-car/summary.json)

| 차량 전용 설정 | 6장 호출 수 | 시간 중앙값(초) | GPU 전체 관측 최대(MiB, 2초 간격) | PyTorch 할당 / 예약 최대(MiB) | 매칭 / 누락 / 추가 | 최소 IoU | 최대 점수 차 |
|---|---:|---:|---:|---:|---:|---:|---:|
| PyTorch FP32 B1 | 6 | 2.537 | 3,439¹ | 2,204.05 / 2,826 | 6 / 0 / 0 | 1.000000 | 0 |
| TensorRT B1 | 6 | 1.308 | 2,218 | 20.52 / 34 | 6 / 0 / 0 | 0.999643 | 0.003326 |
| TensorRT B2 | 3 | 1.336 | 2,853 | 40.67 / 62 | 6 / 0 / 0 | 0.999639 | 0.003000 |
| TensorRT B3 | 2 | 1.319 | 3,591 | 59.89 / 82 | 6 / 0 / 0 | 0.999635 | 0.002998 |
| **TensorRT B6** | **1** | **1.175** | 5,497 | 120.00 / 138 | 6 / 0 / 0 | 0.999637 | 0.002960 |

¹ PyTorch 수치는 차량 전용 측정 프로세스 전체, TensorRT 수치는 배치별 측정 단계에서 관측한 장치 전체 최대다. TensorRT 엔진 내부 메모리는 PyTorch 할당·예약 열에 집계되지 않는다. [배치별 측정·VRAM·품질](artifacts/trt/summary.json) · [PyTorch 장치 시계열](artifacts/torch-car/execution/gpu.csv)

**차량 전용 최저 지연은 B6**였다. PyTorch B1보다 2.16배 빨랐고, 엔진 빌드는 작업공간 2 GiB에서 실패한 뒤 4 GiB로 재시도해 성공했다. 4 GiB는 빌더의 작업공간 상한이며, 실제 추론 단계의 장치 전체 관측 최대는 5,497 MiB였다. 네 배치 모두 최종 자동차 6개를 찾았지만 원시 logits·박스 텐서는 PyTorch와 설정한 허용오차(`rtol=1e-4`, `atol=1e-5`)를 넘었다. 이 엔진은 자동차 한 프롬프트로만 검증했으므로, 나머지 아홉 프롬프트와 최종 3D 출력까지 검증한 10종 `backbone`을 서빙에 적용했다. [빌드 기록](artifacts/trt/stages.json) · [박스와 원시 텐서 비교](artifacts/trt/quality.json)

![같은 차량 프롬프트에서 여섯 카메라를 처리한 시간](artifacts/torch-car/graphs/car_latency.png)

## 실제 3D와 HTTP까지 확인한 결과

| 검증 경로 | 실측 | 확인한 출력 |
|---|---:|---|
| 실제 서빙 검출 어댑터, 예열 후 각 1회 | `reuse` 28.799초 → `backbone` 19.921초 | 2D 박스 45개 일치, 모델 호출 60회 유지, 실제 백본 추출 60 → 6회 |
| 저장한 2D 검출 → SAM → LiDAR → 3D | 16.550초 | 고유 입력 1세트에서 3D 박스 24개 생성. SAM 마스크 11.302초, DINOv2 특징 계산 4.356초 |
| 변경한 로컬 서빙 러너 전체, rigid 적용 | 36.787초 | 3D 박스 24개의 순서·중심·크기·회전 일치. 트랙 ID 유효성, rigid 캐시 13,430,310바이트와 SHA-256 확인 |
| 개발 작업본의 실제 FastAPI `POST /auto-label` | HTTP 200 · 41.214초 | 로컬 서브프로세스에서 기본 `backbone` 실행. 여섯 카메라 2D 45개, 3D 24개, 반환 파일 체크섬 일치 |
| 최신 release-version 기반의 GitHub 게시 소스에서 HTTP 재실행 | HTTP 200 · 52.458초 | 트랙 ID를 포함한 24개 박스 전체와 반환 파일 SHA-256이 개발 작업본과 일치. [독립 검증](artifacts/serving-http-release/summary.json) |

두 HTTP 시간은 각 체크아웃에서 한 번씩 요청한 검증 기록이다. 검출 속도의 판단에는 앞서 같은 모델에서 교차 측정한 3회 중앙값을 썼다.

리플레이에서는 PIL과 OpenCV로 디코딩한 여섯 RGB 이미지의 픽셀 해시가 각각 일치했고, 두 설정의 3회씩 모두 같은 2D 입력을 만들었다. 여섯 결과가 하나의 실제 후속 연산을 공유했으며, 별도로 실행한 서빙 러너와 HTTP 요청에서 3D 형상을 다시 대조했다. 최종 박스는 보행자 11, 자동차 5, 방호벽 4, 교통 콘 2, 버스 1, 트레일러 1개다. [3D 단계별 결과](artifacts/replay-3d/summary.json) · [서빙 어댑터](artifacts/serving-smoke/summary.json) · [rigid 러너 확인](artifacts/serving-runner/runner-check.json)

![월드 좌표에서 본 최종 3D 박스 24개의 중심과 방향](artifacts/replay-3d/graphs/world-boxes.png)

개발 작업본의 검출·워커·런타임·HTTP 래퍼 회귀 테스트는 24개와 하위 테스트 2개가 통과했다. 별도 릴리스 체크아웃의 테스트 묶음은 22개와 하위 테스트 2개가 통과했다. [개발 작업본 테스트](artifacts/serving-tests-final/all-after-fix/stdout.log) · [릴리스 체크아웃 테스트](artifacts/serving-tests-release/stdout.log)

## 재현과 설정 복구

1. nuScenes v1.0-mini에서 위 샘플의 센서 파일 7개를 준비하고 매니페스트의 SHA-256과 대조한다. 동일한 GPU 환경에서 지정한 Grounding DINO 모델 커밋, `p_final.yaml` 해시, 시드 42를 사용한다. [매니페스트](artifacts/vision-final/manifest.json)
2. 10종 검출은 각 모드를 예열한 뒤 6장 전체를 3회 교차 실행한다. 이번 측정에서는 `vision-final`의 반복별 결과를 사용했다. 3D와 HTTP는 같은 샘플 하나만 보이도록 메타데이터를 구성하고 `remove_ground.acc_M=0`으로 이웃 스윕을 제외한다. HTTP는 격리된 Uvicorn과 로컬 GPU 서브프로세스에서 검증했다. [원시 검출 로그](artifacts/vision-final/events.jsonl) · [HTTP 입력·검증 범위](artifacts/serving-http/summary.json)
3. 로컬 러너와 기본·hybrid Compose의 기본값은 `VESPA_GROUNDING_PREPROCESS=backbone`이다. 기존 이미지 전처리 재사용 경로는 `VESPA_GROUNDING_PREPROCESS=reuse`, 초기 프롬프트별 전처리 경로는 `VESPA_GROUNDING_PREPROCESS=baseline`으로 복구한다. Compose에서는 선택한 값을 설정하고 `ai-server` 컨테이너를 재생성하면 적용된다. 배치 B6와 빌드 작업공간은 별도 TensorRT 실험 조건이다. [기본 Compose](../../../compose.yml) · [hybrid Compose](../../../compose.hybrid.yml) · [러너 옵션](../../../ai-server/services/vespa_runner.py)

**평가 범위는 한 키프레임이다.** 여기서 측정한 26.49%는 10종 2D 검출 구간의 절감률이다. 전체 씬의 처리 시간·정답 기준 mAP·시간축 추적 품질·동시 요청 처리량과 외부 배포 지연은 별도 측정이 필요하다.
