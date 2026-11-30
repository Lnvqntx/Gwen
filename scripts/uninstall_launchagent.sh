#!/bin/sh
set -eu
uv_path=$(command -v uv) || { echo "Add uv to PATH first." >&2; exit 1; }
exec "$uv_path" run --locked --no-sync python scripts/launchagent.py uninstall "$uv_path"
