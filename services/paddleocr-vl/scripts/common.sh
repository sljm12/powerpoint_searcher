#!/usr/bin/env bash
set -euo pipefail

SERVICE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL_NAME=PaddlePaddle/PaddleOCR-VL-1.6
MODEL_REVISION=132c45f52c0a26ed5a6b2f6bd8e3985794cc27dd
export HF_HOME="$SERVICE_DIR/.cache/huggingface"
export HF_HUB_CACHE="$HF_HOME/hub"
export HF_HUB_DISABLE_TELEMETRY=1 VLLM_NO_USAGE_STATS=1
export UV_CACHE_DIR="${UV_CACHE_DIR:-$SERVICE_DIR/.uv-cache}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$SERVICE_DIR/.python}"

fail() {
  echo "$*" >&2
  exit 1
}

case "${1:-}" in
  cpu|cuda) backend="$1" ;;
  *) fail 'Expected backend cpu or cuda.' ;;
esac
venv="$SERVICE_DIR/.venv-$backend"
