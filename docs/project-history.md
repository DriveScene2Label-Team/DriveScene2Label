# 개발·운영 상세 기록 · 2026-11~12

이 문서는 당시 README에 남긴 설계, 명령, 측정 기록입니다. 오늘의 서비스 사용법과 단계별 구현은 [프로젝트 안내](../README.md)에서 확인할 수 있습니다.

DriveScene2Label은 **주행 장면을 올리면 차량·보행자 같은 물체의 위치, 크기, 방향을 3D 박스로 표시해 주는 라벨링 도구**입니다. 팀원은 브라우저에서 장면을 찾아 자동으로 생성한 박스를 검토·수정하고, 결과를 JSON으로 내려받을 수 있습니다. 실측 LiDAR가 있는 nuScenes 데이터와 카메라 보정값·촬영 시각이 있는 연속 이미지 ZIP을 지원합니다.

데이터셋 목록의 사진은 첫 씬의 실제 카메라 프레임입니다. nuScenes는 시간순 첫 카메라 키프레임에서 전방 카메라를 우선하고, CamVid·KITTI·A2D2는 프레임 목록의 첫 사진을 표시합니다. 사진이 없는 데이터셋에는 미리보기 상태를 표시합니다.

## 왜 서울 AWS에서 실행하나요?

라벨을 **자동으로 만들 때**는 GPU가 필요하고, 저장된 라벨을 **조회·편집할 때**는 GPU를 쉬게 할 수 있습니다. 서울에 팀이 공유하는 GPU 한 대를 두면 팀원 각자의 PC에 모델을 설치할 필요가 없습니다. 웹과 GPU의 전원을 따로 관리하고, 시연 사이에는 서버를 내리면서 입력 파일과 편집 이력을 보관할 수 있습니다.

### 시연 요청 한 건이 지나가는 경로

```mermaid
flowchart TD
    User["팀원 브라우저"] --> Web["HTTPS 로드밸런서 · 로그인 프록시"]
    Web <-->|팀 로그인| Auth["Cognito"]
    Web --> App["ECS Fargate · 웹과 Spring API"]
    subgraph GpuHost["GPU EC2 한 대 · NVIDIA L4"]
        Camera["카메라 서비스 · RabbitMQ"] --> Convert["UniDepth · DROID-SLAM"]
        Vespa["VESPA 8class"]
    end
    App -->|카메라 원본 ZIP| Camera
    Convert -->|변환한 nuScenes ZIP| App
    App -->|등록된 장면 라벨링| Vespa
    App <-->|데이터셋 파일| S3["S3 · 파일 저장소"]
    Vespa -->|장면 파일 읽기| S3
    App <-->|작업·라벨·수정 이력| DB["RDS · PostgreSQL"]
    EKS["EKS · 같은 앱의 Kubernetes 배포"] <-->|같은 결과 조회| DB
```

**카메라만 올린 경우** UniDepth V2가 각 픽셀까지의 깊이를 추정하고, DROID-SLAM이 연속 프레임에서 카메라의 이동을 추정합니다. 두 결과와 카메라 보정값으로 가상 점군을 만들어 nuScenes 형식으로 변환합니다. Spring이 변환된 장면을 등록하면 VESPA 8class가 3D 박스를 생성합니다. 실제 LiDAR가 있는 장면은 측정된 점군을 사용합니다. 서울 L4에서 합성 RGB 40장으로 이 과정을 검증해 키프레임 8개에 박스 17개를 저장했고, ECS와 EKS에서 읽은 좌표가 일치했습니다. [입력 예시와 검증 결과](../docs/seoul-camera-labeling.md)

| 구성 요소 | 무엇이며, 왜 쓰나요? |
|---|---|
| **VPC · 로드밸런서 · Cognito** | VPC는 서비스끼리 사설 주소로 연결되는 네트워크입니다. 팀원은 HTTPS 주소로 들어와 Cognito로 로그인합니다. 모델과 DB는 내부에서 접근하고, S3 파일은 VPC 게이트웨이를 통해 읽습니다. |
| **ECS · Fargate · EC2** | ECS는 컨테이너의 실행을 관리합니다. 웹과 API는 AWS가 서버를 관리하는 Fargate에서 실행합니다. 모델은 GPU가 장착된 EC2 가상 서버 한 대에서 돌려, 필요할 때만 GPU를 켤 수 있습니다. |
| **RabbitMQ · GPU 워커** | RabbitMQ는 깊이 추정과 장면 변환을 기다리는 작업 ID를 보관합니다. 워커는 연속한 깊이 작업에서 UniDepth를 재사용하고, 다음 모델에 GPU를 넘깁니다. RabbitMQ는 같은 EC2의 CPU에서 실행합니다. |
| **S3 · EBS · RDS** | 카메라 업로드에서는 제출한 RGB ZIP을 GPU에 붙은 EBS 디스크에 보관합니다. 사용자가 데이터셋에서 내려받는 파일은 S3에 등록한 **변환 후 nuScenes ZIP**입니다. EBS는 중간 파일과 큐 상태도 보존하고, PostgreSQL은 작업과 박스·수정 이력을 보관합니다. |
| **EKS** | AWS가 관리하는 Kubernetes에 같은 앱을 배포해, 다른 실행 환경에서도 같은 데이터셋과 라벨을 읽고 쓸 수 있게 했습니다. 공개 웹 요청은 Fargate로 들어가고, PostgreSQL에서 자동 라벨 작업을 가져가는 워커도 Fargate에서만 실행합니다. |

### 시연할 때 켜고, 끝나면 보관하기

| 언제 | GitHub Actions에서 할 일 | 결과 |
|---|---|---|
| 시연 전 | **AWS environment → Run workflow**에서 `release-version`, `start`, `gpu=true` 선택 | 같은 GPU EC2·DB를 깨우고 웹·ECS 앱·EKS를 다시 만듭니다. 성공 후 `status`의 `recovery.public_url`에서 이번 시연의 로그인 주소를 확인합니다. |
| 시연 후 | 같은 워크플로에서 `park` 선택 | 진행 중인 작업을 마치고 GPU·DB는 중지합니다. 웹·로드밸런서·EKS와 CPU 노드는 정리하고 데이터와 모델 이미지는 보존합니다. |

**비용 기준**은 서울 온디맨드·세전 USD입니다. 전체를 730시간 켜면 기본 구성은 약 **$1,182/월**이고, 그중 GPU 서버 한 대가 **$1.20208/시간**입니다. 2026년 12월 2일 보존량 기준으로 `park` 상태의 예상 비용은 **약 $24/월**입니다. 보관 중에는 30분마다 DB 상태를 확인해 AWS가 다시 켠 DB를 중지하며, `start`를 실행하면 이 중지 동작이 해제됩니다. 실제 백업 용량, 요청량, 짧은 재가동 시간에 따라 청구액은 달라집니다. [시연 기동 워크플로](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/aws-environment.yml) · [구성별 비용과 보관 방법](../docs/seoul-camera-labeling.md) · [AWS 배포 구성](../docs/aws-ecs-cicd.md) · [API 명세](../README_API.md)

## 서울 데이터 업로드와 삭제 · 2026-12-03

### 실험 입력 6개와 데이터 출처

[서울 데이터 목록](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets) · [서울 업로드](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/uploads)

| 실험 파일 | 센서 | 원본 정답 | CLIP 대상 사진 | 원본 배포처 |
|---|---|---|---:|---|
| CamVid-train-4-masks.zip | 카메라 | 분할 마스크 4개 | 4 | [SegNet Tutorial · CamVid](https://github.com/alexgkendall/SegNet-Tutorial/tree/bb68b64e72cb004b3ed927fee0f5624dd8097498/CamVid) |
| KITTI-training-50-GT.zip | 카메라 | 객체 라벨 파일 50개 | 50 | [KITTI Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d) |
| KITTI-training-50-noGT.zip | 카메라 | 없음 | 50 | [KITTI Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d) |
| A2D2-front-8-GT.zip | 전방 카메라 + LiDAR | 3D 박스 파일 8개 | 8 | [Audi A2D2](https://a2d2-dataset.github.io/) |
| A2D2-front-8-noGT.zip | 전방 카메라 + LiDAR | 없음 | 8 | [Audi A2D2](https://a2d2-dataset.github.io/) |
| v1.0-mini.tgz | 카메라 6대 + LiDAR + 레이더 | 객체 주석 18,538개 | 2,424 | [nuScenes](https://www.nuscenes.org/nuscenes) |

서울 운영 계정에서 여섯 파일의 업로드와 사진 2,544장의 인덱싱을 확인했다. nuScenes mini는 브라우저 전송·등록에 322.005초, CLIP에 237.911초가 걸렸다. CamVid 첫 사진의 자동차·보행자 평균 IoU는 68.89%였다. A2D2 GT는 실측 LiDAR 8스캔에서 6키프레임에 박스 57개를 만들었으며 첫 사진에서 매칭한 7개 객체의 3D 중심 오차 평균은 1.059 m였다. KITTI의 첫 사진에서는 보행자 GT와 예측 박스 IoU가 85.62%였다. [데이터별 시간·처리량·GT 오차와 원시 로그](../docs/performance/dataset-uploads-20261203/README.md#프레임-라벨링과-씬-라벨링) · [짧은 LiDAR 구간 오류 수정](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/28)

표의 2,544장은 여섯 압축 파일 안에서 직접 센 인덱싱 대상이다. 서울 GPU 실험에서 2,486장을 새로 계산하고, 동일 사진 58장의 벡터를 재사용해 6개 인덱스를 만들었다. [실험별 화면 URL·처리 시간·검색 결과](../docs/performance/dataset-uploads-20261203/README.md) · [원본별 크기·SHA-256·씬별 프레임](../docs/performance/dataset-uploads-20261203/input-inventory.jsonl)

서울 사이트에서 nuScenes mini의 scene-0061 한 씬을 라벨링한 작업 #6은 L4의 PyTorch 실행에서 22분 8초 동안 39프레임을 처리해 박스 1,306개를 저장했다. 클래스가 같고 중심 거리가 2 m 이내인 박스의 정밀도는 70.35%, 재현율은 30.75%였다. [작업 #6의 프레임별 GT와 속도 오차](../docs/performance/dataset-uploads-20261203/seoul-public-scene-0061-gt.json)

CamVid와 KITTI 업로드가 전송 후 형식 검사에서 실패하던 문제는 원본 폴더별 등록기로 고쳤다. A2D2에서는 시퀀스·채널·프레임 번호로 PNG, 카메라 메타데이터, LiDAR NPZ, 선택적 GT JSON을 연결한다. 프레임 화면에서는 원본 파일과 CLIP 텍스트 검색 결과를 열 수 있다. [등록기](../src/main/java/com/example/demo/nuscenes/service/CameraCatalogImport.java) · [프레임 조회·검색](../src/main/java/com/example/demo/nuscenes/api/CameraCatalogController.java) · [프레임 화면](../frontend/src/pages/CameraFramesPage.tsx)

데이터셋 등록 트랜잭션이 커밋되면 검색 워커가 카메라 사진을 읽고 768차원 CLIP 벡터를 저장한다. 마스크와 점군은 인덱싱 대상에서 제외한다. 재시도 때는 같은 프레임·모델·전처리 조합의 누락분만 처리한다. 이번 실험에서 VESPA 라벨링 대상으로 지정한 범위는 nuScenes mini의 `scene-0061` 39프레임이다. [인덱스 워커](../src/main/java/com/example/demo/nuscenes/service/DatasetSearchIndexService.java) · [DB 스키마](../src/main/resources/db/migration/V21__catalog_clip.sql)

서울의 조각 업로드는 파일 전송, 형식 검사, S3 원본 보관, DB 등록 순서로 진행됩니다. 전송량이 100%여도 데이터셋 등록은 계속될 수 있습니다. 서버 교체로 이전 임시 파일이 사라진 경우 같은 ZIP을 다시 선택하면 기존 세션과 사용량 예약을 유지한 채 전송을 재개합니다.

| 실제 ZIP으로 확인한 입력 | 프레임 | 등록 파일 | 프레임에서 열 수 있는 자료 |
|---|---:|---:|---|
| CamVid train + trainannot | 4 | 8 | 사진, 픽셀별 클래스 ID 원본, 색상 마스크 |
| KITTI training/image_2 + calib | 50 | 100 | 사진, 카메라 보정값 |
| KITTI training/image_2 + calib + label_2 | 50 | 150 | 사진, 보정값, GT 박스 원본 |

로컬 Spring 조각 업로드 API에서 세 ZIP의 등록을 확인하고 대표 프레임의 응답 바이트를 원본과 대조했습니다. 세 형식은 카메라 데이터로 탐색하며, VESPA 센서 변환은 보정된 사용자 센서 ZIP의 별도 경로에서 실행합니다. 데이터셋 삭제를 확인하면 카드가 즉시 사라집니다. 서버가 요청을 저장한 뒤에는 새로고침해도 목록에서 제외되며, 진행 중인 작업이 끝나면 워커가 DB와 보관 파일을 정리합니다.

## 워커 변경 사항과 성능 측정 · 2026-12-03

업로드 검증, 삭제 후 파일 정리, 3D recording, 검색 인덱싱, GPU 라벨링은 각 그룹의 실행 스레드에서 작업을 가져옵니다. PostgreSQL은 작업 트랜잭션이 커밋되면 `LISTEN/NOTIFY`로 해당 그룹을 깨웁니다. 실제 작업은 DB에 남고, 연결이 끊긴 동안 들어온 작업은 재접속 또는 정기 조회 때 다시 가져옵니다. GPU가 한 대인 환경에서는 VESPA와 CLIP이 장치를 공유합니다. 인덱싱 중에 라벨 요청이 오면 현재 배치를 끝낸 뒤 GPU를 양보합니다.

카메라 변환 워커는 RabbitMQ의 깊이·변환 큐를 구독합니다. 큐마다 미확인 메시지를 1개까지 받고 한 번에 한 GPU 단계만 실행합니다. 다음 단계 발행이 브로커에서 확인된 뒤 현재 메시지를 ACK합니다. 재전달되면 기존 작업 ID와 저장된 단계 결과를 확인합니다. 검색 상태 API는 진행률과 작업 상태를 SQL 한 번으로 읽고, 업로드 인덱스 등록은 데이터셋 저장 시 처리합니다.

| 측정 구간 | 이전 p50 → 변경 p50 | 이전 p95 → 변경 p95 | 측정 대상 |
|---|---:|---:|---|
| RabbitMQ 발행 시작 → 카메라 변환 핸들러 진입 | 327.55 → 5.27 ms | 464.62 → 14.80 ms | 내구성 큐에 메시지 30개 발행 |
| 라벨 작업에 39프레임 연결 | 117.01 → 7.48 ms | 240.79 → 23.66 ms | 씬 1개 상당, SQL 40회 → 1회 |
| 라벨 작업에 404프레임 연결 | 897.70 → 10.15 ms | 1,825.43 → 18.77 ms | 긴 씬을 가정한 부하, SQL 405회 → 1회 |

Windows 로컬 클라이언트와 Docker의 RabbitMQ 4.4.1, PostgreSQL 16.15를 사용했습니다. RabbitMQ 비교 기준은 `aeef3ca`의 실제 워커입니다. 동일한 시드로 발행 간격을 정했고, 유휴 2초 동안 빈 큐 조회는 6회에서 0회로 줄었습니다. GPU 핸들러는 실행 시각만 기록했습니다. SQL은 세션 전용 임시 테이블에서 같은 프레임을 대상으로 두 방식을 교대로 실행했습니다. 워밍업 1회를 제외하고 방식별 30회씩 커밋까지 측정했으며 매회 연결된 행 수도 확인했습니다. 이 수치는 메시지 전달과 DB 저장 구간에 해당합니다. [RabbitMQ 이전 로그](../docs/performance/worker-dispatch/rabbit-before.jsonl) · [이후 로그](../docs/performance/worker-dispatch/rabbit-after.jsonl) · [SQL 원시 로그](../docs/performance/worker-dispatch/frame-sql.jsonl)

재현할 때는 테스트용 브로커와 DB 주소를 각각 `BENCH_AMQP_URL`, `BENCH_DB_DSN`에 지정합니다. 카메라 워커를 임포트할 수 있는 Python 환경에 `pika`, `psycopg[binary]`가 필요합니다. [측정 스크립트](../scripts/benchmark_worker_dispatch.py)

```sh
git worktree add --detach ../ds2l-bench-before aeef3ca
python scripts/benchmark_worker_dispatch.py rabbit --source ../ds2l-bench-before
python scripts/benchmark_worker_dispatch.py rabbit
python scripts/benchmark_worker_dispatch.py db
```

## 백엔드와 VESPA 모델 서빙

카메라 6장과 LiDAR 한 스윕이 있는 nuScenes 프레임을 예로 들면, 사용자가 검토하는 것은 최종 **3D 박스**다. Grounding DINO에서 빨라진 시간이 SAM 분할, LiDAR 처리, 저장까지 얼마나 남는지 측정했다. 검색·업로드 쪽에서는 같은 파일을 두 번 전송하거나 같은 문장에 GPU 추론을 반복하는 구간을 따로 측정했다.

### 씬을 선택하면 어떤 코드가 실행되나

| 단계 | 코드에서 하는 일 | 이 구성을 선택한 이유 |
|---|---|---|
| 검색 → 작업 접수 | CLIP이 검색 문장을 벡터로 바꾼다. 씬에서 자동 라벨링을 요청하면 Spring이 PostgreSQL에 작업을 저장하고 워커가 FastAPI의 VESPA 실행을 요청한다. [CLIP](../ai-server/services/clip_service.py) · [Spring 워커](../src/main/java/com/example/demo/nuscenes/service/AutoLabelWorker.java) | 검색은 같은 문장이 반복될 수 있다. 긴 라벨링 요청은 브라우저가 닫혀도 상태를 다시 조회할 수 있어야 한다. |
| 이미지 → 2D 박스 → 마스크 | Grounding DINO가 클래스별 2D 박스를 찾는다. SAM은 그 박스를 입력받아 물체 윤곽을 분할한다. API 러너는 이미지 한 장의 백본 출력을 같은 장면의 클래스 프롬프트에 재사용한다. [서빙 러너](../ai-server/services/vespa_runner.py) · [특징 재사용 코드](../ai-server/services/grounding_runtime.py) | 같은 사진에서 자동차와 보행자를 따로 찾아도 사진의 윤곽·질감은 같다. 텍스트에 따라 달라지는 검출 단계는 클래스마다 실행한다. |
| 마스크 + LiDAR → 3D 박스 | 카메라에 투영한 LiDAR 점과 마스크를 연결해 공간상의 박스를 추정한다. 씬 러너가 최종 라벨과 편집에 필요한 상태를 저장한다. [씬 처리 코드](../experiments/vespa-frame-opt/tenclass/scene_schedule.py) · [LiDAR 투영 코드](../experiments/vespa-frame-opt/tenclass/scene_mask_projection.py) | 2D 검출 수가 같아도 최종 3D 좌표나 트랙 ID가 달라질 수 있다. 최적화마다 최종 산출물을 대조했다. |
| 작업대 → 수정본 다운로드 | 예측 박스를 선택해 오탐을 지운 뒤 저장하면 작업별 스냅샷에 버전과 저장 시각이 남는다. v0과 수정본을 다시 열거나 JSON으로 받을 수 있다. 두 편집자가 같은 버전에서 저장하면 나중 요청에 HTTP 409를 반환한다. [편집 UI](../frontend/src/features/inspector/LabelRevisionsPanel.tsx) · [버전 저장 코드](../src/main/java/com/example/demo/nuscenes/service/LabelRevisionService.java) | 데이터셋을 다시 만들 때 모델이 처음 산출한 박스와 사람이 어느 버전에서 제외한 박스를 추적할 수 있다. 버전마다 스냅샷을 보관하므로 저장량은 늘어난다. |

### VESPA가 느려진 원인과 기본 설정

처음 8종을 처리하던 버전에 방호벽·교통 콘과 후처리·편집 캐시를 추가하자, 같은 `scene-0061`이 **1,885.5초·985박스에서 2,564.5초·1,308박스**가 됐다. 기능이 동시에 바뀐 두 실행으로는 원인을 하나로 좁힐 수 없었다. 그래서 입력과 10종을 고정하고 검출기만 바꿨다. 기존 모드는 사진 전처리를 재사용해도 6장 × 10종에서 백본을 60번 호출했다. [이전 버전 비교 기록](../docs/evidence/vespa-one-frame-2026-11-30/README.md)

**일반 API는 PyTorch `backbone`을 기본으로 쓴다.** 백본은 사진에서 특징을 추출하는 신경망 앞부분이다. 한 사진의 첫 프롬프트에서 그 결과를 보관하고 나머지 아홉 프롬프트에 전달하니 실제 백본 계산은 60회에서 6회로 줄었다. RTX 5060 Ti에서 예열 후 3회 측정한 2D 검출 중앙값은 **26.879초 → 19.757초**였다. 박스 45개의 클래스·점수·픽셀 좌표·순서가 같았고, 실제 HTTP 요청의 최종 3D 박스 24개도 순서와 형상이 일치했다. [기본 설정](../ai-server/services/vespa_runner.py) · [HTTP 검증 결과](../docs/evidence/vespa-one-frame-2026-11-30/artifacts/serving-http/summary.json)

**로컬 RTX 5060 Ti 실험 러너는 TensorRT 배치 6 + 이미지 특징 공유 + 혼합 FP16을 사용한다.** 여섯 카메라를 한 번에 처리하고, ONNX 그래프를 이미지 공통 부분과 텍스트별 부분으로 나눴다. 선형층·합성곱에는 16비트를 쓰고 좌표 예측 등 민감한 연산에는 32비트를 유지했다. 전처리에서는 여섯 이미지에 패딩이 없을 때 GPU의 유효영역 마스크를 재사용한다. 패딩이 있는 입력은 실제 마스크를 전달한다. 이 마스크는 SAM이 예측하는 물체 윤곽과 용도가 다르다. [그래프 분리와 GPU 마스크](../experiments/vespa-frame-opt/tenclass/trt_split.py) · [혼합 정밀도 변환](../experiments/vespa-frame-opt/tenclass/mixed_precision.py)

서울 L4 운영 작업 #6은 PyTorch에서 이미지 특징을 재사용하고 SAM을 실행했다. 해당 워커에 UniDepth V2·DROID-SLAM 가중치는 설치돼 있고 TensorRT 엔진은 배포되지 않았다. [실제 추론 프로세스와 설치된 체크포인트](../docs/performance/dataset-uploads-20261203/seoul-active-model-backend.json)

| 같은 프레임 · 카메라 6장 · 10종 | 2D 검출 중앙값 | 최종 3D 저장까지 |
|---|---:|---:|
| PyTorch FP32, 백본 재사용 | 18.682초 | 33.050초 |
| TensorRT FP32, 배치 6 | 12.966초 | 28.950초 |
| 배치 6 + 이미지 특징 공유 | 8.670초 | 24.103초 |
| 특징 공유 + 혼합 FP16 | **6.694초** | **21.683초** |

이 표는 네 엔진을 같은 실행기로 다시 측정한 실험이다. 2D는 디코딩된 입력에서 예열 후 3회 중앙값, 3D는 엔진별 1회다. 네 구성 모두 최종 24개 박스의 클래스와 3D 형상이 일치했다. 혼합 FP16에서는 점수 순서가 달라져 자동차와 버스의 트랙 ID 두 개가 서로 바뀌었다. 아래 그래프는 각 구성의 최종 3D 저장까지 걸린 시간이다. [반복별 측정](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/analysis/runs.csv) · [박스와 ID 비교](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/comparison.md)

![검출 엔진별 한 프레임의 최종 3D 저장 시간](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/analysis/graphs/live-runner.png)

**속도와 정답 라벨(GT)을 함께 본 선택**. 별도 전처리 비교에서 GPU 입력 마스크 재사용은 JPEG부터 2D 반환까지 **6.823초 → 6.567초**였고 GT 일치 17개·오검출 3개·누락 16개를 유지했다. DALI는 6.412초까지 줄였지만 보행자 오검출이 1개 늘었다. Triton에 동시 요청을 1개에서 4개로 늘려도 처리량은 약 0.153요청/초였고 p95 응답시간은 6.64초에서 26.29초가 됐다. 단일 GPU 로컬 러너에는 마스크 재사용을 택했다. [GT와 전처리 실험](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/prep-offload/report.md)

**전체 씬에서는 처리 순서를 바꿨다.** 같은 엔진으로 39프레임을 먼저 검출하고 엔진을 해제한 뒤 SAM을 실행했다. 프레임마다 두 모델을 번갈아 실행할 때보다 **17분 32초 → 16분 57초**로 34.72초 줄었다. 두 실행의 3D 박스 1,306개와 트랙 ID가 모두 일치했다. 거리 2m 기준 GT 일치 852개·오검출 361개·누락 1,458개, 단일 씬 mAP 15.55%와 NDS 19.77%도 같았다. 첫 프레임의 마스크를 받으려면 전체 검출이 끝날 때까지 기다려야 한다. 이 값은 한 씬에서 방식별 1회 얻었다. [프레임별 대조표](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/comparison.json) · [재현 방법과 전체 실험 묶음](../experiments/vespa-frame-opt/README.md)

![같은 씬의 처리 순서별 시간·VRAM·GT 비교](../experiments/vespa-frame-opt/results/tenclass-20261130-220557/scene-schedule/interleaved-01-vs-staged-01/schedule-comparison.png)

### 백엔드에서 줄인 대기 시간과 운영 비용

| 관측한 병목 | 변경한 코드와 검증 | 선택 이유와 대가 |
|---|---|---|
| S3에 올린 파일을 검증하려고 전부 다시 내려받았다. | 신규 객체는 S3가 확인한 SHA-256과 크기를 비교한다. Multipart는 파트별 합성 체크섬도 확인한다. 256 MiB 검증 중앙값 **8.765초 → 0.021초**, 검증용 다운로드 0바이트. [체크섬 코드](../scripts/data_catalog/s3_checksums.py) | 기존 객체에 체크섬이 없으면 전체 다운로드로 검증한다. 같은 회선에서 16 MiB 파트의 4동시 전송이 8동시보다 빨라 작업당 4개를 유지했다. |
| 데이터 목록을 열 때마다 RDS를 다시 읽고, AI 재시작 뒤 같은 검색문을 다시 추론했다. | Redis에는 목록과 재생성 가능한 CLIP 텍스트 결과를 둔다. 목록 6개의 조회 중앙값 **134.2 → 9.8 ms**. 캐시가 비었을 때 같은 요청 10개는 원본 조회 1회로 합쳐졌다. AI 재시작 후 같은 문장의 GPU 추론은 0회였다. [캐시 구현](../ai-server/services/result_cache.py) · [CLIP 연결 코드](../ai-server/services/clip_service.py) | Redis 장애 시 원본에서 읽는다. S3 파일과 라벨 이력은 각각 S3와 PostgreSQL이 보관한다. |
| 검색과 라벨링이 한 GPU를 동시에 점유할 수 있었다. | AI 프로세스에서 한 번에 한 작업만 허용한다. 최대 8개가 5초 대기하고, 포화 시 `503 GPU_BUSY`를 받은 Spring 워커가 작업을 `PENDING`으로 되돌린다. 서로 다른 CLIP 요청 10개와 작업 재시도 경로를 검증했다. [GPU 제한](../ai-server/services/gpu_gate.py) · [워커의 재시도](../src/main/java/com/example/demo/nuscenes/service/AutoLabelWorker.java) | 기존 DB 작업 큐를 사용해 재시도에 별도 브로커를 운영할 필요가 없었다. 긴 VESPA 작업 중 검색은 기다릴 수 있고 이 제한은 프로세스 하나에 적용된다. |
| 작은 라벨 행을 차례로 넣는 동안 DB 왕복이 누적됐다. | 같은 TLS 연결과 임시 테이블에 라벨 JSON 512행을 넣어 `executemany`와 PostgreSQL `COPY`를 비교했다. 적재 구간 중앙값 **57.0 → 33.1 ms**. [적재 코드](../scripts/data_catalog/ingest.py) | 데이터셋별 트랜잭션 안에서 일괄 적재한다. 측정은 방식별 2회이며 연결·외래키 검사·커밋 시간은 제외했다. |

![S3 검증·목록 조회·PostgreSQL 적재 시간의 전후 중앙값](../docs/evidence/backend-decisions-2026-12-01/backend-latency.png)

각 그래프의 가로축 단위는 제목에 표시했다. S3는 256 MiB 검증, 목록은 원본 조회 5회와 캐시 적중 20회, DB는 512행 적재를 비교한다. 서비스 전체 응답시간은 이 값들을 더해서 구할 수 없다. [가설·실험·선택 이유를 담은 백엔드 보고서](../docs/backend-decisions-2026-12-01.md) · [그래프에 사용한 원자료](../docs/evidence/backend-decisions-2026-12-01/measurements.json) · [작업대와 다운로드 사용법](https://github.com/DriveScene2Label-Team/DriveScene2Label/wiki)

> **2026-11-18 시험 마감·운영 종료 완료.** job 14는 20:42 KST에 **39프레임·1,308박스**로 완료됐고 RDS 저장 후 전체 값이 정확히 일치했습니다. 로컬 컨테이너·터널 종료, RDS **stopped**(21:06 KST), Vercel **DEPLOYMENT_PAUSED**를 확인했습니다. S3 원본·DB·모델은 보존하고 G3/R3 후보는 미적용입니다.[^session-close-20261118]

[^session-close-20261118]: [마감 report.md — 단계 시간·RDS 왕복·시도와 보류 이유·테스트·종료 상태](../docs/reports/2026-11-18/report.md). [검토용 로그·SHA256](../docs/evidence/session-close-2026-11-18/README.md). 18:57 운영 재개는 [이전 배포 이력](../docs/manual-test-deployment-2026-11-18.md)입니다.

**2026-11-18 혼합 배포 기록.** 당시에는 Vercel 프론트와 로컬 PC의 백엔드·GPU가 AWS S3와 RDS를 사용했습니다. 아래의 혼합 배포 절차와 별도로 서울 ECS·EKS에서 전체 서비스를 기동할 수 있습니다. [서울 AWS 구성과 비용](../docs/seoul-camera-labeling.md) · [11월 AWS 배포 이력](../docs/aws-deployment-history-2026-11-09.md)

## VESPA 전체 씬 실험 · 2026-12-01

nuScenes `scene-0061`의 39프레임에서 10종 검출을 먼저 끝내고 SAM을 실행하자 전체 처리 시간이 **17분 32초에서 16분 57초**로 줄었다. 두 실행의 최종 3D 박스 1,306개와 트랙 ID가 모두 일치했다. 각 방식 1회씩 측정했으며, 이 설정은 로컬 씬 러너의 기본값이다. [선택 이유·이전 버전 비교·GT·그래프·재현 방법](../experiments/vespa-frame-opt/README.md) · [실험 코드와 결과 ZIP](../experiments/vespa-frame-opt/vespa-experiment-bundle.zip)

## VESPA 단일 프레임 서빙 최적화 · 2026-11-30

nuScenes 카메라 6장과 LiDAR 1스윕에서 10종 검출의 영상 특징 계산을 60회에서 6회로 줄였다. 검출 시간 중앙값은 26.88초에서 19.76초로 줄었고, 실제 서빙 요청에서 2D 박스 45개와 3D 박스 24개가 기준 결과와 일치했다. 실험 목적, TensorRT 배치 비교, 기본 설정과 원시 측정값은 [실험 보고서](../docs/evidence/vespa-one-frame-2026-11-30/README.md)에 정리했다.

## 11월 17~18일 최적화·검증 버전

**[최적화 전후 전체 정리: 로그 → 이전 동작 → 변경 코드 → 실측 → 미해결 문제](../docs/optimization-before-after-2026-11-19.md)** · [Claude 전달용 PPT 프롬프트](../docs/prompts/claude-optimization-ppt-2026-11-19.md). 사용자 제안으로 검토한 스레드·FlashAttention·저정밀도·서빙 엔진과 G3/R3 보류 이유를 구분했습니다. VESPA 모델 상주는 가능하지만 실제 GPU·메모리·복구·3D 검증이 남아 있습니다.

**19:43 KST 사용자 시험 후속:** 새 dataset 22·10씬과 CLIP 2,424장 등록 완료. 이후 S3 multipart를 운영 설정에서 켰습니다(1GiB 초과·16MiB·동시 4파트, 코드 기본값 OFF). job 14는 20:42 KST 완료됐고 현재 상태는 위 마감 기록을 따릅니다. **[문제·해결 이유·장단점·비용·모델 상주 검토](../docs/optimization-decisions-and-costs-2026-11-18.md)** · [해시 포함 검토용 로그](../docs/evidence/optimization-decisions-2026-11-18/README.md). 이번 업로드 자체는 single PUT 기준선입니다.

모델은 CLIP만 서버 시작 시 로드하고 VESPA는 작업별 자식 프로세스에서 필요 시 로드합니다. job 14의 CPU 지면 제거 350.0초, 첫 Grounding DINO 15.6초·SAM 5.7초를 분리했습니다. 모델 상주 worker는 다음 검증 후보이며 아직 적용하지 않았습니다. DINOv2 getter 계측 코드는 추가했지만 이번 사용자 실행 중 AI 컨테이너는 교체하지 않았고 마감 때 중지했습니다.

**[VESPA 계층별 CPU·RAM·GPU·VRAM·디스크·RDS/S3 사용 지도](../docs/vespa-resource-map-2026-11-18.md)**에서 실행 순서와 현재 코드의 자원 사용 위치를 확인할 수 있습니다. 단계별 자원 사용률을 모두 실측했다는 의미는 아니며, 시간 로그·단일 메모리 스냅샷과 구분합니다.

![최적화 전 VESPA 처리 계층과 자원 사용](../docs/images/vespa-resource-baseline-2026-11-18.png)

**[왜 느린지·어떤 시도가 통했고 실패했는지·다음 두 후보](../docs/vespa-bottleneck-diagnosis-2026-11-18.md)**: CPU 지면 계산을 실제로 소비하는 키프레임으로 제한하는 G3와 모델을 작업 사이에도 유지하는 R3는 검증 후보로 남깁니다. 그림은 두 후보 적용 전 구조이며 후보 코드는 아직 운영 기본값이 아닙니다. job 14는 20:42 KST 완료됐고 기준 결과를 보존합니다.

처음에는 **반복 Grounding 전처리**와 **CLIP 인덱싱의 원격 DB 왕복**을 개선했습니다. 후속으로 **검색 실행 계획·거리 계산**, **중복 텍스트 추론**, **S3 전송**, **추론 엔진**을 분리했습니다. 출력 회귀를 통과한 G2·C1·Q2·Q3를 hybrid 기본값에 적용했습니다. 아래 ID는 실험 버전이며 제품 SemVer가 아닙니다.

| 버전 | 변경·실험 | 측정 결과와 결정 |
|---|---|---|
| B0 / C0 | 최신 CLIP 기준선·정상 원본 업로드 | AI 단독과 전체 업로드를 분리해 계측. 측정 경계가 달라 서로 개선율로 비교하지 않음 |
| G0 / G1 | Grounding 반복 호출 계측 → 이미지 전처리 재사용 | 소량 입력에서 전처리 360→36회, 검출 36쌍 일치. 모델 forward 횟수 유지 |
| G2 | 실제 전체 씬 3D 회귀 | **2,242.293→2,173.204초(3.08% 감소)**. 234검출·39프레임·1,308박스·track·GT 지표 일치. `reuse` 채택 |
| C1 | pending Source 재사용으로 이미지별 SELECT 제거 | 474장 × 3쌍 중앙값 **49.192→42.948초(12.69% 감소)**. 벡터 1,422쌍·검색 54개 일치. prefetch 채택 |
| A1 | 기존 S3·RDS를 사용하는 전체 원본 서비스 사이클 | 4.168GB 업로드·10씬·2,424벡터와 검색 확인. 정상 라벨 39프레임·1,308박스 RDS 왕복 일치, RRD 생성·다운로드·Range 통과 |
| S1 | 추출 캐시 / 로컬 압축파일 / S3 복원 | 13개 파일 GET 합 **0.359 / 71.078 / 431.500초**. 해시·inventory·catalog 유지. 반복 사용 시 캐시 보존이 유리 |
| T3 / T4 | CPU 스레드 1·2·4 → 전체 씬 후보 2 검증 | SAM은 빨라졌지만 최종 한 박스의 9개 필드가 달라 채택 보류. 기본값 1 유지 |
| A2 / P | SDPA·FlashAttention·FP16/BF16/TF32 | 현재 모델의 attention 설정 미지원. AMP FP16은 30.198→22.428초지만 검출 차이로 보류 |
| R1 / R2 후속 | ORT·TensorRT와 6카메라 검출 비교 | TRT 빌드 143.666초·추론 중앙값 0.2122초. 자동차 6개 대응하지만 raw/박스/점수 차이 존재. 전체 클래스·3D 미검증으로 엔진 교체 보류 |
| S2 | S3 단일/병렬도 1·2·4, 각 3회 | 109.7MB 업로드 **13.107→4.996초(61.88% 감소)**, 12개 SHA·실험 객체 정리 통과. Python SDK 결과이며 Java 적용 판단은 아래 S3-J로 분리 |
| S3-J | 실제 Java 4.17GB 왕복·복원·5종 장애 | 완료 7건 SHA, 첫 쌍 31,225파일 일치. 3쌍 업로드 감소율 **-1.54% / 12.50% / 4.21%**로 편차. **multipart 기본 false**, 실패 처리·불완전 다운로드 방지·계측 적용. 재부팅 중단/73파트 정리도 기록 |
| S3-J.1 | CI에서 발견한 완료/취소 경쟁 조건 보완 | Complete 직전 interrupt 확인·정리 중 flag 해제·종료 시 복원. 중단 경합 50회 포함 회귀 **65개**, 실제 S3 왕복 2·장애 5케이스 통과. [후속 로그](../docs/evidence/s3-interruption-2026-11-18/README.md). 앞선 대용량 성능 수치와 분리 |
| Q2 | MATERIALIZED + 검색 트랜잭션에서 custom 계획 | auto/custom/generic/최종 후보 비교 216쌍 결과 일치. 최종 SQL 데이터셋 **789.562→55.290ms**, 전체 **4,397.725→218.554ms**. 검색 전용 스위치 채택 |
| C2 | 검색 인덱싱 64장당 `POST /embedding/images` 1회(이미지별 HTTP·forward 2 crop → 호출 1회·forward 128 crop) | 실제 가중치 256장 단일 대비 최소 cos **0.99999982**. 2,424장 AI 호출 **2,424→38회**. Apple M5 MPS는 GPU 포화로 속도 차이 없음. **5060 Ti 전후 미측정이라 기본 false** |
| Q3 | CLIP exact-text LRU 256개, 동시 중복 계산 제거 | 보강 시험 1,152쌍 응답 일치. 반복 32요청 추론 **32→1회**, 배치 시간 약 **65~67% 감소**. 모두 다른 문장에는 추론 절감 없음. cache 0으로 원복 가능 |
| Q2+Q3 | 실제 loopback 검색 HTTP 전후 | 54쌍 응답 전체 일치. dataset **990→88ms**, global **5,433→246ms**. warm·반복 문장 조건이며 공개 인증 경로/동시 사용자 p95는 제외 |

G2는 전체 씬 1쌍이며 전체 데이터셋 정확도나 p95 개선을 입증하지 않습니다. C1의 재시작 조건이 달랐던 pilot은 성능 근거에서 제외하고 다시 측정했습니다. A1 전체 업로드는 S3 보관 구간이 늘어 과거 C0보다 느렸습니다. 두 채택 최적화의 개선율을 서비스 전체에 그대로 적용하지 않습니다.

**[Java S3 문제·SDK 선택·실측·실패·적용/보류 이유](../docs/s3-java-optimization-2026-11-18.md)** · [전후 report.md](../docs/evidence/s3-java-2026-11-18/review/report.md) · [요청 로그·테스트 실패 이력·해시](../docs/evidence/s3-java-2026-11-18/README.md). 초기 Java 저장 테스트 15개와 CI 취소 경합 수정 후 65개를 구분해 기록합니다. 109.7MB 최초 pilot은 단일 PUT이 빨라 후보의 크기 기준을 보수적으로 1GiB 초과로 뒀으며 최적 임계값을 찾았다는 뜻은 아닙니다. 전체 파일 복원은 전송 시간이 커서 다음 후보는 Range GET·씬별 저장 구조이며 Spark/Kafka를 추가하지 않았습니다.

**[후속 보고서: 모델 서빙·RDS 실행 계획·S3·N+1 조사·실패와 보류 이유](../docs/optimization-resume-2026-11-18.md)** · [후속 검토용 로그/해시](../docs/evidence/optimization-resume-2026-11-18/README.md). Q2는 요청마다 계획·설정 왕복 비용을 추가하고 임시 I/O가 증가할 수 있습니다. Q3 첫 소량 시험에서는 모두 다른 동시 요청이 29% 느린 결과도 있어 그대로 보존했습니다. Q4 카메라 metadata 묶음·Q5 라벨 JDBC batch는 좌표/트랜잭션 회귀가 필요한 다음 후보이며 아직 적용하지 않았습니다.

**[문제·해결·도구 선택 이유·상황별 장단점·전체 결과](../docs/optimization-results-2026-11-18.md)** · [코드 위치·구현·검증·원복](../docs/optimization-code-map-2026-11-18.md) · [추가 실험 계획](../docs/optimization-expansion-2026-11-18.md) · [인증·캐시·쿼리·비동기 학습과 새 후보](../docs/request-cache-query-study-2026-11-18.md) · [실험 이력](../docs/optimization-experiment-log.md). [Git 검토용 증거](../docs/evidence/optimization-2026-11-18/README.md)와 로컬 원본 로그를 함께 보존합니다. 비밀·원본 데이터·모델은 Git에서 제외합니다. 공개 Vercel의 새 브라우저 시험이나 EC2 이전 비교는 이번 결과에 포함하지 않습니다.

## 사용 흐름

1. **원본 업로드** — `/uploads`에서 nuScenes ZIP·TGZ·TAR.GZ를 선택합니다. 공식 `v1.0-mini.tgz`는 바로 업로드할 수 있습니다. 카메라 전용 워커가 켜져 있으면 보정값과 촬영 시각이 있는 연속 이미지 ZIP도 받아 3D 라벨을 생성합니다. [입력 예시와 결과 확인](../docs/seoul-camera-labeling.md)
2. **씬 등록·검색 준비** — 파일은 4,000,000바이트 조각으로 전송합니다. 서버는 압축을 검사하고 S3와 RDS에 기록합니다. 일반 nuScenes 업로드는 등록 후 CLIP 이미지 임베딩을 생성하며, 등록된 씬은 임베딩이 진행 중이어도 열 수 있습니다.
3. **라벨 생성** — 일반 nuScenes 업로드에서는 임베딩이 끝난 뒤 씬을 선택하고 **라벨 생성하기**를 누릅니다. 예를 들어 원본 `scene-0103`은 키프레임 40개, 원본 `scene-0061`은 39개입니다. 카메라 전용 ZIP은 변환이 끝나면 서버가 해당 장면의 VESPA 8class 작업을 자동으로 예약합니다.
4. **결과 확인·편집:** 같은 작업대에서 GT·예측, 카메라·LiDAR, 작업 기록을 확인합니다. 완료 결과를 서버에서 다시 조회하므로 새로고침 때문에 재추론할 필요가 없습니다. 객체의 클래스 변경·삭제·되돌리기와 편집 이력을 지원합니다.
5. **객체 기준 후처리:** 객체와 기준 프레임을 지정해 저장된 중간 상태에서 새 결과를 만듭니다. 기존 작업을 보존하고 이미지 검출·분할은 반복하지 않습니다. 캐시가 없는 과거 작업은 새 기본 결과가 필요합니다.

팀에서 공유한 **T1/0프레임, T3/18프레임**은 특정 작업의 예시입니다. 모든 씬에 고정 적용하지 않으며, 해당 예시를 동일하게 재현한 성능·품질 시험은 아직 하지 않았습니다. 객체 번호는 작업 내부에서만 유효합니다.

**팀원은 Windows·macOS·Linux의 브라우저로 같은 서비스 주소와 팀 계정을 사용합니다.** 팀원 PC에 Docker·AWS CLI·Vercel CLI·GPU 설치가 필요하지 않습니다. PowerShell 시작 명령은 현재 서버 역할을 맡은 Windows PC의 운영용입니다. Mac 자체에서 VESPA/CUDA 추론을 실행하는 지원과는 다르며, 실제 Safari/Mac 화면 검증은 아직 하지 않았습니다.

서비스의 Cognito 로그인은 데이터·GPU 실행 권한을 보호합니다. Vercel 로그인은 배포 관리 권한입니다. GitHub 자동 배포가 연결되면 허용된 브랜치에 push해 프론트를 배포하며, 팀원이 매번 Vercel CLI로 로그인할 필요는 없습니다. 로컬 백엔드·GPU 이미지는 Git push만으로 갱신되지 않습니다.

## 공개 화면 검증 이력 — 11월 12일

아래는 이전 공개 브라우저 확인 기록입니다. 11월 18일에는 loopback 정상 API로 새 dataset 21·job 13·recording 13의 전체 사이클을 검증했습니다. 최신 결과는 위 최적화 버전 표와 결과 문서를 따릅니다.

**11월 12일 17:58 KST 공개 서비스 확인:** Cognito 로그인 후 씬 10개, 검색 임베딩 **2,424/2,424장**, `scene-0061` 카메라 6개·GT·LiDAR 3D, 사용자 실행 작업 **#12의 진행 상태 조회**를 확인했습니다. 이때 #12는 실행 중이며 아래 화면은 예측 생성 완료 증거가 아닙니다. HTTP 400 조회 오류를 복구하는 동안 backend·AI 컨테이너와 작업 시작 시각을 유지했습니다.

**후속 결과:** #12는 18:00 완료 상태로 저장됐고 API에서 **39프레임·1,308개 박스**를 다시 조회했습니다. UI/DB 시각 차이는 약 30분 9초이며, worker의 AI 요청+결과 저장 구간은 약 30분 20초입니다. 이미지 검출·분할이 실행기 시간의 약 **84.3%**였습니다. [계측 범위와 시간 차이 설명](../docs/upload-measurement-2026-11-12.md#완료된-단일-씬-작업-12).

![Cloudflare 연결 복구 후 scene-0061과 작업 12 조회](../docs/images/cloudflare-recovered-2026-11-12.jpg)

<details>
<summary>업로드 화면·단일 씬 결과·초기화 후 화면</summary>

11월 11일 완료 작업 #3의 예측을 표시한 이전 작업대입니다.

![카메라와 LiDAR 3D를 함께 보여주는 씬 작업대](../docs/images/scene-workspace-2026-11-11.jpg)
![원본 업로드 전용 화면](../docs/images/upload-2026-11-11.jpg)
![scene-0103의 40프레임 라벨 생성 완료](../docs/images/scene-0103-completed-2026-11-11.jpg)
![2026-11-12 초기화 직후 공개 씬 목록](../docs/images/empty-scenes-2026-11-12.jpg)

</details>

11월 12일 새 코드 배포 → 팀 로그인 → 기존 10개 씬 조회를 확인했습니다. 이후 사용자 요청에 따라 **앱 데이터만 초기화**했습니다. DB 덤프를 별도 DB에 실제 복원해 **33개 테이블의 행 수 일치**를 확인했고, **S3 10개 객체의 key·size·ETag와 로컬 캐시·계정은 보존**했습니다. 새 원본 업로드·씬 추론은 사용자가 직접 수행하며 이전 실행의 결과와 구분해 계측합니다.

## 2026년 11월 혼합 배포 구조

```mermaid
flowchart TB
  U[사용자 브라우저] -->|화면·동일 출처 API| V[Vercel · React]
  V -->|HTTPS| T[Cloudflare 터널]
  subgraph PC[로컬 PC · Docker / WSL2]
    A[oauth2-proxy · 팀 로그인] --> N[Nginx · 인증 후 세션 헤더 제거]
    N --> B[Spring · 업로드·작업·DB 저장]
    B -->|작업 요청| G[FastAPI · CLIP / VESPA · RTX 5060 Ti 16GB]
    B <--> F[(원본·해제 데이터 캐시)]
    F --> G
    G --> R[(모델·후처리 캐시·RRD)]
  end
  T --> A
  subgraph AWS[AWS 서울 · 저장소와 인증]
    C[Cognito · 팀 사용자]
    S[(S3 · 원본 ZIP / TGZ)]
    D[(RDS PostgreSQL / pgvector)]
  end
  A <-. OIDC .-> C
  B <-->|HTTPS · 보관·복원| S
  B <-->|TLS · PC IP 제한| D
```

|구성|역할과 운영 조건|
|---|---|
|Vercel|React 정적 화면과 `/api`, `/oauth2` 전달. GPU 연산은 실행하지 않음|
|Cloudflare Quick Tunnel|Vercel에서 로컬 4180 Cognito 로그인 게이트웨이로 연결. 임시 주소이며 재시작 때 Vercel 연결 갱신 필요|
|Cognito + oauth2-proxy|기존 `team` 그룹 로그인과 브라우저 세션 쿠키 확인|
|내부 Nginx|인증을 마친 요청에서 Spring이 사용하지 않는 Cookie·Authorization 제거. 업로드 스트리밍·Range·멱등 키 보존. 호스트 포트 공개 없음|
|Spring Boot|입력 검증, 압축·원본 저장, catalog·작업 관리, 결과·편집 저장. DB 소유 서비스|
|FastAPI + 로컬 eGPU|CLIP 검색 임베딩, VESPA 추론, 후처리, Rerun export. 브라우저에 직접 공개하지 않음|
|S3|원본 압축 파일 보관. 캐시가 없을 때 원본 전체를 복원할 수 있음|
|RDS + pgvector|씬·GT·이미지 벡터·작업·예측·편집 이력. PC IP /32 제한과 TLS 인증서·호스트 검증|
|로컬 Docker 볼륨|압축 해제본·모델·중간 결과·RRD 재사용. 원격 저장소를 써도 로컬 공간은 필요|

AWS는 원본·업무 DB 외에 기존 **Cognito, IAM/STS 인증도 사용**합니다. 따라서 “AWS는 S3/RDS 외에는 전혀 사용하지 않는다”는 설명은 정확하지 않습니다. 노트북이 꺼지면 Vercel 화면 파일은 제공되어도 API·GPU 작업은 동작하지 않습니다. RRD와 후처리 파일은 아직 S3에 자동 백업하지 않습니다.

## 2026년 11월 혼합 배포를 선택한 이유

**보유 eGPU를 활용하고 팀이 접속할 주소와 원격 원본·DB를 유지하기 위한 시연용 선택**입니다. 전체 AWS보다 단순하거나 항상 빠르기 때문에 고른 구조는 아닙니다. 월 절감액과 전체 성능 우위도 아직 비교 측정하지 않았습니다.

|선택|장점|단점·적합한 상황|
|---|---|---|
|현재 Vercel + 로컬 연산 + S3/RDS|보유 GPU 활용, 공유 HTTPS UI, PC 수명과 분리된 원본·DB|PC·집 회선·터널에 의존, RDS 왕복과 S3 전송, 여러 서비스 운영. 시연 시간에 사용하는 MVP|
|전체 AWS|API·DB·GPU를 같은 리전에 배치, PC와 무관한 운영|GPU/API/DB·네트워크 비용과 클라우드 운영 필요. 상시 공개·동시 사용이 중요할 때 유리|
|전체 로컬|DB 왕복이 짧고 개발 구성이 단순|디스크·백업·장애 복구·외부 공유를 직접 책임. 단독 개발·실험에 적합|

**이전 AWS 구성 요소를 이번에 쓰지 않는 이유:**

|이전 요소|당시 목적|현재 판단|
|---|---|---|
|ECS Fargate 웹/API|EC2 호스트 관리 없이 컨테이너 실행|Spring을 보유 PC에서 실행. 대신 PC 종료 시 API 중단을 감수|
|EKS + CPU EC2|동일 이미지의 Kubernetes 배포 비교 검증|단일 GPU MVP에 두 웹/API 배포 경로를 유지할 필요가 작음. 클러스터 운영·비용 제외|
|GPU EC2 `g6.2xlarge` / L4 24GB|원격 VESPA·CLIP 연산|보유 RTX 5060 Ti 16GB 사용. 더 빠르다고 가정하지 않으며 GPU 내부 병목은 별도 개선|
|ECR·CloudFormation·GitHub OIDC|AWS 이미지 발행·인프라 재생성·단기 배포 권한|과거 자동화와 이력 보존. 현재 시작 명령이 AWS compute 배포를 실행하지 않음|
|RDS·S3|영속 DB·원본 보관|유지. RDS 실행·스토리지, S3 저장·요청·전송 비용은 남음|

전체 AWS로 돌아갈 때도 ECS와 EKS를 모두 쓸 필요는 없습니다. 상시 운영·동시 사용·PC 장애와 무관한 API가 필요해지면 **API/worker의 클라우드 이전부터** 다시 검토합니다. 현재 구조를 고가용성이나 마이크로서비스 확장성의 성과로 포장하지 않습니다.

Redis·Kafka·SQS·Elasticsearch는 도입하지 않았습니다. 작업 상태·선점은 PostgreSQL, 벡터 검색은 pgvector가 처리합니다. 별도 큐·캐시·검색 엔진은 실제 병목과 복구 요구를 확인한 뒤 검토합니다. Nginx를 추가하는 것만으로 모델 연산이나 대용량 전송이 빨라지지는 않습니다.

## 실제 병목과 개선 내용

**11월 12일 사용자 직접 업로드 실측:** 4.168GB TGZ의 공개 경로 전송 **11분 54초**, 서버 처리 관찰 대기 **3분 35초**, 합계 **15분 29초**였다. 서버 내부 S3 보관은 **141.5초**, RDS 등록은 **9.9초**였다. 이번 업로드의 우선 분석 대상은 전송 경로와 조각 사이 대기다. [측정 조건·조각별 시간·임베딩 완료 기록](../docs/upload-measurement-2026-11-12.md).

CLIP은 CUDA로 2,424장 저장을 완료했다. 중간 라벨 작업 때문에 2,208장에서 대기하는 실행 순서 문제가 드러났다. 사용자 흐름은 **임베딩 완료 → 사용자 버튼 클릭 → 선택한 씬 라벨링**으로 명확히 하며, 이 순서 검사의 변경·배포 상태는 별도 기록한다. 임베딩 완료가 라벨링 자동 실행을 뜻하지 않는다.

다음은 **11월 11일 실행의 관측값**입니다. 서로 다른 실행을 같은 조건의 벤치마크처럼 비교하지 않습니다.

|관측 구간|측정|해석|
|---|---:|---|
|TGZ 압축 해제·검증|약 47.8초|브라우저 전송 이후 서버 작업|
|S3 원본 보관|약 358.1초|해당 업로드의 긴 단계. DB/ORM만 바꾸어 해결할 문제 아님|
|DB 메타데이터 등록|약 13.0초|importer는 이미 JDBC 500행 batch 사용|
|scene-0103 작업 #5|40프레임·1,247박스·약 28분 16초|선택한 한 씬의 처리 시간|
|위 작업의 이미지 검출·분할|약 21분 7초|해당 추론의 가장 긴 단계. S3/RDS 통신이 주원인이라는 근거는 없음|

|문제|적용·검증한 조치|남은 일|
|---|---|---|
|어느 단계에서 기다리는지 불명확|HTTP request ID, 업로드·S3·DB import·CLIP·VESPA 내부·3D 단계 시간, JSONL/Markdown 보고서|새 사용자 시험에서 전체 시간과 단계별 기여도 비교|
|반복 전송·긴 공개 경로|분할 전송·같은 파일 재선택 재개, 같은 PC의 loopback 업로드 경로|S3 직접 multipart, 조각 병렬 전송은 미구현|
|검출·분할 비용|SAM `inference_mode` 적용, 1이미지·3박스 비교에서 동일 마스크 확인|Grounding DINO 이미지 특징 재사용·모델 상주·배치 처리 실험|
|결과를 다시 찾기 어려움|씬별 완료 작업 조회·재열기, 결과와 편집 이력 저장|원본 파일명·업로드 날짜 중심 정렬, 편집 override의 RRD 반영|
|재부팅 뒤 실행 준비 실패|Docker 준비 검사·쓰기 재개·GPU 실제 CUDA 확인·연결 동기화|호스트 GPU lost 원인과 반복 실행 안정성, 중단된 RUNNING 작업 자동 복구|
|Cloudflare 터널 발급 timeout/429|Microsoft 비공개 터널로 임시 복구 후 11월 12일 재발급 성공. Cloudflare 복귀 시 Microsoft 토큰 전달 제거|고정 도메인·named tunnel은 미구성. 제공자 교체가 GPU 추론을 빠르게 한다는 근거는 없음|
|로그인 후 씬·작업 조회 HTTP 400|Tomcat `Request header is too large` 확인. 인증 뒤 내부 Nginx에서 불필요한 세션 헤더 제거 후 실제 로그인 화면 조회 복구|익명 401 유지, 합성 12KB 쿠키·4.2MB 업로드·206 Range 회귀 검사. [원인과 검증](../docs/http-400-header-troubleshooting-2026-11-12.md)|
|Docker 로그 조회 누락|최근 tail과 시간 조회 대조, 불일치 보고, 유휴 컨테이너 재생성 후 수집 확인|무손실 로그 플랫폼을 구현한 것은 아님|

SAM 부분 시험의 최대 CUDA 할당량은 **8,042 → 2,796MiB**, 시간 중앙값은 **0.793 → 0.697초**였습니다. **전체 씬 속도·VRAM 개선율이 아닙니다.** 스레드를 무작정 늘리지 않았으며, BLAS/OMP 기본 1은 작은 CPU 연산의 과도한 스레드 생성을 피하려는 기존 설정입니다. [측정 조건·실행 로그·후속 개선](../docs/troubleshooting-2026-11-11.md).

## 백엔드 구현을 설명할 때

- **JWT·세션·쿠키:** Cognito OIDC와 oauth2-proxy를 연결했습니다. JWT는 토큰 형식, 쿠키는 브라우저 전송 수단이며 대체 관계가 아닙니다. 자체 Spring JWT 인증 필터·Redis 세션을 구현한 것으로 설명하지 않습니다.
- **프록시 경계:** 로그인 쿠키는 oauth2-proxy에서 확인한 뒤 내부 Nginx가 제거합니다. Spring의 헤더 제한을 넘던 요청을 줄이는 조치이며 GPU 추론 속도 개선과는 별개입니다. Nginx 로그에는 method·path·status·요청/상위 서버 시간·request ID만 남기고 Cookie·Authorization·쿼리·본문은 기록하지 않습니다.
- **JPA·JDBC:** 일반 catalog·라벨 문서는 JPA를 사용하고 대량 import는 JDBC batch를 사용합니다. 작업 선점·예측·검색·객체 편집은 명시 SQL을 사용합니다. 특정 SQL과 왕복을 측정한 뒤 병목을 판단합니다.
- **작업·정합성:** dataset/scene 범위를 검증하고 idempotency key로 재시도 중복 생성을 막습니다. 완료 작업 조회는 새 추론을 시작하지 않습니다. 중단된 RUNNING 작업 자동 복구는 아직 검증되지 않았습니다.
- **관측:** 공통 ID와 경계별 시간을 추가했습니다. OpenTelemetry 분산 트레이싱이나 GPU 커널 프로파일러를 도입한 상태는 아닙니다.

코드 경로·인증 경계·트랜잭션·면접 답변과 학습 순서는 [상세 문서](../docs/architecture-and-measurement-2026-11-12.md)에 정리했습니다.

## 실행과 직접 시험

이미 설정한 Windows PC에서 저장소 루트를 기준으로 실행합니다. 처음 준비하는 환경은 [혼합 배포 설정](../docs/hybrid-setup.md)을 먼저 따릅니다. 비밀 설정은 Git·OneDrive 밖 `%LOCALAPPDATA%\DriveScene2Label\hybrid`에 보관합니다.

```powershell
# 기존 RDS 준비 + 로컬 서버/GPU + S3 세션 + 인증 터널 + Vercel 연결
powershell -ExecutionPolicy Bypass -File scripts/hybrid.ps1 -Action start

powershell -ExecutionPolicy Bypass -File scripts/hybrid.ps1 -Action status
# 로컬 서비스만 정지. DB·원본·캐시 볼륨은 보존
powershell -ExecutionPolicy Bypass -File scripts/hybrid.ps1 -Action stop
```

AWS/Vercel 로그인이 만료되면 각각 공식 CLI 로그인을 갱신합니다. `start`는 실행 중인 컨테이너를 재생성하지 않고 이미 검증된 Vercel production 소스로 터널 주소를 갱신합니다. **작업 트리의 새 코드를 배포하는 명령은 아닙니다.** 현재 보호된 `tunnel.json`의 provider는 `cloudflare`입니다. Quick Tunnel은 주소·가용성이 고정되지 않으며, 발급 실패 시 기존 공개 연결을 성공으로 표시하지 않습니다. Microsoft fallback은 별도의 요청 헤더 설정 복원과 검증 후 사용할 수 있습니다.

이 PC의 전송 경로를 줄이려면 [로컬 업로드](http://127.0.0.1:8080/uploads), 공개 서비스 경로를 측정하려면 [Vercel 업로드](https://drivescene2label.vercel.app/uploads)를 사용합니다. 두 경로는 같은 S3/RDS를 사용합니다. 업로드 도중 주소를 바꾸면 브라우저 재개 정보가 공유되지 않으므로 원래 탭에서 마칩니다. 로컬 업로드도 압축 해제·S3 보관·RDS 등록 시간은 필요합니다.

S3에는 시작할 인스턴스가 없습니다. 로컬 `stop`은 RDS를 중지하지 않으며 비용도 남습니다. RDS의 일시 중지는 최대 7일 후 자동 해제되고 저장공간 등의 비용은 계속됩니다. [AWS RDS 중지 설명](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html).

### 로그와 결과 보관

```powershell
# 수집기가 이미 실행 중이면 중복 실행하지 않습니다.
python scripts/hybrid/measurement.py begin
python scripts/hybrid/measurement.py watch

# 수집기를 마친 뒤 보고서를 갱신
python scripts/hybrid/measurement.py stop
python scripts/hybrid/measurement.py collect
```

`watch`는 최대 48시간 동안 30초 간격으로 수집합니다. PC 종료 후에는 다시 실행해야 합니다. `.local/hybrid/measurements/<UTC 시작 시각>/`에 다음을 보관하며 Git에 올리지 않습니다.

|파일|내용|
|---|---|
|`manifest.json`|시작 시각·Git revision·작업 트리 변경 여부. 시험 경로와 cold/warm 조건은 별도 기록|
|`events.jsonl`|허용한 request/upload/dataset/job/run ID와 단계·소요 시간|
|`report.json`, `report.md`|작업·단계별 횟수, p50/p95/최대, 실패·누락·수집 오류|

중첩된 시간을 합산하지 않습니다. 브라우저 측정은 프록시·재시도·polling을 포함한 자기 보고이며 순수 네트워크 시간이 아닙니다. CPU 시간도 CUDA 커널 시간이 아닙니다. 비밀번호·쿠키·검색 문장·센서 본문은 이 수집기에 저장하지 않습니다. 실제 라벨은 RDS, RRD·중간 산출물은 로컬 결과 볼륨에 별도로 저장합니다.

내부 Nginx의 요청 시간은 `docker logs --since 10m drivescene-hybrid-auth-upstream-1`로 별도 확인합니다. 이 로그는 현재 위 계측 수집기의 집계 대상은 아니며, Docker에서 10MB × 3개로 순환 보관합니다.

## 검증 범위와 배포

|검증|11월 12일 결과|
|---|---|
|백엔드 핵심 통합 / HTTP 필터|45개 / 1개 통과|
|프론트 단위 / fixture 브라우저 흐름|최신 비교 화면 병합 후 108개, 기존 4개 + 수동 실행·중단 표시 2개 통과|
|AI 계약·패치·계측|33개 통과, 고정 checkout에 패치 적용 포함|
|시작·터널·로그 수집·내부 프록시|30개 통과. 합성 12KB 쿠키 제거·4.5MB 업로드 무결성·Range 포함|
|제품 빌드|프론트·Spring 이미지·GPU 이미지 성공. PyArrow 중복 pin 수정|
|실제 환경|재부팅 후 CUDA 연산, Vercel 팀 로그인·씬 조회·초기화 후 빈 화면, 쓰기 재개 확인|
|백업·초기화|별도 DB 복원·33테이블 행 수 일치, S3 10객체 보존|
|새 대용량 업로드·검색·씬 추론|사용자 TGZ 업로드 dataset 6·10씬, CLIP 2,424장 완료. 사용자 실행 #12 scene-0061 완료, 39프레임·1,308박스 API 재조회|

GitHub 저장소를 기존 Vercel 프로젝트에 연결하고 **Production Branch를 `release-version`, Root Directory를 `frontend`**로 설정했습니다. 현재 `frontend/vercel.json`의 **Git 자동 배포는 false**이며 push는 GitHub CI를 실행합니다. 이번 공개 배포는 커밋을 고정하고 CI·빌드를 확인한 뒤 명시적으로 진행합니다. CI 성공이 Vercel 승격을 자동 차단하는 플랫폼 연동을 구현한 것은 아닙니다. 기존 ECS/EKS 배포 workflow는 수동이며 **push가 AWS compute를 켜지 않습니다.** [최신 배포 기록](../docs/manual-test-deployment-2026-11-18.md), [CI](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/ci.yml).

## 문서 안내

|문서|내용|
|---|---|
|[11월 18일 재배포·직접 시험](../docs/manual-test-deployment-2026-11-18.md)|현재 서비스 상태, 앱 초기화·복원, 새 사용자 시험 로그 위치|
|[Java S3 최적화 비교](../docs/s3-java-optimization-2026-11-18.md)|4.17GB 왕복·장애·재부팅 복구·기본 적용을 보류한 이유|
|[구조 선택·인증·DB·병목 분석](../docs/architecture-and-measurement-2026-11-12.md)|장단점, 코드 근거, 측정 해석, 면접·학습|
|[백엔드 실험과 선택 이유](../docs/backend-decisions-2026-12-01.md)|업로드·DB·캐시·GPU 대기열의 가설, 전후 값, 복잡성을 감수할 조건|
|[11월 12일 직접 업로드 실측](../docs/upload-measurement-2026-11-12.md)|공개 전송·S3·RDS·CLIP 시간과 실행 순서 문제|
|[현재 실행 설정](../docs/hybrid-setup.md)|보호된 설정·GPU·로그인·터널·재부팅|
|[트러블슈팅](../docs/troubleshooting-2026-11-11.md)|업로드 오류, 저장·3D·모델·실측 사례|
|[로그인 후 HTTP 400](../docs/http-400-header-troubleshooting-2026-11-12.md)|Tomcat 헤더 제한 진단, 인증 후 쿠키 제거, 작업 보존·회귀 검사|
|[API 명세](../README_API.md) / [작업 API](../docs/auto-label-jobs-api.md)|프론트·백엔드 계약|
|[라벨 편집](../docs/label-editing.md) / [Rerun](../docs/rerun-recording.md)|결과·수정 이력·3D 계약과 한계|
|[전체 로컬 개발](../docs/local-development.md) / [VESPA](../ai-server/VESPA.md)|모델 pin·환경변수·Docker·개발 테스트|
|[과거 전체 AWS 검증](../docs/aws-deployment-history-2026-11-09.md)|종료한 ECS/EKS/GPU 환경과 당시 CI/CD 기록|
|[구현 체크리스트](../docs/frontend-implementation-checklist.md)|구현 완료와 미검증 범위|

모델·nuScenes 원본·DB 덤프·추론 산출물·비밀 설정은 Git에 넣지 않습니다. 모델·데이터 라이선스는 원본 배포처를 따릅니다. VESPA upstream 변경은 고정 commit과 `ai-server/vespa-patches`로 관리합니다.
