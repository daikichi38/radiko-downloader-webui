#!/usr/bin/env bash
set -euo pipefail

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
PORT="${PORT:-8080}"
CONFIG_DIR="${CONFIG_DIR:-/config}"
DOWNLOAD_DIR="${DOWNLOAD_DIR:-/downloads}"
WORK_DIR="${WORK_DIR:-/tmp/radiko_work}"

mkdir -p "$CONFIG_DIR" "$DOWNLOAD_DIR" "$WORK_DIR"

if [ "$(id -u)" = "0" ]; then
  chown -R "${PUID}:${PGID}" "$CONFIG_DIR" "$WORK_DIR" || true
  # Avoid slow recursive chown on huge media libraries; ensure root dir is writable
  chown "${PUID}:${PGID}" "$DOWNLOAD_DIR" || true
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups \
    uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
else
  exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
fi
