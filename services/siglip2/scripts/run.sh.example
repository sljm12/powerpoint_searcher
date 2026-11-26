#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
check_backend "${1:-}"
backend="$1"
[[ $# == 1 ]] || fail 'Use SIGLIP2_PORT and other documented environment settings to configure the server.'
venv="$SERVICE_DIR/.venv-$backend"
[[ -x "$venv/bin/vllm" ]] || fail "Run scripts/install-$backend.sh first."
[[ -f "$SERVICE_DIR/model/.revision" ]] || fail 'Model not installed; rerun the installer.'
[[ "$(cat "$SERVICE_DIR/model/.revision")" == "$MODEL_REVISION" ]] || fail 'Installed model revision differs from the pinned revision.'
export HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 VLLM_NO_USAGE_STATS=1
export HF_HUB_DISABLE_PROGRESS_BARS=1
export VLLM_CACHE_ROOT="$SERVICE_DIR/.cache/vllm"
export HF_HOME="$SERVICE_DIR/.cache/huggingface"
export TORCHINDUCTOR_CACHE_DIR="$SERVICE_DIR/.cache/torchinductor"
export TRITON_CACHE_DIR="$SERVICE_DIR/.cache/triton"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
options=(--dtype float32)
if [[ "$backend" == cpu ]]; then
  export VLLM_CPU_KVCACHE_SPACE=0
else
  "$venv/bin/python" -c 'import torch; assert torch.cuda.is_available(), "CUDA unavailable: check the NVIDIA driver and GPU visibility before starting SigLIP2"; print("CUDA:", torch.cuda.get_device_name()); print(torch.ones(1, device="cuda").sum().item())'
  options=(--dtype float16 --gpu-memory-utilization "${SIGLIP2_GPU_MEMORY_UTILIZATION:-0.55}")
fi
exec "$venv/bin/vllm" serve "$SERVICE_DIR/model" \
  --served-model-name "$MODEL_NAME" --runner pooling \
  --chat-template "$SERVICE_DIR/siglip2-image.jinja" \
  --host 127.0.0.1 --port "${SIGLIP2_PORT:-8765}" \
  --max-model-len 64 --max-num-seqs 1 --enforce-eager \
  --no-enable-log-requests "${options[@]}"
