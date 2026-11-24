# SigLIP 2 HTTP contract

The pinned vLLM server implements this stateless subset on loopback port 8765. The Search harness validates model identity, response bounds, finite nonzero vectors and dimensions. No deck data is persisted. There are no indexing jobs or deletion API in this service. Installation/provisioning is the only network download phase.

- `GET /health`: 200 with an empty body when healthy. Connection failure before the API starts; 503 when the engine is unhealthy.
- `GET /v1/models`: 200, OpenAI model list with `data[].id` equal to `google/siglip2-base-patch16-224`.
- `POST /v1/embeddings`: JSON, returning 200 with `object: "list"`, `model`, `data: [{object: "embedding", index: 0, embedding: [768 floating-point values]}]`, and `usage` token counts. The served model name is always `google/siglip2-base-patch16-224`.

Text request:

```json
{
  "model": "google/siglip2-base-patch16-224",
  "input": [1, 1, 1],
  "add_special_tokens": false,
  "encoding_format": "float"
}
```

The illustrative `input` must be replaced with the pinned tokenizer's IDs, including EOS, right-padded to exactly 64 tokens with the tokenizer's pad ID. Do not use arbitrary variable-length strings for retrieval: they do not establish the tested SigLIP text preprocessing. The existing Search harness enforces this contract and rejects overlong queries.

Image request (replace the base64 placeholder with an inline RGB PNG):

```json
{
  "model": "google/siglip2-base-patch16-224",
  "messages": [{
    "role": "user",
    "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]
  }],
  "encoding_format": "float"
}
```

The supplied chat template renders image-only content as an empty text prompt. The checkpoint processor resizes to 224 × 224 with bilinear sampling, rescales by 1/255 and normalizes with mean/std 0.5. The client applies its bounded raster policy before sending. Use inline images; callers must not provide remote URLs. Output vectors are normalized by the Search harness before cosine ranking.

Malformed JSON/fields, unsupported modalities and invalid token limits yield a vLLM 400 or validation 422 error. Unknown model names yield 404. Engine failures may yield 500/503 or disconnect. Errors use the pinned vLLM error format (`error` with `message`, `type`, `param`, `code`; validation failures may contain `detail`). Clients must handle the HTTP status and fail with an actionable diagnostic without logging payloads. Never assume an error is a successful embedding response.

Search's harness rejects redirects, sets the configured request timeout (30 seconds by default), limits response bodies to 1 MiB, verifies 768 finite nonzero elements, and performs no automatic retries. A failed local snapshot build preserves the previous snapshot. Inference requests have no persistent side effects and can be repeated explicitly. [Pinned upstream embedding API](https://github.com/vllm-project/vllm/blob/v0.23.0/docs/models/pooling_models/embed.md)
