# 한 프레임의 GPU 전처리·서빙 실측

RTX 5060 Ti 한 장에서 scene-0061 첫 프레임의 카메라 6장과 열 프롬프트를 사용했다. 모든 경로가 동일한 특징 공유 TensorRT 혼합 FP16 엔진을 사용한다. 3D 생성에는 해당 프레임의 LiDAR 한 스윕을 사용했다.

| 설정 | JPEG→2D 중앙값(초) | 실제 3D 저장까지(초) | 2D / 3D 개수 | GT 일치 / 오검출 / 누락(2m) |
|---|---:|---:|---:|---:|
| HF reference | 6.823 | 22.148 | 45 / 24 | 17 / 3 / 16 |
| Cached GPU mask | 6.567 | 22.309 | 45 / 24 | 17 / 3 / 16 |
| DALI + TensorRT | 6.412 | 23.234 | 47 / 25 | 17 / 4 / 16 |
| Triton ensemble | 6.446 | 21.363 | 47 / 25 | 17 / 4 / 16 |

JPEG→2D는 디스크에서 미리 읽은 JPEG 바이트에서 시작한다. 세 로컬 경로는 각 1회 예열 후 측정 순서를 순환해 세 번씩 쟀다. Triton 수치는 루프백 HTTP 직렬화·전송·응답 해석까지 포함한다. 3D는 검출기 예열 후 설정당 한 번씩 실제 러너를 호출했다. DALI·Triton 통합 러너에서는 기존 SAM용 이미지 로딩에 더해 JPEG를 다시 읽는 시간도 포함한다. Triton 서비스는 이미 준비된 상태다. 네 설정 모두 독립 리플레이와 통합 실행에서 각자의 3D 출력이 일치했다.

마스크 전용 경로는 패딩 없는 입력 크기를 확인하고 GPU에서 값 1인 마스크를 재사용한다. 6장당 45.76 MiB 마스크의 CPU 생성과 전송이 생략된다. DALI는 JPEG 디코더의 mixed 백엔드와 GPU 리사이즈·정규화를 사용하며 GPU 출력 메모리를 TensorRT 입력에 직접 바인딩한다. 현재 로컬 환경에서 두 Python 모델 프로세스 사이의 큰 GPU 텐서 전달은 CUDA IPC 오류가 발생했다. 실측한 Triton Ensemble은 첫 단계에서 JPEG 6장을 묶고 두 번째 GPU 단계에서 DALI와 TensorRT를 함께 실행한다. 서버 로그에서 DALI 픽셀 텐서와 TensorRT 입력 바인딩의 GPU 주소가 같은지 확인했다. 압축된 JPEG의 HTTP·프로세스 간 전송과 최종 응답 생성도 발생한다.

기본 로컬 분리형 TensorRT 러너에는 마스크 재사용을 적용했다. 마스크 전용 설정은 기존 검출의 2D 박스·점수·순서 및 3D 박스·트랙 ID를 보존했다. DALI와 Triton은 서로 동일한 최종 3D 출력을 냈으며 기존 24개와 형상이 같은 박스 외에 보행자 오검출 1개가 추가됐다. 이 한 프레임에서 누락 수는 네 방식 모두 16개였다. 단일 통합 측정값의 차이에는 SAM 초기화와 시스템 변동도 포함된다.

![전처리별 지연](latency.png)

## 초당 처리량과 응답 시간

요청 1건은 여섯 JPEG의 10종 2D 검출이다. 각 동시성에서 같은 프레임을 12회 요청하고 반환값을 확인했다. RPS는 완료 수를 전체 경과 시간으로 나눴다. p95는 이 12회에서 구한 표본 백분위수다.

| 동시 요청 | 완료 RPS | p50(초) | p95(초) |
|---:|---:|---:|---:|
| 1 | 0.153 | 6.55 | 6.64 |
| 2 | 0.155 | 12.84 | 13.00 |
| 4 | 0.153 | 26.18 | 26.29 |

![동시성별 latency와 RPS](latency-rps.png)

[GT 클래스별 CSV](gt/gt-by-class-2m.csv) · [3D 박스 차이](quality.json) · [서버 부하 원시 기록](server/load.json)

## 실행 환경

실험용 볼륨에 설치한 NVIDIA DALI 2.4.0, NVIDIA PyTriton 0.7.0의 Triton Server 2.51.0, 기존 TensorRT 11.4.0.106 엔진을 사용했다. Triton은 컨테이너 루프백에서만 실행했다. 로컬 실행용 모델 저장소는 ensemble, DALI와 TensorRT 직접 경로는 prep_offload.py, 루프백 서버와 부하 측정은 prep_server.py에 있다. [NVIDIA DALI](https://docs.nvidia.com/deeplearning/dali/user-guide/docs/installation.html) · [NVIDIA Triton Python backend](https://github.com/triton-inference-server/python_backend)
