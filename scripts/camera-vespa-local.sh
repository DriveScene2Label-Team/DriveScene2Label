#!/usr/bin/env bash
# Start a local VESPA-only API with the repository's dense-tracking patch on an existing AI image.
set -euo pipefail
umask 077
repo=$(cd "$(dirname "$0")/.." && pwd)
root=${CAMERA_INGEST_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/drivescene-camera}
state=${CAMERA_VESPA_STATE:-$root/vespa-service}
mkdir -p "$state"
state=$(realpath "$state")
socket="$state/bridge/vespa.sock"
port=${CAMERA_VESPA_PORT:-18793}
name=${CAMERA_VESPA_CONTAINER:-drivescene-camera-vespa}
image=${VESPA_IMAGE:-drivescene-hybrid-ai-server:latest}
exec 9>"$state/launcher.lock"
flock 9

running_proxy() {
    [[ -s "$state/proxy.pid" ]] || return 1
    local pid
    read -r pid < "$state/proxy.pid"
    [[ $pid =~ ^[0-9]+$ && -r /proc/$pid/cmdline ]] && grep -Fzq -- "$socket" "/proc/$pid/cmdline"
}

owned_container() {
    [[ $(docker inspect --format '{{index .Config.Labels "drivescene.camera.vespa-state"}}' "$name" 2>/dev/null) == "$state" ]]
}

case ${1:-status} in
    status)
        if running_proxy && owned_container && curl -fsS --max-time 5 "http://127.0.0.1:$port/health"; then echo; else echo 'Local VESPA is stopped or unavailable' >&2; exit 1; fi ;;
    stop)
        if running_proxy; then kill -TERM "$(cat "$state/proxy.pid")"; fi
        if owned_container; then docker stop --timeout 15 "$name" >/dev/null; fi ;;
    start)
        : "${UPLOAD_ROOT:?Set UPLOAD_ROOT to the Spring upload directory}"
        : "${VESPA_OUTPUT_ROOT:?Set VESPA_OUTPUT_ROOT to persistent VESPA result storage}"
        : "${VESPA_DATA_ROOT:?Set VESPA_DATA_ROOT to the reference nuScenes dataset root}"
        version=${VESPA_DATASET_VERSION:-v1.0-mini}
        lock=${GPU_DEVICE_LOCK:-$root/locks/gpu.lock}
        [[ -d "$UPLOAD_ROOT" && -f "$VESPA_DATA_ROOT/$version/scene.json" ]]
        mkdir -p "$VESPA_OUTPUT_ROOT" "$(dirname "$lock")" "$state/bridge"
        touch "$lock"
        if owned_container && running_proxy; then curl -fsS "http://127.0.0.1:$port/health"; echo; exit; fi
        if docker inspect "$name" >/dev/null 2>&1 || running_proxy; then echo "Resolve the existing $name container or proxy before starting." >&2; exit 1; fi
        patch="$repo/ai-server/vespa-patches/0003-bounded-dense-tracking.patch"
        overlay=$(mktemp -d "$state/overlay.XXXXXX")
        docker run --rm --pull never --network none --read-only --entrypoint bash "$image" -ceu '
            cd /opt/vespa
            test "$(git rev-parse HEAD)" = acb2b6e8683363795528f049fe0444ef9f3efdb9
            test -f src/pointcloud/visibility_filter.py
            files=(src/pointcloud/sceneflow.py)
            if [[ -f src/pointcloud/bounded_tracking.py ]]; then files+=(src/pointcloud/bounded_tracking.py); fi
            tar -cf - "${files[@]}"
        ' | tar -C "$overlay" -xf -
        if ! git -C "$overlay" apply --reverse --check "$patch" 2>/dev/null; then
            git -C "$overlay" apply --check "$patch"
            git -C "$overlay" apply "$patch"
        fi
        docker run -d --rm --pull never --name "$name" --label "drivescene.camera.vespa-state=$state" \
            --network none --gpus all --memory "${VESPA_MEMORY_LIMIT:-15g}" --memory-swap "${VESPA_MEMORY_LIMIT:-15g}" --shm-size 1g --no-healthcheck \
            --mount "type=bind,src=$(realpath "$UPLOAD_ROOT"),dst=/uploads,readonly" --mount "type=bind,src=$(realpath "$VESPA_OUTPUT_ROOT"),dst=/results" \
            --mount "type=bind,src=$(realpath "$VESPA_DATA_ROOT"),dst=/data/nuscenes,readonly" --mount "type=bind,src=$(realpath "$lock"),dst=/locks/gpu.lock" \
            --mount "type=bind,src=$repo/ai-server,dst=/app/ai-server,readonly" --mount "type=bind,src=$state/bridge,dst=/local-state" \
            --mount "type=volume,src=${VESPA_MODEL_VOLUME:-demo_model_cache},dst=/models,readonly" \
            --mount "type=bind,src=$overlay/src/pointcloud/sceneflow.py,dst=/opt/vespa/src/pointcloud/sceneflow.py,readonly" \
            --mount "type=bind,src=$overlay/src/pointcloud/bounded_tracking.py,dst=/opt/vespa/src/pointcloud/bounded_tracking.py,readonly" \
            -e UPLOAD_ROOT=/uploads -e VESPA_EXECUTOR=local -e VESPA_OUTPUT_ROOT=/results -e VESPA_DATA_ROOT=/data/nuscenes -e "VESPA_DATASET_VERSION=$version" \
            -e GPU_DEVICE_LOCK=/locks/gpu.lock -e AI_REQUIRE_GPU=true -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
            -e HF_HOME=/models/huggingface -e TORCH_HOME=/models/torch -e PYTHONDONTWRITEBYTECODE=1 \
            --entrypoint python "$image" -m uvicorn vespa_only:app --uds /local-state/vespa.sock --workers 1 >/dev/null
        proxyd=${SYSTEMD_SOCKET_PROXYD:-/usr/lib/systemd/systemd-socket-proxyd}
        nohup systemd-socket-activate --listen="127.0.0.1:$port" "$proxyd" "$socket" \
            </dev/null >"$state/proxy.log" 2>&1 9>&- &
        echo "$!" > "$state/proxy.pid"
        for attempt in {1..45}; do
            if running_proxy && curl -fsS --max-time 3 "http://127.0.0.1:$port/health" 2>/dev/null; then echo; exit; fi
            sleep 1
        done
        echo "VESPA did not become ready. Inspect docker logs $name and $state/proxy.log." >&2
        exit 1 ;;
    *) echo "Usage: $0 {start|status|stop}" >&2; exit 2 ;;
esac
