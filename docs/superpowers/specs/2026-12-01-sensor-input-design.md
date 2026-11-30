# 사용자 센서 데이터 → VESPA 입력 변환 설계 (2026-12-01)

대화로 합의한 기획을 정리한 문서다. 구현 계획은 `docs/superpowers/plans/2026-12-01-*.md`를 따른다.

## 배경

- VESPA는 nuScenes 형식(키프레임 JPG, `LIDAR_TOP` .bin, calibrated_sensor, ego_pose, sample_data 체인)만 읽는다.
- 카메라 1~6대는 이미 지원한다. 작업 트리에 아직 커밋되지 않은 `ai-server/services/sensor_setup.py`가 이웃 카메라 쌍을 자동으로 계산하고 `SENSOR_*` 422로 거절한다.
- VESPA는 사진 크기를 고정하지 않는다. 사진과 K(intrinsic)만 서로 맞으면 된다.
- 주 고객은 B2B(센서 장비와 보정 파일을 가진 회사·연구실)다. 현재 목적은 학업용이며, 비상업 라이선스(UniDepth CC BY-NC, ORB-SLAM3 GPL 등)는 학업 범위에서만 허용한다.

## 입력 3종과 처리

| 입력 | VESPA | 처리 |
|---|---|---|
| ① LiDAR + 카메라 | 그대로 | 형식 변환, 시간 동기화, ego pose(GPS/IMU 또는 LiDAR odometry) |
| ② 카메라만 | 가짜 LiDAR | UniDepth V2 깊이 → DROID-SLAM RGB-D pose → 가짜 `LIDAR_TOP` |
| ③ LiDAR만 | 불가 | `SENSOR_CAMERA_REQUIRED`(422)로 거절. 이미 구현됨. 별도 경로(LiDAR 3D 검출기)는 범위 밖 |

### 공통 출력 (nuScenes 형식)
- Spring importer가 읽는 13개 테이블(log, map, scene, sample, sensor, calibrated_sensor, ego_pose, sample_data, category, instance, visibility, attribute, sample_annotation)을 모두 만든다. 정답 라벨 관련 테이블은 빈 배열로 둔다.
- 키프레임은 2 Hz다. 키프레임 사이 LiDAR sweep도 넣는다. VESPA 로더는 `LIDAR_TOP`의 next 체인을 따라간다.
- 사용자 입력은 LiDAR(②에서는 rig) 좌표계 기준이다. 출력 ego 원점은 그 원점 바로 아래 지면에 둔다. `LIDAR_TOP` calibrated_sensor는 `[0, 0, h]`(회전 없음)이고 h는 LiDAR(rig 원점)의 지면 위 높이다. VESPA 지면 제거가 LiDAR 좌표계에서 z = -h 주변 ±1 m를 지면 후보로 쓰기 때문이다(`remove_ground.py`). h는 rig.json `lidar_height_m`(①)이나 `camera_height_m - pose 카메라 z`(②)로 정하고, 없으면 도로면으로 추정한다. ②에서는 rig 원점에 가상 `LIDAR_TOP`을 둔다. (2026-12-01 교차 검증 C1로 변경: 처음 설계는 항등 보정이었다.)
- version 폴더는 `v1.0-mini` 또는 `v1.0-trainval`이어야 한다(Spring 업로드·VespaService·VESPA 로더). 기본값은 `v1.0-trainval`이다. scene 이름은 `scene-NNNN` 형식이다.
- ②의 WORLD는 첫 키프레임의 rig 프레임(z-up)이다. DROID-SLAM의 world(첫 카메라 프레임)를 그대로 쓰지 않는다.
- 사진: 왜곡 계수가 있으면 펴고 새 K를 저장한다. 긴 변이 1920 px를 넘으면 비율을 유지한 채 줄이고 K도 같은 배율로 바꾼다.
- LiDAR: float32 `x, y, z, intensity, ring`(N×5) .bin. 축은 x 앞, y 왼쪽, z 위이고 단위는 m다. ring이 없으면 0으로 채운다.
- 변환 결과에는 `ingest.json`(입력 종류, 깊이 모델, pose 출처, 사진 크기 변경 배율)을 남긴다.

### 사용자 입력 형식 (폴더)
```
<root>/rig.json                      # 보정 파일 (차량 프로필)
<root>/images/<CHANNEL>/<timestamp_us>.jpg
<root>/lidar/<timestamp_us>.(bin|pcd|npy)   # ②에는 없음
<root>/poses.json                    # 선택: [{timestamp_us, translation[3], rotation[w,x,y,z]}] (LiDAR 프레임 기준 world pose)
                                     # rig.json에 선택 "lidar_height_m": LiDAR의 지면 위 높이(m), 없으면 도로면으로 추정
```
`rig.json`:
```json
{"cameras": {"CAM_FRONT": {"K": [[fx,0,cx],[0,fy,cy],[0,0,1]], "dist": [k1,k2,p1,p2,k3] | null,
                           "width": 1600, "height": 900,
                           "translation": [x,y,z], "rotation": [w,x,y,z]}},
 "lidar": {"channel": "LIDAR_TOP"} | null,
 "camera_height_m": 1.51 | null}
```
`camera_height_m`은 pose 추정에 쓰는 카메라(기본 첫 번째 카메라)의 지면 위 높이(m)이고, ②의 스케일 검사에만 쓴다. 카메라 translation과 rotation은 카메라 좌표계(x 오른쪽, y 아래, z 앞)를 LiDAR(②에서는 rig) 좌표계로 옮기는 변환이다. nuScenes calibrated_sensor와 같은 규약을 따른다.

### ① 세부
- 시간 동기화: LiDAR 스캔을 기준으로 2 Hz 키프레임을 고른다. 카메라마다 ±50 ms 안에서 가장 가까운 사진을 짝짓고, 없으면 그 키프레임은 버린다(카메라 구성은 모든 키프레임에서 같아야 함).
- ego pose: `poses.json`이 있으면 쓰고, 없으면 KISS-ICP(MIT)로 모든 sweep에서 LiDAR odometry를 구한다.
- 확인: 업로드 화면의 LiDAR 투영 오버레이는 별도 프론트 작업이다. 변환기는 투영 검사 PNG를 만든다.

### ② 세부
- 프레임은 10 Hz 이상이어야 한다(pose 추적용). K는 rig.json에 있으면 쓰고, 없으면 UniDepth 추정값을 쓴다.
- 모든 프레임에 UniDepth V2로 미터 단위 깊이를 구한다.
- ego pose는 DROID-SLAM RGB-D 모드(사진 + UniDepth 깊이)로 구하고, `camera_height_m`과 도로면 높이 비교로 스케일을 검증한다.
- 가짜 점군: stride 8, 1~40 m, 깊이 경계 제거, 하위 신뢰도 비율 제거. 카메라별 점을 가상 `LIDAR_TOP` 하나로 합친다.
- 결과는 `ingest.json.depth_source="unidepth-v2"`로 남겨 LiDAR 기반 결과와 구분한다.
- 알려진 한계: 먼 거리 위치, 정지/이동 판단, 속도, 카메라 간 병합.

## 검증 기준
- 왕복 검증: nuScenes mini scene-0061을 사용자 형식으로 내보낸 뒤 다시 변환한다. ①은 LiDAR와 12 Hz 사진, rig.json을 쓰고 poses는 없다. ②는 사진과 rig.json만 쓴다.
- ① 변환 결과가 `sensor_setup.from_tables`, nuscenes-devkit, VESPA 로더를 통과하는지 확인한다. odometry ATE를 nuScenes 정답 ego pose와 비교해 기록한다.
- ② DROID-SLAM ATE와 깊이 구간별 오차를 기록하고, VESPA 결과를 실제 LiDAR 결과와 `compare_scene.py`로 비교한다.
- GPU가 필요한 검증(UniDepth, DROID-SLAM, VESPA 전체)은 Colab이나 혁수 PC에서 하고, 실행 기록이 없으면 통과로 쓰지 않는다.
