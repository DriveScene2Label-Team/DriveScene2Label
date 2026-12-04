# DriveScene2Label

주행 데이터를 업로드하고, 원하는 씬에서 차량·보행자의 3D 박스를 생성하고 검토하는 웹 도구입니다. 서울 서비스에서 모델은 EC2의 NVIDIA L4에서 실행됩니다. 팀원은 브라우저와 팀 계정으로 접속하면 됩니다. [서울 데이터셋 목록](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets) · [업로드](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/uploads) · [실제 라벨링 결과 열기](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes/26?dataset=13&job=6&view=split)

## 처음 사용하는 순서

1. **업로드**에서 ZIP·TGZ·TAR.GZ를 선택합니다. 폴더 구조를 유지해야 카메라, 보정값, 점군을 서로 연결할 수 있습니다. 파일 하나의 제한은 5 GB, 사용자별 저장 한도는 20 GB입니다. 전송이 끝나면 서버가 압축 검사와 데이터 등록을 진행합니다.
2. **데이터셋 목록**에서 첫 씬의 카메라 사진과 LiDAR 포함 여부를 보고 데이터를 엽니다. nuScenes의 대표 사진은 첫 씬에서 가장 이른 카메라 키프레임을 사용하며 전방 카메라를 우선합니다. CamVid·KITTI·A2D2는 프레임 목록의 첫 원본 사진을 사용합니다.
   사진만 담긴 CamVid·KITTI는 사진 한 장마다 카드 한 개가 열립니다. 선택한 사진의 3D 박스를 생성하면 카메라 영상 위에서 모서리와 방향을 확인할 수 있습니다. A2D2와 nuScenes는 주행 씬 단위로 엽니다.

3. **씬 탐색**에서 장면을 고릅니다. CLIP 인덱싱이 끝나면 문장으로 검색할 수 있습니다. 검색 진행률의 단위는 카메라 사진입니다. nuScenes mini는 404프레임에 카메라가 6대여서 2,424장을 처리합니다.
4. **라벨 생성**에서 대상과 처리 범위를 확인하고 실행합니다. 완료된 nuScenes 작업은 GT와 예측을 켜고 끄며 비교하고, 수정 이력을 저장하거나 JSON을 내려받을 수 있습니다. **3D recording**은 별도 워커가 생성합니다. [API 명세](README_API.md) · [라벨 편집](docs/label-editing.md) · [3D recording](docs/rerun-recording.md)

### 여러 프레임의 3D 라벨 생성

- nuScenes는 씬을 열고 **라벨 생성 → 범위**에서 씬 전체 또는 프레임 선택을 고릅니다. 서울 GPU는 선택한 키프레임과 추적에 필요한 바로 앞뒤 키프레임에 영상 모델을 실행합니다. LiDAR 누적은 원래 시간 순서의 스캔을 사용합니다. 떨어진 구간은 독립적으로 추적하므로 전체 씬 실행과 트랙 번호나 속도 추정이 달라질 수 있습니다. DB와 내려받는 JSON에는 선택한 프레임의 결과만 저장합니다.
- CamVid와 KITTI 사진 목록에서는 체크박스로 여러 장을 고른 뒤 **선택한 사진 3D 라벨 생성**을 한 번 누릅니다. 워커가 선택한 사진을 차례로 처리합니다. 기존 3D 결과는 재사용하며 실패한 사진은 다시 접수할 수 있습니다.

## 업로드부터 결과 저장까지

| 단계 | 담당 코드 | 선택한 이유와 얻는 효과 | 비용과 한계 |
|---|---|---|---|
| 1. 전송·용량 예약 | [조각 전송](src/main/java/com/example/demo/nuscenes/service/ChunkedDatasetUploadService.java) · [사용량](src/main/java/com/example/demo/nuscenes/service/UploadUsage.java) | 큰 파일을 나눠 보내고 업로드 세션에 용량을 예약합니다. 같은 조각을 재전송해도 중복 과금 없이 진행 상태를 복원할 수 있습니다. | 임시 디스크와 세션 정리가 필요합니다. 전송 100% 이후에도 압축 검사·S3 쓰기·DB 등록 시간이 남습니다. |
| 2. 형식 판별·등록 | [데이터셋 등록](src/main/java/com/example/demo/nuscenes/service/DatasetUploadService.java) · [개별 포맷 어댑터](src/main/java/com/example/demo/nuscenes/service/CameraCatalogImport.java) | 파일 구조에서 카메라·LiDAR·보정값·GT를 확인합니다. S3는 큰 원본, PostgreSQL은 관계와 작업 상태를 보관해 GT 없는 데이터도 열 수 있습니다. | 같은 확장자라도 대응 센서 파일이 없으면 변환할 수 없습니다. S3와 DB 사이에는 실패 복구와 정리 작업이 필요합니다. |
| 3. 사진 임베딩·씬 검색 | [인덱싱 서비스](src/main/java/com/example/demo/nuscenes/service/DatasetSearchIndexService.java) · [CLIP](ai-server/services/clip_service.py) · [검색](src/main/java/com/example/demo/nuscenes/service/SceneSearchService.java) | 카메라 이미지와 검색 문장을 같은 벡터 공간에 놓고 pgvector로 유사도를 계산합니다. 프레임·모델·전처리가 같은 기존 임베딩을 재사용할 수 있습니다. | 최초 인덱싱은 GPU 시간이 들고 모델이나 전처리가 바뀌면 새 인덱스가 필요합니다. 일치도는 검색 순위를 위한 값입니다. |
| 4. 센서 변환·3D 추론 | [LiDAR 변환](ai-server/ingest/convert_folder.py) · [카메라 변환](ai-server/ingest/convert_camera_only.py) · [VESPA 실행](ai-server/services/vespa_runner.py) | 입력을 nuScenes의 보정값·좌표계·키프레임 형식으로 맞춰 공통 실행기를 사용합니다. Grounding DINO의 검출과 SAM의 마스크를 점군에 대응시켜 공간상 박스를 얻습니다. | 실측 점군과 카메라에서 추정한 깊이는 오차 특성이 다릅니다. 촬영 시각, 센서 정렬, 연속성에 따라 사용할 수 있는 정보가 달라집니다. |
| 5. 작업 저장·재시도 | [Spring 작업 알림](src/main/java/com/example/demo/nuscenes/config/WorkerNotifications.java) · [라벨 워커](src/main/java/com/example/demo/nuscenes/service/AutoLabelWorker.java) · [카메라 워커](ai-server/ingest/camera_worker.py) | 업로드·삭제·인덱싱·라벨링은 작업 그룹별로 깨어납니다. DB 상태와 실행 토큰으로 같은 작업의 중복 완료를 막습니다. | 한 GPU에서 CLIP·깊이 추정·VESPA를 함께 사용하므로 모델 단계 사이에는 대기가 생깁니다. [GPU 공유 코드](ai-server/services/gpu_gate.py) |
| 6. 검토·편집·삭제 | [편집 버전](src/main/java/com/example/demo/nuscenes/service/LabelRevisionService.java) · [데이터 삭제](src/main/java/com/example/demo/nuscenes/service/DatasetDeletion.java) | 원본 예측과 편집 버전을 보존해 변경 전후를 비교합니다. 삭제 요청을 저장하면 목록에서 숨기고 워커가 파일을 정리합니다. | 스냅샷마다 저장 공간을 사용합니다. 삭제 버튼을 누른 시각과 실제 파일 정리 완료 시각은 다를 수 있습니다. |

### 센서에 따라 라벨이 달라지는 이유

| 입력 | 위치·깊이를 얻는 방법 | 라벨 해석 |
|---|---|---|
| nuScenes 또는 실측 LiDAR + 카메라 | 기존 센서 보정과 ego pose를 쓰거나, 원시 스캔을 KISS-ICP로 정렬합니다. A2D2는 같은 주행 구간에서 키프레임을 고릅니다. | 실측 LiDAR 점을 이용한 3D 중심·크기·회전입니다. [A2D2 어댑터](ai-server/ingest/a2d2.py) |
| 시간순으로 촬영한 보정된 카메라 ZIP | UniDepth V2가 깊이를, DROID-SLAM이 카메라 이동을 추정합니다. 가상 점군을 만든 뒤 VESPA에서 카메라 전용 설정을 적용합니다. | 결과에 `use_lidar=false`를 기록합니다. 보정값과 연속 영상 품질이 깊이와 위치 정확도에 영향을 줍니다. [GPU 설치·모델 라이선스](ai-server/ingest/gpu/README.md) · [서울 변환 검증](docs/seoul-camera-labeling.md) |
| 독립 사진 또는 간격이 큰 사진 표본 | 서울 L4 실험에서 CamVid는 UniDepth가 추정한 내부 파라미터, KITTI는 원본 P2 보정값으로 사진 한 장을 역투영했습니다. | 카메라에 상대적인 추정 3D 박스입니다. 단일 관측으로 속도·주행 궤적을 측정할 수 없습니다. 기존 2D 결과와 별도로 기록했습니다. [단일 사진 실험 원시값](docs/performance/dataset-uploads-20261203/seoul-single-photo-3d.json) |

### 중복 요청과 장애 복구

- **Spring 작업**은 PostgreSQL 행이 기준입니다. 커밋 후 `LISTEN/NOTIFY`로 그룹을 깨우고, 워커는 `FOR UPDATE SKIP LOCKED`로 작업을 가져갑니다. 알림을 놓쳐도 미완료 행을 다시 읽을 수 있습니다. [알림 코드](src/main/java/com/example/demo/nuscenes/config/WorkerNotifications.java) · [프레임 작업 스키마](src/main/resources/db/migration/V22__catalog_frame_label.sql)
- **카메라 변환**은 RabbitMQ의 깊이·변환 큐를 사용합니다. 워커는 단계 결과를 보존하고 다음 메시지 발행을 확인한 뒤 현재 메시지를 ACK합니다. 재전달 시 같은 작업 ID를 확인합니다. 이 경로의 복구 기준은 메시지 ACK와 작업 상태이며 별도 SQS 또는 Kafka 토픽 offset을 관리할 필요가 없습니다. [큐](ai-server/ingest/camera_queue.py) · [ACK 순서](ai-server/ingest/camera_worker.py)

## 측정 결과와 판단

수치는 **실행 환경·입력·측정 구간**을 함께 읽어야 합니다. 브라우저 총시간은 등록 완료까지이고 S3 쓰기를 포함합니다. CLIP과 VESPA는 이후 별도 작업으로 측정했습니다.

| 환경·측정 대상 | 결과 | 무엇을 판단할 수 있나 |
|---|---|---|
| 서울 운영 · 6개 업로드 | 524프레임, 31,520파일, 4.322 GB. CLIP 2,544 / 2,544장 완료 | 저장 용량, 검색 대상 사진 수, 씬 프레임 수를 각각 확인했습니다. nuScenes mini의 전송·등록은 322.005초, 인덱싱은 237.911초였습니다. [전송 로그](docs/performance/dataset-uploads-20261203/seoul-production-upload.jsonl) · [CLIP 로그](docs/performance/dataset-uploads-20261203/seoul-production-clip.jsonl) |
| 서울 운영 · nuScenes `scene-0061`, 작업 #6 | 39프레임, 1,327.992초, 3D 박스 1,306개. 평가 범위에서 GT 2,940개, TP 904, FP 381, FN 2,036 | 이 씬의 정밀도 70.35%, 재현율 30.75%, 매칭된 객체의 중심 오차 평균 0.419 m였습니다. 속도를 비교할 수 있었던 902쌍에서 속력 절대 오차 평균은 0.377 m/s였습니다. [프레임별 GT·속도](docs/performance/dataset-uploads-20261203/seoul-public-scene-0061-gt.json) · [실행 단계](docs/performance/dataset-uploads-20261203/public-scene-0061-stages.jsonl) |
| 서울 운영 · A2D2 GT 표본 | 실측 8스캔 → 6키프레임, 57박스 | 첫 키프레임에서 매칭된 7개 객체의 평균 3D 중심 오차는 1.059 m였습니다. [GT 매칭 결과](docs/performance/dataset-uploads-20261203/a2d2-public-3d-gt.json) |
| 서울 L4 격리 실험 · 카메라 사진당 1회 | CamVid 24.823초, KITTI GT 24.221초. 각각 추정 3D 박스 4개 | UniDepth부터 VESPA 출력까지 실행한 값입니다. CamVid의 마스크는 깊이 정답을 제공하지 않습니다. [작업 ID·보정 출처·점 수](docs/performance/dataset-uploads-20261203/seoul-single-photo-3d.json) |
| 서울 L4 격리 실험 · 같은 nuScenes 키프레임 | PyTorch 33.60초 → TensorRT 27.95초. 두 실행 모두 검출 45개, 최종 3D 박스 24개 | 전처리부터 결과 저장까지 같은 입력으로 비교했습니다. 이 키프레임의 3D 중심 차이는 0 m, 카메라 박스 꼭짓점 최대 차이는 1 px였습니다. 엔진은 GPU 및 런타임 조합별 검증이 필요합니다. [비교 로그](docs/performance/dataset-uploads-20261203/seoul-l4-tensorrt.json) |
| 로컬 반복 실험 · 워커 전달과 DB 작업 | RabbitMQ 핸들러 진입 p50 327.55 → 5.27 ms. 39프레임 작업 연결 p50 117.01 → 7.48 ms | 메시지 30건, DB는 방식별 30회 측정했습니다. GPU 추론 시간은 제외했습니다. [이전 큐](docs/performance/worker-dispatch/rabbit-before.jsonl) · [변경 큐](docs/performance/worker-dispatch/rabbit-after.jsonl) · [DB](docs/performance/worker-dispatch/frame-sql.jsonl) |

**실험 입력의 출처**는 [CamVid](https://github.com/alexgkendall/SegNet-Tutorial/tree/bb68b64e72cb004b3ed927fee0f5624dd8097498/CamVid), [Audi A2D2](https://a2d2-dataset.github.io/), [KITTI Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d), [nuScenes mini](https://www.nuscenes.org/nuscenes)입니다. GT를 제외한 A2D2·KITTI ZIP도 같은 센서 입력에서 따로 실행했습니다. 각 ZIP의 원본 라벨 유형, 전송 시간, 처리량, 평가 범위와 실패 이력은 [데이터별 실험 기록](docs/performance/dataset-uploads-20261203/README.md)에서 확인할 수 있습니다.

## 배포·운영·재현

| 목적 | 방법과 선택 이유 |
|---|---|
| 서울 서비스 사용 | 웹과 Spring API는 ECS Fargate, 모델은 EC2 L4에서 실행합니다. 웹 요청과 GPU 용량을 따로 관리할 수 있고, GPU가 한 대여서 동시에 진행할 수 있는 추론량은 제한됩니다. 팀원 PC의 Docker Desktop을 꺼도 서비스를 이용할 수 있습니다. [서울 구성](docs/seoul-camera-labeling.md) |
| 시연 시작·종료 | 팀 운영자는 `AWS environment`에서 `release-version`과 `start` 또는 `park`를 선택합니다. `status` 결과의 `recovery.public_url`에서 현재 주소를 확인합니다. 중지 중에도 모델·원본·백업 보관 비용이 발생합니다. [운영 워크플로](.github/workflows/aws-environment.yml) · [복구 절차](docs/operations-recovery.md) |
| 코드 배포 | `release-version` 머지·push 후 CI를 통과하면 변경된 앱·AI 이미지를 자동 빌드하고 발행합니다. GPU 이미지는 서울 CodeBuild를 사용합니다. 켜진 환경은 갱신하고, 꺼둔 환경은 다음 시작 때 최신 이미지를 적용합니다. 수동 재배포도 가능합니다. [CI](.github/workflows/ci.yml) · [자동 배포](.github/workflows/deploy-ecs.yml) · [운영 안내](docs/aws-ecs-cicd.md) |
| 개발·재현 | Spring 테스트에는 PostgreSQL과 pgvector가 필요합니다. 프런트는 `frontend`에서 `npm ci`, `npm test`, `npm run build` 순으로 확인합니다. CUDA 모델 설치와 센서 변환은 GPU 검증 스크립트를 사용합니다. [로컬 개발](docs/local-development.md) · [GPU 검증](scripts/verify_ingest_gpu.sh) · [VESPA 설정](ai-server/VESPA.md) |

## 변경 이력과 상세 자료

| 시점 | 변경·문제·결정 기록 |
|---|---|
| 11월 9~18일 | ECS/EKS 비교 배포, Vercel·로컬 GPU 혼합 운영, 업로드 복구 및 캐시 검증. [AWS 배포 이력](docs/aws-deployment-history-2026-11-09.md) · [11월 재배포 기록](docs/manual-test-deployment-2026-11-18.md) |
| 11월 30일~12월 1일 | 같은 이미지의 클래스별 백본 재계산 제거, 최종 3D와 트랙 ID 비교, S3·DB·캐시 실측. [단일 프레임](docs/evidence/vespa-one-frame-2026-11-30/README.md) · [전체 씬](experiments/vespa-frame-opt/README.md) · [백엔드 선택 근거](docs/backend-decisions-2026-12-01.md) |
| 12월 3일 | 서울에서 6개 표본 업로드·CLIP 완료, 짧은 A2D2 구간 수정, `scene-0061` 추론과 GT 대조, L4 TensorRT·모델 캐시 검증. [서울 실험 기록](docs/performance/dataset-uploads-20261203/README.md) · [기존 README 상세 기록](docs/project-history.md) |

모델 가중치와 데이터 사용 조건은 각 원본 배포처에서 확인해야 합니다. 이 프로젝트에서 UniDepth V2는 학업용으로 사용합니다. [모델별 설치·라이선스](ai-server/ingest/gpu/README.md)
