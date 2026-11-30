from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import os
import stat
import warnings
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError, field_validator
from tokenizers import Tokenizer

MAX_RESPONSE_BYTES = 1024**2
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
ModelName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_./:-]{1,160}$")]

class HarnessError(Exception):
    pass


class BaseProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    api_base_url: str
    model: ModelName
    response_model: ModelName
    dimensions: Annotated[int, Field(ge=1, le=4096)]
    server: Annotated[str, Field(pattern=r"^vllm==[0-9]+[.][0-9]+[.][0-9]+([+][a-z0-9]+)?$")]
    server_dtype: Literal["float32", "float16", "bfloat16"]
    model_revision: Revision
    tokenizer_revision: Revision
    raster_preprocessing: Literal["exif-rgb-lanczos-png-v1"]
    normalization: Literal["l2"]
    max_source_bytes: Annotated[int, Field(ge=1, le=32 * 1024**2)]
    max_source_pixels: Annotated[int, Field(ge=1, le=24_000_000)]
    max_image_side: Annotated[int, Field(ge=1, le=1024)]
    background: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
    timeout_seconds: Annotated[float, Field(gt=0, le=120)]

    @field_validator("api_base_url")
    @classmethod
    def local_api_url(cls, value: str) -> str:
        try:
            url = urlsplit(value)
            port = url.port
            address = ipaddress.ip_address(url.hostname or "")
            if (
                address.is_loopback and port is not None and port > 0
                and url.scheme in ("http", "https")
            ):
                host = f"[{address}]" if address.version == 6 else str(address)
                base = f"{url.scheme}://{host}:{port}/v1"
                if value in (base, base + "/"):
                    return base
        except ValueError:
            pass
        raise ValueError("use a literal loopback URL with a port and /v1, such as http://127.0.0.1:8765/v1")

    def metadata(self) -> dict[str, object]:
        return self.model_dump(exclude={"tokenizer_file", "timeout_seconds"})


class SiglipProfile(BaseProfile):
    tokenizer_file: Annotated[str, Field(min_length=1, max_length=1024)]
    tokenizer_sha256: SHA256
    text_policy: Literal["siglip2-eos-right-pad-64"]
    image_request: Literal["vllm-image-only-messages"]
    server_preprocessing: Literal["siglip2-base-224-bilinear"]


class QwenProfile(BaseProfile):
    text_policy: Literal["qwen3-vl-default-instruction"]
    image_request: Literal["vllm-qwen3-vl-messages"]
    server_preprocessing: Literal["qwen3-vl-pinned-image-processor"]
    server_max_model_len: Annotated[int, Field(ge=1, le=262144)]


Profile = SiglipProfile | QwenProfile


class ProfileFile(RootModel[Annotated[Profile, Field(discriminator="text_policy")]]):
    pass


def read_bounded(path: Path, limit: int, *, no_links: bool = False) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    if no_links:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise HarnessError("expected a regular file")
        size = opened.st_size
        if size > limit:
            raise HarnessError(f"file exceeds the {limit}-byte limit")
        data = source.read(size + 1)
        if no_links:
            current = path.lstat()
            if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
                raise HarnessError("file changed while it was being read")
    if len(data) != size:
        raise HarnessError("file changed while it was being read")
    return data


def unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def load_json(path: Path, limit: int, label: str) -> object:
    try:
        return json.loads(read_bounded(path, limit), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise HarnessError(f"{label} is not valid JSON") from None
    except (OSError, HarnessError) as error:
        detail = error.strerror if isinstance(error, OSError) else str(error)
        raise HarnessError(f"cannot read {label} ({detail})") from None


def load_profile(path: Path) -> Profile:
    try:
        return ProfileFile.model_validate(load_json(path, 64 * 1024, "profile")).root
    except ValidationError as error:
        fields = SiglipProfile.model_fields.keys() | QwenProfile.model_fields.keys()
        messages = [
            f"{item['loc'][-1]} ({item['msg']})" if item["loc"] and item["loc"][-1] in fields
            else "text_policy must select the SigLIP 2 or Qwen3-VL profile" if item["type"].startswith("union_tag_")
            else "unexpected or invalid profile field"
            for item in error.errors(include_input=False)
        ]
        raise HarnessError("invalid profile. " + ". ".join(messages)) from None


def fingerprint(metadata: dict[str, object]) -> str:
    canonical = json.dumps(metadata, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def raster_png(source: bytes, expected_format: str, profile: Profile) -> bytes:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(source), formats=[expected_format]) as image:
                if image.width * image.height > profile.max_source_pixels:
                    raise HarnessError(f"image exceeds the {profile.max_source_pixels}-pixel limit")
                if getattr(image, "is_animated", False):
                    raise HarnessError("animated images are unsupported")
                image.verify()
            with Image.open(BytesIO(source), formats=[expected_format]) as image:
                with ImageOps.exif_transpose(image).convert("RGBA") as rgba:
                    background = Image.new("RGB", rgba.size, profile.background)
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    background.thumbnail((profile.max_image_side, profile.max_image_side), Image.Resampling.LANCZOS)
                    output = BytesIO()
                    background.save(output, format="PNG")
                    return output.getvalue()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombWarning, Image.DecompressionBombError):
            raise HarnessError(f"cannot decode a valid {expected_format} raster within the limits") from None


def checked_vector(values: object, dimensions: int) -> list[float]:
    if not isinstance(values, list) or len(values) != dimensions or any(
        type(value) not in (int, float) for value in values
    ):
        raise HarnessError(f"expected an embedding vector of {dimensions} numbers")
    try:
        vector = [float(value) for value in values]
    except OverflowError:
        raise HarnessError("expected a finite, nonzero embedding vector") from None
    if not all(map(math.isfinite, vector)) or not any(vector):
        raise HarnessError("expected a finite, nonzero embedding vector")
    return vector


async def embed(
    client: httpx.AsyncClient, profile: Profile, modality: str, payload: dict[str, object]
) -> list[float]:
    try:
        async with (
            asyncio.timeout(profile.timeout_seconds),
            client.stream("POST", "embeddings", json={
                "model": profile.model, "encoding_format": "float", **payload,
            }) as response,
        ):
            if not response.is_success:
                if response.is_redirect:
                    raise HarnessError("the local embedding endpoint returned a redirect")
                raise HarnessError(
                    f"the local endpoint rejected {modality} embeddings (HTTP {response.status_code}). "
                    "Check the profile, modality support and endpoint configuration."
                )
            body = bytearray()
            async for chunk in response.aiter_raw(64 * 1024):
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise HarnessError("embedding response exceeds the size limit")
                body.extend(chunk)
    except (httpx.TimeoutException, TimeoutError):
        raise HarnessError(f"{modality} embedding timed out") from None
    except httpx.HTTPError:
        raise HarnessError(f"cannot reach the local endpoint for {modality} embeddings") from None

    try:
        record: object = json.loads(body, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise HarnessError("the local endpoint returned invalid embedding JSON") from None
    if not isinstance(record, dict) or record.get("model") != profile.response_model:
        raise HarnessError("unexpected response model. Check the endpoint and response_model in the profile.")
    data = record.get("data")
    if (
        not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict)
        or type(data[0].get("index")) is not int or data[0]["index"] != 0
    ):
        raise HarnessError(f"expected one {modality} embedding with index 0")
    values = checked_vector(data[0].get("embedding"), profile.dimensions)
    scale = max(map(abs, values))
    scaled = [value / scale for value in values]
    norm = math.hypot(*scaled)
    return [value / norm for value in scaled]


def text_tokens(query: str, profile: SiglipProfile, profile_path: Path) -> list[int]:
    path = profile_path.parent / profile.tokenizer_file
    try:
        data = read_bounded(path, 64 * 1024**2)
    except (OSError, HarnessError):
        raise HarnessError("cannot read the pinned tokenizer file. Check tokenizer_file in the profile.") from None
    if hashlib.sha256(data).hexdigest() != profile.tokenizer_sha256:
        raise HarnessError("tokenizer SHA-256 mismatch. Restore the pinned tokenizer file.")
    try:
        tokenizer = Tokenizer.from_buffer(data)
        tokenizer.no_padding()
        tokenizer.no_truncation()
        pad = tokenizer.token_to_id("<pad>")
        eos = tokenizer.token_to_id("<eos>")
        tokens = tokenizer.encode(query, add_special_tokens=True).ids
    except Exception:
        raise HarnessError("cannot tokenize with the pinned SigLIP 2 tokenizer") from None
    if pad is None or eos is None or not tokens or tokens[-1] != eos:
        raise HarnessError("the tokenizer must provide SigLIP 2 EOS and padding tokens")
    if len(tokens) > 64:
        raise HarnessError("query exceeds the 64-token SigLIP 2 limit including EOS. Shorten the query.")
    return tokens + [pad] * (64 - len(tokens))


def qwen_messages(content: list[dict[str, object]]) -> dict[str, object]:
    return {
        "messages": [
            {"role": "system", "content": [{"type": "text", "text": "Represent the user's input."}]},
            {"role": "user", "content": content},
            {"role": "assistant", "content": [{"type": "text", "text": ""}]},
        ],
        "continue_final_message": True,
        "add_special_tokens": True,
    }
