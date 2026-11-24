# Local SigLIP 2 runtime

Provide an independently startable model endpoint in `services/siglip2/`, using uv-managed CPU and CUDA environments and one pinned local SigLIP 2 Base Patch16 224 checkpoint. Follow the [constitution](../constitution.md) and existing [image-search harness](image-search-harness.md) contract. No constitutional conflict or communication exception is required. This provisions the direct-embedding experiment from the [image-search design](image-search.md); it does not enable production image indexing or replace the preliminary design's caption/OCR comparison.

Implementation tasks:

- Provide separate Linux x86-64 CPU and CUDA 12.9 installation and foreground launch scripts, with Python 3.12 and vLLM 0.23.0.
- Pin PyTorch and Transformers to the versions in the existing harness evidence; resolve each backend's dependencies independently. Keep environments, weights, caches and generated profiles ignored.
- Download one immutable checkpoint atomically, verify its tokenizer digest, and generate profiles from Search's public example contract. The profile is a shared contract artifact; no service implementation or private storage is imported. Provisioned tokenizer bytes originate from the model publisher, and are not Search's private data.
- Serve embeddings over loopback HTTP with downloads disabled at runtime, eager execution and conservative concurrency. Preserve separate CPU float32 and CUDA float16 profile identities.
- Verify setup failures and launch configuration automatically, then exercise the real image/text Search probe against the CPU endpoint. Install CUDA dependencies and report whether this host can exercise the GPU.

The service is stateless: it owns no decks, indexing jobs, database or searchable records. Search continues to own retry, reprocessing and deletion. Endpoint schemas and operator configuration belong in the [module documentation](../../services/siglip2/README.md) and [API contract](../../services/siglip2/API.md). Installation requires outbound package/model downloads; inference must stay local and offline.

Current documentation was consulted through Context7 for `/vllm-project/vllm/v0.23.0`. The GitHub release asset listing determines exact wheel filenames and published SHA-256 hashes (the documentation's generic wheel platform suffix differs from these release assets).

Completed on 2026-11-25: both environments installed, both real CPU/CUDA image/text probes passed, and launcher/profile and existing Search contract checks passed. See the [runtime evidence](../../services/siglip2/evidence.md). This completes provisioning and compatibility verification; the parent plan's representative retrieval evaluation remains open.
