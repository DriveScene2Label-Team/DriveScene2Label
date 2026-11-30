# scene-0061 전체 씬의 실행 순서 비교

RTX 5060 Ti 한 장에서 39개 키프레임, 카메라 234장과 10개 클래스에 동일한 TensorRT 배치 6·이미지 특징 공유·혼합 FP16·GPU 입력 마스크 재사용을 적용했다. 각 실행은 새로운 프로세스와 빈 VESPA 중간 캐시에서 시작했다. VESPA 러너의 데이터 로딩부터 3D 결과와 수정용 상태 저장까지 측정했으며 앞선 Docker 시작과 공통 Python 모듈 import는 제외했다.

| 처리 순서 | 전체 시간 | 장치 VRAM 표본 최대 | 3D 박스 | GT 일치 / 오검출 / 누락 | 10종 mAP |
|---|---:|---:|---:|---:|---:|
| 프레임별 검출·SAM | 17.53분 | 10.83 GiB | 1306 | 852 / 361 / 1458 | 15.55% |
| 씬 전체 검출 후 SAM | 16.95분 | 10.42 GiB | 1306 | 852 / 361 / 1458 | 15.55% |

씬 전체를 먼저 검출한 방식은 프레임별 실행보다 34.7초 덜 걸렸다. 각 방식 한 번의 관측값이다. 카메라 처리 순서와 VRAM 활용을 함께 바꿨고, 공용 디스크 캐시와 GPU의 다른 작업은 통제하지 않았다.

새 방식은 검출 전에 39개 프레임의 전처리된 카메라 입력 2.61 GiB를 GPU에 올렸다. 검출 엔진을 해제한 뒤 유효한 검출이 있는 카메라 233장의 SAM 입력 2.73 GiB를 GPU에 준비했다. 기존 윤곽 정리 후 이진 마스크를 GPU에서 침식하고 1비트로 압축해 총 404.8 MiB를 보관했다. LiDAR 점의 카메라 좌표는 기존 코드로 계산하고 해당 위치가 물체 안인지 GPU에서 조회했다. 기존 CPU 윤곽 정리·3D 박스 계산·캐시 파일 기록도 실행했다. VRAM 사용량은 다른 프로세스를 포함한 장치 전체의 약 2초 간격 표본이다.

두 방식의 39개 프레임 중 2D 검출이 다른 프레임 0개, SAM 마스크·순서·점수가 다른 프레임 0개, 트랙 ID를 포함한 최종 3D 결과가 다른 프레임 0개였다. GT 2310개를 nuScenes 평가 필터와 클래스별 수평 중심거리 2 m 미만 기준으로 대조했다. mAP는 nuScenes의 4개 거리 기준을 적용한 단일 씬 진단 수치다.

![씬 전체 측정값](schedule-comparison.png)

![두 방식의 GPU 사용률과 VRAM](gpu-timeline.png)

[기존 3D 라벨](../interleaved-01/labels.json) · [새 방식 3D 라벨](../staged-01/labels.json) · [상세 비교](comparison.json) · [측정 표](comparison.csv)

## 같은 씬 재실행

프로젝트 루트에서 아래 PowerShell 명령을 실행하면 로컬 전체 씬 러너가 기본값인 staged 모드를 사용한다. 프레임별 방식을 실행할 때는 스크립트 경로 다음에 interleaved를 명시한다. 이름은 실행마다 새로 만든다.

```powershell
$runLabel = "scene-" + (Get-Date -Format "yyyyMMdd-HHmmss")
python -B experiments/vespa-frame-opt/tenclass/run_local.py --image sha256:b61b44a541b251dca8ec2ed3608f086f1cda3c9abc7a291676d35b7c7e593178 $runLabel /bench/tenclass/scene_schedule.py $runLabel
```
