from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Never

import httpx

from search_service.image_embeddings import (  # re-export the shared profile/encoder contract
    HarnessError as HarnessError, SiglipProfile as SiglipProfile, QwenProfile as QwenProfile,
    Profile as Profile, read_bounded as read_bounded, load_json as load_json,
    load_profile as load_profile, fingerprint as fingerprint, raster_png as raster_png,
    checked_vector as checked_vector, embed as embed, text_tokens as text_tokens,
    qwen_messages as qwen_messages, unique_keys as unique_keys,
)

FORMATS = {".png": "PNG", ".jpeg": "JPEG", ".jpg": "JPEG"}
MAX_SNAPSHOT_BYTES = 256 * 1024**2
TOKEN_ENV = "IMAGE_SEARCH_HARNESS_API_KEY"


@dataclass
class ImageRecord:
    sha256: str
    paths: list[str]
    vector: list[float]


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
