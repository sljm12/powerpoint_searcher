from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from search_service.image_models import ImageIndexRequest, ImageQuery
from search_service.image_store import ImageStore
from search_service.images import Images
from search_service.models import IndexRequest, ReindexActivation, ReindexRequest
from search_service.settings import Settings
from search_service.store import SearchError, SearchStore
from test_reindex import ScopedConnection


@pytest.fixture
def image_store() -> Iterator[ImageStore]:
    dsn = os.getenv("SEARCH_REINDEX_VALIDATION_DSN") or os.getenv("SEARCH_DATABASE_URL")
    if not dsn:
        pytest.skip("Set SEARCH_REINDEX_VALIDATION_DSN for rollback-only PostgreSQL image checks")
    settings = replace(Settings.from_environment(), embedding_dimensions=3)
    base = SearchStore(settings)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5, row_factory=dict_row) as connection:
        with connection.transaction(force_rollback=True):
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            schema = f"search_verify_{uuid4().hex}"
            connection.execute(f"CREATE SCHEMA {schema}")
            scoped = ScopedConnection(connection, schema)
            base.db = scoped  # type: ignore[assignment]
            base.migrate()
            store = ImageStore(base)
            store.register("image-old", {"model": "synthetic-old", "dimensions": 2}, 2)
            store.register("image-new", {"model": "synthetic-new", "dimensions": 3}, 3)
            yield store
            base.db = None


def request(**updates: Any) -> ImageIndexRequest:
    return ImageIndexRequest.model_validate({"library_id": str(uuid4()), "deck_id": str(uuid4()),
        "generation_id": str(uuid4()), "source_revision": 1, "index_revision": 1,
        "profile_id": "image-old", "assets": [], **updates})


def asset(checksum: str = "a" * 64, **updates: Any) -> dict[str, Any]:
    return {"asset_id": str(uuid4()), "sha256": checksum, "byte_length": 100, "media_type": "image/png",
            "role": "slide_preview", "slide_number": 1, "occurrence_id": None, "scope": "slide_images", **updates}


def assert_error(status: int, code: str, function: Any, *args: Any) -> None:
    with pytest.raises(SearchError) as caught:
        function(*args)
    assert (caught.value.status, caught.value.code) == (status, code)


def test_empty_images_publish_and_do_not_advance_text_revision(image_store: ImageStore) -> None:
    initial = request(index_revision=7)
    result = image_store.submit("initial", initial)
    claimed = image_store.claim(initial.profile_id)
    assert claimed and image_store.publish(claimed, initial)
    assert image_store.status(result["job_id"])["completed_assets"] == 0
    base = image_store.store
    base.register_profile("text", {"dimensions": 3})
    text = IndexRequest(library_id=initial.library_id, deck_id=initial.deck_id, generation_id=initial.generation_id,
                        source_revision=1, index_revision=1, profile_id="text", slides=[{"slide_number": 1}])
    base.submit("text", text, text.model_dump(mode="json"))
    job = base.claim()
    assert job and base.publish(job, 0)
    assert image_store.status(result["job_id"])["state"] == "ready"
    next_image = initial.model_copy(update={"index_revision": 8})
    image_store.submit("new-image", next_image)
    assert base.status(job["id"]).state == "ready"
    base.delete(initial.library_id, initial.deck_id)
    assert_error(410, "deck_deleted", image_store.submit, "late", next_image)
    unknown = uuid4()
    base.delete(initial.library_id, unknown)
    assert_error(410, "deck_deleted", image_store.submit, "unknown-fenced",
                 request(library_id=initial.library_id, deck_id=unknown))


def test_replay_retry_restart_dimensions_and_fenced_publication(image_store: ImageStore) -> None:
    first = request(assets=[asset(), asset(slide_number=2)])
    accepted = image_store.submit("index-key", first)
    assert image_store.submit("index-key", first) == accepted
    assert_error(409, "idempotency_conflict", image_store.submit, "index-key", first.model_copy(update={"source_revision": 2}))
    assert_error(409, "revision_conflict", image_store.submit, "other-key", first.model_copy(update={"source_revision": 2}))
    job = image_store.claim(first.profile_id)
    assert job
    with pytest.raises(psycopg.Error):
        image_store.save_vector(job, "a" * 64, [1, 0, 0])
    assert image_store.save_vector(job, "a" * 64, [1, 0])
    assert len(image_store.existing(job["id"])) == 1
    image_store.register("image-old", {"model": "synthetic-old", "dimensions": 2}, 2)
    resumed = image_store.claim(first.profile_id)
    assert resumed and image_store.existing(resumed["id"]) == {"a" * 64}
    image_store.fail(job["id"], "image_asset_unavailable", True)
    retried = image_store.retry(job["id"], "retry-key")
    assert retried["job_id"] == job["id"]
    assert image_store.retry(job["id"], "retry-key")["state"] == "queued"
    active = image_store.claim(first.profile_id)
    assert active and image_store.publish(active, first)
    query = ImageQuery(library_id=first.library_id, profile_id=first.profile_id, query="sample", scope="slide_images")
    hits = image_store.search(query, [1, 0], time.monotonic() + 5)
    assert [hit["slide_number"] for hit in hits] == [1, 2]
    newer = first.model_copy(update={"index_revision": 2, "generation_id": uuid4()})
    image_store.submit("replacement", newer)
    assert image_store.existing(job["id"]) == set()
    assert not image_store.publish(active, first)
    replacement = image_store.claim(first.profile_id)
    assert replacement
    image_store.store.delete(first.library_id, first.deck_id)
    assert not image_store.save_vector(replacement, "a" * 64, [1, 0])
    assert not image_store.publish(replacement, newer)
    assert_error(410, "deck_deleted", image_store.retry, replacement["id"], "late-retry")


def test_image_profile_activation_and_old_profile_cannot_query(image_store: ImageStore) -> None:
    initial = request(assets=[asset()])
    image_store.submit("old", initial)
    job = image_store.claim("image-old")
    assert job and image_store.save_vector(job, "a" * 64, [1, 0]) and image_store.publish(job, initial)
    rebuild = ReindexRequest(library_id=initial.library_id, operation_id=uuid4(), profile_id="image-new")
    assert image_store.reindex(rebuild)["state"] == "building"
    assert image_store.state()["maintenance"]
    new = initial.model_copy(update={"index_revision": 2, "profile_id": "image-new"})
    image_store.submit("new", new)
    active = image_store.claim("image-new")
    assert active and image_store.save_vector(active, "a" * 64, [1, 0, 0]) and image_store.publish(active, new)
    excluded = uuid4()
    activation = ReindexActivation(**rebuild.model_dump(), ready={initial.deck_id: 2}, excluded={excluded: 1})
    assert image_store.reindex(rebuild, activation)["state"] == "complete"
    assert image_store.reindex(rebuild)["state"] == "complete"
    assert_error(409, "stale_revision", image_store.submit, "excluded-late", request(library_id=initial.library_id, deck_id=excluded, profile_id="image-new"))
    query = ImageQuery(library_id=initial.library_id, profile_id="image-old", query="sample", scope="slide_images")
    assert_error(503, "image_reindex_required", image_store.search, query, [1, 0], time.monotonic() + 5)
    assert len(image_store.search(query.model_copy(update={"profile_id": "image-new"}), [1, 0, 0], time.monotonic() + 5)) == 1


def test_asset_associations_reject_duplicates_and_scope_errors() -> None:
    item = asset()
    with pytest.raises(ValueError):
        request(assets=[item, item])
    with pytest.raises(ValueError):
        request(assets=[asset(scope="graphics")])
    with pytest.raises(ValueError):
        request(assets=[asset(sha256="wrong")])


def test_local_query_deadline_cache_and_failed_inference(tmp_path: Path) -> None:
    # Qwen avoids a client tokenizer in this protocol test; vectors and response identity are real boundary validation.
    config = json.loads((Path(__file__).parents[1] / "qwen3-vl-embedding-2b.local.example.json").read_text())
    config["dimensions"] = 2
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(config))
    settings = replace(Settings.from_environment(), image_profile=str(profile_path), image_library_url="http://127.0.0.1:8510",
                       image_library_token="read-only", query_timeout=1)
    calls = []
    mode = ["valid"]

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if mode[0] == "slow":
            await asyncio.sleep(0.1)
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"model": config["response_model"] if mode[0] == "valid" else "wrong",
                                       "data": [{"index": 0, "embedding": [1, 0]}]}).encode()))

    async def run() -> None:
        service = Images(settings, SearchStore(settings), httpx.MockTransport(respond))
        class Store:
            def state(self, *_: object) -> dict[str, object]:
                return {"maintenance": False, "active_profile": service.profile_id}
            def search(self, *_: object) -> list[dict[str, object]]:
                return [{"distance": 0.0}, {"distance": 0.5}]
        service.store = Store()  # type: ignore[assignment]
        query = ImageQuery(library_id=uuid4(), profile_id=service.profile_id, query="a diagram", scope="graphics", limit=1)
        try:
            first = await service.query(query)
            assert len(calls) == 1 and first["next_offset"] == 1
            await service.query(query.model_copy(update={"query_id": first["query_id"], "candidate_offset": 1}))
            assert len(calls) == 1
            with pytest.raises(SearchError) as error:
                await service.query(query.model_copy(update={"query_id": first["query_id"], "query": "changed"}))
            assert error.value.code == "query_expired"
            mode[0] = "wrong"
            with pytest.raises(SearchError) as error:
                await service.query(query)
            assert error.value.status == 503
            service.settings = replace(settings, query_timeout=0.01)
            mode[0] = "slow"
            with pytest.raises(SearchError) as error:
                await service.query(query)
            assert error.value.status == 504
        finally:
            await service.close()
    asyncio.run(run())


def test_worker_pulls_verified_bytes_once_and_never_publishes_corrupt_build(
    image_store: ImageStore, tmp_path: Path,
) -> None:
    config = json.loads((Path(__file__).parents[1] / "qwen3-vl-embedding-2b.local.example.json").read_text())
    config["dimensions"] = 2
    profile_path = tmp_path / "worker-profile.json"
    profile_path.write_text(json.dumps(config))
    settings = replace(Settings.from_environment(), image_profile=str(profile_path),
                       image_library_url="http://127.0.0.1:8510", image_library_token="private-read")
    pixels = (Path(__file__).parent / "fixtures/image-search-probe/blue-rocket.png").read_bytes()
    import hashlib
    checksum = hashlib.sha256(pixels).hexdigest()
    pulls, inferences = [], []

    def respond(outbound: httpx.Request) -> httpx.Response:
        if outbound.method == "GET":
            assert outbound.url.path.startswith("/internal/v1/image-index/decks/")
            assert outbound.headers["authorization"] == "Bearer private-read"
            pulls.append(outbound)
            return httpx.Response(200, headers={"content-type": "image/png", "content-length": str(len(pixels))},
                                  stream=httpx.ByteStream(pixels))
        inferences.append(json.loads(outbound.read()))
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"model": config["response_model"],
                                       "data": [{"index": 0, "embedding": [1, 0]}]}).encode()))

    async def run() -> None:
        service = Images(settings, image_store.store, httpx.MockTransport(respond))
        try:
            await service.start()
            raster = asset(checksum, byte_length=len(pixels), role="original_picture", scope="graphics", occurrence_id="one")
            duplicate = {**raster, "occurrence_id": "two"}
            initial = request(profile_id=service.profile_id, assets=[raster, duplicate])
            accepted = await service.submit("worker-first", initial)
            assert await service.process_one()
            status = image_store.status(accepted["job_id"])
            assert status["state"] == "ready" and status["completed_assets"] == status["total_assets"] == 1
            assert len(pulls) == len(inferences) == 1
            first_image = inferences[0]["messages"][1]["content"][0]
            assert first_image["image_url"]["url"].startswith("data:image/png;base64,")
            broken = request(library_id=initial.library_id, deck_id=initial.deck_id, index_revision=2,
                             profile_id=service.profile_id, assets=[{**raster, "sha256": "f" * 64}])
            accepted = await service.submit("worker-corrupt", broken)
            assert await service.process_one()
            failed = image_store.status(accepted["job_id"])
            assert failed["state"] == "failed" and failed["error"]["code"] == "image_asset_corrupt"
            assert not failed["error"]["retryable"]
            assert len(inferences) == 1
            query = ImageQuery(library_id=initial.library_id, profile_id=service.profile_id, query="rocket", scope="graphics")
            assert image_store.search(query, [1, 0], time.monotonic() + 5) == []
        finally:
            await service.close()
    asyncio.run(run())
