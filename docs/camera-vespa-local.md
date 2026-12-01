# 단일 GPU의 VESPA 8class 실행

`scripts/camera-vespa-local.sh`는 저장된 AI Docker 이미지로 VESPA 전용 API를 기동한다. Spring의 `POST /auto-label` 요청은 기존 `VespaService`를 통해 실제 추론을 실행하고 결과 스키마와 프레임 토큰을 검증한다. `GET /capabilities`는 데이터셋별 준비 상태를 제공한다. UniDepth와 DROID-SLAM의 워커 및 VESPA가 같은 `GPU_DEVICE_LOCK`을 사용해야 세 모델이 차례로 실행된다.

### 로컬 기동

Linux 또는 WSL2에서 GPU를 사용할 수 있는 Docker, Git, `systemd-socket-activate`, `systemd-socket-proxyd`, `flock`과 `curl`이 필요하다. 기존 AI 이미지는 VESPA 커밋 `acb2b6e8683363795528f049fe0444ef9f3efdb9` 및 배포 패치 0001·0002가 적용된 이미지여야 한다. `VESPA_MODEL_VOLUME`에는 Grounding DINO, SAM 및 DINOv2 모델이 있어야 한다.

```bash
export CAMERA_INGEST_ROOT=/var/tmp/ds2l-camera-service
export UPLOAD_ROOT=/mnt/c/Users/User/Documents/Codex/DriveScene2Label-local/uploads
export VESPA_OUTPUT_ROOT=/mnt/c/Users/User/Documents/Codex/DriveScene2Label-local/vespa-runs
export VESPA_DATA_ROOT=/home/hyuksu/Cap_Project_Data/v1.0-mini
export VESPA_DATASET_VERSION=v1.0-mini
export VESPA_IMAGE=drivescene-hybrid-ai-server:latest
export VESPA_MODEL_VOLUME=demo_model_cache
bash scripts/camera-vespa-local.sh start
bash scripts/camera-vespa-local.sh status
```

`UPLOAD_ROOT`는 Spring의 업로드 디렉터리와 같은 경로여야 한다. AI는 이 경로를 읽기 전용으로 마운트한다. `VESPA_OUTPUT_ROOT`에는 각 실행의 결과 JSON, 센서 구성과 수정본 재처리에 필요한 rigid 상태가 기록된다. `VESPA_DATA_ROOT`와 `VESPA_DATASET_VERSION`은 기본 참조 데이터셋이며, 업로드 작업은 Spring이 전달하는 데이터셋 키·버전으로 해당 폴더를 선택한다.

Spring에는 `AI_SERVER_BASE_URL=http://127.0.0.1:18793` 및 `AUTO_LABEL_WORKER_ENABLED=true`를 설정한다. 포트를 바꾸려면 `CAMERA_VESPA_PORT`와 Spring 설정의 포트를 같이 바꾼다. 준비 상태는 `curl -fsS http://127.0.0.1:18793/health`로 확인한다. 운영 데이터와 모델 디렉터리를 유지하면서 이 API를 종료하는 명령은 `bash scripts/camera-vespa-local.sh stop`이다.

### 메모리 제한과 이미지 호환성

조밀한 카메라 점군의 프레임 간 추적은 점 쌍을 작은 블록으로 계산한다. 원래 투표 구간, 거리 임곗값, 클래스와 8class 파라미터를 유지한다. `ai-server/vespa-patches/0003-bounded-dense-tracking.patch`는 새 이미지의 기존 `apply.sh` 빌드 과정에 포함된다. 위 기동 스크립트는 기존 이미지에서 해당 소스만 임시 디렉터리로 읽은 뒤 같은 패치를 적용하고 두 파일을 읽기 전용으로 마운트한다. 이미 패치가 적용된 이미지면 일치 여부를 확인한다.

컨테이너 메모리는 기본 15GiB이고 스왑 추가 할당은 0이다. `VESPA_MEMORY_LIMIT`로 호스트에 맞춰 조정할 수 있다. 컨테이너의 네트워크는 끄고, WSL의 루프백 포트에서 Unix 소켓으로 요청을 전달한다. `CAMERA_VESPA_STATE` 기본 경로는 `$CAMERA_INGEST_ROOT/vespa-service`이며 Unix 소켓을 지원하는 Linux 파일시스템에 둔다.
