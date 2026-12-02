# PaddleOCR-VL HTTP interface

The local vLLM server exposes `http://127.0.0.1:8767` by default. The API model ID is `PaddlePaddle/PaddleOCR-VL-1.6`.

| Endpoint | Success | Errors |
| --- | --- | --- |
| `GET /health` | `200` while healthy | `503` if the engine is unavailable |
| `GET /v1/models` | `200` with `data[].id` containing the model ID | Server errors use vLLM's error response |
| `POST /v1/chat/completions` | `200` with OCR text in `choices[0].message.content` | `400` for invalid inputs or limits, `404` for an unknown model and `500` for inference failures |

Send `Content-Type: application/json` and one user message. Embed slide image bytes as a Base64 data URI so the request stays local:

```json
{
  "model": "PaddlePaddle/PaddleOCR-VL-1.6",
  "messages": [
    {
      "role": "user",
      "content": [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,<image bytes>"}},
        {"type": "text", "text": "OCR:"}
      ]
    }
  ],
  "temperature": 0,
  "max_tokens": 512
}
```

Use a client timeout appropriate for the hardware. vLLM reports error details in `error.message` for chat request errors. A successful response can end with `choices[0].finish_reason` set to `length` when the output limit truncates recognition. There are no persistent jobs or stored results on this endpoint. See [vLLM's PaddleOCR recipe](https://docs.vllm.ai/projects/recipes/en/latest/PaddlePaddle/PaddleOCR-VL.html#querying-with-openai-api-client) for additional recognition prompts.
