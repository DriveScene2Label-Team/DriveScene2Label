# DriveScene2Label

nuScenes 기반 **3D Auto-Labeling + 자연어 Scene Retrieval** 백엔드입니다. 카메라 이미지를 CLIP 벡터로 저장하고 자연어로 scene을 검색합니다. 선택한 scene은 VESPA로 3D pseudo-label을 생성하여 GT와 분리해 저장합니다.

## 백엔드와 VESPA 모델 서빙

아래 내용은 기본 브랜치 `release-version`에 통합된 구현과 실험 기록이다. 코드·그래프 링크는 해당 릴리스 파일을 연다. [현재 릴리스](https://github.com/DriveScene2Label-Team/DriveScene2Label/tree/release-version)

카메라 6장과 LiDAR 한 스윕이 있는 nuScenes 프레임을 예로 들면, 사용자가 검토하는 것은 최종 **3D 박스**다. Grounding DINO에서 빨라진 시간이 SAM 분할, LiDAR 처리, 저장까지 얼마나 남는지 측정했다. 검색·업로드 쪽에서는 같은 파일을 두 번 전송하거나 같은 문장에 GPU 추론을 반복하는 구간을 따로 측정했다.

### 씬을 선택하면 어떤 코드가 실행되나

| 단계 | 코드에서 하는 일 | 이 구성을 선택한 이유 |
|---|---|---|
| 검색 → 작업 접수 | CLIP이 검색 문장을 벡터로 바꾼다. 씬에서 자동 라벨링을 요청하면 Spring이 PostgreSQL에 작업을 저장하고 워커가 FastAPI의 VESPA 실행을 요청한다. [CLIP](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/clip_service.py) · [Spring 워커](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/src/main/java/com/example/demo/nuscenes/service/AutoLabelWorker.java) | 검색은 같은 문장이 반복될 수 있다. 긴 라벨링 요청은 브라우저가 닫혀도 상태를 다시 조회할 수 있어야 한다. |
| 이미지 → 2D 박스 → 마스크 | Grounding DINO가 클래스별 2D 박스를 찾는다. SAM은 그 박스를 입력받아 물체 윤곽을 분할한다. API 러너는 이미지 한 장의 백본 출력을 같은 장면의 클래스 프롬프트에 재사용한다. [서빙 러너](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/vespa_runner.py) · [특징 재사용 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/grounding_runtime.py) | 같은 사진에서 자동차와 보행자를 따로 찾아도 사진의 윤곽·질감은 같다. 텍스트에 따라 달라지는 검출 단계는 클래스마다 실행한다. |
| 마스크 + LiDAR → 3D 박스 | 카메라에 투영한 LiDAR 점과 마스크를 연결해 공간상의 박스를 추정한다. 씬 러너가 최종 라벨과 편집에 필요한 상태를 저장한다. [씬 처리 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/tenclass/scene_schedule.py) · [LiDAR 투영 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/tenclass/scene_mask_projection.py) | 2D 검출 수가 같아도 최종 3D 좌표나 트랙 ID가 달라질 수 있다. 최적화마다 최종 산출물을 대조했다. |
| 작업대 → 수정본 다운로드 | 예측 박스를 선택해 오탐을 지운 뒤 저장하면 작업별 스냅샷에 버전과 저장 시각이 남는다. v0과 수정본을 다시 열거나 JSON으로 받을 수 있다. 두 편집자가 같은 버전에서 저장하면 나중 요청에 HTTP 409를 반환한다. [편집 UI](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/frontend/src/features/inspector/LabelRevisionsPanel.tsx) · [버전 저장 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/src/main/java/com/example/demo/nuscenes/service/LabelRevisionService.java) | 데이터셋을 다시 만들 때 모델이 처음 산출한 박스와 사람이 어느 버전에서 제외한 박스를 추적할 수 있다. 버전마다 스냅샷을 보관하므로 저장량은 늘어난다. |

### VESPA가 느려진 원인과 기본 설정

처음 8종을 처리하던 버전에 방호벽·교통 콘과 후처리·편집 캐시를 추가하자, 같은 `scene-0061`이 **1,885.5초·985박스에서 2,564.5초·1,308박스**가 됐다. 기능이 동시에 바뀐 두 실행으로는 원인을 하나로 좁힐 수 없었다. 그래서 입력과 10종을 고정하고 검출기만 바꿨다. 기존 모드는 사진 전처리를 재사용해도 6장 × 10종에서 백본을 60번 호출했다. [이전 버전 비교 기록](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/docs/evidence/vespa-one-frame-2026-11-30/README.md)

**일반 API는 PyTorch `backbone`을 기본으로 쓴다.** 백본은 사진에서 특징을 추출하는 신경망 앞부분이다. 한 사진의 첫 프롬프트에서 그 결과를 보관하고 나머지 아홉 프롬프트에 전달하니 실제 백본 계산은 60회에서 6회로 줄었다. RTX 5060 Ti에서 예열 후 3회 측정한 2D 검출 중앙값은 **26.879초 → 19.757초**였다. 박스 45개의 클래스·점수·픽셀 좌표·순서가 같았고, 실제 HTTP 요청의 최종 3D 박스 24개도 순서와 형상이 일치했다. [기본 설정](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/vespa_runner.py) · [HTTP 검증 결과](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/docs/evidence/vespa-one-frame-2026-11-30/artifacts/serving-http/summary.json)

**로컬 GPU 러너는 TensorRT 배치 6 + 이미지 특징 공유 + 혼합 FP16을 사용한다.** 여섯 카메라를 한 번에 처리하고, ONNX 그래프를 이미지 공통 부분과 텍스트별 부분으로 나눴다. 선형층·합성곱에는 16비트를 쓰고 좌표 예측 등 민감한 연산에는 32비트를 유지했다. 전처리에서는 여섯 이미지에 패딩이 없을 때 GPU의 유효영역 마스크를 재사용한다. 패딩이 있는 입력은 실제 마스크를 전달한다. 이 마스크는 SAM이 예측하는 물체 윤곽과 용도가 다르다. [그래프 분리와 GPU 마스크](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/tenclass/trt_split.py) · [혼합 정밀도 변환](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/tenclass/mixed_precision.py)

| 같은 프레임 · 카메라 6장 · 10종 | 2D 검출 중앙값 | 최종 3D 저장까지 |
|---|---:|---:|
| PyTorch FP32, 백본 재사용 | 18.682초 | 33.050초 |
| TensorRT FP32, 배치 6 | 12.966초 | 28.950초 |
| 배치 6 + 이미지 특징 공유 | 8.670초 | 24.103초 |
| 특징 공유 + 혼합 FP16 | **6.694초** | **21.683초** |

이 표는 네 엔진을 같은 실행기로 다시 측정한 실험이다. 2D는 디코딩된 입력에서 예열 후 3회 중앙값, 3D는 엔진별 1회다. 네 구성 모두 최종 24개 박스의 클래스와 3D 형상이 일치했다. 혼합 FP16에서는 점수 순서가 달라져 자동차와 버스의 트랙 ID 두 개가 서로 바뀌었다. 아래 그래프는 각 구성의 최종 3D 저장까지 걸린 시간이다. [반복별 측정](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/analysis/runs.csv) · [박스와 ID 비교](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/comparison.md)

![검출 엔진별 한 프레임의 최종 3D 저장 시간](https://raw.githubusercontent.com/DriveScene2Label-Team/DriveScene2Label/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/analysis/graphs/live-runner.png)

**속도와 정답 라벨(GT)을 함께 본 선택**. 별도 전처리 비교에서 GPU 입력 마스크 재사용은 JPEG부터 2D 반환까지 **6.823초 → 6.567초**였고 GT 일치 17개·오검출 3개·누락 16개를 유지했다. DALI는 6.412초까지 줄였지만 보행자 오검출이 1개 늘었다. Triton에 동시 요청을 1개에서 4개로 늘려도 처리량은 약 0.153요청/초였고 p95 응답시간은 6.64초에서 26.29초가 됐다. 단일 GPU 로컬 러너에는 마스크 재사용을 택했다. [GT와 전처리 실험](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/prep-offload/report.md)

**전체 씬에서는 처리 순서를 바꿨다.** 같은 엔진으로 39프레임을 먼저 검출하고 엔진을 해제한 뒤 SAM을 실행했다. 프레임마다 두 모델을 번갈아 실행할 때보다 **17분 32초 → 16분 57초**로 34.72초 줄었다. 두 실행의 3D 박스 1,306개와 트랙 ID가 모두 일치했다. 거리 2m 기준 GT 일치 852개·오검출 361개·누락 1,458개, 단일 씬 mAP 15.55%와 NDS 19.77%도 같았다. 첫 프레임의 마스크를 받으려면 전체 검출이 끝날 때까지 기다려야 한다. 이 값은 한 씬에서 방식별 1회 얻었다. [프레임별 대조표](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/comparison.json) · [재현 방법과 전체 실험 묶음](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/experiments/vespa-frame-opt/README.md)

![같은 씬의 처리 순서별 시간·VRAM·GT 비교](https://raw.githubusercontent.com/DriveScene2Label-Team/DriveScene2Label/release-version/experiments/vespa-frame-opt/results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/schedule-comparison.png)

### 백엔드에서 줄인 대기 시간과 운영 비용

| 관측한 병목 | 변경한 코드와 검증 | 선택 이유와 대가 |
|---|---|---|
| S3에 올린 파일을 검증하려고 전부 다시 내려받았다. | 신규 객체는 S3가 확인한 SHA-256과 크기를 비교한다. Multipart는 파트별 합성 체크섬도 확인한다. 256 MiB 검증 중앙값 **8.765초 → 0.021초**, 검증용 다운로드 0바이트. [체크섬 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/scripts/data_catalog/s3_checksums.py) | 기존 객체에 체크섬이 없으면 전체 다운로드로 검증한다. 같은 회선에서 16 MiB 파트의 4동시 전송이 8동시보다 빨라 작업당 4개를 유지했다. |
| 데이터 목록을 열 때마다 RDS를 다시 읽고, AI 재시작 뒤 같은 검색문을 다시 추론했다. | Redis에는 목록과 재생성 가능한 CLIP 텍스트 결과를 둔다. 목록 6개의 조회 중앙값 **134.2 → 9.8 ms**. 캐시가 비었을 때 같은 요청 10개는 원본 조회 1회로 합쳐졌다. AI 재시작 후 같은 문장의 GPU 추론은 0회였다. [캐시 구현](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/result_cache.py) · [CLIP 연결 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/clip_service.py) | Redis 장애 시 원본에서 읽는다. S3 파일과 라벨 이력은 각각 S3와 PostgreSQL이 보관한다. |
| 검색과 라벨링이 한 GPU를 동시에 점유할 수 있었다. | AI 프로세스에서 한 번에 한 작업만 허용한다. 최대 8개가 5초 대기하고, 포화 시 `503 GPU_BUSY`를 받은 Spring 워커가 작업을 `PENDING`으로 되돌린다. 서로 다른 CLIP 요청 10개와 작업 재시도 경로를 검증했다. [GPU 제한](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/ai-server/services/gpu_gate.py) · [워커의 재시도](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/src/main/java/com/example/demo/nuscenes/service/AutoLabelWorker.java) | 기존 DB 작업 큐를 사용해 재시도에 별도 브로커를 운영할 필요가 없었다. 긴 VESPA 작업 중 검색은 기다릴 수 있고 이 제한은 프로세스 하나에 적용된다. |
| 작은 라벨 행을 차례로 넣는 동안 DB 왕복이 누적됐다. | 같은 TLS 연결과 임시 테이블에 라벨 JSON 512행을 넣어 `executemany`와 PostgreSQL `COPY`를 비교했다. 적재 구간 중앙값 **57.0 → 33.1 ms**. [적재 코드](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/scripts/data_catalog/ingest.py) | 데이터셋별 트랜잭션 안에서 일괄 적재한다. 측정은 방식별 2회이며 연결·외래키 검사·커밋 시간은 제외했다. |

![S3 검증·목록 조회·PostgreSQL 적재 시간의 전후 중앙값](https://raw.githubusercontent.com/DriveScene2Label-Team/DriveScene2Label/release-version/docs/evidence/backend-decisions-2026-12-01/backend-latency.png)

각 그래프의 가로축 단위는 제목에 표시했다. S3는 256 MiB 검증, 목록은 원본 조회 5회와 캐시 적중 20회, DB는 512행 적재를 비교한다. 서비스 전체 응답시간은 이 값들을 더해서 구할 수 없다. [가설·실험·선택 이유를 담은 백엔드 보고서](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/docs/backend-decisions-2026-12-01.md) · [그래프에 사용한 원자료](https://github.com/DriveScene2Label-Team/DriveScene2Label/blob/release-version/docs/evidence/backend-decisions-2026-12-01/measurements.json) · [작업대와 다운로드 사용법](https://github.com/DriveScene2Label-Team/DriveScene2Label/wiki)

- [프론트엔드 REST API 명세](README_API.md)
- [DB / VESPA 결과 스키마](docs/auto-label-result-schema.md)
- [통합 검증 및 테스트 범위](docs/integration-verification.md)
- [Docker 검증 결과와 배포 제약](docs/docker-integration.md)
- [프론트엔드 개발 기획서](docs/frontend-product-plan.md)
- [프론트 구현 체크리스트](docs/frontend-implementation-checklist.md)
- [Claude Code 구현 시작 프롬프트](docs/claude-code-frontend-prompt.md)
- [Rerun recording 계약](docs/rerun-recording.md)
- [프론트 실행·구조](frontend/README.md)
- [실제 데이터·프론트 연동 개선 기획서](docs/frontend-integration-plan.md) / [개선 체크리스트](docs/frontend-integration-checklist.md)
- [작업·recording 운영 복구 절차](docs/operations-recovery.md)
- [실제 데이터·프론트 연동 개선 기획서](docs/frontend-integration-plan.md)
- [개선 구현·실제 성공 검증 체크리스트](docs/frontend-integration-checklist.md)
- [Claude Code 연동 업데이트 프롬프트](docs/claude-code-integration-prompt.md)
- [I1/I2 구현 검토 (2026-10-06)](docs/frontend-integration-audit-2026-10-06.md)
- [Claude Code I1/I2 보완·후속 검증 프롬프트](docs/claude-code-integration-followup-prompt.md)

React 프론트는 [`frontend/`](frontend/README.md)에 있습니다(씬 탐색·검색, 6카메라 작업대, 이미지 위 GT/예측 투영, VESPA 작업, 두 씬 비교, Rerun 3D). 디자인 기준은 `docs/frontend-design/`, 저장소 개발 지침은 [CLAUDE.md](CLAUDE.md), 진행·검증 상태는 [구현 체크리스트](docs/frontend-implementation-checklist.md)를 따릅니다. 실제 nuScenes mini·GPU 환경에서의 통합 확인 범위는 체크리스트의 검증 기록에 따로 적습니다.

## 1. Architecture

```mermaid
flowchart TD
 F[React frontend - frontend/] --> C[Spring REST Controller]
 C --> S[Spring Service / Job Worker]
 S --> R[Repository]
 R --> DB[(PostgreSQL 16 + pgvector)]
 S --> A[FastAPI Router]
 A --> CLIP[CLIP Service]
 A --> V[VESPA subprocess wrapper]
 DATA[nuScenes read-only mount] --> CLIP
 DATA --> V
 V --> OUT[Final JSON + intermediate files /results]
 CLIP --> CACHE[Model cache /models]
 V --> CACHE
```

Spring은 Controller→Service→Repository 구조로 요청 검증, 데이터 저장/검색, job 상태를 관리합니다. FastAPI Router는 Spring Controller, AI Service는 추론 업무 Service에 대응합니다. FastAPI에는 DB driver/Repository가 없습니다. JSON 응답을 받은 Spring만 DB에 저장합니다.

AI 컨테이너에서 CLIP은 기본 Python, VESPA는 `/opt/vespa-env/bin/python`으로 실행합니다. 큰 PyTorch 설치는 공유하고 VESPA가 요구하는 NumPy/Transformers 등은 별도 환경으로 분리합니다. VESPA source는 Docker build 때 고정 commit을 checkout하며 upstream 파일을 수정하지 않습니다. OpenPCDet 모델 학습은 이 이미지의 대상이 아닙니다. 원본의 `np.bool` 사용은 subprocess에서만 호환 alias로 처리합니다. Python3.12 빌드 호환성을 위해 nuScenes devkit은 upstream Dockerfile의1.1.11 대신1.2.0을 사용합니다.

## 2. Tech Stack

|구분|구성|
|---|---|
|Backend|Java21, Spring Boot4.1.1, Spring Data JDBC, JdbcClient, Flyway|
|AI|Python3.12, FastAPI, PyTorch, OpenCLIP, VESPA-Direct|
|DB|PostgreSQL16, pgvector vector(768)|
|Infrastructure|Docker Engine/Desktop, Docker Compose v2|
|Dataset|nuScenes mini 또는 trainval|

정확한 Python 버전 pin은 [CLIP requirements](ai-server/requirements.txt), [VESPA requirements](ai-server/requirements-vespa.txt)를 참조합니다.

## 3. Prerequisites

- Linux 또는 Docker Desktop의 WSL2 integration 환경, Docker Compose v2.
- nuScenes 데이터의 로컬 압축 해제본. [공식 다운로드](https://www.nuscenes.org/nuscenes).
- 최초 Docker build 및 모델 다운로드에 인터넷 연결과 충분한 디스크 공간이 필요합니다. PyTorch CUDA 패키지와 Open3D가 커서 image build에 시간이 걸립니다.
- CLIP은 CUDA가 없으면 CPU로 서버 기동/추론할 수 있습니다. CPU에서는 느리고 timeout 조정이 필요할 수 있습니다.
- VESPA의 코드에도 CPU fallback이 있지만 전체 scene 처리 성능은 보장하지 않습니다. 실제 auto-label은 NVIDIA GPU 사용을 권장합니다.
- GPU 사용 시 호스트 NVIDIA 드라이버 및 Docker GPU 지원이 필요합니다. macOS 컨테이너에서는 MPS를 사용할 수 없습니다.

## 4. Dataset Setup

아래 전체 root를 마운트합니다. `v1.0-mini` metadata 디렉터리 자체를 root로 지정하지 않습니다.

```text
/path/to/nuscenes/
├── samples/             # keyframe JPG / pointcloud
├── sweeps/              # intermediate sensors
├── maps/
└── v1.0-mini/
    ├── scene.json
    ├── sample.json
    ├── sample_data.json
    ├── sample_annotation.json
    └── ...              # official complete metadata JSON set
```

Spring metadata importer는 원본 관계/경로를 검증합니다. 같은 입력의 반복 import는 건너뛰고, 변경된 metadata를 같은 dataset에 혼합하지 않습니다. 첫 실행에는 `.env`의 `NUSCENES_IMPORT_ENABLED=true`를 사용합니다. 이후 false로 바꿔도 저장된 catalog는 유지됩니다. trainval은 version 및 데이터 모두 함께 바꿔야 합니다.

## 5. 모델 / 다운로드 / Git 제외 정책

모델 가중치, 데이터셋, DB 파일, 결과 JSON/NPZ, 로그, Python venv, `.env`는 Git에 올리지 않습니다. `.gitignore`와 Docker build allowlist를 적용합니다. 기존 `embedding/fixtures/*.npz`는 작은 테스트 기준 벡터만 예외입니다.

|역할|모델/소스|다운로드 및 저장|
|---|---|---|
|CLIP|[OpenCLIP](https://github.com/mlfoundations/open_clip), ViT-L-14-quickgelu / openai|서버 시작 시 open_clip이 다운로드, `/models/huggingface`|
|VESPA source|[TUMFTM/VESPA](https://github.com/TUMFTM/VESPA), commit `acb2b6e8683363795528f049fe0444ef9f3efdb9`|Docker build에서 `/opt/vespa`에 clone|
|Grounding DINO|[IDEA-Research/grounding-dino-base](https://huggingface.co/IDEA-Research/grounding-dino-base)|첫 VESPA 사용 시 Hugging Face cache|
|SAM ViT-base|[facebook/sam-vit-base](https://huggingface.co/facebook/sam-vit-base)|첫 VESPA 사용 시 Hugging Face cache|
|DINOv2|[facebookresearch/dinov2](https://github.com/facebookresearch/dinov2), `dinov2_vitb14_reg`|torch.hub 다운로드, `/models/torch`|

각 모델/데이터의 라이선스와 사용 조건은 원본 링크를 따릅니다. VESPA 설정은 `/opt/vespa/configs/vlm/p_final.yaml`이며 실제 설정은 DINOv2 **register variant**입니다. 모델 캐시는 컨테이너 재생성 시 유지됩니다. 가중치를 이미지 layer에 굽지 않습니다. 첫 VESPA 요청에는 다운로드 시간이 포함될 수 있으므로 운영 전 사전 준비/연결 확인이 필요합니다.

## 6. Environment Variables

```bash
cp .env.example .env
# 편집기로 .env의 password와 실제 dataset 절대 경로를 설정
```

|변수|기본/의미|
|---|---|
|POSTGRES_DB / POSTGRES_USER|drivescene|
|POSTGRES_PASSWORD|반드시 개인 값으로 변경. 실제 .env는 Git 제외|
|NUSCENES_HOST_PATH|필수, 호스트의 dataset root 절대 경로|
|NUSCENES_VERSION|v1.0-mini; Spring과 VESPA에 동일 적용|
|NUSCENES_IMPORT_ENABLED|example=true, compose 기본false|
|NUSCENES_DATA_ORIGIN|UNKNOWN. import checksum과 함께 기록할 출처: 공식 원본이면 `NUSCENES`, 테스트 fixture면 `SYNTHETIC`. 이름·버전으로 추정하지 않으며 SYNTHETIC이면 VESPA 실행을 막는다|
|APP_PORT / AI_PORT|8080 / 8000, host loopback에만 공개|
|VESPA_NUM_THREADS|1, VESPA subprocess의 BLAS/OMP 스레드 수. CLIP 설정과 독립|
|VESPA_TIMEOUT_SECONDS|7200초 subprocess 상한|
|VESPA_EXECUTOR|local. `ssh`면 원격 Slurm 클러스터에서 실행 (`compose.seraph.yml`, [VESPA_Seraph.md](ai-server/VESPA_Seraph.md))|
|AI_SERVER_READ_TIMEOUT|30s, CPU CLIP 처리에 더 필요한 경우 조정|
|AUTO_LABEL_READ_TIMEOUT|7300s, VESPA timeout보다 길게|
|AUTO_LABEL_WORKER_ENABLED|true, Spring DB polling worker|
|RECORDING_TIMEOUT_SECONDS|600초, Rerun exporter subprocess 상한(ai-server)|
|RECORDING_READ_TIMEOUT|660s, Spring의 `POST /recordings` 대기. exporter 상한 이상으로|
|RECORDING_WORKER_ENABLED|true, Spring recording worker|

컨테이너 내부 고정 경로/주소: Spring DB_URL=`jdbc:postgresql://db:5432/<db>`, AI_SERVER_BASE_URL=`http://ai-server:8000`, NUSCENES_ROOT=`/data/nuscenes`, VESPA_ROOT=`/opt/vespa`, VESPA_OUTPUT_ROOT=`/results`, RECORDING_OUTPUT_ROOT(ai-server)/RECORDING_ROOT(backend)=`/recordings`, HF_HOME=`/models/huggingface`, TORCH_HOME=`/models/torch`. 호스트 localhost를 컨테이너 간 주소로 사용하지 않습니다.

## 7. Quick Start

```bash
git clone https://github.com/leehyeoksu/DriveScene2Label.git
cd DriveScene2Label
cp .env.example .env
# 실제 비밀번호와 NUSCENES_HOST_PATH를 .env에 입력하고 dataset 준비
docker compose up --build -d
docker compose ps
docker compose logs -f ai-server backend
```

기본 명령은 GPU 할당 없이 CPU로 동작합니다. NVIDIA GPU 사용:

```bash
docker compose -f compose.yml -f compose.gpu.yml up --build -d
```

DB healthy 후 backend가 기동합니다(2026-10-05부터 AI는 시작만 기다리고 health를 기다리지 않음). CLIP 다운로드·로딩 중에도 씬 목록·카메라·GT는 쓸 수 있고, 검색/VESPA/recording 준비 여부는 `GET /api/system/status`로 확인합니다. CLIP 로딩이 실패해도 AI 서버는 recording/VESPA를 계속 제공하며 `/health`는 503입니다(이전 fail-fast는 `AI_REQUIRE_CLIP=true`). AI health start period는15분입니다. 모델/네트워크가 준비되지 않으면 이 명령이 모든 기능의 readiness를 보장하지 않습니다. 준비 완료 후에는 컨테이너 재시작으로 모델을 매번 다운로드하지 않습니다.

기존 compose의 서비스명 `app`은 `backend`로 바뀌었습니다. 이전 app 컨테이너가 떠 있다면 현재 포트를 비운 뒤 실행하세요. 기존 `postgres_data` volume 이름은 유지하며 자동 삭제하지 않습니다.

## 8. Services / Volumes / Health

|서비스|호스트|내부|health|
|---|---|---|---|
|backend|127.0.0.1:8080|backend:8080|GET /api/datasets (DB 조회 포함)|
|ai-server|127.0.0.1:8000|ai-server:8000|GET /health|
|db|127.0.0.1:55433 (`DB_PORT`)|db:5432|pg_isready|

backend·ai-server·db 호스트 포트는 각각 `APP_PORT`·`AI_PORT`·`DB_PORT`(기본 8080·8000·55433)입니다. 같은 PC에서 두 번째 Compose project(`-p` 또는 `COMPOSE_PROJECT_NAME`)를 띄울 때는 세 값을 모두 바꿔야 합니다. project 이름만 바꾸면 volume은 분리되지만 포트는 충돌합니다. `docker compose up -d db backend`는 `depends_on` 때문에 제품 ai-server도 build·시작합니다. AI 없이(또는 recording 전용 하네스로) 띄우려면 `--no-deps`와 override 파일을 함께 사용합니다. 예와 검증 기록은 [Docker 통합](docs/docker-integration.md#별도-compose-project-포트-분리-2026-10-06)에 있습니다. `scripts/embed.sh`도 같은 우선순위(실행 시 `DB_PORT` → `ENV_FILE`의 값 → 55433)를 따르므로, 별도 project에서는 Compose와 같은 env 파일을 `ENV_FILE=<파일>`로 지정합니다.

|volume/mount|사용 서비스|내용|
|---|---|---|
|postgres_data|db|PostgreSQL persistent data|
|model_cache → /models|ai-server|CLIP/Hugging Face/torch hub caches|
|vespa_results → /results|ai-server|run별 최종 JSON, 로그, intermediate NPZ|
|rerun_recordings → /recordings|ai-server(rw), backend(ro)|recording별 `.rrd`, 요청 JSON, exporter 로그|
|dataset bind → /data/nuscenes:ro|backend, ai-server|동일 원본 센서/metadata 파일|

Spring은 최종 결과를 HTTP JSON으로 받으므로 `/results`를 공유하지 않습니다. DB에는 artifact storageKey/relativePath만 저장합니다. artifact download API는 아직 없습니다.

```bash
curl http://localhost:8080/api/datasets
curl http://localhost:8000/health
docker compose exec ai-server python -c 'import torch; print(torch.cuda.is_available()); print(torch.__version__)'
docker compose exec ai-server /opt/vespa-env/bin/python -c 'import sys; sys.path.insert(0,"/opt/vespa"); import main_pseudo_vlm; print("VESPA imports OK")'
```

AI health의 `vespa=configured`는 파일 경로 점검이며 모델 다운로드 완료/전체 추론 성공 의미가 아닙니다. GPU compose 파일을 사용하지 않으면 호스트에 GPU가 있어도 CUDA가 보이지 않습니다.

## 9. Main Flow

자연어 검색: camera image → Spring → FastAPI CLIP image → 768-d L2 vector → image_embedding. text → Spring → CLIP text → pgvector cosine distance `<=>` → scene별 TOP_K_AVERAGE → Scene 목록.

Auto-label: scene 선택 → Spring job PENDING → worker RUNNING → FastAPI subprocess → VESPA final JSON → Spring 검증 → predicted_annotation + artifact + job COMPLETED atomic commit. 저장 오류는 rollback 후 FAILED. 프론트엔드는 job REST polling을 사용합니다.

Rerun recording: Spring이 keyframe sample·LIDAR_TOP pose/calibration·GT·(선택) 완료 job 예측을 FastAPI `POST /recordings`로 보냄 → exporter subprocess(rerun-sdk 0.38.1)가 `/recordings/<id>-<token>/<scene>.rrd` 생성 → Spring 검증 후 READY, 브라우저는 Spring content API로 받아 Web Viewer 0.38.1에 연다. recording 실패는 VESPA job을 다시 실행하지 않는다. 계약은 [Rerun recording](docs/rerun-recording.md), exporter는 [RECORDING.md](ai-server/RECORDING.md).

## 10. API

전체 request/response/enum/error/호출 순서는 [README_API.md](README_API.md). 프론트엔드는 Spring만 호출하고 FastAPI는 내부 AI 서비스입니다.

```bash
curl -X POST http://localhost:8080/api/sensor-files/42/embedding
curl --get http://localhost:8080/api/search/scenes --data-urlencode 'q=rainy night road' --data 'k=10'
curl -X POST http://localhost:8080/api/auto-label/jobs -H 'Content-Type: application/json' -H 'Idempotency-Key: scene-run-1' -d '{"sceneToken":"REPLACE_WITH_TOKEN","datasetId":1,"classMode":8}'
curl http://localhost:8080/api/auto-label/jobs/12
curl http://localhost:8080/api/auto-label/jobs/12/results
```

ID/token은 실제 목록에서 얻은 값으로 교체합니다. 이미지가 DB에 있어도 embedding은 자동 생성되지 않으므로 검색 전에 저장 API를 호출해야 합니다. CPU inference가30초를 넘으면 `.env`의 AI_SERVER_READ_TIMEOUT을합니다.

## 11. Database

```text
dataset → scene → sample → sample_data → image_embedding
                    └── gt_annotation (GT only)
auto_label_job → auto_label_job_sample → predicted_annotation
              └── auto_label_artifact
```

토큰 FK는 dataset_id와 묶어 데이터셋 간 충돌을 방지합니다. `image_embedding` unique는 dataset/sample_data/model/preprocess, 예측 unique는 job/sample/box_index입니다. 원본 이미지는 파일에 유지하고 vector/metadata/box만 DB 저장합니다.
Flyway V1 catalog, V2 pgvector, V3 scene flags, V4 auto-label을 startup 시 적용합니다. 이미 배포된 migration을 수정하지 말고 새 migration을 추가하세요. GT와 pseudo-label 모두 world 좌표, sizeWLH, quaternionWXYZ. VESPA score1.0은 고정값입니다.

## 12. Development / Tests

프론트 (Node 20.19+ / npm, 상세는 [frontend/README.md](frontend/README.md)):

```bash
cd frontend && npm ci
API_PROXY_TARGET=http://127.0.0.1:8080 npm run dev   # /api 를 Spring으로 proxy
npm run typecheck && npm test && npm run build
npm run test:e2e                                       # route fixture 기반 UI 흐름 (실제 서버 연동 아님)
DS2L_API=http://127.0.0.1:8080 npx playwright test -c playwright.live.config.ts   # 실행 중인 Spring 대상
```

Spring 단독 (JDK21):

```bash
export DB_URL=jdbc:postgresql://localhost:55433/drivescene
export DB_USERNAME=drivescene
export DB_PASSWORD='your-local-password'
export NUSCENES_ROOT=/absolute/path/to/nuscenes
export AI_SERVER_BASE_URL=http://localhost:8000
export VESPA_DATASET_VERSION=v1.0-mini
sh gradlew bootRun
```

FastAPI 단독:

```bash
cd ai-server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
export CLIP_IMAGE_ROOT=/absolute/path/to/nuscenes
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

로컬 VESPA 환경은 [VESPA.md](ai-server/VESPA.md), 기존 batch CLI는 [offline embedding 가이드](docs/legacy-catalog-and-embedding.md)를 참조합니다. Docker에서는 Python 환경이 자동 준비됩니다.

```bash
# 실제 별도 PostgreSQL을 띄우고 제거하는 Spring 테스트
bash scripts/docker-test.sh
# AI 테스트 (fake models/subprocess; 실제 weights 불필요)
ai-server/.venv/bin/pip install pytest httpx
(cd ai-server && .venv/bin/python -m pytest -q tests)
# 실제 실행 중인 stack: CLIP 이미지 저장→검색 검증 (DB 쓰기 발생)
python3 scripts/docker-smoke.py
# 전체 scene VESPA 실행 포함; 새 job 생성, 장시간 소요
python3 scripts/docker-smoke.py --auto-label
```

## 13. Troubleshooting

- **DB 연결 실패**: docker compose ps/logs db. 컨테이너는 db:5432, 호스트는 `DB_PORT`(기본 55433). 기존 volume의 DB password는 .env 변경만으로 바뀌지 않습니다.
- **nuScenes path 오류**: host root 존재 여부, samples/sweeps/maps/version 디렉터리 확인. bind는 없는 폴더를 자동 생성하지 않습니다.
- **CLIP 다운로드 실패**: logs ai-server에서 외부 네트워크/Hugging Face 연결 확인. model_cache를 무작정 삭제하지 마세요.
- **CUDA unavailable**: GPU overlay를 사용했는지, Docker NVIDIA 지원과 드라이버 확인. CPU fallback은 정상이나 느립니다.
- **AI health 실패**: 최초 모델 로딩을 기다리고 로그 확인. startup 모델 실패 시 서버는 준비된 것처럼 응답하지 않습니다.
- **VESPA weight/path 오류**: /opt/vespa config, /models 접근, /data/nuscenes version 및 run의 execution.log 확인. 한 번에 한 worker 사용.
- **pgvector extension 실패**: 일반 postgres 대신 compose의 pgvector 이미지를 사용하고 Flyway 로그 확인.
- **job RUNNING에 머무름**: 현재 프로세스 crash 자동 복구/lease는 없습니다. 로그와 실제 실행을 확인하고 운영자 복구가 필요합니다.
- **API 결과 없음**: 먼저 이미지 embedding 저장, model/preprocess 일치 확인. 한국어 CLIP 검색 품질은 별도 평가가 필요합니다.

## 14. Shutdown

```bash
docker compose down
```

컨테이너/network만 제거하며 DB/model cache/results/recordings는 유지됩니다. GPU 실행 시 동일한 `-f compose.yml -f compose.gpu.yml` 조합을 사용합니다.

**아래 명령은 DB 데이터·모델 캐시·VESPA 결과·Rerun recording 볼륨까지 삭제합니다. 백업 없이 실행하지 마세요.** dataset bind의 원본 파일은 삭제하지 않습니다.

```bash
docker compose down -v
```

### 실제 통합 검증

nuScenes mini scene-0061의 실제 VESPA 8class 결과 39 sample/985 boxes를 Spring으로 반환하고 PostgreSQL에 저장하여 COMPLETED 상태와 GT 분리를 확인했다. CPU/GPU CLIP 저장·Scene 검색도 확인했다. 설치 호환 수정과 캐시 재사용을 포함한 검증 방법·범위는 [Docker 검증 기록](docs/docker-integration.md)을 참고한다.
