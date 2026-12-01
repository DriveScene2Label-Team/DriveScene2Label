# 카메라 전용 변환용 GPU 환경 (UniDepth V2, DROID-SLAM)

`ingest/convert_camera_only.py`는 두 모델을 각자 Python 환경에서 subprocess로 실행한다(`ingest/gpu_runner.py`). ai-server와 VESPA 환경에는 설치하지 않는다.

| 환경 변수 | 값 |
|---|---|
| `UNIDEPTH_PYTHON` | UniDepth 환경의 python 경로 |
| `DROID_PYTHON` | DROID-SLAM 환경의 python 경로 |
| `DROID_SLAM_DIR` | DROID-SLAM 저장소 경로(`droid_slam/`, `droid.pth`가 있는 곳) |
| `DROID_WEIGHTS` | 선택. 기본값은 `$DROID_SLAM_DIR/droid.pth` |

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

## 설치 기록 (팀원 작성)

| 항목 | 값 |
|---|---|
| GPU / 드라이버 / OS(WSL) | |
| UniDepth commit, torch, CUDA | |
| DROID-SLAM commit, torch, CUDA, 라이선스 | |
| `scripts/verify_ingest_gpu.sh` 결과 | |
