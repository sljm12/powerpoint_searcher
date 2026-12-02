#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

[[ $# == 1 ]] || fail 'Run scripts take no arguments. Use the settings in the service README.'
[[ -x "$venv/bin/vllm" ]] || fail "Run scripts/install-$backend.sh first."
model_dir="$HF_HUB_CACHE/models--PaddlePaddle--PaddleOCR-VL-1.6/snapshots/$MODEL_REVISION"
[[ -f "$model_dir/model.safetensors" && -f "$model_dir/chat_template.jinja" ]] ||
  fail "Pinned model files are missing. Rerun scripts/install-$backend.sh."

export PATH="$venv/bin:$PATH"
export HF_HUB_OFFLINE=1
export VLLM_CACHE_ROOT="$SERVICE_DIR/.cache/vllm"
export TORCHINDUCTOR_CACHE_DIR="$SERVICE_DIR/.cache/torchinductor"
export TRITON_CACHE_DIR="$SERVICE_DIR/.cache/triton"

if [[ "$backend" == cpu ]]; then
  # vLLM's CPU sampler calls torch.compile even with --enforce-eager.
  export TORCH_COMPILE_DISABLE=1
  export VLLM_CPU_KVCACHE_SPACE="${VLLM_CPU_KVCACHE_SPACE:-1}"
  export VLLM_CPU_OMP_THREADS_BIND="${VLLM_CPU_OMP_THREADS_BIND:-nobind}"
  export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
  if [[ -f "$venv/lib/libiomp5.so" ]]; then
    export LD_PRELOAD="$venv/lib/libiomp5.so${LD_PRELOAD:+:$LD_PRELOAD}"
  fi
  options=(--dtype float32)
else
  # Use vLLM's sampler so FlashInfer does not need a system nvcc.
  export VLLM_USE_FLASHINFER_SAMPLER=0
  "$venv/bin/python" -c 'import torch; torch.ones(1, device="cuda").item()' ||
    fail 'CUDA unavailable. Check the NVIDIA driver and GPU visibility.'
  # A fixed cache covers the single 4,096-token sequence without filling VRAM.
  options=(--dtype float16 --kv-cache-memory-bytes 268435456 --gpu-memory-utilization 0.25)
fi

exec "$venv/bin/vllm" serve "$model_dir" \
  --served-model-name "$MODEL_NAME" --host 127.0.0.1 --port "${PADDLEOCR_PORT:-8767}" \
  --max-model-len 4096 --max-num-batched-tokens 4096 --max-num-seqs 1 \
  --limit-mm-per-prompt '{"image":1}' --enforce-eager \
  --no-enable-prefix-caching --mm-processor-cache-gb 0 --no-enable-log-requests \
  "${options[@]}"
