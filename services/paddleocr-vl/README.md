# Local PaddleOCR-VL endpoint

Serve [PaddleOCR-VL-1.6](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.6) with vLLM 0.23.0 for local image-to-text recognition. The service accepts one image crop per request. Full-page layout detection belongs to the caller. The service runs independently of the PowerPoint indexer and database. See the [API contract](API.md) and [implementation plan](../../docs/plans/paddleocr-vl-service.md).

## Install

Requires Bash, uv and Linux x86-64, including WSL2. CPU requires AVX2 or newer, glibc 2.34 or newer, and the libnuma and libgomp runtimes (`libnuma1` and `libgomp1` on Ubuntu). CUDA requires a compatible NVIDIA GPU, a driver that supports CUDA 12.9, and a host C/C++ toolchain for runtime kernel compilation (`build-essential` on Ubuntu). The system CUDA toolkit is optional. Allow several GB per environment plus the shared checkpoint. Installation needs access to GitHub, PyPI, the PyTorch index and Hugging Face.

Run either or both installers from the repository root:

```sh
services/paddleocr-vl/scripts/install-cpu.sh
services/paddleocr-vl/scripts/install-cuda.sh
```

Each installer provisions Python 3.12 in its own `.venv-cpu` or `.venv-cuda` and checks the installed dependencies. Both use the same model snapshot at revision `132c45f52c0a26ed5a6b2f6bd8e3985794cc27dd`. Rerun the installer to complete an interrupted download. The environments and caches stay under this module by default. The installers respect standard `UV_CACHE_DIR` and `UV_PYTHON_INSTALL_DIR` overrides.

## Run

Choose the launcher for the installed backend:

```sh
services/paddleocr-vl/scripts/run-cpu.sh
services/paddleocr-vl/scripts/run-cuda.sh
```

The launcher runs in the foreground and stops with Ctrl+C. Both default to the unauthenticated loopback endpoint `http://127.0.0.1:8767/v1`. Set different ports to run both at once. The server loads the pinned checkpoint offline using vLLM's native model implementation. Request logging is disabled. Both backends use eager execution, a 4,096-token limit and one concurrent sequence. CUDA uses a 256 MiB key/value cache and vLLM checks that at least 25% of VRAM is free at startup.

| Setting | Default | Purpose |
| --- | --- | --- |
| `PADDLEOCR_PORT` | `8767` | HTTP port |
| `OMP_NUM_THREADS` | `4` | CPU threads |
| `VLLM_CPU_KVCACHE_SPACE` | `1` | CPU key/value cache in GiB |
| `CUDA_VISIBLE_DEVICES` | PyTorch default | Select the CUDA device |

## Verify

With the chosen backend running, use that environment's Python to send a synthetic image and check the recognized text:

```sh
services/paddleocr-vl/.venv-cpu/bin/python services/paddleocr-vl/tests/smoke.py
# With the CUDA server running:
services/paddleocr-vl/.venv-cuda/bin/python services/paddleocr-vl/tests/smoke.py
```

The smoke check reads `PADDLEOCR_PORT` and expects the model to return `SLIDE SEARCH`. See the [model card](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.6#accelerate-vlm-inference-via-optimized-inference-servers) for PaddleOCR's separate full-page parsing pipeline.
