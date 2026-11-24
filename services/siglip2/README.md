# Local SigLIP 2 embedding endpoint

This module provisions vLLM 0.23.0 and `google/siglip2-base-patch16-224` at revision `75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2`. It serves local image and text embeddings for the [Search harness](../search/README.md#search-an-image-folder). It needs no database or other running application service. It owns its model files and environments; Search owns indexing and retrieval. [API contract](API.md) · [Implementation plan](../../docs/plans/siglip2-service.md)

## Install

Requires Linux x86-64 (including WSL2), Bash, curl, uv, glibc 2.34 or newer, AVX2 or newer for CPU, and the libnuma/libgomp runtimes (`libnuma1` and `libgomp1` on Ubuntu). CUDA requires a CUDA 12.9-compatible NVIDIA driver and a supported GPU; the system CUDA toolkit is not required. Provision several GB of disk space per environment in addition to approximately 1.5 GB of shared model weights. No system Python packages are changed.

From the repository root:

```sh
services/siglip2/scripts/install-cpu.sh
services/siglip2/scripts/install-cuda.sh
```

Install either or both. Each script uses uv to provision Python 3.12 and sync the corresponding pinned requirements into `.venv-cpu/` or `.venv-cuda/`. CPU pins PyTorch 2.11.0+cpu and float32; CUDA pins PyTorch 2.11.0+cu129 and float16. Both use Transformers 5.24.0, matching the existing harness evidence. Dependencies are resolved separately to avoid mixing the PyTorch builds. Downloads require network access. vLLM wheel hashes are taken from the official release. The model is downloaded from one immutable revision into a staging directory and published only when all required files and the pinned tokenizer digest pass. Repeat installation to repair packages; model downloads are reused. Run one installer at a time. To redownload weights, stop the endpoint and move `model/` aside, then rerun an installer.

All local artifacts stay under this module by default: `.python/`, `.uv-cache/`, runtime `.cache/`, environments, `model/`, and generated `profiles/cpu.json` and `profiles/cuda.json` are ignored by Git. Standard `UV_CACHE_DIR` and `UV_PYTHON_INSTALL_DIR` overrides are respected.

## Run

```sh
services/siglip2/scripts/run-cpu.sh
# Or, in place of the CPU server:
services/siglip2/scripts/run-cuda.sh
```

Scripts work from any current directory and run in the foreground. Stop with Ctrl+C. Both default to `http://127.0.0.1:8765/v1`; run one at a time on that port. The runtime disables Hub downloads, usage telemetry and request logging. It uses only the local checkpoint, no remote model code, eager execution, 64-token inputs and one concurrent sequence. Run scripts do not install packages or download weights. A CUDA launch first executes a real PyTorch CUDA operation and fails with a diagnostic when the driver/GPU is unavailable.

| Setting | Default | Purpose |
| --- | --- | --- |
| `SIGLIP2_PORT` | `8765` | Endpoint port; update `api_base_url` in the generated harness profile if changed. |
| `OMP_NUM_THREADS` | `4` | CPU threads; tune against the host workload. |
| `SIGLIP2_GPU_MEMORY_UTILIZATION` | `0.55` | vLLM GPU memory fraction; CUDA only. |
| `CUDA_VISIBLE_DEVICES` | PyTorch default | Select the CUDA GPU. |

The endpoint is unauthenticated and bound to loopback. It must stay private. Input pixels and query text are sensitive. Profiles identify distinct CPU/CUDA deployments: create a separate vector snapshot for each, and rebuild after changing model or preprocessing. These scripts do not change the application's production embedding configuration. GPU fit and representative retrieval quality still require measurements on deployment hardware.

## Verify

```sh
UV_CACHE_DIR="$PWD/services/siglip2/.uv-cache" \
  uv pip check --python services/siglip2/.venv-cpu/bin/python
UV_CACHE_DIR="$PWD/services/siglip2/.uv-cache" \
  uv pip check --python services/siglip2/.venv-cuda/bin/python
services/siglip2/.venv-cpu/bin/python -m unittest discover -s services/siglip2/tests -v
curl --fail --max-time 10 http://127.0.0.1:8765/health
curl --fail --max-time 10 http://127.0.0.1:8765/v1/models
```

With the CPU server running, use the Search environment and public API to exercise the real image and padded text requests:

```sh
cd services/search
uv sync --locked --group image-harness
uv run --locked python scripts/image_search_harness.py index \
  --images tests/fixtures/image-search-probe --profile ../siglip2/profiles/cpu.json \
  --out ../siglip2/probe-cpu.vectors.json
uv run --locked python scripts/image_search_harness.py search \
  --index ../siglip2/probe-cpu.vectors.json --profile ../siglip2/profiles/cpu.json \
  --query 'blue rocket icon' --top-k 2
```

Expect `blue-rocket.png` ahead of `blue-airplane.png`, both with finite, nonzero 768-dimensional vectors. For CUDA, use `profiles/cuda.json` and a separate `probe-cuda.vectors.json`. Generated profiles reference this module's provisioned tokenizer by absolute path; rerun the installer after moving the repository. No tokenizer needs copying into Search. See [verification evidence](evidence.md) for this host's results.

To intentionally update the dependency locks, run from this module and verify both backends afterward:

```sh
UV_CACHE_DIR="$PWD/.uv-cache" UV_PYTHON_INSTALL_DIR="$PWD/.python" \
  uv pip compile --python 3.12 --index-strategy unsafe-best-match --emit-index-url \
  --output-file requirements-cpu.txt requirements-cpu.in
UV_CACHE_DIR="$PWD/.uv-cache" UV_PYTHON_INSTALL_DIR="$PWD/.python" \
  uv pip compile --python 3.12 --index-strategy unsafe-best-match --emit-index-url \
  --output-file requirements-cuda.txt requirements-cuda.in
```

The extra PyTorch index and `unsafe-best-match` are explicit so the exact backend builds can be resolved with PyPI dependencies. [vLLM release assets](https://github.com/vllm-project/vllm/releases/tag/v0.23.0) · [CPU installation](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/getting_started/installation/cpu.x86.inc.md) · [CUDA installation](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/getting_started/installation/gpu.cuda.inc.md) · [SigLIP example](https://github.com/vllm-project/vllm/blob/v0.23.0/examples/pooling/embed/vision_embedding_online.py) · [Pinned model and Apache 2.0 license](https://huggingface.co/google/siglip2-base-patch16-224/tree/75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2)
