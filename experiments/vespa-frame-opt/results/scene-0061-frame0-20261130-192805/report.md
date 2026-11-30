# VESPA 단일 키프레임 최적화 실험

nuScenes mini의 scene-0061 첫 키프레임을 사용했다. 카메라 여섯 장과 LIDAR_TOP 한 스윕(34,688개 포인트)이 입력이다. 샘플 토큰은 `ca9a282c9e77460f8360f564131a8af5`이다.

측정 장비는 NVIDIA GeForce RTX 5060 Ti이다. Grounding DINO 가중치는 FP32이며 모델 리비전은 `12bdfa3120f3e7ec7b434d90674b3396eccf88eb`이다. 단일 프레임에서 검출 재현성과 실행 비용을 비교했다.

## Grounding DINO 10개 클래스

여섯 카메라의 검출 시간 중앙값이 **26.88초 → 19.76초**로 줄었다. 절감 시간은 7.12초(26.49%)다. 각 방식을 한 장으로 예열한 뒤 같은 입력으로 세 번 측정했고 실행 순서를 교차했다. 모델 로딩과 JPEG 디코딩은 측정 경계 밖이다.

| 방식 | 6장 검출 시간 중앙값 | 백본 실행 | 전체 모델 호출 | PyTorch 최대 할당 메모리 중앙값 |
|---|---:|---:|---:|---:|
| 이미지 전처리 재사용 | 26.88초 | 60회 | 60회 | 2,207.22 MiB |
| 전처리와 백본 출력 재사용 | 19.76초 | 6회 | 60회 | 2,207.22 MiB |

기준 검출은 프레임당 45개다. 3회 전체의 같은 클래스·카메라 박스 매칭 수는 135개, 누락 0개, 추가 0개였다. 최소 IoU 1.000000, 최대 절대 점수 차이 0.000000.

[검출 비교 그래프](vision-final/graphs/detector_pairs.png) · [GPU 시계열](vision-final/graphs/device-telemetry.png) · [반복별 CSV](vision-final/runs.csv) · [카메라별 원시 박스와 측정 로그](vision-final/events.jsonl)

## TensorRT 카메라 배치

여섯 카메라에 한 프롬프트 `car.`를 사용했다. 준비된 호스트 입력을 GPU로 복사한 시점부터 추론 결과를 호스트로 다시 가져오는 구간을 측정했다. 표의 배치는 한 번의 엔진 호출로 처리한 카메라 수다. 배치별 1회 예열 후 3회의 중앙값을 사용했다. 엔진 빌드와 이미지 전처리는 별도다.

| 배치 | 6장 시간 중앙값 | 6장당 엔진 호출 | PyTorch 기준 매칭·누락·추가 | 최소 IoU | 최대 점수 차이 | 원시 출력 허용오차 통과 |
|---|---:|---:|---|---:|---:|---|
| 1 | 1.308초 | 6회 | 6 · 0 · 0 | 0.999643 | 0.003326 | 미통과 |
| 2 | 1.336초 | 3회 | 6 · 0 · 0 | 0.999639 | 0.003000 | 미통과 |
| 3 | 1.319초 | 2회 | 6 · 0 · 0 | 0.999635 | 0.002998 | 미통과 |
| 6 | 1.175초 | 1회 | 6 · 0 · 0 | 0.999637 | 0.002960 | 미통과 |

실측한 구성 중 배치 6의 중앙값이 가장 짧았다. 모든 성공한 구성에서 입력 JPEG 6개의 SHA-256이 위 10클래스 실험의 카메라별 SHA-256과 일치했다.

점수 임계값은 0.3, 검출 매칭 IoU 기준은 0.5이다. 원시 출력 비교는 logits 및 정규화된 3D 이전의 2D 박스 텐서에 rtol 1e-4, atol 1e-5를 적용했다. PyTorch allocator 수치는 TensorRT 내부 메모리를 포함하지 않는다. 장치 전체 메모리와 사용률은 별도 GPU 시계열에 있다.

[배치별 원시 시간](trt/runs.jsonl) · [출력 비교](trt/quality.json) · [빌드 단계와 종료 코드](trt/stages.json)

## 같은 프레임의 SAM과 LiDAR 3D 결과

저장된 2D 검출에서 시작해 SAM 마스크, LiDAR 재투영, 객체 병합과 박스 생성을 실행했다. 고유한 2D 입력 1개를 재생했고 기준 입력에서 **3D 박스 24개**가 나왔다. 모든 반복의 입력이 같을 때는 같은 3D 실행 결과를 연결했다. 박스는 월드 좌표계의 중심, 폭·길이·높이와 회전을 포함한다. 시간 방향 추적 및 속도 품질은 평가 범위 밖이다.

[3D 박스](./replay-3d/preprocess_reuse-1/boxes.json) · [단계별 실측과 연결 기록](./replay-3d/summary.json)

## 저장된 자료

[센서 입력 명세](input/sensor-input.json) · [데이터·가중치·설정 버전](vision-final/manifest.json) · [최종 실행 명령](dino-final-execution/invocation.json)

결과 폴더의 vision-final이 최종 검출 측정이다. vision은 위치 임베딩 목록을 캐시하는 방식을 수정하기 전의 예비 측정으로 원본 로그를 함께 보관했다. 각 execution 폴더에는 표준 출력, 오류, 실제 실행 명령, GPU 샘플이 있다. [공개 묶음과 실행·분석 코드](../../README.md)를 함께 제공한다.

이 수치는 키프레임 하나의 측정값이다. 전체 씬 처리 시간, 전체 nuScenes의 정확도, INT8·FP16 성능은 이번 결과로 추정할 수 없다.

## 서빙 코드 적용 및 검증

원본 로컬 VESPA 러너와 일반·hybrid Compose의 기본 검출 모드를 `backbone`으로 바꿨다. 각 카메라의 픽셀에서 얻은 특징을 그 카메라의 클래스 프롬프트들이 공유한다. 다음 카메라에 들어가면 다시 계산하며, 기존 `baseline` 및 `reuse` 모드도 선택할 수 있다.

실제 서빙 모델로 확인한 여섯 카메라의 검출 시간(각 1회)은 28.80초 → 19.92초다. 두 방식 모두 45개 검출값 전체가 일치했다. 실제 rigid 서빙 러너를 단일 프레임으로 끝까지 실행한 시간은 36.79초였다. 최종 3D 박스 24개의 순서·중심·크기·회전이 기준과 정확히 일치했고 트랙 ID와 상태 캐시 해시도 검증했다.

같은 자동차 프롬프트와 준비된 여섯 입력에서는 PyTorch FP32 2.537초, TensorRT 배치 6 1.175초로 2.16배 차이였다. 두 구현 모두 호스트→GPU→호스트 구간을 쟀으며 호스트 버퍼 할당 위치는 구현별로 다르다. 배치 6 엔진 빌드는 작업공간 2GiB로 실패한 뒤 4GiB로 성공했다. 검증 범위가 자동차 한 종류여서 10종 서빙에는 위의 백본 재사용을 적용했다.

[실제 서빙 모델 원시 검출](serving-smoke/events.jsonl) · [3D 러너 검증 결과](serving-runner/runner-check.json) · [자동차 전용 동일 입력 비교](torch-car/graphs/car_latency.png) · [배치 6 최초 빌드 로그](trt/b6/attempt1_2g/build.log)

## API 회귀 검증

작업 ID를 생략할 때 서버가 선택형 정수 인수에 문자열 None을 보내던 문제를 수정했다. 실제 러너가 계측하는 단계에 맞게 API 테스트용 VESPA 모형도 갱신했다.

검출·상주 워커·런타임·HTTP 래퍼 테스트의 마지막 실행 결과는 24 passed, 2 subtests passed in 23.71s이다. [테스트 출력](serving-tests-final/all-after-fix/stdout.log)

격리 환경에서 실제 HTTP POST /auto-label 요청을 보낸 결과 상태 코드 200을 받았다. 6개 카메라의 2D 박스 45개와 최종 3D 박스 24개가 기준 결과와 일치했고 반환된 파일의 체크섬도 확인했다. [HTTP 검증 기록](serving-http/summary.json)

## 그래프 파일

- 10개 클래스 검출 / detector_pairs · [PNG](vision-final/graphs/detector_pairs.png) · [SVG](vision-final/graphs/detector_pairs.svg)
- 10개 클래스 검출 / device-telemetry · [PNG](vision-final/graphs/device-telemetry.png) · [SVG](vision-final/graphs/device-telemetry.svg)
- TensorRT 배치 / gpu_memory · [PNG](trt/graphs/gpu_memory.png)
- TensorRT 배치 / quality · [PNG](trt/graphs/quality.png)
- TensorRT 배치 / six_camera_latency · [PNG](trt/graphs/six_camera_latency.png)
- 3D 단계 / device-telemetry · [PNG](replay-3d/graphs/device-telemetry.png) · [SVG](replay-3d/graphs/device-telemetry.svg)
- 3D 단계 / stage-times · [PNG](replay-3d/graphs/stage-times.png) · [SVG](replay-3d/graphs/stage-times.svg)
- 3D 단계 / world-boxes · [PNG](replay-3d/graphs/world-boxes.png) · [SVG](replay-3d/graphs/world-boxes.svg)
- 같은 입력의 PyTorch와 TensorRT 비교 / car_latency · [PNG](torch-car/graphs/car_latency.png) · [SVG](torch-car/graphs/car_latency.svg)
- 같은 입력의 PyTorch와 TensorRT 비교 / device-telemetry · [PNG](torch-car/graphs/device-telemetry.png) · [SVG](torch-car/graphs/device-telemetry.svg)
- 실제 서빙 검출 / device-telemetry · [PNG](serving-smoke/graphs/device-telemetry.png) · [SVG](serving-smoke/graphs/device-telemetry.svg)
- 실제 서빙 검출 / serving-comparison · [PNG](serving-smoke/graphs/serving-comparison.png) · [SVG](serving-smoke/graphs/serving-comparison.svg)
- 실제 3D 서빙 러너 / device-telemetry · [PNG](serving-runner/graphs/device-telemetry.png) · [SVG](serving-runner/graphs/device-telemetry.svg)
