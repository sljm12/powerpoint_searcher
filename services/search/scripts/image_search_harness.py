from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import stat
import sys
import tempfile
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Never
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError, field_validator
from tokenizers import Tokenizer

FORMATS = {".png": "PNG", ".jpeg": "JPEG", ".jpg": "JPEG"}
MAX_SNAPSHOT_BYTES = 256 * 1024**2
MAX_RESPONSE_BYTES = 1024**2
TOKEN_ENV = "IMAGE_SEARCH_HARNESS_API_KEY"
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


@dataclass
class ImageRecord:
    sha256: str
    paths: list[str]
    vector: list[float]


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


def valid_relative_path(value: object) -> bool:
    if not isinstance(value, str) or re.search(r'[\\<>:"|?*\x00-\x1f\x7f\ud800-\udfff]', value):
        return False
    return PurePosixPath(value).suffix.lower() in FORMATS and all(
        part and not part.endswith((".", " ")) and not re.fullmatch(
            r"(?i:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]|conin\$|conout\$)", part.split(".")[0].rstrip()
        )
        for part in value.split("/")
    )


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def fail_walk(error: OSError) -> None:
    raise error


def scan(root: Path) -> tuple[list[str], int]:
    if any(linked(path) for path in (root, *root.parents)) or not root.is_dir():
        raise HarnessError("images must be a directory reached without symlinks or junctions")
    images = []
    skipped = 0
    for directory, subdirectories, filenames in os.walk(root, onerror=fail_walk, followlinks=False):
        folder = Path(directory)
        subdirectories[:] = [name for name in subdirectories if not linked(folder / name)]
        for name in filenames:
            source = folder / name
            if linked(source) or not stat.S_ISREG(source.lstat().st_mode):
                continue
            if source.suffix.lower() not in FORMATS:
                skipped += 1
                continue
            relative = source.relative_to(root).as_posix()
            if not valid_relative_path(relative):
                raise HarnessError(f"image path is not portable ({ascii(relative)})")
            images.append(relative)
    if not images:
        raise HarnessError("no eligible PNG or JPEG files were found")
    return sorted(images), skipped


async def build_records(
    client: httpx.AsyncClient, profile: Profile, root: Path, paths: list[str]
) -> list[ImageRecord]:
    records: dict[str, ImageRecord] = {}
    for relative in paths:
        path = root / relative
        try:
            if any(linked(component) for component in (path, *path.parents)):
                raise HarnessError("path became a symlink or junction during indexing")
            source = read_bounded(path, profile.max_source_bytes, no_links=True)
            checksum = hashlib.sha256(source).hexdigest()
            if checksum not in records:
                png = raster_png(source, FORMATS[path.suffix.lower()], profile)
                image_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                image: dict[str, object] = {"type": "image_url", "image_url": {"url": image_url}}
                if isinstance(profile, QwenProfile):
                    payload = qwen_messages([image, {"type": "text", "text": ""}])
                else:
                    payload = {"messages": [{"role": "user", "content": [image]}]}
                vector = await embed(client, profile, "image", payload)
                records[checksum] = ImageRecord(checksum, [], vector)
            elif FORMATS[path.suffix.lower()] != FORMATS[Path(records[checksum].paths[0]).suffix.lower()]:
                raise HarnessError("file content does not match its extension")
        except (OSError, HarnessError) as error:
            detail = error.strerror if isinstance(error, OSError) else str(error)
            raise HarnessError(f"cannot index {ascii(relative)} ({detail})") from None
        records[checksum].paths.append(relative)
    return list(records.values())


def save_snapshot(path: Path, profile: Profile, records: list[ImageRecord]) -> None:
    metadata = profile.metadata()
    header = {"version": 1, "profile_fingerprint": fingerprint(metadata), "profile": metadata}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", newline="\n", delete=False,
                                         dir=path.parent, prefix=".image-search-", suffix=".tmp") as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(header, separators=(",", ":"))[:-1] + ',"records":[\n')
            for index, record in enumerate(records):
                if index:
                    stream.write(",\n")
                stream.write(json.dumps(vars(record), separators=(",", ":"), allow_nan=False))
                if stream.tell() + 4 > MAX_SNAPSHOT_BYTES:
                    raise HarnessError(f"snapshot exceeds the {MAX_SNAPSHOT_BYTES}-byte limit")
            stream.write("\n]}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_snapshot(path: Path, profile: Profile) -> list[ImageRecord]:
    snapshot = load_json(path, MAX_SNAPSHOT_BYTES, "snapshot")
    if (
        not isinstance(snapshot, dict) or set(snapshot) != {"version", "profile_fingerprint", "profile", "records"}
        or type(snapshot["version"]) is not int or snapshot["version"] != 1
        or not isinstance(snapshot["profile"], dict)
        or not isinstance(snapshot["records"], list) or not snapshot["records"]
    ):
        raise HarnessError("invalid snapshot schema or version. Rebuild the index.")
    try:
        stored_fingerprint = fingerprint(snapshot["profile"])
    except (ValueError, RecursionError):
        raise HarnessError("invalid snapshot profile metadata. Rebuild the index.") from None
    if snapshot["profile_fingerprint"] != stored_fingerprint:
        raise HarnessError("invalid snapshot profile fingerprint. Rebuild the index.")
    if stored_fingerprint != fingerprint(profile.metadata()):
        raise HarnessError("snapshot profile does not match. Search with its original profile or rebuild.")

    records = []
    checksums: set[str] = set()
    all_paths: set[str] = set()
    for record in snapshot["records"]:
        if not isinstance(record, dict) or set(record) != {"sha256", "paths", "vector"}:
            raise HarnessError("invalid snapshot record. Rebuild the index.")
        checksum, paths, vector = record["sha256"], record["paths"], record["vector"]
        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum) or checksum in checksums:
            raise HarnessError("invalid or duplicate image checksum in snapshot. Rebuild the index.")
        if (
            not isinstance(paths, list) or not paths or not all(valid_relative_path(part) for part in paths)
            or paths != sorted(set(paths)) or not all_paths.isdisjoint(paths)
        ):
            raise HarnessError("invalid or duplicate image path in snapshot. Rebuild the index.")
        try:
            vector = checked_vector(vector, profile.dimensions)
            if not math.isclose(math.hypot(*vector), 1.0, rel_tol=1e-9):
                raise HarnessError("expected a unit-normalized vector")
        except HarnessError as error:
            raise HarnessError(f"invalid snapshot vector ({error}). Rebuild the index.") from None
        checksums.add(checksum)
        all_paths.update(paths)
        records.append(ImageRecord(checksum, paths, vector))
    return records


def rank(records: list[ImageRecord], query: list[float], top_k: int) -> list[dict[str, object]]:
    scored = []
    for record in records:
        score = math.fsum(left * right for left, right in zip(record.vector, query, strict=True))
        scored.append((max(-1.0, min(1.0, score)), record))
    scored.sort(key=lambda hit: (-hit[0], hit[1].paths[0]))
    return [
        {"rank": index, "path": record.paths[0], "score": score,
         "aliases": record.paths[1:]}
        for index, (score, record) in enumerate(scored[:top_k], start=1)
    ]


async def run(args: argparse.Namespace) -> dict[str, object]:
    profile = load_profile(args.profile)
    token = os.environ.get(TOKEN_ENV)
    if token and not re.fullmatch(r"[\x21-\x7e]+", token):
        raise HarnessError(f"{TOKEN_ENV} contains invalid bearer token characters")
    headers = {"Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(base_url=profile.api_base_url + "/", trust_env=False,
                                 follow_redirects=False, headers=headers,
                                 timeout=profile.timeout_seconds) as client:
        if args.command == "index":
            tokenizer = (args.profile.parent / profile.tokenizer_file).resolve() if isinstance(profile, SiglipProfile) else None
            if (
                args.out.suffix.lower() in FORMATS or args.out.resolve() == args.profile.resolve()
                or args.out.resolve() == tokenizer
            ):
                raise HarnessError("choose a snapshot output path separate from the images, profile and tokenizer")
            if not args.out.parent.is_dir() or (args.out.exists() and not args.out.is_file()):
                raise HarnessError("choose a snapshot output file in an existing directory")
            root = args.images.absolute()
            paths, skipped = scan(root)
            records = await build_records(client, profile, root, paths)
            save_snapshot(args.out, profile, records)
            return {"files": len(paths), "vectors": len(records), "skipped_unsupported": skipped}

        if args.top_k < 1:
            raise HarnessError("top-k must be a positive integer")
        records = load_snapshot(args.index, profile)
        if not args.query.strip() or len(args.query) > 4096:
            raise HarnessError("enter a nonblank query of at most 4096 characters")
        payload: dict[str, object]
        if isinstance(profile, SiglipProfile):
            tokens = text_tokens(args.query, profile, args.profile)
            payload = {"input": tokens, "add_special_tokens": False}
        else:
            payload = qwen_messages([{"type": "text", "text": args.query}])
        query = await embed(client, profile, "text", payload)
        return {"results": rank(records, query, args.top_k)}


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, "invalid command arguments. Run the harness with --help for usage.\n")


def main() -> int:
    parser = ArgumentParser(description="Index a local raster folder and search it by text.")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="build or replace a vector snapshot")
    index.add_argument("--images", required=True, type=Path)
    index.add_argument("--profile", required=True, type=Path)
    index.add_argument("--out", required=True, type=Path)
    search = commands.add_parser("search", help="rank images from an existing snapshot")
    search.add_argument("--index", required=True, type=Path)
    search.add_argument("--profile", required=True, type=Path)
    search.add_argument("--query", required=True)
    search.add_argument("--top-k", default=5, type=int)
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except HarnessError as error:
        print(f"image search harness: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"image search harness: file operation failed ({error.strerror})", file=sys.stderr)
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
