#!/usr/bin/env bash
# Пакує проєкти в zip для deploy-galene-player.sh: ./package.sh  →  dist/galene-player.zip, dist/recordings-web.zip
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
mkdir -p dist
for d in galene-player recordings-web; do
  rm -f "dist/$d.zip"
  zip -qr "dist/$d.zip" "$d" -x '*/__pycache__/*' '*/.venv/*'
  echo "dist/$d.zip"
done
