import base64
import io
import json
import os
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont


def main() -> None:
    expected = "SLIDE SEARCH"
    image = Image.new("RGB", (440, 144), "white")
    ImageDraw.Draw(image).text(
        (22, 42), expected, fill="black", font=ImageFont.load_default(size=48)
    )
    with io.BytesIO() as png:
        image.save(png, format="PNG")
        data = base64.b64encode(png.getvalue()).decode("ascii")

    port = int(os.environ.get("PADDLEOCR_PORT", "8767"))
    body = {
        "model": "PaddlePaddle/PaddleOCR-VL-1.6",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}},
                    {"type": "text", "text": "OCR:"},
                ],
            }
        ],
        "temperature": 0,
        "max_tokens": 64,
    }
    request = Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=180) as response:
        choice = json.load(response)["choices"][0]
    text = choice["message"]["content"]
    if choice["finish_reason"] != "stop" or expected not in " ".join(text.upper().split()):
        raise RuntimeError(f"Expected a complete recognition of {expected!r}, got {choice!r}")
    print(text.strip())


if __name__ == "__main__":
    main()
