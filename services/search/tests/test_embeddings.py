from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from search_service.embeddings import EmbeddingError, Embeddings
from search_service.settings import Settings


def settings() -> Settings:
    return Settings(
        host="127.0.0.1", port=8002, token="test-secret", database_url="",
        database_connect_timeout=2,
        database_statement_timeout_ms=1000, query_timeout=10,
        embedding_url="http://127.0.0.1:8080/v1", embedding_api_key="",
        embedding_model="model", embedding_expected_model="model", embedding_revision="revision",
        embedding_dimensions=2, embedding_request_dimensions=None,
        query_prefix="", document_prefix="", tokenizer_path=Path("tokenizer.json"),
        max_input_tokens=100, chunk_tokens=10, chunk_overlap=2, batch_size=1,
        max_batch_tokens=10, embedding_timeout=2, max_attempts=1,
        max_response_bytes=1024, embedding_location="local", allow_cloud=False,
    )


def test_reorders_response_by_index_and_normalizes_vectors() -> None:
    async def run() -> list[list[float]]:
        def respond(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/embeddings"
            assert json.loads(request.read()) == {
                "input": ["first", "second"], "model": "model",
                "encoding_format": "float",
            }
            return httpx.Response(200, json={"model": "model", "data": [
                {"index": 1, "embedding": [0, 2]}, {"index": 0, "embedding": [3, 4]},
            ]})

        client = Embeddings(settings(), httpx.MockTransport(respond))
        try:
            return await client.embed(["first", "second"])
        finally:
            await client.close()

    assert asyncio.run(run()) == [[0.6, 0.8], [0.0, 1.0]]


def test_sends_dimensions_only_when_configured() -> None:
    async def run() -> None:
        config = replace(settings(), embedding_request_dimensions=2)

        def respond(request: httpx.Request) -> httpx.Response:
            assert json.loads(request.read()) == {
                "input": ["text"], "model": "model", "dimensions": 2,
                "encoding_format": "float",
            }
            return httpx.Response(200, json={"model": "model", "data": [
                {"index": 0, "embedding": [3, 4]},
            ]})

        client = Embeddings(config, httpx.MockTransport(respond))
        try:
            assert await client.embed(["text"]) == [[0.6, 0.8]]
        finally:
            await client.close()

    asyncio.run(run())


@pytest.mark.parametrize(("response_model", "accepted"), [
    ("qwen/qwen3-embedding-8b", True),
    ("Qwen/Qwen3-Embedding-8B", True),
    ("qwen/qwen3-embedding-4b", False),
])
def test_matches_configured_model_spellings(response_model: str, accepted: bool) -> None:
    async def run() -> None:
        config = replace(settings(), embedding_model="qwen/qwen3-embedding-8b",
                         embedding_expected_model="Qwen/Qwen3-Embedding-8B")
        response = httpx.Response(200, json={"model": response_model, "data": [
            {"index": 0, "embedding": [3, 4]},
        ]})
        client = Embeddings(config, httpx.MockTransport(lambda _: response))
        try:
            if accepted:
                assert await client.embed(["Synthetic text"]) == [[0.6, 0.8]]
            else:
                with pytest.raises(EmbeddingError, match="unexpected_embedding_model"):
                    await client.embed(["Synthetic text"])
        finally:
            await client.close()

    asyncio.run(run())


@pytest.mark.parametrize(("status", "retryable", "requests"), [(429, True, 3), (401, False, 1)])
def test_retries_only_transient_local_indexing_failures(
    status: int, retryable: bool, requests: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    delays = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(status, headers={"Retry-After": "2.5"})

    async def run() -> None:
        client = Embeddings(replace(settings(), max_attempts=3), httpx.MockTransport(respond))
        try:
            with pytest.raises(EmbeddingError) as error:
                await client.embed(["Synthetic text only"], retry_indexing=True)
            assert error.value.retryable is retryable
        finally:
            await client.close()

    monkeypatch.setattr("search_service.embeddings.asyncio.sleep", sleep)
    asyncio.run(run())
    assert len(calls) == requests
    assert all(url.host == "127.0.0.1" for url in calls)
    assert delays == [2.5] * (requests - 1)


@pytest.mark.parametrize("vector", [[0, 0], [float("inf"), 1]])
def test_rejects_invalid_vectors(vector: list[object]) -> None:
    async def run() -> None:
        def respond(_: httpx.Request) -> httpx.Response:
            if vector == [float("inf"), 1]:
                return httpx.Response(200, content=b'{"model":"model","data":[{"index":0,"embedding":[Infinity,1]}]}')
            return httpx.Response(200, json={"model": "model", "data": [
                {"index": 0, "embedding": vector},
            ]})

        client = Embeddings(settings(), httpx.MockTransport(respond))
        try:
            with pytest.raises(EmbeddingError) as error:
                await client.embed(["text"])
            assert error.value.code == "invalid_embedding_vector"
        finally:
            await client.close()

    asyncio.run(run())


def test_rejects_oversized_and_malformed_provider_bodies() -> None:
    async def run() -> None:
        for body in (b"x" * 1025, b'{"model":"model","data":null}'):
            client = Embeddings(settings(), httpx.MockTransport(lambda _: httpx.Response(200, content=body)))
            try:
                with pytest.raises(EmbeddingError, match="invalid_embedding_response"):
                    await client.embed(["Synthetic fixture"])
            finally:
                await client.close()

    asyncio.run(run())
