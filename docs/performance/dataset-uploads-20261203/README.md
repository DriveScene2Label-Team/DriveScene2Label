# 데이터 업로드와 CLIP 실험 · 2026-12-03

서울 계정에 바탕화면 압축 파일 6개를 브라우저로 업로드했다. 목록에서 524프레임, 파일 31,520개, 사용량 4.322 GB를 확인했다. CamVid는 4/4장, nuScenes는 2,424/2,424장 검색 준비를 완료했다. [서울 데이터 목록](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets) · [운영 브라우저 기록](seoul-browser.jsonl)

| 서울 등록 데이터 | 프레임 | 서울 등록 데이터 | 프레임 |
|---|---:|---|---:|
| [CamVid 마스크](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/8/frames) | 4 | [nuScenes mini](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes?dataset=13) | 404 |
| [A2D2 GT](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/9/frames) | 8 | [A2D2 원본](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/10/frames) | 8 |
| [KITTI GT](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/11/frames) | 50 | [KITTI 원본](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/datasets/12/frames) | 50 |

아래 표의 전송·등록 시간은 별도 로컬 Spring 실험에서 측정했다. 서울 L4 배치 실험은 공식 원본의 사진 바이트를 확인한 뒤 실행했다.

서울 운영 화면에서 CamVid 4/4장, A2D2 두 세트 각각 8/8장, KITTI 두 세트 각각 50/50장, nuScenes 2,424/2,424장의 인덱싱 완료를 확인했다. [네이티브 프레임 운영 확인](seoul-native-indexes.jsonl) · [nuScenes 운영 확인](seoul-browser.jsonl)

| 원본 ZIP의 GT | 전체 표본 | 첫 프레임 GT |
|---|---|---|
| CamVid | 분할 마스크 4장 | 자동차 40,851픽셀 · 보행자 731픽셀 |
| A2D2 GT | 8장 · 3D 박스 62개 | 자동차 7 · 보행자 1 · 트럭 1 |
| KITTI GT | 50장 · 객체 204개 · 별도 평가 제외 영역 145개 | 보행자 1 |

GT가 없는 두 ZIP은 동일한 센서 입력만 제공한다. A2D2를 Windows에서 재현할 때 OpenCV가 한글 폴더의 PNG를 열지 못해서 경로 열기와 픽셀 디코딩을 분리했다. 수정 후 로컬 CPU에서 KISS-ICP 1.3.0으로 GT ZIP은 1.427초, noGT ZIP은 1.164초에 8스캔을 각각 6키프레임으로 변환했다. [프레임별 원본 출처와 GT 집계](native-source-gt.jsonl) · [LiDAR 변환 시간](a2d2-lidar-conversion.jsonl)


| 입력과 원본 출처 | 실험 화면 | 전송 / 등록 | 서울 CLIP 저장 | GPU 신규 계산 / 재사용 | 인덱싱 시간 |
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

서울 GPU에서 먼저 실행한 격리 실험의 scene-0061은 원본의 39개 샘플 토큰과 결과 토큰이 모두 일치했고 3D 박스 1,306개가 생성됐다. [결과 검증과 클래스별 수량](seoul-scene-0061-artifact.json) · [운영 scene-0061](https://ds-1232020f3ead418195dd7bf737644735.ecs.ap-northeast-2.on.aws/scenes/26?dataset=13&view=split)

| 평가 대상 | 추론 단계 소요 시간 | 처리 속도 | GT / 정탐 / 오탐 / 미검출 | 정밀도 / 재현율 | 위치·속도 오차 |
|---|---:|---:|---:|---:|---|
| 서울 L4 격리 실험 · scene-0061 | 1,321.07초 | 0.0295 프레임/초 | 2,940 / 904 / 381 / 2,036 | 70.35% / 30.75% | 중심 0.419 m · 속도 벡터 0.518 m/s |

첫 모델 단계 시작에서 마지막 단계 종료까지 측정했다. 같은 프레임·클래스에서 BEV 중심 거리 2 m 이내인 쌍을 가까운 순서대로 한 번씩 매칭했다. 반경 50 m 안의 예측 1,285개를 평가했고, GT는 해당 범위에서 실제 LiDAR 점이 한 개 이상인 박스다. 미검출률은 69.25%다. 속도 GT를 계산할 수 있었던 정탐 902개의 GT 평균 속력은 0.788 m/s였다. [클래스별 실측 로그](seoul-scene-0061-gt.json) · [평가 코드](../../../scripts/measure_nuscenes_label_run.py)

네이티브 작업창은 nuScenes와 같은 툴바·타임라인·인스펙터를 쓴다. CamVid와 KITTI Object는 선택한 한 장의 Grounding DINO + SAM 예측을 저장한다. CamVid는 자동차·보행자의 클래스별 픽셀 IoU에서 미분류 픽셀을 제외한다. KITTI는 자동차·보행자·트럭의 2D 박스를 IoU 0.5에서 일대일 매칭한다. A2D2 전방 데이터는 실제 스캔과 촬영 시각으로 KISS-ICP를 실행하고 변환된 씬에서 VESPA 8class를 실행한다. 키프레임의 월드 좌표 박스를 원본 카메라와 평면도에 투영한다. 8개 스캔 간격은 최대 8.434초로, 표본의 차량 궤적 정확도는 별도 검증이 필요하다.

보정값과 연속 촬영 시각을 포함한 카메라 전용 센서 ZIP은 UniDepth V2와 DROID-SLAM으로 변환하고 VESPA에 `acc_M=2`, `use_lidar=false`를 적용한다. CamVid 정지 이미지 4장과 KITTI Object 개별 프레임에는 연속 주행 시각 정보가 없다.
