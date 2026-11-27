#!/usr/bin/env bash
# Запуск playerd для разработческих тестов (нужны: venv с requirements.txt, Galène на 127.0.0.1:8310 с админом admin/adminpw и комнатой room1).
#   VENV=/path/to/venv GALENE_URL=http://127.0.0.1:8310 ./tests/run_playerd.sh [datadir]
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${VENV:-$HERE/.venv}/bin/activate"
export DATA_DIR=${1:-/tmp/galene-player-test} PORT=${PORT:-8130} HOST=127.0.0.1 AUTH_USER=player AUTH_PASSWORD=pw
export GALENE_URL=${GALENE_URL:-http://127.0.0.1:8310} GALENE_ADMIN_USER=${GALENE_ADMIN_USER:-admin} GALENE_ADMIN_PASSWORD=${GALENE_ADMIN_PASSWORD:-adminpw}
export IDLE_UNPUBLISH_SEC=1 IDLE_LEAVE_SEC=3 DISPLAY_TZ=Europe/Berlin SCHEDULE_GRACE_SEC=${GRACE:-120}
export WWW_DIR="$HERE/www"
cd "$HERE/server" && exec python -I playerd.py
