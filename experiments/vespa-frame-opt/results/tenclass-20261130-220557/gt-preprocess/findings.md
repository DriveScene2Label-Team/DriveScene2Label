# scene-0061 첫 프레임의 정답 대조와 전처리 비용

nuScenes mini의 첫 키프레임 `ca9a282c9e77460f8360f564131a8af5`에서 기존 백본 재사용, TensorRT 배치 6, 배치 6과 특징 공유, 특징 공유와 혼합 FP16의 실제 러너 출력 네 개를 평가했다. 한 장면의 개별 프레임을 진단한 결과다.

## 정답 대조

nuScenes devkit 1.2.0의 10종 매핑과 `detection_cvpr_2019` 평가 필터를 적용했다. 원본 주석 69개 중 평가 클래스에 해당하는 박스는 68개였고, 클래스별 거리·센서 포인트·자전거 거치대 필터를 거친 정답은 33개였다. 각 설정의 출력 24개 중 평가에 포함된 예측은 20개였다. 같은 클래스에서 아직 대응되지 않은 가장 가까운 정답을 예측 신뢰도 순으로 골랐다. 아래 수치는 네 설정에서 동일했다. [devkit 평가 방식](https://github.com/nutonomy/nuscenes-devkit/blob/master/python-sdk/nuscenes/eval/detection/README.md)

| 수평 중심 거리 기준 | 일치 | 오검출 | 누락 | 정밀도 | 재현율 |
|---|---:|---:|---:|---:|---:|
| 0.5 m 미만 | 15 | 5 | 18 | 75.0% | 45.5% |
| 1 m 미만 | 17 | 3 | 16 | 85.0% | 51.5% |
| 2 m 미만 | 17 | 3 | 16 | 85.0% | 51.5% |
| 4 m 미만 | 18 | 2 | 15 | 90.0% | 54.5% |

2 m 기준에서 일치한 17개는 평균 수평 중심 오차가 0.337 m였다. 방호벽은 정답 14개 중 2개를 찾았고 트럭은 2개 모두 놓쳤다. 자동차는 4개 전부, 보행자는 10개 중 9개를 찾았다. 오검출 3개는 방호벽 2개, 트레일러 1개였다. [클래스별 건수](gt-by-class-2m.csv) · [설정·거리별 전체 수치](gt-thresholds.csv)

![정답과 혼합 FP16 예측의 평면 비교](gt-vs-fp16.png)

## CPU 전처리와 GPU 이관

기존 혼합 FP16 검출 3회에서 전체 검출 중앙값은 6.694초, CPU 이미지·텍스트 준비는 0.363초, CUDA 이벤트로 잰 엔진 실행은 6.240초였다. 디코딩은 이 검출 타이머 밖에서 수행했다. 별도 CPU 측정에서는 메모리에 올린 JPEG 6장 디코딩이 0.016초, 이미지 배치 준비가 0.269초, 텍스트 준비가 0.001초였다(1회 예열 후 5회 중앙값). GPU 검출을 다시 세 번 실행했을 때 프로세스의 평균 CPU 사용량 중앙값은 가용 8개 CPU 중 1.00개 분량인 12.53%였다. 드라이버에서 소비한 CPU 시간도 포함한다. [원래 검출 로그](../trt-split-fp16/events.jsonl) · [CPU 구간 측정](host-preprocess.json) · [검출 중 CPU 측정](detector-cpu.json)

이 프레임의 픽셀 텐서와 마스크 합계는 114.41 MiB다. 그중 45.76 MiB인 마스크의 모든 값이 1이어서, 같은 입력 형태와 패딩 조건을 확인한 경우 GPU에 한 번 생성해 재사용할 수 있다. 다음 후보는 기존 BGR 입력을 유지하고 TensorRT 앞에서 리사이즈·정규화하거나, DALI가 JPEG 배치부터 처리해 같은 GPU의 TensorRT 입력으로 전달하는 구성이다. DALI 경로는 원본 이미지를 사용하는 SAM의 복사·재디코딩 시간도 전체 러너 측정에 포함해야 한다. Triton Ensemble은 이 경로를 하나의 API 요청으로 묶을 수 있다. 실제 버퍼 복사 여부는 백엔드·장치·레이아웃 경계를 프로파일링해 확인한다. 현재 로컬 실험 이미지는 DALI와 Triton Inference Server가 설치되기 전 상태다. [NVIDIA DALI 백엔드](https://github.com/triton-inference-server/dali_backend) · [Triton Ensemble](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/architecture.html)
