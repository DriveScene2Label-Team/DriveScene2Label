#!/usr/bin/env bash
# Run from a Linux GPU host or WSL. Set CAMERA_INGEST_ROOT to keep jobs and private settings on persistent storage.
set -euo pipefail
umask 077
repo=$(cd "$(dirname "$0")/.." && pwd)
export CAMERA_INGEST_ROOT=${CAMERA_INGEST_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/drivescene-camera}
mkdir -p "$CAMERA_INGEST_ROOT"
export CAMERA_INGEST_ROOT=$(cd "$CAMERA_INGEST_ROOT" && pwd -P)
exec 9>"$CAMERA_INGEST_ROOT/service.lock"
flock 9
settings="$CAMERA_INGEST_ROOT/service.env"
if [[ ! -e "$settings" ]]; then
    queue_secret=$(openssl rand -hex 24)
    api_secret=$(openssl rand -hex 32)
    printf 'CAMERA_QUEUE_PASSWORD=%s\nCAMERA_INGEST_TOKEN=%s\n' "$queue_secret" "$api_secret" > "$settings"
fi
set -a
source "$settings"
if [[ -f "$CAMERA_INGEST_ROOT/runtime.env" ]]; then source "$CAMERA_INGEST_ROOT/runtime.env"; fi
set +a
export CAMERA_AMQP_PORT=${CAMERA_AMQP_PORT:-5673}
export CAMERA_INGEST_PORT=${CAMERA_INGEST_PORT:-8791}
export GPU_DEVICE_LOCK=${GPU_DEVICE_LOCK:-$CAMERA_INGEST_ROOT/locks/gpu.lock}
export CAMERA_AMQP_URL="amqp://camera:${CAMERA_QUEUE_PASSWORD}@127.0.0.1:${CAMERA_AMQP_PORT}/%2F"
compose=(docker compose -p ds2l-camera-queue -f "$repo/compose.camera-queue.yml")
py=${CAMERA_AI_PYTHON:-python3}
export PYTHONUNBUFFERED=1
export PYTHONPATH="$repo/ai-server${PYTHONPATH:+:$PYTHONPATH}"
# WSL may detach a Windows-mounted launch directory when its shell exits. Native
# libraries such as oneMKL need a resolvable working directory in the background.
cd "$CAMERA_INGEST_ROOT"

running() {
    local pidfile="$CAMERA_INGEST_ROOT/$1.pid"
    [[ -s "$pidfile" ]] || return 1
    local pid
    read -r pid < "$pidfile"
    [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
    tr '\0' ' ' < "/proc/$pid/cmdline" | grep -Fq -- "$2"
}

launch() {
    local name=$1 identify=$2
    shift 2
    if running "$name" "$identify"; then return; fi
    nohup "$py" "$@" 9>&- </dev/null >>"$CAMERA_INGEST_ROOT/$name.log" 2>&1 &
    echo "$!" > "$CAMERA_INGEST_ROOT/$name.pid"
}

case "${1:-status}" in
    start)
        mkdir -p "$(dirname "$GPU_DEVICE_LOCK")"
        : "${UNIDEPTH_PYTHON:?Set UNIDEPTH_PYTHON in runtime.env}"
        : "${DROID_PYTHON:?Set DROID_PYTHON in runtime.env}"
        : "${DROID_SLAM_DIR:?Set DROID_SLAM_DIR in runtime.env}"
        : "${CAMERA_INGEST_TOKEN:?Missing private token}"
        "$py" -c 'import fastapi, uvicorn, pika, cv2, boto3, numpy'
        "${compose[@]}" up -d --wait
        launch gateway ingest.camera_gateway -m uvicorn ingest.camera_gateway:app --host "${CAMERA_INGEST_BIND:-127.0.0.1}" --port "$CAMERA_INGEST_PORT"
        launch worker ingest.camera_worker -m ingest.camera_worker
        for attempt in {1..30}; do
            if running gateway ingest.camera_gateway && running worker ingest.camera_worker && \
                curl -sS -o /dev/null --fail -H "Authorization: Bearer $CAMERA_INGEST_TOKEN" "http://${CAMERA_INGEST_BIND:-127.0.0.1}:$CAMERA_INGEST_PORT/health" 2>/dev/null; then
                echo "Camera gateway and GPU worker listening on ${CAMERA_INGEST_BIND:-127.0.0.1}:$CAMERA_INGEST_PORT"; exit 0
            fi
            sleep 1
        done
        echo "Service did not become ready. See $CAMERA_INGEST_ROOT/gateway.log and worker.log." >&2
        exit 1 ;;
    status)
        "${compose[@]}" ps
        for spec in 'gateway ingest.camera_gateway' 'worker ingest.camera_worker'; do
            read -r name identify <<< "$spec"
            if running "$name" "$identify"; then echo "$name running"; else echo "$name stopped"; fi
        done ;;
    stop)
        for spec in 'gateway ingest.camera_gateway' 'worker ingest.camera_worker'; do
            read -r name identify <<< "$spec"
            if running "$name" "$identify"; then kill -TERM "$(cat "$CAMERA_INGEST_ROOT/$name.pid")"; fi
        done
        "${compose[@]}" stop ;;
    *) echo "Usage: $0 {start|status|stop}" >&2; exit 2 ;;
esac
