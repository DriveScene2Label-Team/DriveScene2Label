# 데이터 업로드와 CLIP 실험 · 2026-12-03

서울 계정에 바탕화면 압축 파일 6개를 브라우저로 업로드했다. 목록에서 524프레임, 파일 31,520개, 사용량 4.322 GB를 확인했다. CamVid는 4/4장, nuScenes는 2,424/2,424장 검색 준비를 완료했다. [서울 데이터 목록](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets) · [운영 브라우저 기록](seoul-browser.jsonl)

| 서울 등록 데이터 | 프레임 | 서울 등록 데이터 | 프레임 |
|---|---:|---|---:|
| [CamVid 마스크](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/8/frames) | 4 | [nuScenes mini](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes?dataset=13) | 404 |
| [A2D2 GT](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/9/frames) | 8 | [A2D2 원본](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/10/frames) | 8 |
| [KITTI GT](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/11/frames) | 50 | [KITTI 원본](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/12/frames) | 50 |

### 서울 운영 사이트의 전송과 검색 준비

| 서울 데이터 | 브라우저 전송 | 전송 후 서버 처리 | 브라우저 총시간 | S3 원본 쓰기 | CLIP 인덱스 |
|---|---:|---:|---:|---:|---:|
| CamVid 마스크 | 0.552초 | 3.093초 | 3.646초 | 1.101초 | 0.697초 |
| A2D2 GT | 1.340초 | 1.557초 | 2.896초 | 0.456초 | 1.635초 |
| A2D2 noGT | 1.114초 | 1.551초 | 2.664초 | 0.375초 | 1.621초 |
| KITTI GT | 1.284초 | 1.565초 | 2.849초 | 0.421초 | 3.709초 |
| KITTI noGT | 1.247초 | 1.545초 | 2.792초 | 0.425초 | 3.707초 |
| nuScenes mini | 131.499초 | 190.506초 | 322.005초 | 36.251초 | 237.911초 |

브라우저 총시간은 업로드 시작부터 등록 완료 응답을 확인할 때까지다. S3 쓰기는 서버 처리에 포함된다. CLIP 시간은 별도 인덱싱 워커가 시작해서 임베딩 저장을 마칠 때까지다. 업로드 세션과 데이터셋 ID로 CloudWatch 이벤트를 연결했다. [브라우저·S3 로그](seoul-production-upload.jsonl) · [운영 CLIP 배치 로그](seoul-production-clip.jsonl)

운영 인덱스 생성 당시 각 사진을 개별 AI 요청으로 처리했다. 사진 2,544장 모두 Spring의 개별 작업 로그가 있고, 같은 여섯 인덱싱 시간대의 GPU 이미지 처리 이벤트도 2,544건이다. nuScenes의 Spring 사진당 처리 시간은 중앙값 64 ms, 평균 97.10 ms였다. [사진별 DB·AI·저장 시간](seoul-clip-images.jsonl) · [GPU 디코딩·전처리·모델 시간](seoul-clip-gpu-stages.jsonl)

서울 운영 화면에서 CamVid 4/4장, A2D2 두 세트 각각 8/8장, KITTI 두 세트 각각 50/50장, nuScenes 2,424/2,424장의 인덱싱 완료를 확인했다. [네이티브 프레임 운영 확인](seoul-native-indexes.jsonl) · [nuScenes 운영 확인](seoul-browser.jsonl)

| 원본 ZIP의 GT | 전체 표본 | 첫 프레임 GT |
|---|---|---|
| CamVid | 분할 마스크 4장 | 자동차 40,851픽셀 · 보행자 731픽셀 |
| A2D2 GT | 8장 · 3D 박스 62개 | 자동차 7 · 보행자 1 · 트럭 1 |
| KITTI GT | 50장 · 객체 204개 · 별도 평가 제외 영역 145개 | 보행자 1 |

GT가 없는 두 ZIP은 동일한 센서 입력만 제공한다. A2D2를 Windows에서 재현할 때 OpenCV가 한글 폴더의 PNG를 열지 못해서 경로 열기와 픽셀 디코딩을 분리했다. 수정 후 로컬 CPU에서 KISS-ICP 1.3.0으로 GT ZIP은 1.427초, noGT ZIP은 1.164초에 8스캔을 각각 6키프레임으로 변환했다. [프레임별 원본 출처와 GT 집계](native-source-gt.jsonl) · [LiDAR 변환 시간](a2d2-lidar-conversion.jsonl)


### 로컬 업로드와 별도 서울 L4 배치 실험

| 입력과 원본 출처 | 실험 화면 | 로컬 전송 / 등록 | 서울 CLIP 저장 | GPU 신규 계산 / 재사용 | 배치 실험 시간 |
|---|---|---:|---:|---:|---:|
| CamVid 마스크 · [SegNet](https://github.com/alexgkendall/SegNet-Tutorial/tree/bb68b64e72cb004b3ed927fee0f5624dd8097498/CamVid) | [4프레임](http://127.0.0.1:18468/datasets/1/frames) | 1.25 / 4.31초 | 4 | 4 / 0 | 0.368초 |
| KITTI GT · [KITTI Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d) | [50프레임](http://127.0.0.1:18468/datasets/2/frames) | 2.11 / 3.64초 | 50 | 50 / 0 | 2.865초 |
| KITTI GT 없음 · [KITTI Object](https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d) | [50프레임](http://127.0.0.1:18468/datasets/3/frames) | 2.33 / 3.00초 | 50 | 0 / 50 | 0.035초 |
| A2D2 LiDAR + GT · [Audi](https://a2d2-dataset.github.io/) | [8프레임](http://127.0.0.1:18468/datasets/4/frames) | 1.94 / 1.75초 | 8 | 8 / 0 | 0.970초 |
| A2D2 LiDAR · GT 없음 · [Audi](https://a2d2-dataset.github.io/) | [8프레임](http://127.0.0.1:18468/datasets/5/frames) | 1.19 / 1.11초 | 8 | 0 / 8 | 0.007초 |
| nuScenes mini · [Motional 원본 TGZ](https://motional-nuscenes.s3.amazonaws.com/public/v1.0/v1.0-mini.tgz) | [10개 씬](http://127.0.0.1:18468/scenes?dataset=6) | 92.30 / 870.33초 | 2,424 | 2,424 / 0 | 150.471초 |

원본 센서와 정답을 직접 비교할 때는 다음 파일을 열 수 있다.

- CamVid의 같은 프레임에서 도로 사진과 클래스 ID를 비교한다. [RGB 사진](https://raw.githubusercontent.com/alexgkendall/SegNet-Tutorial/bb68b64e72cb004b3ed927fee0f5624dd8097498/CamVid/train/0001TP_006750.png) · [정답 마스크](https://raw.githubusercontent.com/alexgkendall/SegNet-Tutorial/bb68b64e72cb004b3ed927fee0f5624dd8097498/CamVid/trainannot/0001TP_006750.png)
- KITTI 실험은 공개 이미지 아카이브에서 앞쪽 50프레임을 범위 요청으로 읽었다. 아래는 배포처의 전체 ZIP이다. [왼쪽 컬러 카메라](https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_image_2.zip) · [보정값](https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_calib.zip) · [훈련 라벨](https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_label_2.zip)
- A2D2의 같은 시각, 전방 중앙 카메라 프레임 91에서 세 원본을 대조할 수 있다. [카메라 PNG](https://audi-autonomous-driving-dataset.s3.eu-central-1.amazonaws.com/camera_lidar_semantic_bboxes/20180807_145028/camera/cam_front_center/20180807145028_camera_frontcenter_000000091.png) · [LiDAR NPZ](https://audi-autonomous-driving-dataset.s3.eu-central-1.amazonaws.com/camera_lidar_semantic_bboxes/20180807_145028/lidar/cam_front_center/20180807145028_lidar_frontcenter_000000091.npz) · [3D 박스 JSON](https://audi-autonomous-driving-dataset.s3.eu-central-1.amazonaws.com/camera_lidar_semantic_bboxes/20180807_145028/label3D/cam_front_center/20180807145028_label3D_frontcenter_000000091.json)

전송은 로컬 Spring 조각 업로드가 파일 전체를 수신할 때까지 측정했다. 등록은 전송 완료 요청부터 서버가 압축 해제와 DB 등록을 완료했다고 응답한 시점까지다. 등록 후 로컬 계정의 사용량은 4,322,170,448바이트로 원본 6개 크기의 합과 같았다. 예약량은 0바이트, 한도는 20GB였다. 네이티브 데이터셋에서는 대표 카메라 원본 바이트를 대조했고, A2D2에서는 LiDAR NPZ도 대조했다. [전송·등록 원시 로그](local-upload.jsonl) · [크기·체크섬·씬 구성](input-inventory.jsonl)

서울 GPU 실험은 `ViT-L-14-quickgelu/openai`, `lr-square-crop-mean`, 768차원 벡터를 사용했다. KITTI·A2D2의 GT 유무 쌍은 이미지 바이트가 같아 실험 중 벡터 58개를 재사용했다. 2,544개 항목을 저장한 후 각 세트에서 `street with buildings`를 검색했다. nuScenes의 GPU 인덱싱은 초당 약 16.1장이었다. 표의 인덱싱 시간에는 벡터 파일 저장이 포함된다. 원본 다운로드는 별도로 측정했다. [서울 배치별 측정·검색 결과](seoul-clip.jsonl) · [nuScenes 공식 배포본 SHA-256](seoul-official-mini.json)

로컬 앱은 같은 검색어를 실제 PostgreSQL 인덱스에서 조회했다. nuScenes 사진 2,424장의 파일별 SHA-256, 메타데이터 체크섬, 프레임 토큰, 모델과 전처리를 확인한 뒤 로컬 이전 실험에서 2,419개 벡터를 재사용했다. 서울 GPU에서는 nuScenes 2,424장을 모두 새로 계산했다. [로컬 검색 결과](local-search.jsonl) · [캐시 대조 기록](mini-verified-cache.json)

### 변경 코드

- CamVid·KITTI·A2D2에서 nuScenes와 같은 프레임 탐색·라벨 생성 인스펙터를 열고, 실측 LiDAR 유무에 맞춰 모델을 실행한다. [공통 작업창과 모델 연결 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/26)
- 라벨 요청, 워커 시작, 모델 종료와 GT 비교를 프레임 ID로 연결했다. 앱·GPU의 이미지 빌드가 서로 취소하던 문제는 컴포넌트별 빌드 그룹으로 수정했다. [실측·워커 로그 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/27)
- 짧은 구간에서 실제 스캔 개수에 맞춰 지면 제거 범위를 조정했다. 이 수정은 서울 L4에서 같은 입력의 실패와 성공을 차례로 확인했다. [LiDAR 구간 수정 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/28) · [서울 앱 배포](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/runs/46948545103) · [서울 GPU 배포](https://github.com/DriveScene2Label-Team/DriveScene2Label/actions/runs/46949417951)

- [업로드·즉시 숨김 수정 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/24)에서 CamVid·KITTI 원본 등록, 전송 중 임시 파일 복구, 삭제 요청 이후 목록 숨김을 추가했다.
- [A2D2·CLIP 검색 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/25)에서 A2D2 센서 짝맞춤, 원본 프레임 검색, 기존 카탈로그의 인덱스 대기열 등록을 추가했다.
- [워커 분리·성능 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/23)에서 작업 커밋 후 해당 그룹을 깨우고, 카메라 워커는 RabbitMQ의 깊이·변환 큐를 각각 구독한다. 실험 전 서울에서 두 큐의 소비자는 각각 1개였고 대기·미확인 메시지는 0개였다. [서울 워커·CLIP 문장 임베딩 점검](seoul-gpu.json)

### 로컬 재검증

검증용 Spring 서버와 빈 실험 DB를 준비한다. 업로드 측정 스크립트는 루프백 주소만 사용한다. 다음 명령에서 `DATASET_DIR`은 압축 파일이 있는 실제 디렉터리로 바꾼다. 모델과 서버의 부하에 따라 측정 시간은 달라진다.

```sh
python scripts/measure_experiment_inputs.py DATASET_DIR inventory.jsonl
python scripts/verify_experiment_uploads.py DATASET_DIR inventory.jsonl upload.jsonl --port 18465
python scripts/record_experiment_search.py search.jsonl --port 18468 --expected 6
```

### 프레임 라벨링과 씬 라벨링

**서울의 이번 실측은 PyTorch 실행이다.** 작업 #6 프로세스의 모델 단계에서 Grounding DINO 이미지 특징 재사용(`backbone`)과 SAM 추론 모드가 켜져 있었다. 실행 중인 프로세스의 TensorRT 라이브러리 매핑은 없었고, VESPA 파이썬 환경에서 TensorRT를 임포트할 수 없었다. 모델·서빙 디렉터리의 엔진 파일은 0개였다. RTX 5060 Ti의 TensorRT 배치 6·혼합 FP16 성능은 별도 로컬 실험에서 얻었다. 서울에는 UniDepth V2의 고정 리비전 가중치와 DROID-SLAM 체크포인트가 있으며 연속 카메라 ZIP에서 사용하는 경로다. [운영 프로세스·체크포인트 확인](seoul-active-model-backend.json) · [로컬 TensorRT 성능 실험](../../../experiments/vespa-frame-opt/README.md)

서울 브라우저에서 작은 표본부터 각 데이터셋의 첫 사진을 선택해 아래 순서로 실행했다. CamVid와 KITTI의 시간에는 모델 프로세스 기동, 로딩, 추론, 결과 직렬화가 포함된다. A2D2의 시간에는 실측 LiDAR 8스캔 변환과 6키프레임의 씬 추론이 포함된다. 처리량은 출력 키프레임 수를 해당 시간으로 나눈 값이다.

| 운영 표본 | 작업 대기 | 라벨 생성 | 프레임/초 | 생성 결과 | 해당 프레임의 GT 비교 |
|---|---:|---:|---:|---|---|
| CamVid GT | 14 ms | 12.134초 | 0.0824 | 1장, 객체 5개 | 자동차 IoU 46.25%, 보행자 91.53%, 평균 68.89% |
| A2D2 GT | 10 ms | 56.382초 | 0.1064 | 6키프레임, 3D 박스 57개 | GT 9개, BEV 중심 2 m 기준 정탐 7, 오탐 5, 미검출 2 |
| A2D2 noGT | 4 ms | 55.178초 | 0.1087 | 6키프레임, 3D 박스 57개 | — |
| KITTI GT | 12 ms | 10.782초 | 0.0927 | 1장, 2D 박스 4개 | 보행자 GT 1개 검출, 박스 IoU 85.62% |
| KITTI noGT | 4 ms | 10.682초 | 0.0936 | 1장, 2D 박스 4개 | — |

CamVid는 클래스별로 원본·예측 마스크의 합집합에서 둘이 어긋난 비율을 구해 평균하면 31.11%다. KITTI 첫 사진에서 보행자 GT 박스 좌표는 [712.40, 143.00, 810.73, 307.92]픽셀이고 예측은 [714, 151, 805, 313]픽셀이었다. 나머지 예측 세 개는 자전거로 평가 클래스 밖이다. KITTI GT의 순수 추론은 2.583초, noGT는 2.546초였다. [KITTI 원본 좌표와 예측](kitti-public-box-gt.json) · [프레임별 출력과 GT 로그](seoul-label-events.jsonl) · [모델 로드·추론 시간](seoul-frame-models.jsonl)

A2D2 첫 프레임에는 자동차 7대, 보행자 1명, 트럭 1대가 있다. 센서 반경 50 m에서 클래스가 같고 평면 중심 간격이 2 m 이하인 쌍 7개를 매칭했다. 미검출률은 22.22%, 매칭된 박스의 3D 중심 거리 평균은 1.059 m였다. 같은 예측을 카메라에 투영해 2D 박스 IoU 0.5로 평가하면 정탐 6, 오탐 6, 미검출 3이고 매칭 IoU 평균은 67.18%다. 원본 박스의 속도 GT 필드는 없다. [원본·예측 좌표 쌍과 3D 오차](a2d2-public-3d-gt.json) · [GT 세트의 모델 단계](a2d2-gt-stages.jsonl) · [noGT 세트의 모델 단계](a2d2-nogt-stages.jsonl)

두 A2D2 실행의 VESPA 결과에는 샘플별 월드 좌표, 크기, 회전, 속도와 추적 ID가 들어 있다. 각 실행의 원본 파일 바이트를 SHA-256으로 대조해 저장했다. [A2D2 GT 입력의 예측 JSON](a2d2-gt-predictions.json) · [A2D2 noGT 입력의 예측 JSON](a2d2-nogt-predictions.json)

CamVid의 첫 제출은 웹 교체 중 HTTP 503을 받았다. 배포 완료 후 같은 버튼을 누르자 14 ms 만에 워커가 작업을 가져갔고, 저장된 결과에는 객체 5개가 있었다. 모델 로딩은 3.192초, 순수 추론은 3.880초, 모델 프로세스의 전체 경과 시간은 12.134초였다. [첫 HTTP 요청](seoul-first-submit.json) · [작업 이벤트](seoul-label-events.jsonl) · [저장 결과에서 읽은 모델 시간](seoul-frame-models.jsonl)

A2D2의 첫 운영 실행은 지면 제거에서 종료됐다. VESPA는 끝 프레임에서 누적 범위를 한쪽으로 옮기므로 기본 반경 5에 실제 스캔이 11개 필요했다. 이 구간에 있는 스캔 8개에서 반경을 3으로 조정한 뒤 서울 L4 격리 검증에서 키프레임 6개, 3D 박스 57개를 생성했다. 같은 변경은 좁은 화면에서 카메라 영상과 평면도가 모두 보이게 하고 라벨 생성 단축 버튼으로 인스펙터를 열 수 있게 했다. [실패한 실행의 마지막 50줄](a2d2-first-failure.log) · [수정 후 단계별 시간](a2d2-window-probe.jsonl) · [수정 PR](https://github.com/DriveScene2Label-Team/DriveScene2Label/pull/28)

서울 GPU에서 먼저 실행한 격리 실험의 scene-0061은 원본의 39개 샘플 토큰과 결과 토큰이 모두 일치했고 3D 박스 1,306개가 생성됐다. [결과 검증과 클래스별 수량](seoul-scene-0061-artifact.json) · [운영 scene-0061](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes/26?dataset=13&view=split)

| 평가 대상 | 추론 단계 소요 시간 | 처리 속도 | GT / 정탐 / 오탐 / 미검출 | 정밀도 / 재현율 | 위치·속도 오차 |
|---|---:|---:|---:|---:|---|
| 서울 L4 격리 실험 · scene-0061 | 1,321.07초 | 0.0295 프레임/초 | 2,940 / 904 / 381 / 2,036 | 70.35% / 30.75% | 중심 0.419 m · 속도 벡터 0.518 m/s |
| 서울 사이트 작업 #6 · scene-0061 | 1,327.99초 | 0.0294 프레임/초 | 2,940 / 904 / 381 / 2,036 | 70.35% / 30.75% | 중심 0.419 m · 속도 벡터 0.518 m/s |

운영 작업 #6은 12월 3일 04시 52분(KST)에 39프레임의 3D 박스 1,306개를 저장했다. 이 중 반경 조건을 만족하는 1,285개를 평가했다. 속력 절대오차 평균은 0.377 m/s, 속력 가중 절대 백분율 오차는 47.82%였다. [사이트에서 결과 열기](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes/26?dataset=13&job=6&view=split) · [프레임별 GT·오차](seoul-public-scene-0061-gt.json) · [원본 예측](public-scene-0061-predictions.json) · [단계별 시간](public-scene-0061-stages.jsonl) · [데이터셋 6개 통합 측정](seoul-benchmark.jsonl)

첫 모델 단계 시작에서 마지막 단계 종료까지 측정했다. 같은 프레임·클래스에서 BEV 중심 거리 2 m 이내인 쌍을 가까운 순서대로 한 번씩 매칭했다. 반경 50 m 안의 예측 1,285개를 평가했고, GT는 해당 범위에서 실제 LiDAR 점이 한 개 이상인 박스다. 미검출률은 69.25%다. 속도 GT를 계산할 수 있었던 정탐 902개의 GT 평균 속력은 0.788 m/s였다. [클래스별 실측 로그](seoul-scene-0061-gt.json) · [평가 코드](../../../scripts/measure_nuscenes_label_run.py)

이 격리 실험에서 예측 평균 속력은 0.868 m/s, 속력 절대오차 평균은 0.377 m/s였다. 속력 오차율은 각 쌍의 속력 절대차 합을 GT 속력 합으로 나눈 47.82%다. 영상 검출·분할에 991.20초가 들었고 전체 단계 시간의 75.03%를 차지했다. 그 안에서 Grounding DINO는 644.44초, SAM은 295.02초를 사용했다. [2,140개 단계 이벤트](isolated-scene-0061-stages.jsonl) · [서울 GPU와 PyTorch 버전](seoul-gpu-runtime.json)

네이티브 작업창은 nuScenes와 같은 툴바·타임라인·인스펙터를 쓴다. CamVid와 KITTI Object는 선택한 한 장의 Grounding DINO + SAM 예측을 저장한다. CamVid는 자동차·보행자의 클래스별 픽셀 IoU에서 미분류 픽셀을 제외한다. KITTI는 자동차·보행자·트럭의 2D 박스를 IoU 0.5에서 일대일 매칭한다. A2D2 전방 데이터는 실제 스캔과 촬영 시각으로 KISS-ICP를 실행하고 변환된 씬에서 VESPA 8class를 실행한다. 키프레임의 월드 좌표 박스를 원본 카메라와 평면도에 투영한다. 8개 스캔 간격은 최대 8.434초로, 표본의 차량 궤적 정확도는 별도 검증이 필요하다.

보정값과 연속 촬영 시각을 포함한 카메라 전용 센서 ZIP은 UniDepth V2와 DROID-SLAM으로 변환하고 VESPA에 `acc_M=2`, `use_lidar=false`를 적용한다. CamVid 정지 이미지 4장과 KITTI Object 개별 프레임에는 연속 주행 시각 정보가 없다.

### 검증 및 재집계

### L4에서 측정한 TensorRT와 모델 재사용

실험 코드 커밋 `643c4b5`는 `b47efc6`에서 릴리스에 들어갔다. 당시 운영 VESPA는 PyTorch 검출기를 호출했다. 같은 모델 리비전의 혼합 FP16 그래프 네 개를 SHA-256으로 확인한 후 서울 L4에서 엔진을 빌드했다. 엔진은 모델 볼륨에 저장되고 작업 사이에 재사용된다. 여섯 카메라의 900×1600 입력을 지원하며, 다른 카메라 구성은 기존 PyTorch 경로를 사용한다.

| scene-0061 첫 프레임 · 동일 입력 | 검출 단계 | 엔진 로드 | 전체 단계 | 2D 검출 / 3D 박스 |
|---|---:|---:|---:|---:|
| PyTorch 이미지 특징 재사용 | 16.50초 | — | 33.60초 | 45 / 24 |
| TensorRT 혼합 FP16 · 배치 6 | 7.25초 | 2.91초 | 27.95초 | 45 / 24 |

두 실행의 3D 박스 중심 최대 차이는 0 m, 2D 박스 모서리 최대 차이는 1픽셀이었다. CamVid 첫 사진은 상주 워커에서 첫 실행 9.42초, 두 번째 실행 3.12초였고 객체 5개와 좌표·점수가 일치했다. 이 워커는 유휴 시간에 가중치를 호스트 메모리에 놓아 다른 작업이 GPU를 사용할 수 있게 한다. [L4 엔진 빌드·씬 비교](seoul-l4-tensorrt.json) · [CamVid 재사용 실측](seoul-frame-worker-cache.json)

프런트엔드 테스트 124개와 TypeScript 검사를 통과했다. 실제 mini 메타데이터를 사용한 센서 설정·누적 범위 테스트 18개와 카탈로그 프레임 테스트 4개도 통과했다. 설치 환경은 [서울 GPU 기록](../../../ai-server/ingest/gpu/README.md)에 있다.

```sh
python scripts/summarize_label_benchmark.py docs/performance/dataset-uploads-20261203
python scripts/measure_nuscenes_label_run.py /path/to/nuscenes-root /path/to/vespa-run --scene scene-0061 --per-frame
```
