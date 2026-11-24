#!/usr/bin/env bash
set -euo pipefail

SERVICE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$SERVICE_DIR/.uv-cache}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$SERVICE_DIR/.python}"
MODEL_NAME='google/siglip2-base-patch16-224'
MODEL_REVISION='75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2'

fail() { echo "$*" >&2; exit 1; }

check_backend() {
  case "${1:-}" in cpu|cuda) ;; *) fail 'Expected backend: cpu or cuda' ;; esac
}
