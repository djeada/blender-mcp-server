#!/usr/bin/env bash
# Stop the Blender instance that scripts/start.sh launched (a Blender you opened yourself is left alone).

set -euo pipefail

if [ "$#" -gt 0 ]; then
    usage="Usage: scripts/stop.sh [-h|--help]
Without arguments, stop the Blender instance launched by scripts/start.sh."
    if [ "$#" -eq 1 ] && { [ "$1" = "-h" ] || [ "$1" = "--help" ]; }; then
        echo "$usage"
        exit 0
    fi
    echo "$usage" >&2
    exit 2
fi

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

PID_FILE="${BLENDER_PID_FILE}"
if [ ! -f "${PID_FILE}" ]; then
    log "No Blender started by start.sh is recorded"
    exit 0
fi
PID="$(cat "${PID_FILE}")"
if kill -0 "${PID}" 2>/dev/null; then
    kill "${PID}"
    for _ in $(seq 1 20); do
        kill -0 "${PID}" 2>/dev/null || break
        sleep 0.25
    done
    kill -0 "${PID}" 2>/dev/null && kill -9 "${PID}"
    ok "Stopped Blender (pid ${PID})"
else
    log "Blender (pid ${PID}) is not running"
fi
rm -f "${PID_FILE}"
