#!/usr/bin/env bash
# Serve the built web UI and the local Spring API on one loopback origin.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
state=${CAMERA_INGEST_ROOT:-${XDG_STATE_HOME:-$HOME/.local/state}/drivescene-camera}/web-server
mkdir -p "$state/logs" "$state/temp"
state=$(cd "$state" && pwd)
nginx=${NGINX_BIN:-nginx}
export CAMERA_WEB_PORT=${CAMERA_WEB_PORT:-18460} CAMERA_BACKEND_PORT=${CAMERA_BACKEND_PORT:-8080}
for port in "$CAMERA_WEB_PORT" "$CAMERA_BACKEND_PORT"; do
    [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] && ((port <= 65535)) || { echo "Invalid port $port" >&2; exit 2; }
done
case "${1:-status}" in
    start)
        dist=${CAMERA_WEB_DIST:-$repo/frontend/dist}
        test -s "$dist/index.html" || { echo "Build the frontend with VITE_UPLOAD_BACKEND=spring" >&2; exit 1; }
        ln -sfnT "$(cd "$dist" && pwd)" "$state/web"
        envsubst '${CAMERA_WEB_PORT} ${CAMERA_BACKEND_PORT}' < "$repo/infra/local/camera-web.conf.template" > "$state/nginx.conf"
        "$nginx" -p "$state/" -c nginx.conf -t
        if [[ -s "$state/logs/nginx.pid" ]] && kill -0 "$(cat "$state/logs/nginx.pid")" 2>/dev/null; then
            "$nginx" -p "$state/" -c nginx.conf -s reload
        else
            "$nginx" -p "$state/" -c nginx.conf
        fi
        curl -fsS --max-time 10 "http://127.0.0.1:$CAMERA_WEB_PORT/api/datasets" >/dev/null
        echo "Web app: http://localhost:$CAMERA_WEB_PORT/" ;;
    status) curl -fsS --max-time 5 "http://127.0.0.1:$CAMERA_WEB_PORT/api/datasets" >/dev/null && echo "Web and Spring ready" ;;
    stop) "$nginx" -p "$state/" -c nginx.conf -s quit ;;
    *) echo "Usage: $0 {start|status|stop}" >&2; exit 2 ;;
esac
