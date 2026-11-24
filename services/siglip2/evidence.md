# Local runtime verification — 2026-11-25

Both installers completed in `services/siglip2/` with uv-managed Python 3.12.16. `uv pip check` passed for all 153 CPU packages and 196 CUDA packages. CPU versions are vLLM 0.23.0+cpu, PyTorch 2.11.0+cpu and Transformers 5.24.0. CUDA versions are vLLM 0.23.0+cu129, PyTorch 2.11.0+cu129 and Transformers 5.24.0. Both installers generated their harness profiles and reused the same pinned checkpoint. The tokenizer SHA-256 check passed.

Host: Linux x86-64, Intel Core i7-9750H (AVX2), approximately 15 GiB system RAM. Outside the command sandbox, the NVIDIA driver is 615.78.08 and the visible GPU is an RTX 2060 with 6,144 MiB VRAM. The initial sandboxed `nvidia-smi` could not communicate with the driver; the unsandboxed CUDA environment successfully ran a tensor operation. This machine is below the constitution's 8 GB production GPU target; these checks establish this small model's compatibility, not full application capacity.

## CPU probe

Started `scripts/run-cpu.sh` with the defaults (float32, eager execution, one concurrent sequence). `GET /health` returned 200 and `/v1/models` returned the expected model ID. Using the Search environment and this module's generated CPU profile, separate harness processes indexed both synthetic fixtures and searched the saved snapshot. All returned vectors passed the harness's model, dimension and finite/nonzero checks.

| Query | Rank | Image | Cosine |
| --- | ---: | --- | ---: |
| blue rocket icon | 1 | blue-rocket.png | 0.1812467693 |
| blue rocket icon | 2 | blue-airplane.png | 0.1273746624 |

Commands from the repository root:

```sh
services/siglip2/scripts/install-cpu.sh
services/siglip2/scripts/run-cpu.sh
services/search/.venv/bin/python services/search/scripts/image_search_harness.py index \
  --images services/search/tests/fixtures/image-search-probe \
  --profile services/siglip2/profiles/cpu.json --out services/siglip2/probe-cpu.vectors.json
services/search/.venv/bin/python services/search/scripts/image_search_harness.py search \
  --index services/siglip2/probe-cpu.vectors.json --profile services/siglip2/profiles/cpu.json \
  --query 'blue rocket icon' --top-k 2
```

The initial live launch found that this pinned vLLM version uses `--no-enable-log-requests`, rather than the older `--disable-log-requests` spelling. The launcher and its check now use the supported flag. The server was stopped after the probe.

## CUDA probe

`scripts/install-cuda.sh` completed and `scripts/run-cuda.sh` passed its real CUDA preflight. The vLLM endpoint started on the RTX 2060 using float16, eager execution, one concurrent sequence and `--gpu-memory-utilization 0.55`. `/health` returned 200. The same two-image build and separate text-query process passed using `profiles/cuda.json` and `probe-cuda.vectors.json` instead of the CPU paths in the commands above. Both image requests and the query returned valid 768-dimensional vectors.

| Query | Rank | Image | Cosine |
| --- | ---: | --- | ---: |
| blue rocket icon | 1 | blue-rocket.png | 0.1812841636 |
| blue rocket icon | 2 | blue-airplane.png | 0.1273186035 |

The CUDA test server was stopped after verification. Both environments and the shared weights remain installed; neither endpoint is left running.

## Automated checks

- Five launcher/profile tests passed: missing installation, offline CPU configuration from another working directory, CUDA preflight failure, mismatched model revision, and distinct CPU/CUDA profiles.
- All 14 existing Search harness tests passed, including image/text request contracts and malformed responses, incorrect models/dimensions, timeouts, redirects and failed rebuild preservation. The fixture server required execution outside the socket-restricted sandbox.
- Ruff and strict mypy passed for the new Python files; Bash syntax checks passed for all shell scripts.

Representative slide retrieval quality, throughput, peak memory and full indexing capacity remain unevaluated. No production embedding profile or application search behavior was changed.
