#!/usr/bin/env bash
# Apre il database calcetto nel browser con sqlite-web (solo lettura).
set -e
cd "$(dirname "$0")"

if [ ! -x .venv/bin/sqlite_web ]; then
  echo "Preparo l'ambiente (solo la prima volta)..."
  python3 -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet sqlite-web
fi

echo "Apri http://127.0.0.1:8080 nel browser. Ctrl+C per fermare."
exec .venv/bin/sqlite_web --read-only --no-browser --port 8080 calcetto.db
