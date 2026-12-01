# 카메라 전용 데이터 → 가짜 LiDAR nuScenes 변환 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** LiDAR가 없는 사용자 폴더(사진 + rig.json)를 UniDepth V2 깊이와 DROID-SLAM pose로 가짜 `LIDAR_TOP`이 있는 nuScenes 씬으로 바꿔서, VESPA를 수정 없이 돌린다.

**Architecture:** GPU 모델 두 개(UniDepth, DROID-SLAM)는 각자 별도 Python 환경에서 도는 작은 스크립트로 분리한다. 변환기는 이 스크립트들을 subprocess로 부르고 파일(npz, json)로 결과를 주고받는다. 깊이로 점을 만드는 부분, 스케일 검증, nuScenes 쓰기는 CPU 코드다. 쓰기는 LiDAR+카메라 plan의 `nuscenes_writer.write_scene`을 그대로 쓴다. runner는 `ingest.json`을 읽어 지면 누적 프레임 수(`acc_M`)를 2로 바꾸고, 결과 meta의 `use_lidar`를 false로 둔다.

**Tech Stack:** Python 3.10+, numpy, opencv, UniDepth V2 (CC BY-NC, 학업용만), DROID-SLAM (별도 환경, 라이선스는 설치할 때 확인해 기록), pytest

**Spec:** `docs/superpowers/specs/2026-12-01-sensor-input-design.md`

## Global Constraints

- 선행 조건: `docs/superpowers/plans/2026-12-01-lidar-camera-ingest.md`의 Task 1(`model.py`, `folder.py`)과 Task 5(`nuscenes_writer.py`)가 끝나 있어야 한다.
- VESPA upstream은 고치지 않는다. 설정 변경은 runner의 config dict에서만 한다.
- UniDepth와 DROID-SLAM은 ai-server 이미지·VESPA 환경에 설치하지 않는다. 각자 환경의 python 경로를 `UNIDEPTH_PYTHON`, `DROID_PYTHON` 환경 변수로 받는다.
- 가짜 점군 기본값: stride 8, 깊이 1.0~40.0 m, edge_radius 2, edge_rel 0.10, conf_drop 0.0. CLI 옵션으로 바꿀 수 있다.
- 가짜 `LIDAR_TOP`은 rig 원점(ego)에 항등 calibrated_sensor로 둔다. 키프레임(2 Hz)에만 .bin을 만들고, LIDAR_TOP 체인은 키프레임끼리 잇는다.
- pose 추정은 rig.json의 첫 번째 카메라(기본은 `CAM_FRONT`, `--pose-camera`로 변경 가능)의 모든 프레임(10 Hz 이상)으로 한다.
- `ingest.json`: `input_kind="camera_only"`, `depth_source="unidepth-v2-vitl14"`, `pose_source="droid-slam-rgbd"`, `scale_check`(아래 Task 2).
- 결과 meta에는 새 키를 추가하지 않는다(Spring 계약 유지). `use_lidar`만 false로 바꾸고, 깊이 출처는 run 폴더의 `sensor-setup.json`에 남긴다.
- GPU 검증은 Colab이나 혁수 PC에서 한다. 실행 기록이 없으면 체크리스트에 "미검증"으로 남긴다.

## Review Focus

1. **사진이 10 Hz보다 듬성듬성한 경우**: DROID-SLAM 추적이 끊긴다. pose 카메라의 중앙값 프레임 간격이 > 120 ms면 GPU를 쓰기 전에 `IngestError("INGEST_FRAME_RATE_LOW")`로 거절해야 한다. Task 4 테스트에 포함한다.
2. **DROID-SLAM이 일부 프레임 pose를 내지 못하는 경우**(키프레임만 최적화해서 출력이 듬성할 수 있음): 키프레임 시각의 pose는 보간으로 채워야 하고, 범위 밖이면 그 키프레임을 버린다. Task 3 테스트에 포함한다.
3. **하늘, 유리, 먼 배경**: max_depth 40 m와 신뢰도 필터 밖 점이 섞이면 안 된다. Task 1 테스트에서 40 m 초과 점이 0개인지 확인한다.
4. **스케일이 어긋난 깊이**(UniDepth 스케일 오차): 도로면 높이와 `camera_height_m`의 비율이 0.8~1.25를 벗어나면 경고하고 `scale_check.ok=false`로 기록한다. 자동 보정은 하지 않는다. Task 2 테스트에 포함한다.
5. **rig.json에 `camera_height_m`이 없는 경우**: 스케일 검사를 건너뛰고 `scale_check=null`로 남기며, 변환은 계속한다. Task 2 테스트에 포함한다.

---

### Task 1: 깊이 → 가짜 점군 (CPU 부분 이전)

**Files:**
- Create: `ai-server/ingest/pseudo_cloud.py`
- Test: `ai-server/tests/test_ingest_pseudo_cloud.py`

**Interfaces:**
- Consumes: `CameraCalib`, `pose_matrix` (ingest/model.py)
- Produces:
  - `edge_mask(depth: np.ndarray, radius: int, rel: float) -> np.ndarray[bool]`
  - `backproject(depth, K, stride, min_depth, max_depth, edge_radius, edge_rel, keep=None) -> np.ndarray(N,3)` (카메라 좌표)
  - `@dataclass CloudSettings`: `stride=8, min_depth=1.0, max_depth=40.0, edge_radius=2, edge_rel=0.10, conf_drop=0.0`
  - `keyframe_cloud(depths: dict[str, tuple[np.ndarray, np.ndarray | None]], cams: dict[str, CameraCalib], cam_ego_poses: dict[str, np.ndarray], lidar_ego_pose: np.ndarray, s: CloudSettings) -> np.ndarray(N,5) float32` (가짜 LIDAR_TOP=키프레임 시각의 ego 좌표)

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_backproject_center_pixel`: 깊이 10 m 평면, K(fx=fy=100, cx=cy=50), 100×100 → (50,50) 픽셀 점이 `[0,0,10]`
  - `test_depth_range_and_edges` (Review Focus 3): 절반 5 m, 절반 60 m 깊이 맵 → 40 m 초과 점 0개, 경계 ±2 px 열의 점 0개
  - `test_conf_drop_removes_lowest_fraction`: conf_drop 0.5 → 남은 점이 대략 절반(±stride 반올림)
  - `test_cloud_in_ego_frame`: 카메라 translation `[1.7,0,1.5]`, 정면(rotation이 카메라 z→ego x) → 깊이 10 m 중앙 픽셀의 출력 점이 `[11.7, 0, 1.5]`, 열 3·4는 0
  - `test_moving_ego_between_camera_and_keyframe`: 카메라 시각 ego가 키프레임 ego보다 x로 +1 m 앞이면 출력 x도 +1 m
- [ ] **Step 2: 실패 확인** — `cd ai-server && pytest tests/test_ingest_pseudo_cloud.py -v`
- [ ] **Step 3: 구현** — `vespa-unidepth-experiment/pseudo_lidar.py`의 `edge_mask`, `backproject`를 옮긴다. 변환식은 `inv(lidar_ego_pose) @ cam_ego_pose @ pose_matrix(cam.translation, cam.rotation)`이다.
- [ ] **Step 4: 통과 확인** — 5 passed
- [ ] **Step 5: 커밋** — `feat(ingest): pseudo point cloud from metric depth in the rig frame`

### Task 2: 지면 높이로 스케일 검사

**Files:**
- Create: `ai-server/ingest/scale_check.py`
- Test: `ai-server/tests/test_ingest_scale_check.py`

**Interfaces:**
- Produces:
  - `ground_height(points_ego: np.ndarray, iterations: int = 200, inlier_m: float = 0.1, seed: int = 0) -> float | None` (z<0 점에 RANSAC 평면을 맞춰 ego 원점에서 평면까지 거리. 평면 법선이 z축과 20° 넘게 벌어지거나 inlier가 500개 미만이면 None)
  - `scale_check(clouds_ego: list[np.ndarray], pose_cam: CameraCalib, camera_height_m: float | None) -> dict | None` → `{"ground_height_median_m", "expected_m", "ratio", "ok"}`, `ok = 0.8 <= ratio <= 1.25`. 점을 `- pose_cam.translation`만큼 옮겨(원점=pose 카메라 위치, 축은 ego 그대로) `ground_height`를 잰다. `camera_height_m`이 None이면 None
- `camera_height_m`은 pose 카메라의 지면 위 높이다(spec의 rig.json 규약). ego 원점 높이가 아니다. nuScenes는 ego 원점이 지면에 있다.

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_flat_ground_height`: z=-1.5 평면 + 잡음 0.02 m + 위쪽 박스 점 → 1.5 ±0.05
  - `test_ratio_flags_scale_error` (Review Focus 4): 점을 0.7배 → `ok == False`, ratio ≈ 0.7
  - `test_no_camera_height_skips` (Review Focus 5): `scale_check(..., None) is None`
  - `test_no_ground_returns_none`: 수직 벽 점만 있으면 None
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_scale_check.py -v`
- [ ] **Step 3: 구현** — numpy RANSAC(3점 평면, 고정 seed)
- [ ] **Step 4: 통과 확인** — 4 passed
- [ ] **Step 5: 커밋** — `feat(ingest): ground-plane scale check for monocular depth`

### Task 3: GPU 모델 실행기 (UniDepth, DROID-SLAM subprocess)

**Files:**
- Create: `ai-server/ingest/gpu/unidepth_infer.py` (UniDepth 환경에서 실행), `ai-server/ingest/gpu/droid_poses.py` (DROID 환경에서 실행), `ai-server/ingest/gpu_runner.py` (변환기 쪽 호출·결과 읽기)
- Create: `ai-server/ingest/gpu/README.md` (환경 설치: torch 고정 버전, xFormers 제외, DROID-SLAM 빌드 절차와 라이선스 확인 결과)
- Test: `ai-server/tests/test_ingest_gpu_runner.py` (가짜 스크립트로 테스트)

**Interfaces:**
- 파일 규약:
  - `unidepth_infer.py --list frames.json --out DIR [--model unidepth-v2-vitl14]`: frames.json은 `[{"id", "image", "K"}]`. 출력은 `DIR/<id>.npz`(`depth` float32 H×W, `conf` float32 또는 없음)
  - `droid_poses.py --images frames.json --depth-dir DIR --out poses.json [--stride 1]`: 출력은 `[{"id", "timestamp_us", "T_world_cam": 4×4}]`. DROID-SLAM이 낸 프레임만 들어 있음
- Produces:
  - `run_unidepth(frames: list[dict], out_dir: Path, python: str | None = None) -> dict[str, tuple[np.ndarray, np.ndarray | None]]`
  - `run_droid(frames: list[dict], depth_dir: Path, out_json: Path, python: str | None = None) -> list[tuple[int, np.ndarray]]`
  - `rig_poses(cam_poses: list[tuple[int, np.ndarray]], cam: CameraCalib, timestamps_us: list[int]) -> list[np.ndarray | None]` (`T_world_rig = T_world_cam @ inv(T_rig_cam)`, 시각별로 보간하고 범위 밖이면 None. 보간은 LiDAR+카메라 plan의 `odometry.interpolate_poses`를 감싸서 범위 밖일 때 예외 대신 None을 돌려준다)
  - python 인자가 None이면 각각 `UNIDEPTH_PYTHON`, `DROID_PYTHON`을 쓰고, 둘 다 없으면 `IngestError("INGEST_GPU_ENV_MISSING")`

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_run_unidepth_reads_npz`: 받은 K를 그대로 상수 깊이로 쓰는 가짜 스크립트(테스트 안에서 tmp 파일로 작성) → 반환 dict의 키가 id와 같고 shape가 맞음
  - `test_run_droid_parses_poses`
  - `test_subprocess_failure_raises`: 가짜 스크립트가 exit 1 → `IngestError.code == "INGEST_GPU_FAILED"`, stderr 마지막 20줄이 message에 들어감
  - `test_missing_env_raises`
  - `test_rig_poses_interpolate_and_drop` (Review Focus 2): 카메라 pose가 t=0, 1000 000에만 있음 → t=500 000은 보간값, t=1 500 000은 None
  - `test_rig_pose_removes_camera_extrinsic`: T_world_cam=항등, 카메라 translation `[1.7,0,1.5]` → rig 원점이 world `[-1.7,0,-1.5]`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_gpu_runner.py -v`
- [ ] **Step 3: 구현** — `gpu/` 스크립트 두 개는 위 파일 규약만 지키면 된다. UniDepth 쪽은 실험의 `UniDepth` 클래스를 옮긴다. DROID 쪽은 DROID-SLAM 저장소의 RGB-D 데모 입력 방식을 따른다(설치한 commit의 API를 README에 기록). 이 두 스크립트는 GPU에서만 검증한다(Task 5).
- [ ] **Step 4: 통과 확인** — 6 passed
- [ ] **Step 5: 커밋** — `feat(ingest): subprocess runners for UniDepth depth and DROID-SLAM poses`

### Task 4: 카메라 전용 CLI

**Files:**
- Create: `ai-server/ingest/convert_camera_only.py`
- Modify: `ai-server/tools/export_user_format.py` (`--no-lidar` 옵션: lidar 폴더를 만들지 않고 rig.json의 `lidar=null`, `camera_height_m` = nuScenes CAM_FRONT translation z. nuScenes ego 원점이 지면이라 약 1.51)
- Test: `ai-server/tests/test_ingest_camera_only.py`

**Interfaces:**
- Consumes: `read_folder`, `prepare_image`, `run_unidepth`, `run_droid`, `rig_poses`, `keyframe_cloud`, `scale_check`, `write_scene`
- Produces:
  - `convert_camera_only(root: Path, out_root: Path, version: str = "v1.0-user", scene_name: str | None = None, pose_camera: str | None = None, settings: CloudSettings = CloudSettings(), unidepth=run_unidepth, droid=run_droid) -> dict` (manifest를 반환. 테스트에서는 unidepth와 droid를 가짜로 주입)
  - CLI: `python -m ingest.convert_camera_only --input R --out O [--pose-camera CAM_FRONT] [--stride 8 --max-depth 40 ...] [--zip]`
- 키프레임 선택: pose 카메라 시각을 기준으로 2 Hz를 고르고, 다른 카메라는 LiDAR+카메라 plan의 `select_keyframes`로 짝짓는다. LiDAR 시각 자리에 pose 카메라 시각을 넣는다.

- [ ] **Step 1: 실패하는 테스트 작성** (mini가 없으면 skip. 가짜 depth는 실제 LiDAR를 사진에 투영한 희소 깊이를 최근접 채움으로 만들고, 가짜 droid는 정답 카메라 pose를 돌려줌)
  - `test_low_frame_rate_rejected_before_gpu` (Review Focus 1): 2 Hz 사진만 있는 폴더 → `INGEST_FRAME_RATE_LOW`. 가짜 unidepth가 호출되지 않았는지 확인
  - `test_roundtrip_camera_only_loads`: scene-0061 `--no-lidar` export → convert → `from_tables`+`analyze` 통과(카메라 6, LIDAR_TOP 있음). `NuScenes` 로드, 키프레임 39 ±1. `ingest.json`의 `input_kind == "camera_only"`
  - `test_pseudo_points_match_real_lidar_world`: 가짜 depth와 정답 pose로 만든 키프레임 점을 world로 옮겼을 때, 실제 LiDAR world 점과의 최근접 거리 중앙값 < 0.3 m
  - `test_scale_check_recorded`: manifest의 `scale_check.ratio`가 0.8~1.25
- [ ] **Step 2: 실패 확인** — `pytest tests/test_ingest_camera_only.py -v`
- [ ] **Step 3: 구현** — 순서: 폴더 읽기 → 프레임 간격 검사 → 사진 정리(prepare_image) → pose 카메라 전 프레임과 키프레임의 다른 카메라 사진에 깊이 추정 → droid → rig_poses(None이 된 키프레임은 버림) → 키프레임마다 keyframe_cloud → scale_check → write_scene(sweeps는 키프레임만, `is_key_frame=True`)
- [ ] **Step 4: 통과 확인** — 4 passed
- [ ] **Step 5: 커밋** — `feat(ingest): camera-only folder → pseudo-LiDAR nuScenes scene`

### Task 5: runner 연동과 GPU 검증

**Files:**
- Modify: `ai-server/services/vespa_runner.py` (`configure_sensors`)
- Modify: `ai-server/tests/test_vespa_wrapper.py`
- Modify: `ai-server/VESPA.md`, `docs/frontend-implementation-checklist.md`
- Create: `ai-server/tools/eval_camera_only.py` (ATE, 깊이 구간별 오차, `compare_scene.py` 호출을 한 번에)

**Interfaces:**
- Consumes: `<data_root>/ingest.json`
- Produces:
  - `configure_sensors`: ingest.json의 `input_kind == "camera_only"`이면 `config["remove_ground"]["acc_M"] = 2`로 바꾸고, `sensor-setup.json`에 `"depth_source"`, `"pose_source"`, `"acc_M": 2`를 추가한다. payload `meta.use_lidar = False`
  - ingest.json이 없으면 지금과 동작이 같다
  - `eval_camera_only.py --data-root MINI --converted OUT --scene scene-0061 [--vespa-result R --reference-result R0]` → 표 3개(ATE, 깊이 오차, recall/precision)를 stdout과 `eval.json`에 출력

- [ ] **Step 1: 실패하는 테스트 작성** (test_vespa_wrapper.py의 가짜 VESPA 사용)
  - `test_camera_only_sets_acc_m_and_meta`: data_root에 `ingest.json{"input_kind":"camera_only",...}` → VESPA가 받은 config의 `remove_ground.acc_M == 2`, 결과 `meta.use_lidar is False`, sensor-setup.json에 depth_source가 있음
  - `test_no_manifest_keeps_defaults`: acc_M 5, use_lidar True
- [ ] **Step 2: 실패 확인** — `pytest tests/test_vespa_wrapper.py -k "camera_only or no_manifest" -v`
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인과 전체 회귀** — `pytest tests -q`. 기존 SSH 테스트 6개가 macOS `stat` 때문에 실패하는 것은 원래 있던 문제이고, 그 외 실패는 0개
- [ ] **Step 5: GPU 검증 (Colab 또는 혁수 PC, 수동)**
  1. `gpu/README.md`대로 두 환경을 설치하고 버전과 라이선스를 기록한다.
  2. scene-0061 `--no-lidar` export → `convert_camera_only` → zip 업로드 → VESPA job COMPLETED
  3. `eval_camera_only.py`로 DROID ATE, 깊이 오차 표, 실제 LiDAR 결과 대비 recall/precision을 체크리스트에 기록한다.
  4. 실행하지 못한 항목은 "미검증 + 필요한 환경"으로 남긴다.
- [ ] **Step 6: 문서와 커밋** — VESPA.md에 카메라 전용 경로, 환경 변수, 알려진 한계(먼 거리, 이동 판단, 속도, 카메라 간 병합)를 적는다. `git diff --check` 후 `feat(vespa): run camera-only pseudo-LiDAR scenes with acc_M=2 and use_lidar=false`
