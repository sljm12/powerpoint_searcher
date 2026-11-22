from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from typing import Any

import pytest
from PIL import Image
from tokenizers import Tokenizer, models, pre_tokenizers, processors

SEARCH = Path(__file__).resolve().parents[1]
MODEL = "google/siglip2-base-patch16-224"
QWEN_MODEL = "Qwen/Qwen3-VL-Embedding-2B"
QUERY = "blue rocket icon"
TOKEN = "fixture-private-token"


@dataclass
class Endpoint:
    url: str = ""
    mode: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Iterator[Endpoint]:
    endpoint = Endpoint()
    monkeypatch.setenv("IMAGE_SEARCH_HARNESS_API_KEY", TOKEN)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path == "/v1/embeddings"
            assert self.headers["Authorization"] == f"Bearer {TOKEN}"
            model = request["model"]
            assert model in (MODEL, QWEN_MODEL) and request["encoding_format"] == "float"
            endpoint.calls.append(request)
            status = 200
            headers = {}
            content = None
            if model == QWEN_MODEL:
                assert "input" not in request
                assert request["continue_final_message"] is True and request["add_special_tokens"] is True
                system, user, assistant = request["messages"]
                assert system == {"role": "system", "content": [
                    {"type": "text", "text": "Represent the user's input."},
                ]}
                assert assistant == {"role": "assistant", "content": [{"type": "text", "text": ""}]}
                assert user["role"] == "user"
                if user["content"][0]["type"] == "image_url":
                    content, empty = user["content"]
                    assert empty == {"type": "text", "text": ""}
                else:
                    assert user["content"] == [{"type": "text", "text": QUERY}]
            elif "messages" in request:
                assert "input" not in request
                [message] = request["messages"]
                [content] = message["content"]
                assert message["role"] == "user" and content["type"] == "image_url"
            else:
                assert request["input"] == [3, 4, 5, 1] + [0] * 60
                assert request["add_special_tokens"] is False

            if content is not None:
                prefix, encoded = content["image_url"]["url"].split(",", 1)
                assert prefix == "data:image/png;base64"
                with Image.open(BytesIO(base64.b64decode(encoded, validate=True))) as image:
                    assert image.format == "PNG" and image.mode == "RGB"
                    assert image.size == (20, 10)
                    assert not image.info
                    pixel = image.getpixel((10, 5))
                    assert isinstance(pixel, tuple)
                    vector = [3, 4] if pixel[0] < 10 else [0, -2]
            else:
                vector = [3, 4]
            if endpoint.mode == "text-only" and content is not None:
                status = 400
            elif endpoint.mode == "wrong-model":
                model = "other-model"
            elif endpoint.mode == "wrong-dimension":
                vector = [3]
            elif endpoint.mode == "nonfinite":
                vector = [float("inf"), 1]
            elif endpoint.mode == "zero":
                vector = [0, 0]
            elif endpoint.mode == "redirect":
                status = 307
                headers["Location"] = "/v1/embeddings"
            elif endpoint.mode == "timeout":
                time.sleep(0.6)

            body = json.dumps({"model": model, "data": [{"index": 0, "embedding": vector}]}).encode()
            if endpoint.mode == "invalid-json":
                body = b"not JSON"
            elif endpoint.mode == "oversized":
                body = b"x" * (1024**2 + 1)
            elif status >= 300:
                body = f"server error echoes {TOKEN} and {QUERY}".encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        endpoint.url = f"http://127.0.0.1:{server.server_port}/v1"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield endpoint
        finally:
            server.shutdown()
            thread.join()


@dataclass
class Harness:
    profile: Path
    images: Path
    snapshot: Path

    def call(self, command: str, *options: str) -> subprocess.CompletedProcess[str]:
        if command == "index":
            args = ["--images", str(self.images), "--out", str(self.snapshot)]
        else:
            args = ["--index", str(self.snapshot), "--query", QUERY]
        return subprocess.run(
            [sys.executable, str(SEARCH / "scripts/image_search_harness.py"), command,
             "--profile", str(self.profile), *args, *options],
            capture_output=True, text=True, timeout=20, check=False,
        )

    def config(self, **updates: object) -> None:
        profile = json.loads(self.profile.read_text(encoding="utf-8"))
        self.profile.write_text(json.dumps(profile | updates), encoding="utf-8")


@pytest.fixture
def harness(tmp_path: Path, endpoint: Endpoint) -> Harness:
    profile = tmp_path / "profile.json"
    shutil.copyfile(SEARCH / "siglip2.local.example.json", profile)
    tokenizer_path = tmp_path / "tokenizer.json"
    tokenizer = Tokenizer(models.WordLevel(
        {"<pad>": 0, "<eos>": 1, "<unk>": 2, "blue": 3, "rocket": 4, "icon": 5}, unk_token="<unk>",
    ))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.post_processor = processors.TemplateProcessing(single="$A <eos>", special_tokens=[("<eos>", 1)])
    tokenizer.save(str(tokenizer_path))
    images = tmp_path / "images"
    images.mkdir()
    harness = Harness(profile, images, tmp_path / "images.vectors.json")
    harness.config(api_base_url=endpoint.url, dimensions=2, tokenizer_file=tokenizer_path.name,
                   tokenizer_sha256=hashlib.sha256(tokenizer_path.read_bytes()).hexdigest(),
                   max_image_side=20, timeout_seconds=3.0)
    return harness


def save_image(path: Path, mode: str = "RGB", color: str = "blue") -> None:
    with Image.new(mode, (60, 30), color) as image:
        image.save(path)


def result(call: subprocess.CompletedProcess[str]) -> Any:
    assert call.returncode == 0, call.stderr
    assert not call.stderr
    return json.loads(call.stdout)


def failure(call: subprocess.CompletedProcess[str], expected: str) -> None:
    assert call.returncode != 0
    assert not call.stdout
    assert expected in call.stderr
    assert TOKEN not in call.stderr and QUERY not in call.stderr


def test_round_trip_and_failed_rebuild(harness: Harness, endpoint: Endpoint) -> None:
    (harness.images / "a").mkdir()
    first = harness.images / "a/first.PNG"
    save_image(first)
    shutil.copyfile(first, harness.images / "z-alias.png")
    save_image(harness.images / "b-tied.jpg", color="#0000cc")
    save_image(harness.images / "c-other.png", "RGBA", "#0000ff00")
    (harness.images / "ignored.txt").touch()
    assert result(harness.call("index")) == {"files": 4, "vectors": 3, "skipped_unsupported": 1}
    assert len(endpoint.calls) == 3
    previous = harness.snapshot.read_bytes()
    snapshot = json.loads(previous)
    assert snapshot["records"][0]["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()
    assert snapshot["records"][0]["vector"] == [0.6, 0.8]
    assert TOKEN.encode() not in previous and str(harness.images).encode() not in previous
    endpoint.mode = "text-only"
    assert result(harness.call("search", "--top-k", "2")) == {"results": [
        {"rank": 1, "path": "a/first.PNG", "score": 1.0, "aliases": ["z-alias.png"]},
        {"rank": 2, "path": "b-tied.jpg", "score": 1.0, "aliases": []},
    ]}
    assert len(endpoint.calls) == 4 and "input" in endpoint.calls[-1]
    assert result(harness.call("search", "--top-k", "9"))["results"][2]["score"] == -0.8
    failure(harness.call("index"), "rejected image embeddings (HTTP 400)")
    assert harness.snapshot.read_bytes() == previous

    endpoint.mode = ""
    (harness.images / "z-broken.png").write_bytes(b"broken raster")
    failure(harness.call("index"), "cannot decode")
    assert harness.snapshot.read_bytes() == previous
    assert not list(harness.snapshot.parent.glob(".image-search-*.tmp"))


@pytest.mark.parametrize(("mode", "error"), [
    ("text-only", "rejected image embeddings (HTTP 400)"),
    ("wrong-model", "unexpected response model"),
    ("wrong-dimension", "vector of 2 numbers"),
    ("nonfinite", "finite, nonzero"),
    ("zero", "finite, nonzero"),
    ("redirect", "returned a redirect"),
    ("invalid-json", "invalid embedding JSON"),
    ("oversized", "exceeds the size limit"),
    ("timeout", "timed out"),
])
def test_inference_failures(harness: Harness, endpoint: Endpoint, mode: str, error: str) -> None:
    save_image(harness.images / "match.png")
    endpoint.mode = mode
    if mode == "timeout":
        harness.config(timeout_seconds=0.2)
    failure(harness.call("index"), error)
    assert len(endpoint.calls) == 1
    assert not harness.snapshot.exists()


def test_rejects_incompatible_or_corrupt_snapshot_before_inference(
    harness: Harness, endpoint: Endpoint,
) -> None:
    save_image(harness.images / "a.png")
    result(harness.call("index"))
    original = harness.snapshot.read_bytes()
    tokenizer = harness.profile.parent / "tokenizer.json"
    tokenizer_bytes = tokenizer.read_bytes()
    tokenizer.write_bytes(tokenizer_bytes + b"\n")
    failure(harness.call("search"), "tokenizer SHA-256 mismatch")
    tokenizer.write_bytes(tokenizer_bytes)
    harness.config(model_revision="2" * 40)
    failure(harness.call("search"), "snapshot profile does not match")
    harness.config(model_revision=json.loads(original)["profile"]["model_revision"])

    for corrupt, error in [
        (lambda data: data.update(version=True), "schema or version"),
        (lambda data: data["profile"].update(background="#123456"), "profile fingerprint"),
        (lambda data: data["records"].append(data["records"][0]), "duplicate image checksum"),
        (lambda data: data["records"][0]["paths"].extend(["../escape.png"]), "invalid or duplicate image path"),
        (lambda data: data["records"][0].update(paths=["a.png", "a.png"]), "invalid or duplicate image path"),
        (lambda data: data["records"][0].update(vector=[1, 1]), "unit-normalized"),
    ]:
        snapshot = json.loads(original)
        corrupt(snapshot)
        harness.snapshot.write_text(json.dumps(snapshot), encoding="utf-8")
        failure(harness.call("search"), error)
    assert len(endpoint.calls) == 1


def test_qwen_profile_indexes_and_searches_without_client_tokenizer(
    harness: Harness, endpoint: Endpoint,
) -> None:
    (harness.profile.parent / "tokenizer.json").unlink()
    shutil.copyfile(SEARCH / "qwen3-vl-embedding-2b.local.example.json", harness.profile)
    harness.config(api_base_url=endpoint.url, dimensions=2, max_image_side=20, timeout_seconds=3.0)
    save_image(harness.images / "rocket.png")
    save_image(harness.images / "airplane.jpg", color="red")
    assert result(harness.call("index"))["vectors"] == 2
    assert result(harness.call("search"))["results"][0]["path"] == "rocket.png"
    assert [request["model"] for request in endpoint.calls] == [QWEN_MODEL] * 3

    harness.config(server_max_model_len=4096)
    failure(harness.call("search"), "snapshot profile does not match")
    assert len(endpoint.calls) == 3


def test_invalid_inputs_do_not_reach_endpoint(harness: Harness, endpoint: Endpoint) -> None:
    failure(harness.call("index"), "no eligible")
    image = harness.images / "match.png"
    save_image(image)
    harness.config(max_source_pixels=100)
    failure(harness.call("index"), "100-pixel limit")
    harness.config(max_source_bytes=20)
    failure(harness.call("index"), "20-byte limit")
    harness.config(api_base_url="http://example.com:8765/v1")
    failure(harness.call("index"), "literal loopback")
    assert endpoint.calls == []


def test_scan_skips_file_and_directory_symlinks(harness: Harness, endpoint: Endpoint) -> None:
    outside = harness.images.parent / "outside"
    outside.mkdir()
    save_image(outside / "outside.png")
    try:
        (harness.images / "linked.png").symlink_to(outside / "outside.png")
        (harness.images / "linked-folder").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this host does not allow symlink creation")
    save_image(harness.images / "real.png")
    assert result(harness.call("index")) == {"files": 1, "vectors": 1, "skipped_unsupported": 0}
    assert len(endpoint.calls) == 1
