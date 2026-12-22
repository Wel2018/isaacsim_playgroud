#!/usr/bin/env bash
# isaacsim_playgroud_service 统一入口：启动 REST/WS/SSE 服务与内建网页端。
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOST="${ISAACSIM_SERVICE_HOST:-0.0.0.0}"
PORT="${ISAACSIM_SERVICE_PORT:-18100}"
PYTHON="${ISAACSIM_SERVICE_PYTHON:-$SCRIPT_DIR/.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON=python3
export PYTHONPATH="$SCRIPT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$PYTHON" -m isaacsim_playgroud_service.main --host "$HOST" --port "$PORT" "$@"
