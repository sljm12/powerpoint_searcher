# Local PaddleOCR-VL runtime

Provide a standalone vLLM server for PaddleOCR-VL-1.6 with CPU and NVIDIA CUDA launchers. The [constitution](../constitution.md) requires local inference, uv-managed Python environments and an OpenAI-compatible HTTP interface. This setup has no constitutional conflict or service communication exception. The [preliminary design](../design_doc.md#45-ocr-and-text-reconciliation) identifies OCR as an indexing input. This service makes PaddleOCR available for evaluation before any integration or engine selection.

- Use the same vLLM release and Linux x86-64 wheel variants as [SigLIP 2](../../services/siglip2/README.md), with independent environments and one pinned PaddleOCR checkpoint.
- Serve image recognition over loopback with offline model loading. Keep page layout, text reconciliation and deck lifecycle in their owning application modules.
- Verify both installers and run the same local image-to-text request through each backend when the hardware is available.

On 2026-12-02 both installers completed and passed `uv pip check`. CPU on WSL2 and CUDA on an NVIDIA RTX 5000 Ada Generation Laptop GPU both returned HTTP 200 from `/health` and `/v1/models`, then recognized `SLIDE SEARCH` through `/v1/chat/completions`. Verification used temporary host libraries and a temporary CUDA host compiler. Both servers were stopped after the checks. Representative slide accuracy and performance remain unmeasured.
