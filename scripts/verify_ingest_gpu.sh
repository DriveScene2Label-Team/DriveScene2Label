#!/usr/bin/env bash
# Verify ai-server/ingest on a CUDA machine (RTX 5070 Ti / 5060 Ti, Linux or WSL2) with nuScenes v1.0-mini.
#
#   AI_PYTHON=~/envs/ai/bin/python UNIDEPTH_PYTHON=~/envs/unidepth/bin/python \
#   DROID_PYTHON=~/envs/droid/bin/python DROID_SLAM_DIR=~/DROID-SLAM \
#   MINI=/path/to/v1.0-mini OUT=~/ds2l-ingest-verify scripts/verify_ingest_gpu.sh [step ...]
#
# Steps (default: all, in order): env tests lidar camera. Each step logs to $OUT/<step>.log and stops on error.
#   env     GPU, Python environments, torch/CUDA versions
#   tests   pytest of ingest + sensor setup + VESPA wrapper (AI_PYTHON needs torch, kiss-icp, nuscenes-devkit)
#   lidar   scene-0061 LiDAR+camera without poses.json -> KISS-ICP -> eval + upload zip
#   camera  scene-0061 camera-only -> UniDepth + DROID-SLAM -> eval + upload zip
# Then upload $OUT/*.zip, run VESPA (8class) on each, download the result JSONs and run the printed eval command.
# Send back: $OUT/*.log, $OUT/*/eval.json, ai-server/ingest/gpu/README.md install table.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../ai-server"
: "${AI_PYTHON:?set AI_PYTHON to the ai-server environment python}"
MINI="${MINI:-$PWD/../v1.0-mini}"
OUT="${OUT:-$HOME/ds2l-ingest-verify}"
SCENE=scene-0061
mkdir -p "$OUT"
steps=("$@"); [ ${#steps[@]} -eq 0 ] && steps=(env tests lidar camera)

run() { local name=$1; shift; echo "== $name"; "$@" 2>&1 | tee "$OUT/$name.log"; }

env_check() {
  nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv
  for py in "$AI_PYTHON" "${UNIDEPTH_PYTHON:-}" "${DROID_PYTHON:-}"; do
    [ -n "$py" ] || continue
    echo "-- $py"; "$py" -c "import sys, torch; print(sys.version.split()[0], 'torch', torch.__version__, 'cuda', torch.version.cuda, 'gpu', torch.cuda.is_available() and torch.cuda.get_device_name())"
  done
  "$AI_PYTHON" -c "import kiss_icp, nuscenes; print('kiss-icp', kiss_icp.__version__)"
  echo "DROID_SLAM_DIR=${DROID_SLAM_DIR:-unset}"
  ls "${DROID_WEIGHTS:-${DROID_SLAM_DIR:-/nonexistent}/droid.pth}" || echo "warning: DROID-SLAM weights not found (camera step will fail)"
}

tests() {
  NUSCENES_MINI_ROOT="$MINI" "$AI_PYTHON" -m pytest -s -q tests/test_ingest_*.py tests/test_eval_converted.py \
      tests/test_sensor_setup.py tests/test_vespa_wrapper.py
}

lidar() {
  rm -rf "$OUT/lidar"
  "$AI_PYTHON" tools/export_user_format.py --data-root "$MINI" --version v1.0-mini --scene $SCENE --out "$OUT/lidar/user" --copy
  "$AI_PYTHON" -m ingest.convert_folder --input "$OUT/lidar/user" --out "$OUT/lidar/out" --scene $SCENE --zip "$OUT/lidar-$SCENE.zip"
  "$AI_PYTHON" tools/eval_converted.py --data-root "$MINI" --version v1.0-mini --scene $SCENE --converted "$OUT/lidar/out" --out "$OUT/lidar/eval.json"
}

camera() {
  : "${UNIDEPTH_PYTHON:?}" "${DROID_PYTHON:?}" "${DROID_SLAM_DIR:?}"
  rm -rf "$OUT/camera" "$OUT/camera/out_work"
  "$AI_PYTHON" tools/export_user_format.py --data-root "$MINI" --version v1.0-mini --scene $SCENE --out "$OUT/camera/user" --copy --no-lidar
  time "$AI_PYTHON" -m ingest.convert_camera_only --input "$OUT/camera/user" --out "$OUT/camera/out" --scene $SCENE --zip "$OUT/camera-$SCENE.zip"
  "$AI_PYTHON" tools/eval_converted.py --data-root "$MINI" --version v1.0-mini --scene $SCENE --converted "$OUT/camera/out" --out "$OUT/camera/eval.json"
}

for s in "${steps[@]}"; do
  case $s in
    env) run env env_check ;;
    tests) run tests tests ;;
    lidar) run lidar lidar ;;
    camera) run camera camera ;;
    *) echo "unknown step $s"; exit 2 ;;
  esac
done
cat <<EOF

Done. After running VESPA 8class on the uploaded zips (and on the original scene-0061 for the reference):
  $AI_PYTHON tools/eval_converted.py --data-root $MINI --version v1.0-mini --scene $SCENE --converted $OUT/camera/out \\
      --result CAMERA_RUN.json --reference ORIGINAL_RUN.json --out $OUT/camera/eval-detection.json
EOF
