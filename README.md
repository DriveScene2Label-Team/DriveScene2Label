# DriveScene2Label

주행 데이터에서 원하는 장면을 문장으로 찾고, 차량·보행자의 3D 박스를 자동으로 생성한 뒤 사람이 검토·수정하는 웹 도구입니다. 현재 릴리스는 nuScenes, A2D2, KITTI, CamVid와 개별 사진·라벨 파일을 받습니다.

[팀 서비스 열기](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets) · [라벨링이 끝난 장면 보기](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes/26?dataset=13&job=6&view=split) · [API 명세](README_API.md)

![같은 주행 장면의 여섯 방향 카메라 영상과 LiDAR 점군 위에서 3D 박스를 검토하는 화면](docs/images/scene-workspace-2026-11-11.jpg)

## 현재 사용 흐름

1. **데이터를 올립니다.** 팀 계정으로 로그인한 뒤 **업로드**에서 압축 파일 하나 또는 개별 사진과 라벨 파일을 선택합니다. 한 번에 최대 5GB를 올릴 수 있습니다. 센서 보정 파일과 원본 사진이 여러 폴더에 걸쳐 있으면 폴더 구조를 유지합니다. 사진과 라벨의 대응이 모호하면 **사진 연결 확인**에서 직접 연결할 수 있습니다. [업로드 화면 구현](frontend/src/features/labeling/DatasetUpload.tsx)
2. **장면을 찾습니다.** CLIP이 카메라 사진을 인덱싱하면 “교차로에 서 있는 차량” 같은 문장으로 검색할 수 있습니다. Spring API가 검색 문장과 사진의 임베딩을 pgvector로 비교해 관련 장면을 반환합니다. [검색 API와 점수](docs/scene-retrieval-api.md)
3. **라벨을 만들고 검토합니다.** nuScenes에서는 씬 전체나 선택한 키프레임에 대해 3D 박스를 생성합니다. 작업대에서 카메라 영상·점군·정답 라벨(GT)을 겹쳐 보고 박스 위치와 크기를 수정합니다. 수정본은 버전별로 저장하고 JSON으로 내려받을 수 있습니다. [라벨 편집 예시](docs/label-editing.md)

**입력에 따라 3D 위치의 의미가 달라집니다.** nuScenes와 LiDAR가 있는 A2D2는 실측 점군을 사용합니다. 보정된 연속 카메라 영상은 깊이와 카메라 이동을 추정해 점군을 만들고, CamVid·KITTI의 독립 사진은 카메라 기준의 3D 박스를 추정합니다. [센서별 처리와 서울 검증 기록](docs/performance/dataset-uploads-20261203/README.md)

**실제 결과.** 서울 환경에서 nuScenes의 `scene-0061` 39프레임에 3D 박스 1,306개를 저장했습니다. 이 씬에서 50m 이내를 평가한 정밀도는 70.35%, 재현율은 30.75%였습니다. 검토 화면에서 자동 라벨과 정답을 비교해 놓친 객체를 확인할 수 있습니다. [프레임별 평가와 기준](docs/performance/dataset-uploads-20261203/seoul-public-scene-0061-gt.json)

## 이전 방식에서 무엇을 바꿨나

- **정해진 형식 밖의 사진도 열 수 있게 했습니다.** 기존에는 알려진 데이터셋 구조를 기준으로 파일을 읽었습니다. 지금은 PNG 한 장만 담은 ZIP도 프레임으로 등록하고, 라벨 안의 이미지 참조가 명확하면 자동으로 연결합니다. PostgreSQL 통합 테스트에서 원본 사진을 다시 읽고 라벨링 작업을 큐에 넣는 단계까지 확인했습니다. [변경 전후와 테스트 범위 · PR #42](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/42)
- **같은 문장을 검색할 때 반복하던 계산을 줄였습니다.** 문장 임베딩을 캐시하고, pgvector 쿼리에서 이미지별 거리를 한 번 계산해 재사용하도록 실행 계획을 조정했습니다. 모델 예열 후 같은 문장을 반복한 로컬 HTTP 시험에서 전체 데이터셋 검색 중앙값은 **5.433초 → 0.246초**였습니다. 단일·전체 데이터셋 검색을 합쳐 전후 응답 54쌍이 일치했습니다. [검색 SQL](src/main/java/com/example/demo/nuscenes/repository/SceneSearchRepository.java) · [측정 조건과 결과](docs/optimization-resume-2026-11-18.md)
- **같은 사진의 특징을 객체 종류마다 다시 추출하던 연산을 줄였습니다.** Grounding DINO로 자동차와 보행자를 찾을 때, 사진의 윤곽과 질감을 추출하는 백본은 같은 입력을 받습니다. 서울에서 검증한 PyTorch 경로는 사진별 특징을 한 번 구해 10개 클래스가 공유합니다. 카메라 6장 기준 프레임당 백본 호출은 **60회 → 6회**가 됐습니다. 서울 L4의 별도 단일 키프레임 실험에서는 전처리부터 저장까지 PyTorch가 33.60초, TensorRT가 27.95초였고 두 실행 모두 최종 3D 박스 24개를 생성했습니다. [특징 재사용 전후](experiments/vespa-frame-opt/README.md) · [TensorRT 비교 로그](docs/performance/dataset-uploads-20261203/seoul-l4-tensorrt.json)
- **짧은 LiDAR 구간에서 멈추던 라벨링을 수정했습니다.** A2D2 스캔 8개를 처리할 때 지면 제거 단계가 데이터 범위 밖의 스캔을 읽었습니다. 앞뒤로 합칠 범위를 실제로 읽은 스캔 수에 맞춘 뒤, 같은 입력으로 서울 L4에서 키프레임 6개와 박스 57개를 생성했습니다. [오류 재현과 수정 · PR #28](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/28)

## 배포를 나눈 이유

이전 혼합 환경에서는 웹을 Vercel에 두고 로컬 GPU에서 추론해 팀 PC가 켜져 있어야 새 라벨을 만들 수 있었습니다. 현재 서울 구성에서는 웹과 Spring Boot API를 ECS Fargate에, FastAPI와 추론 모델을 NVIDIA L4가 달린 EC2에 둡니다. 원본 파일은 S3에, 작업 상태와 수정 이력은 RDS PostgreSQL에 저장합니다. 팀 운영자는 시연 일정에 맞춰 환경을 시작하거나 일시 중지하고, `AWS environment`의 `status` 결과에서 접속 주소를 확인할 수 있습니다. [이전 혼합 구성](docs/hybrid-mvp-update-2026-11-11.md) · [서울 GPU 구성](docs/seoul-camera-labeling.md) · [환경 상태 확인](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/workflows/aws-environment.yml)

## 로컬 실행과 개발 문서

Docker Compose v2와 압축을 푼 nuScenes 데이터가 필요합니다. 저장소 루트에서 `.env.example`을 `.env`로 복사하고 `POSTGRES_PASSWORD`와 `NUSCENES_HOST_PATH`를 설정한 뒤 실행합니다. [모델 준비와 NVIDIA GPU 실행 방법](docs/local-development.md)

```bash
docker compose up --build -d
cd frontend
npm ci
npm run dev
```

[로컬 웹](http://localhost:5173) · [프런트엔드 설정](frontend/README.md) · [모델 설치·라이선스](ai-server/ingest/gpu/README.md) · [CI와 배포](docs/aws-ecs-cicd.md) · [작업 복구](docs/operations-recovery.md) · [전체 개발 이력](docs/project-history.md)
