# SigLIP 2 image search harness probe

On 2026-11-22, the CLI indexed two synthetic PNGs and searched the saved snapshot from a second process. Search was expected to return the rocket ahead of the visually similar airplane. Both image requests and the text request returned the configured model identity and finite, nonzero 768-dimensional vectors.

| Query | Rank | Path | Cosine |
| --- | ---: | --- | ---: |
| blue rocket icon | 1 | `blue-rocket.png` | 0.18124678 |
| blue rocket icon | 2 | `blue-airplane.png` | 0.12737466 |

The rank-one path opened as a 192 × 192 PNG with source SHA-256 `bd1766904937b9321b5b9f2830de1420c1ac1fc696639197905e868259d40649`. The CLI ran on Windows against a loopback vLLM 0.23.0 CPU server in Ubuntu 24.04 under WSL2. The server used float32, PyTorch 2.11.0 CPU, and Transformers 5.24.0. Representative retrieval quality, GPU memory, capacity and model scheduling remain open. [Example profile](../siglip2.local.example.json)

## Pinned contract

Google publishes the model and tokenizer together at revision `75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2` under Apache 2.0. The model processor resizes to 224 × 224 with bilinear sampling, rescales by 1/255, and normalizes each channel with mean and standard deviation of 0.5. The harness applies its bounded raster policy before that preprocessing. Text uses the pinned tokenizer's EOS and right-padding to 64 tokens, with no prompt prefix. Queries exceeding the token limit are rejected. The harness L2-normalizes returned vectors. [Pinned model and license](https://huggingface.co/google/siglip2-base-patch16-224/tree/75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2) · [Image processor settings](https://huggingface.co/google/siglip2-base-patch16-224/blob/75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2/preprocessor_config.json)

Context7 confirmed the vLLM 0.23.0 embedding contract. The pinned source provides the image-only SigLIP request and the 64-token padding reference test. This server exposes token IDs through the embedding completion request, so the CLI pads the text itself and sends `input` with `add_special_tokens: false`. Image requests use `messages` with a single `image_url` data URI and an empty rendered prompt. Both use `encoding_format: "float"` and the same `POST /v1/embeddings` route and model. The response model string identifies the served name. Pinning the server launch artifacts establishes the deployed revision. [Embedding API](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/models/pooling_models/embed.md) · [SigLIP request example](https://github.com/vllm-project/vllm/blob/v0.23.0/examples/pooling/embed/vision_embedding_online.py) · [SigLIP padding test](https://github.com/vllm-project/vllm/blob/v0.23.0/tests/models/multimodal/pooling/test_siglip.py) · [Embedding input fields](https://github.com/vllm-project/vllm/blob/v0.23.0/vllm/entrypoints/pooling/base/protocol.py)

The subprocess tests exercised a text-only endpoint, wrong returned model, malformed and wrong-dimension vectors, nonfinite and zero vectors, a redirect, an oversized response and a timeout. They also checked deduplication, stable ties, corrupt and incompatible snapshots, and preservation of a previous snapshot after failure. [CLI tests](../tests/test_image_search_harness.py)

## Reproduce the CPU endpoint

Use an Ubuntu x86-64 environment with `uv`, `curl` and the `libnuma1` runtime. The model download is approximately 1.5 GB. Start from a private working directory in Ubuntu or WSL. [vLLM 0.23.0 release artifacts](https://github.com/vllm-project/vllm/releases/tag/v0.23.0)

```sh
uv venv --python 3.12 .venv
wheel='https://github.com/vllm-project/vllm/releases/download/v0.23.0/vllm-0.23.0%2Bcpu-cp38-abi3-manylinux_2_34_x86_64.whl'
uv pip install --python .venv/bin/python \
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match \
  "$wheel" 'torch==2.11.0+cpu' 'transformers==5.24.0'

mkdir -p siglip2-model
base='https://huggingface.co/google/siglip2-base-patch16-224/resolve/75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2'
for file in config.json preprocessor_config.json special_tokens_map.json tokenizer.json tokenizer.model tokenizer_config.json model.safetensors; do
  curl --fail --silent --show-error --location "$base/$file" -o "siglip2-model/$file" || exit 1
done

printf '%s' '{{ messages[0].content }}' > siglip2-image.jinja
HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 VLLM_NO_USAGE_STATS=1 \
VLLM_CPU_KVCACHE_SPACE=0 OMP_NUM_THREADS=4 \
.venv/bin/vllm serve "$PWD/siglip2-model" \
  --served-model-name google/siglip2-base-patch16-224 --runner pooling \
  --chat-template "$PWD/siglip2-image.jinja" --host 127.0.0.1 --port 8765 \
  --dtype float32 --max-model-len 64 --max-num-seqs 1 --enforce-eager
```

Copy `siglip2-model/tokenizer.json` to the path in the example profile, then build and query the probe snapshot. [Search README commands](../README.md#search-an-image-folder)

## CUDA check on WSL

The vLLM 0.23.0 CUDA 12.9 wheel and PyTorch 2.11.0 CUDA 12.9 passed a CUDA kernel check and served the real SigLIP 2 probe on an RTX 4060 Laptop GPU under WSL2 with NVIDIA driver 528.76. With float16, eager mode, and `--gpu-memory-utilization 0.55`, the harness ranked the rocket first at 0.18125984 and the airplane second at 0.12732530. Use `vllm==0.23.0+cu129` and `float16` in the SigLIP profile for this deployment. [Pinned CUDA build](https://github.com/vllm-project/vllm/releases/tag/v0.23.0)

## Qwen3-VL-Embedding-2B

The Qwen profile expects 2,048-dimensional embeddings from vLLM 0.23.0. It pins the model, processor, tokenizer, and chat template to checkpoint `9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda`. Both requests use the same system instruction, `Represent the user's input.`, and continue an empty final assistant message. vLLM renders the pinned template, processes the raster, and pools the last token. The harness validates the returned model and vector, then L2-normalizes the vector. [Qwen model card](https://huggingface.co/Qwen/Qwen3-VL-Embedding-2B/tree/9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda) · [vLLM Qwen request example](https://github.com/vllm-project/vllm/blob/v0.23.0/examples/pooling/embed/vision_embedding_online.py)

On 2026-11-22, the Qwen subprocess test passed against the loopback fixture. Two CPU launches with the real weights stalled during startup under memory pressure on this Windows host. A CUDA launch on the same host also stalled during checkpoint loading. WSL had 27 MiB of available RAM and its 2 GiB swap was full. The API never opened port 8766. The live Qwen response and ranking are pending.

Reuse the vLLM CPU environment above. Run Qwen and SigLIP 2 one at a time on a machine with limited memory. The pinned Qwen weights download is approximately 4.3 GB.

```sh
mkdir -p qwen3-vl-embedding-2b/1_Pooling
base='https://huggingface.co/Qwen/Qwen3-VL-Embedding-2B/resolve/9f2f7e710d6d81056aa5c0a4f04764fec6bb7bda'
for file in 1_Pooling/config.json added_tokens.json chat_template.jinja config.json config_sentence_transformers.json merges.txt model.safetensors modules.json preprocessor_config.json sentence_bert_config.json special_tokens_map.json tokenizer.json tokenizer_config.json video_preprocessor_config.json vocab.json; do
  curl --fail --silent --show-error --location "$base/$file" -o "qwen3-vl-embedding-2b/$file" || exit 1
done

HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 VLLM_NO_USAGE_STATS=1 \
VLLM_ENABLE_V1_MULTIPROCESSING=0 OMP_NUM_THREADS=4 \
.venv/bin/vllm serve "$PWD/qwen3-vl-embedding-2b" \
  --served-model-name Qwen/Qwen3-VL-Embedding-2B --runner pooling --convert embed \
  --host 127.0.0.1 --port 8766 --dtype bfloat16 --max-model-len 2048 \
  --max-num-seqs 1 --limit-mm-per-prompt '{"image":1,"video":0}' --skip-mm-profiling \
  --distributed-executor-backend uni --kv-cache-memory-bytes 134217728 \
  --no-enable-prefix-caching --enforce-eager
```

Once `http://127.0.0.1:8766/health` responds, run the Qwen CLI commands to verify that `blue-rocket.png` ranks ahead of `blue-airplane.png`. [Qwen probe commands](../README.md#qwen3-vl-embedding-2b)
