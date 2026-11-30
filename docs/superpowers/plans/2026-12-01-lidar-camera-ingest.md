# LiDAR + 카메라 사용자 데이터 → nuScenes 변환기 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 사용자 폴더(사진, LiDAR, rig.json, 선택적 poses.json)를 VESPA와 Spring importer가 읽는 nuScenes 형식 씬으로 바꾸는 CPU 변환기를 만든다.

**Architecture:** `ai-server/ingest/` 패키지에 단계별 모듈을 둔다. 모듈은 입력 읽기, 시간 동기화, 사진 정리, LiDAR 변환, odometry, nuScenes 쓰기로 나뉜다. CLI `convert_folder.py`가 이 모듈들을 순서대로 호출한다. nuScenes 쓰기 모듈(`nuscenes_writer.py`)은 카메라만 있는 경로(별도 plan)에서도 그대로 다시 쓴다. 검증은 nuScenes mini를 사용자 형식으로 내보냈다가 다시 변환하는 왕복 방식이다.

**Tech Stack:** Python 3.10+, numpy, opencv-python-headless, kiss-icp (MIT), pytest, nuscenes-devkit (통합 테스트만)

**Spec:** `docs/superpowers/specs/2026-12-01-sensor-input-design.md`

## Global Constraints

- 선행 조건: 작업 트리에 커밋되지 않은 `ai-server/services/sensor_setup.py` 변경을 먼저 커밋한다. Task 6이 `analyze`/`from_tables`를 쓴다.
- VESPA upstream 코드는 고치지 않는다(고정 commit + `ai-server/vespa-patches`만 허용).
- 출력 .bin: float32 N×5 `x, y, z, intensity, ring`. 축은 x 앞, y 왼쪽, z 위이고 단위는 m다.
- 시간 단위는 µs 정수다(nuScenes `timestamp`와 같음).
- quaternion 순서는 `[w, x, y, z]`다.
- ego 좌표계는 LiDAR 좌표계와 같다. `LIDAR_TOP` calibrated_sensor는 translation `[0,0,0]`, rotation `[1,0,0,0]`이다.
- 키프레임 주기는 2 Hz, 카메라 짝짓기 허용 오차는 ±50 000 µs다. 사진 긴 변 상한은 1920 px다.
- 출력 테이블 13개: log, map, scene, sample, sensor, calibrated_sensor, ego_pose, sample_data, category, instance, visibility, attribute, sample_annotation. category, instance, visibility, attribute, sample_annotation은 `[]`다.
- nuScenes 원본, 변환 결과, 모델 weights는 커밋하지 않는다.
- 테스트는 기존 방식대로 `sys.path.insert(0, <ai-server>)` 후 `from ingest import ...`로 불러온다. 실제 mini가 필요한 테스트는 `NUSCENES_MINI_ROOT`(기본 `<project>/v1.0-mini`)가 없으면 skip한다.

## Review Focus

1. **카메라 사진이 일부 LiDAR 키프레임에서 빠지는 경우**: 해당 키프레임만 버리고 계속 진행해야 한다. 남은 키프레임이 0개면 `IngestError("INGEST_NO_KEYFRAMES")`. Task 2 테스트에 포함한다.
2. **rig.json에 없는 카메라 폴더가 있는 경우**: 조용히 무시하지 말고 `IngestError("INGEST_UNKNOWN_CAMERA")`로 막아야 한다. Task 1 테스트에 포함한다.
3. **.pcd가 binary이거나 intensity 필드가 없는 경우**: 읽혀야 하고 intensity는 0으로 채운다. Task 3 테스트에 포함한다.
4. **ego 원점이 지면이 아니라 LiDAR 높이(약 1.8 m)인 경우**: VESPA 지면 제거와 박스 z 좌표가 WORLD 기준이라 결과는 같아야 한다. Task 6 통합 테스트에서 정답 ego pose로 변환한 결과와 원본 nuScenes 결과의 world 좌표가 같은지 확인한다.
5. **사진 크기 변경 후 K 불일치**: 줄인 사진과 새 K로 LiDAR 점을 투영했을 때 원본 사진과 원본 K로 투영한 위치에 배율을 곱한 값과 같아야 한다. Task 3 테스트에 포함한다.

---

### Task 1: 입력 모델과 폴더 읽기

**Files:**
- Create: `ai-server/ingest/__init__.py`, `ai-server/ingest/model.py`, `ai-server/ingest/folder.py`
- Test: `ai-server/tests/test_ingest_folder.py`

**Interfaces:**
- Produces:
  - `class IngestError(ValueError)`: `__init__(self, code: str, message: str)`, 속성 `code`
  - `@dataclass CameraCalib`: `channel: str, K: np.ndarray(3,3), dist: np.ndarray | None, width: int, height: int, translation: list[float], rotation: list[float]`
  - `@dataclass Rig`: `cameras: dict[str, CameraCalib], lidar_channel: str | None, camera_height_m: float | None`
  - `@dataclass FolderInput`: `root: Path, rig: Rig, images: dict[str, list[tuple[int, Path]]]` (채널별 (timestamp_us, 경로), 시간순), `lidar: list[tuple[int, Path]]`, `poses: list[tuple[int, np.ndarray(4,4)]] | None`
  - `load_rig(path: Path) -> Rig`
  - `read_folder(root: Path) -> FolderInput`

- [ ] **Step 1: 실패하는 테스트 작성** (`tmp_path`에 작은 폴더를 만듦)
  - `test_reads_sorted_images_and_lidar`: `images/CAM_FRONT/2000.jpg, 1000.jpg`, `lidar/1000.bin` → `images["CAM_FRONT"]`의 timestamp가 `[1000, 2000]`, `lidar`가 `[(1000, ...)]`
  - `test_unknown_camera_folder_is_rejected`: rig에 없는 `images/CAM_X/` → `IngestError.code == "INGEST_UNKNOWN_CAMERA"`
  - `test_rig_requires_3x3_K_and_size`: K가 2×3이면 `INGEST_RIG_INVALID`
  - `test_poses_optional`: poses.json이 없으면 `poses is None`, 있으면 4×4 행렬 리스트(quaternion `[1,0,0,0]`과 translation `[1,2,3]`이면 `m[:3,3] == [1,2,3]`)
  - `test_non_integer_filename_rejected`: `images/CAM_FRONT/a.jpg` → `INGEST_BAD_TIMESTAMP`
- [ ] **Step 2: 실행해서 실패 확인** — `cd ai-server && pytest tests/test_ingest_folder.py -v` → ImportError
- [ ] **Step 3: 구현** — 파일 이름(확장자 제외)을 int µs로 읽는다. 이미지 확장자는 `.jpg/.jpeg/.png`, LiDAR는 `.bin/.pcd/.npy`. quaternion→행렬은 `services/sensor_setup._rotation`과 같은 식을 `ingest/model.py`의 `pose_matrix(translation, rotation) -> np.ndarray` 로 둔다.
- [ ] **Step 4: 통과 확인** — 같은 명령 → 5 passed
- [ ] **Step 5: 커밋** — `git add ai-server/ingest ai-server/tests/test_ingest_folder.py && git commit -m "feat(ingest): read user sensor folder and rig.json"`

### Task 2: 시간 동기화 (키프레임 선택과 카메라 짝짓기)

**Files:**
- Create: `ai-server/ingest/timesync.py`
- Test: `ai-server/tests/test_ingest_timesync.py`

**Interfaces:**
- Consumes: `FolderInput.images`, `FolderInput.lidar`, `IngestError`
- Produces:
  - `@dataclass Keyframe`: `lidar_index: int, timestamp_us: int, images: dict[str, tuple[int, Path]]`
  - `select_keyframes(lidar_ts: list[int], images: dict[str, list[tuple[int, Path]]], hz: float = 2.0, tol_us: int = 50_000) -> list[Keyframe]`

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_keyframes_every_500ms`: LiDAR 20 Hz 2초 분량(0, 50 000, …) + 카메라 12 Hz → 키프레임 timestamp가 `[0, 500000, 1000000, 1500000]`(첫 스캔부터 ≥ 500 000 µs 간격의 첫 스캔)
  - `test_nearest_camera_within_tolerance`: 카메라 시각이 키프레임에서 +30 000 µs면 짝지어지고, +60 000 µs면 그 키프레임은 버려짐
  - `test_drop_keyframe_missing_one_camera`: 2대 중 1대의 사진이 한 키프레임에서 빠지면 그 키프레임만 빠지고 나머지는 유지
  - `test_no_keyframes_left_raises`: 모두 빠지면 `IngestError.code == "INGEST_NO_KEYFRAMES"`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_timesync.py -v`
- [ ] **Step 3: 구현** — 카메라 시각 배열에 `np.searchsorted`를 써서 가장 가까운 사진을 찾는다. 한 사진이 두 키프레임에 쓰이지는 않는다(500 ms 간격이라 자연스럽게 보장됨).
- [ ] **Step 4: 통과 확인** — 4 passed
- [ ] **Step 5: 커밋** — `feat(ingest): pick 2 Hz keyframes and pair camera images`

### Task 3: LiDAR 형식 변환과 사진 정리

**Files:**
- Create: `ai-server/ingest/lidar_io.py`, `ai-server/ingest/image_ops.py`
- Test: `ai-server/tests/test_ingest_lidar_image.py`

**Interfaces:**
- Produces:
  - `read_points(path: Path) -> np.ndarray` (N×5 float32. `.bin`은 길이로 N×4(KITTI) 또는 N×5(nuScenes)를 판단, `.pcd`는 ascii/binary, `.npy`는 N×3 이상)
  - `write_bin(points: np.ndarray, path: Path) -> None`
  - `prepare_image(src: Path, dst: Path, cam: CameraCalib, max_long_side: int = 1920) -> tuple[np.ndarray, float]` → (출력 K, 배율). 왜곡 계수가 있으면 `cv2.getOptimalNewCameraMatrix(alpha=0)` + `cv2.undistort` 후 크기를 조정한다. JPG(quality 95)로 저장한다.

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_kitti_bin_gets_ring_zero`: N×4 bin → N×5, 마지막 열이 0
  - `test_ascii_and_binary_pcd_without_intensity`: x,y,z만 있는 pcd(ascii, binary 각각) → intensity·ring 열이 0, xyz 일치
  - `test_ambiguous_bin_length_rejected`: 바이트 수가 16과 20 어느 쪽으로도 나누어떨어지지 않으면 `IngestError("INGEST_LIDAR_FORMAT")`
  - `test_resize_scales_K` (Review Focus 5): 3840×2160, fx=2000, cx=1920 → 출력 1920×1080, 배율 0.5, fx=1000, cx=960. 임의 3D 점 하나를 두 K로 투영했을 때 `uv_new == uv_old * 0.5` (오차 1e-6)
  - `test_small_image_untouched`: 1600×900은 배율 1.0이고 K가 그대로
  - `test_undistort_changes_K_and_keeps_size`: dist가 0이 아니면 출력 크기는 같고 K가 갱신됨
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_lidar_image.py -v`
- [ ] **Step 3: 구현** — pcd 헤더의 FIELDS/SIZE/TYPE/DATA로 numpy dtype을 만든다. `binary_compressed`는 `IngestError("INGEST_LIDAR_FORMAT")`로 거절한다(지원 범위 밖). `.bin`이 20과 16 둘 다로 나누어떨어지면(80바이트 배수) 5열을 우선하고, 5열 해석에서 ring 값이 0~255 정수가 아니면 4열로 다시 읽는다.
- [ ] **Step 4: 통과 확인** — 6 passed
- [ ] **Step 5: 커밋** — `feat(ingest): LiDAR file conversion and K-consistent image resize/undistort`

### Task 4: ego pose (poses.json 또는 KISS-ICP)

**Files:**
- Create: `ai-server/ingest/odometry.py`
- Modify: `ai-server/requirements-contract-test.txt` (`kiss-icp` 추가, 설치 시 확인한 버전으로 고정)
- Test: `ai-server/tests/test_ingest_odometry.py`

**Interfaces:**
- Consumes: `read_points`, `FolderInput.poses`
- Produces:
  - `lidar_odometry(scans: list[np.ndarray], timestamps_us: list[int]) -> list[np.ndarray]` (스캔마다 world←LiDAR 4×4, 첫 스캔이 항등)
  - `interpolate_poses(poses: list[tuple[int, np.ndarray]], timestamps_us: list[int]) -> list[np.ndarray]` (translation 선형, rotation slerp. 범위 밖이면 `IngestError("INGEST_POSE_RANGE")`)
  - `ate_m(estimated: list[np.ndarray], reference: list[np.ndarray]) -> float` (첫 프레임을 맞춘 뒤 translation 오차 RMSE)

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_interpolate_midpoint`: t=0 항등, t=1000 x+2 m·yaw 90° → t=500에서 x=1 m, yaw 45°
  - `test_interpolate_out_of_range_raises`
  - `test_odometry_recovers_straight_motion` (kiss_icp가 없으면 skip): 합성 장면(벽 3개 + 바닥 점군)을 매 스캔 0.5 m씩 x로 옮긴 20개 스캔 → `ate_m(est, truth) < 0.05`
  - `test_ate_zero_for_identical`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_odometry.py -v`
- [ ] **Step 3: 구현** — `kiss_icp.pipeline` 대신 `KissICP(config).register_frame(points, timestamps)`를 스캔 순서대로 호출한다. 설정은 기본값에 `max_range=100`을 쓴다. 정확한 API 이름은 설치한 버전에서 확인하고 이 단계에 기록한다.
- [ ] **Step 4: 통과 확인** — 4 passed (또는 3 passed + 1 skipped. 그때는 skip 사유를 보고서에 적음)
- [ ] **Step 5: 커밋** — `feat(ingest): ego pose from poses.json or KISS-ICP LiDAR odometry`

### Task 5: nuScenes writer

**Files:**
- Create: `ai-server/ingest/nuscenes_writer.py`
- Test: `ai-server/tests/test_ingest_writer.py`

**Interfaces:**
- Consumes: `Rig`, `pose_matrix`
- Produces (②의 plan도 이 인터페이스를 씀):
  - `@dataclass SweepRecord`: `timestamp_us: int, bin_relpath: str, ego_pose: np.ndarray(4,4), is_key_frame: bool`
  - `@dataclass CameraRecord`: `channel: str, timestamp_us: int, jpg_relpath: str, width: int, height: int, K: np.ndarray, ego_pose: np.ndarray(4,4)`
  - `@dataclass SceneRecords`: `scene_name: str, log_location: str, cameras: dict[str, CameraCalib]` (출력 K/크기 반영), `sweeps: list[SweepRecord]` (시간순), `keyframe_cameras: list[list[CameraRecord]]` (키프레임 순서, `is_key_frame` sweep과 1:1)
  - `write_scene(out_root: Path, version: str, records: SceneRecords, manifest: dict) -> Path` → `out_root/version`. `out_root/ingest.json`에 manifest를 쓴다.

- [ ] **Step 1: 실패하는 테스트 작성** (합성 레코드: 카메라 2대, sweep 5개 중 키프레임 2개)
  - `test_writes_all_13_tables`: 13개 json이 존재하고, annotation 관련 5개는 `[]`
  - `test_lidar_chain_follows_all_sweeps`: `LIDAR_TOP` sample_data의 prev/next가 5개를 시간순으로 잇고, `is_key_frame` 2개만 sample_token이 키프레임 sample을 가리킴
  - `test_lidar_calibration_is_identity`
  - `test_sample_chain_and_scene_counts`: scene의 `nbr_samples == 2`, first/last token, sample prev/next
  - `test_sensor_setup_accepts_output`: `services/sensor_setup.from_tables(out_root, version, scene_name)`을 `analyze`에 넣으면 `cameras`가 2개, 오류 없음
  - `test_camera_calibration_matches_rig`: calibrated_sensor의 `camera_intrinsic == K.tolist()`, translation과 rotation이 rig 값과 같음
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_writer.py -v`
- [ ] **Step 3: 구현** — token은 `uuid.uuid5(NAMESPACE, f"{scene}/{table}/{key}").hex`로 결정적으로 만든다(같은 입력이면 같은 출력). sample_data의 `filename`은 `out_root` 기준 상대 경로(`samples/<CHANNEL>/...`, `sweeps/LIDAR_TOP/...`)다. map 테이블은 `[]`이고 log 1개(`location=log_location`)를 둔다.
- [ ] **Step 4: 통과 확인** — 6 passed
- [ ] **Step 5: 커밋** — `feat(ingest): deterministic nuScenes writer with full LIDAR_TOP sweep chain`

### Task 6: CLI와 왕복 검증

**Files:**
- Create: `ai-server/ingest/convert_folder.py` (CLI), `ai-server/tools/export_user_format.py` (nuScenes 씬 → 사용자 폴더)
- Modify: `ai-server/VESPA.md` (사용자 데이터 변환 절), `docs/frontend-implementation-checklist.md` (진행 항목)
- Test: `ai-server/tests/test_ingest_roundtrip.py`

**Interfaces:**
- Consumes: Task 1~5 전체
- Produces:
  - `convert_folder(root: Path, out_root: Path, version: str = "v1.0-user", scene_name: str | None = None, overlay: bool = True) -> dict` (manifest를 반환. 키: `input_kind="lidar_camera"`, `pose_source="poses.json"|"kiss-icp"`, `keyframes`, `sweeps`, `cameras`, `image_scale` {channel: float})
  - CLI: `python -m ingest.convert_folder --input R --out O [--version v1.0-user] [--scene NAME] [--zip]`
  - `export_user_format(data_root: Path, version: str, scene: str, out: Path, cameras: list[str] | None = None, with_poses: bool = False) -> Path`
  - overlay: 첫 키프레임, 카메라마다 `out_root/ingest_overlay/<CHANNEL>.png`(LiDAR 점을 깊이색으로 투영)

- [ ] **Step 1: 실패하는 테스트 작성** (mini가 없으면 skip)
  - `test_roundtrip_scene0061_loads`: export(scene-0061, poses 없음) → convert → `from_tables` + `analyze`로 카메라 6개, 이웃 쌍 6개 확인. `NuScenes(version, dataroot=out)`이 오류 없이 로드되고 키프레임 수가 원본 39 ±1
  - `test_roundtrip_with_gt_poses_matches_world` (Review Focus 4): `with_poses=True`로 변환한 키프레임 LiDAR 점을 world로 옮기면 원본 nuScenes의 같은 스캔을 world로 옮긴 점과 최대 오차 < 0.01 m
  - `test_roundtrip_odometry_ate_recorded`: poses 없이 변환했을 때 키프레임 ego pose와 원본 정답의 `ate_m`을 출력하고, `< 2.0` m인지 검사. 실제 값은 체크리스트에 기록
  - `test_front_only_subset`: `cameras=["CAM_FRONT"]` 왕복 → 카메라 1개, 쌍 0개
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_roundtrip.py -v`
- [ ] **Step 3: 구현** — 사용자 폴더의 poses는 "LiDAR world pose"이므로 export에서 `ego_pose @ lidar_calib`로 만든다. convert는 read_folder → select_keyframes → 모든 sweep을 write_bin → poses(보간 또는 odometry) → 카메라 사진별 ego_pose(카메라 시각으로 보간) → write_scene 순서다. `--zip`은 기존 `tools/make_camera_subset.py`의 zip 구조를 따른다.
- [ ] **Step 4: 통과 확인** — 4 passed. ATE 값과 실행 환경을 기록한다.
- [ ] **Step 5: GPU 통합 확인 (Colab 또는 혁수 PC, 수동)** — 변환 zip을 업로드해서 VESPA job을 COMPLETED까지 돌리고, 원본 scene-0061 결과와 `ai-server/tools/compare_scene.py`로 비교한다. 실행하지 못하면 체크리스트에 "미검증 + 필요한 환경"으로 남긴다.
- [ ] **Step 6: 문서 갱신과 커밋** — VESPA.md에 입력 폴더 규격과 CLI를, 체크리스트에 결과를 적는다. `git diff --check` 후 `feat(ingest): folder→nuScenes CLI with round-trip verification on scene-0061`
