# 카메라 전용 변환용 GPU 환경 (UniDepth V2, DROID-SLAM)

`ingest/convert_camera_only.py`는 두 모델을 각자 Python 환경에서 subprocess로 실행한다(`ingest/gpu_runner.py`). ai-server와 VESPA 환경에는 설치하지 않는다.

| 환경 변수 | 값 |
|---|---|
| `UNIDEPTH_PYTHON` | UniDepth 환경의 python 경로 |
| `DROID_PYTHON` | DROID-SLAM 환경의 python 경로 |
| `DROID_SLAM_DIR` | DROID-SLAM 저장소 경로(`droid_slam/`, `droid.pth`가 있는 곳) |
| `DROID_WEIGHTS` | 선택. 기본값은 `$DROID_SLAM_DIR/droid.pth` |
| `DROID_BUFFER` | 선택. DROID가 미리 할당하는 포즈 버퍼 크기. 기본값은 입력 프레임 수 + 16, 최대 1024. 224장이면 240을 할당합니다. 16개는 최종 궤적 보간용이므로 수동 지정값은 16보다 커야 합니다. |

## UniDepth 작업을 연속 처리하는 워커

`ingest.depth_session.DepthSession`은 첫 캐시 미스 때 `UNIDEPTH_PYTHON`으로 모델을 한 번 로드합니다. 한 세션의 요청은 순서대로 처리되며, 캐시 적중만 있는 요청은 모델을 새로 로드하지 않습니다. 다음 예에서 각 배치의 프레임 목록은 기존 `run_unidepth`와 같은 형식이고 작업별 출력 폴더를 따로 사용합니다.

```python
from ingest.depth_session import DepthSession

with DepthSession() as depth:
    for frames, output_dir in batches:
        depth.run(frames, output_dir)
    depth.release()  # DROID-SLAM 또는 VESPA 실행 전에 CUDA 프로세스 종료를 기다립니다.
```

`release()` 이후에도 같은 세션에서 새 요청을 처리할 수 있습니다. 다음 캐시 미스 시 프로세스를 다시 시작합니다. 워커 로그는 표준 오류로 출력됩니다. 단독 CLI는 기존 `--list`, `--out`, `--model` 인수를 사용합니다.

## RTX 50 계열(5060 Ti, 5070 Ti) 주의

- Blackwell(sm_120)은 **CUDA 12.8 이상으로 빌드된 torch**(`cu128` 이상 wheel)가 필요하다. 옛 torch나 옛 xFormers가 같이 깔리면 `no kernel image is available` 오류가 난다.
- CUDA 확장을 직접 빌드할 때는 `TORCH_CUDA_ARCH_LIST="12.0"`을 지정한다.
- WSL2에서는 Windows NVIDIA 드라이버만 설치하고, WSL 안에는 CUDA toolkit(nvcc)만 설치한다. 드라이버는 WSL 안에 설치하지 않는다.
- GPU 메모리는 16GB다. UniDepth, DROID-SLAM, VESPA, 서비스 CLIP을 동시에 올리지 말고 순서대로 실행한다.

## UniDepth V2 (CC BY-NC 4.0, 학업용만)

```bash
python3 -m venv ~/envs/unidepth && source ~/envs/unidepth/bin/activate
pip install --index-url https://download.pytorch.org/whl/cu128 torch torchvision   # 설치한 버전을 아래 표에 기록
git clone https://github.com/lpiccinelli-eth/UniDepth && cd UniDepth
pip install -e . --no-deps && pip install einops huggingface_hub timm wandb pillow numpy   # requirements.txt에서 torch·xformers는 빼고 설치
python -c "import torch; print(torch.__version__, torch.cuda.get_device_name())"
export UNIDEPTH_PYTHON=~/envs/unidepth/bin/python
```
- xFormers는 설치하지 않는다. UniDepth는 xFormers 없이도 동작한다고 README에 적혀 있다(느려질 수 있음). 설치되면 torch 버전을 바꿀 수 있다.
- `unidepth_infer.py`는 `model.infer(rgb, K)`를 먼저 시도하고, 실패하면 `Pinhole(K=...)`를 시도한다. 둘 다 실패하면 설치한 UniDepth commit의 README 예제를 보고 `infer()`를 고친다.

## DROID-SLAM (라이선스는 설치 시 저장소의 LICENSE 확인 후 기록)

```bash
python3 -m venv ~/envs/droid && source ~/envs/droid/bin/activate
pip install --index-url https://download.pytorch.org/whl/cu128 torch torchvision
pip install opencv-python-headless numpy scipy tqdm matplotlib open3d torch-scatter   # torch-scatter가 안 되면 소스 빌드
git clone --recursive https://github.com/princeton-vl/DROID-SLAM && cd DROID-SLAM
export TORCH_CUDA_ARCH_LIST="12.0"
python setup.py install            # lietorch·droid_backends CUDA 확장 빌드. 가장 막히기 쉬운 단계
# droid.pth: 저장소 README의 다운로드 링크로 받아 DROID-SLAM/ 아래에 둔다
export DROID_PYTHON=~/envs/droid/bin/python DROID_SLAM_DIR=$PWD
```
- 빌드 오류가 나면 오류 로그 마지막 50줄과 `nvcc --version`, `python -c "import torch; print(torch.__version__, torch.version.cuda)"` 출력을 남긴다.
- `droid_poses.py`는 `Droid(args).track(t, image, depth, intrinsics=...)`와 `terminate(stream)`(카메라→world [tx,ty,tz,qx,qy,qz,qw])를 쓴다. 설치한 commit에서 시그니처가 다르면 이 파일만 고친다.

## 설치 기록 (2026-12-01, scene-0061)

| 항목 | 값 |
|---|---|
| GPU / 드라이버 / OS(WSL) | NVIDIA GeForce RTX 5060 Ti 16 GB, 드라이버 610.88, WSL2 커널 6.6.114.1 |
| UniDepth commit, torch, CUDA | `8d8cfe4c7ee15297099983607febf0d4f32eb3d6`, torch 2.11.0+cu130, CUDA 13.0. ViT-L/14 모델 리비전 `52b349b514bd8b47642f67ac78cb7b5dc5c51dd9` |
| DROID-SLAM commit, torch, CUDA, 라이선스 | `2dfd39f0dcad44012ca7bbb8aa70b55edbfa9c99`, torch 2.10.0+cu128, CUDA 12.8, nvcc 12.8.93, BSD 3-Clause. lietorch의 구형 GPU 빌드 플래그를 제거하고 CUDA 확장 두 개를 sm_120으로 빌드 |
| 카메라 전용 변환 실측 | 깊이 419장, DROID-SLAM 궤적 224/224장 (버퍼 240) |
| 상주 워커 실측 | 앞/뒤 카메라 각 1장, 동일 모델 프로세스에서 각각 유효 깊이 1,440,000픽셀. 종료 직전 시스템 GPU 사용량 3,873 MiB → 종료 후 552 MiB |

## 서울 ECS 워커 실측 · 2026-12-03

| 항목 | 실행 환경 |
|---|---|
| GPU | NVIDIA L4 · 23,034 MiB · 드라이버 580.178.04 · compute capability 8.9 |
| VESPA | `acb2b6e8683363795528f049fe0444ef9f3efdb9` · torch 2.14.1+cu130 · CUDA 13.0 |
| UniDepth V2 | `8d8cfe4c7ee15297099983607febf0d4f32eb3d6` · torch 2.10.0+cu128 · CUDA 12.8 |
| DROID-SLAM | `2dfd39f0dcad44012ca7bbb8aa70b55edbfa9c99` · torch 2.10.0+cu128 · CUDA 12.8 · BSD 3-Clause |
| 운영 체크포인트 | UniDepth V2 ViT-L/14 가중치 리비전 `52b349b514bd8b47642f67ac78cb7b5dc5c51dd9` · DROID-SLAM 체크포인트 16,061,701바이트 |
| VESPA 추론 백엔드 | 서울 작업 #6에서 PyTorch 백본 재사용과 SAM 추론 모드 확인. 서빙 경로의 TensorRT 엔진 0개. [프로세스 점검 기록](../../../docs/performance/dataset-uploads-20261203/seoul-active-model-backend.json) |
| 후속 L4 검증 | TensorRT 11.4.0.106, SM 8.9, CUDA 13.0. 네 엔진을 같은 GPU에서 빌드하고 scene-0061의 첫 프레임으로 3D 박스 24개를 검증했다. [체크섬·시간](../../../docs/performance/dataset-uploads-20261203/seoul-l4-tensorrt.json) |

세 실행 환경에서 CUDA 사용 가능 여부를 확인했다. UniDepth와 DROID-SLAM 소스 리비전은 이미지 빌드 정의에 고정돼 있다. 런타임 PATH에는 nvcc가 없다. [실행 환경 로그](../../../docs/performance/dataset-uploads-20261203/seoul-gpu-runtime.json) · [이미지 빌드 정의](../../Dockerfile.camera)
