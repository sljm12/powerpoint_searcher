#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
check_backend "${1:-}"
backend="$1"
[[ $# == 1 ]] || fail 'Install scripts take no arguments.'
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || fail 'Requires Linux x86_64 (WSL2 supported).'
command -v uv >/dev/null || fail 'Install uv before running this script.'
command -v curl >/dev/null || fail 'Install curl before running this script.'
venv="$SERVICE_DIR/.venv-$backend"
if [[ ! -x "$venv/bin/python" ]]; then
  uv venv --python 3.12 "$venv"
fi
uv pip sync --python "$venv/bin/python" --index-strategy unsafe-best-match \
  "$SERVICE_DIR/requirements-$backend.txt"
uv pip check --python "$venv/bin/python"
bash "$SERVICE_DIR/scripts/download-model.sh"
"$venv/bin/python" "$SERVICE_DIR/scripts/create-profile.py" "$backend"
echo "Installed $backend. Start with $SERVICE_DIR/scripts/run-$backend.sh"
