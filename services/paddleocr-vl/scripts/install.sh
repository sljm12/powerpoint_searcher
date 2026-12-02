#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

[[ $# == 1 ]] || fail 'Install scripts take no arguments.'
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]] || fail 'Requires Linux x86-64 (WSL2 supported).'
command -v uv >/dev/null || fail 'Install uv before running this script.'

if [[ ! -x "$venv/bin/python" ]]; then
  uv venv --python 3.12 "$venv"
fi
uv pip install --python "$venv/bin/python" --index-strategy unsafe-best-match \
  -r "$SERVICE_DIR/requirements-$backend.txt"
uv pip check --python "$venv/bin/python"

"$venv/bin/hf" download "$MODEL_NAME" --revision "$MODEL_REVISION" \
  --include '*.json' --include '*.jinja' --include 'model.safetensors' --include 'tokenizer.model'
echo "Installed $backend. Start with $SERVICE_DIR/scripts/run-$backend.sh"
