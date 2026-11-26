from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from library_service.api import Settings, create_app
from library_service.image_search import ImageSearch
from library_service.images import ImageCandidates, ImageQuery, eligible_assets
from library_service.models import Manifest, ServiceError
from library_service.search import SearchClient
from library_service.store import Store
from test_library import CROP, EXTRACTION_TOKEN, HEADERS, TOKEN, Remote, manifest

READ_TOKEN = "image-read-token-distinct-and-32-bytes"
SEARCH_TOKEN = "search-service-token-distinct-32-bytes"


def published(store: Store, hidden: bool = False) -> Manifest:
    source = store.root / "incoming" / "fixture.pptx"
    source.write_bytes(b"deck")
    accepted = store.upload(source, "team.pptx", "image-upload")
    work = store.due()
    assert work is not None
    value = Manifest.model_validate(manifest(accepted.deck_id, uuid4(), 1,
        hashlib.sha256(b"deck").hexdigest(), "team.pptx"))
    value.content.slides[0].source.hidden = hidden
    store.publish(work, value)
    return value


def test_intent_restart_revision_and_disabled_deletion_on_each_backend(
    tmp_path: Path, database_backend: tuple[str, str | None],
) -> None:
    backend, dsn = database_backend
    kind: Literal["sqlite", "postgresql"] = "postgresql" if backend == "postgresql" else "sqlite"
    root = tmp_path / "data"
    store = Store(root, kind, dsn, search_configured=True, image_search_enabled=True)
    try:
        value = published(store)
        intent = store.image_work()
        assert intent and intent.image_payload and len(intent.image_payload["assets"]) == 3
        first_revision = intent.image_revision
    finally:
        store.close()
    store = Store(root, kind, dsn, search_configured=True, image_search_enabled=False)
    try:
        intent = store.image_work()
        assert intent and intent.image_revision == first_revision and intent.image_payload
        assert not store.image_backfill()
        store.delete(value.deck_id)
        fenced = store._deck(value.deck_id, allow_deleted=True)
        assert fenced.search_delete_pending and fenced.image_payload is None
        assert fenced.image_search and fenced.image_search.state == "deleting"
        assert store.image_work() is None
        with pytest.raises(ServiceError):
            store.manifest(value.deck_id)
    finally:
        store.close()


def test_eligibility_excludes_hidden_inherited_and_not_visible(tmp_path: Path) -> None:
    store = Store(tmp_path / "data", image_search_enabled=True)
    try:
        value = published(store)
        assert len(eligible_assets(value)) == 3
        occurrence = value.content.slides[0].occurrences[0]
        occurrence.source.inherited = True
        assert len(eligible_assets(value)) == 1
        occurrence.source.inherited = False
        occurrence.rendition.status = "not_visible"
        assert len(eligible_assets(value)) == 1
        value.content.slides[0].source.hidden = True
        assert eligible_assets(value) == []
    finally:
        store.close()


def test_worker_replays_lost_submission_and_zero_asset_ready(tmp_path: Path) -> None:
    async def run() -> None:
        store = Store(tmp_path / "data", image_search_enabled=True)
        value = published(store, hidden=True)
        job_id = uuid4()
        keys: list[str] = []
        requests: list[dict[str, object]] = []
        first = True
        async def respond(request: httpx.Request) -> httpx.Response:
            nonlocal first
            if request.url.path == "/v1/image-policy":
                return httpx.Response(200, json={"state": "ready", "profile_id": "visual", "model": "local",
                    "maintenance": False, "location": "local", "disclosure": "Pixels sent locally"})
            if request.method == "POST":
                keys.append(request.headers["idempotency-key"])
                requests.append(json.loads(request.content))
                if first:
                    first = False
                    raise httpx.ConnectError("lost response")
                return httpx.Response(202, json={"job_id": str(job_id), "state": "queued", "status_url": "/v1/image-index-jobs/test"})
            assert store.metadata
            return httpx.Response(200, json={"job_id": str(job_id), "library_id": str(store.metadata.library_id),
                "deck_id": str(value.deck_id), "generation_id": str(value.generation_id), "source_revision": 1,
                "index_revision": 1, "profile_id": "visual", "state": "ready", "completed_assets": 0,
                "total_assets": 0, "error": None})
        client = SearchClient("http://127.0.0.1:8002", SEARCH_TOKEN, transport=httpx.MockTransport(respond))
        images = ImageSearch(store, client, 0.01)
        try:
            clock = [1.0]
            with patch("library_service.store.time.time", side_effect=lambda: clock[0]):
                # Intent was created before the fake clock was installed.
                clock[0] = 10_000_000_000.0
                assert await images.reconcile()
                clock[0] += 100
                assert await images.reconcile()
                clock[0] += 100
                assert await images.reconcile()
            status = store.deck(value.deck_id).image_search
            assert status and status.state == "ready" and status.total_assets == 0
            assert keys[0] == keys[1] and requests[0] == requests[1]
        finally:
            await client.close()
            store.close()
    asyncio.run(run())


def test_candidate_validation_refill_and_timeout(tmp_path: Path) -> None:
    async def run() -> None:
        store = Store(tmp_path / "data", image_search_enabled=True)
        value = published(store)
        selected = eligible_assets(value)[1]
        record = store.image_work()
        assert record and record.image_search
        ready = record.image_search.model_copy(update={"state": "ready", "profile_id": "visual"})
        store.image_update(record, ready)
        pages = []
        timeout = False
        query_id = uuid4()
        async def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/image-policy":
                return httpx.Response(200, json={"state": "ready", "profile_id": "visual", "model": "local",
                    "location": "local", "disclosure": "Pixels local", "maintenance": False})
            if timeout:
                return httpx.Response(504)
            payload = json.loads(request.content)
            pages.append(payload)
            candidate = selected.model_dump(mode="json", exclude={"byte_length", "media_type"})
            candidate.update(deck_id=str(value.deck_id), generation_id=str(value.generation_id), index_revision=1, distance=0.2)
            if payload["candidate_offset"] == 0:
                candidate["sha256"] = "f" * 64
            return httpx.Response(200, json={"profile_id": "visual", "query_id": str(query_id),
                "matches": [candidate], "next_offset": 1 if payload["candidate_offset"] == 0 else None})
        client = SearchClient("http://127.0.0.1:8002", SEARCH_TOKEN, transport=httpx.MockTransport(respond))
        images = ImageSearch(store, client, 0.01)
        try:
            result = await images.query(ImageQuery(query="diagram", scope="graphics"))
            assert len(result.matches) == 1 and result.matches[0].asset_id == selected.asset_id
            assert result.matches[0].warnings and result.matches[0].preview_url.startswith("/v1/decks/")
            assert result.coverage == {"ready_decks": 1, "total_decks": 1}
            assert len(pages) == 2 and pages[1]["query_id"] == str(query_id)
            timeout = True
            with pytest.raises(ServiceError) as error:
                await images.query(ImageQuery(query="diagram", scope="graphics"))
            assert error.value.status == 504
            store.delete(value.deck_id)
            raw = selected.model_dump(mode="json", exclude={"byte_length", "media_type"})
            raw.update(deck_id=str(value.deck_id), generation_id=str(value.generation_id), index_revision=1, distance=0.2)
            assert images.validate(ImageCandidates(profile_id="visual", query_id=query_id, matches=[raw]),
                                   ImageQuery(query="diagram", scope="graphics")) == []
        finally:
            await client.close()
            store.close()
    asyncio.run(run())


def test_internal_credential_is_read_only_and_generation_scoped(tmp_path: Path) -> None:
    remote = Remote()
    settings = Settings(data_dir=tmp_path / "data", token=TOKEN, extraction_url="http://extraction.test",
        extraction_token=EXTRACTION_TOKEN, search_url="http://127.0.0.1:8002", search_token=SEARCH_TOKEN,
        image_search_enabled=True, image_read_token=READ_TOKEN)
    app = create_app(settings, httpx.MockTransport(remote), start_worker=False, secure_storage=False)
    with TestClient(app) as client:
        service = app.state.library
        value = published(service.store)
        remote.manifests[value.generation_id] = value.model_dump(mode="json")
        asset = next(a for a in value.assets if a.role == "contextual_crop")
        path = f"/internal/v1/image-index/decks/{value.deck_id}/generations/{value.generation_id}/assets/{asset.asset_id}"
        read = {"Authorization": "Bearer " + READ_TOKEN}
        assert client.get(path, headers=HEADERS).status_code == 401
        assert client.get("/v1/decks", headers=read).status_code == 401
        response = client.get(path, headers=read)
        assert response.status_code == 200 and response.content == CROP
        service.store.delete(value.deck_id)
        assert client.get(path, headers=read).status_code == 410


def test_image_rebuild_is_keyed_durable_and_tracks_replacements(tmp_path: Path) -> None:
    root = tmp_path / "data"
    store = Store(root, image_search_enabled=True)
    value = published(store)
    operation = store.start_image_reindex("rebuild-key", "target")
    assert store.start_image_reindex("rebuild-key", "target") == operation
    with pytest.raises(ServiceError):
        store.start_image_reindex("rebuild-key", "other")
    store.update_image_reindex(operation.operation_id, "building")
    assert store.image_reindex_cohort(store.image_reindex(operation.operation_id)) is None
    work = store.image_work()
    assert work and work.image_search and work.image_search.profile_id == "target"
    revision = work.image_revision
    store.image_update(work, work.image_search.model_copy(update={"state": "ready"}))
    cohort = store.image_reindex_cohort(store.image_reindex(operation.operation_id))
    assert cohort == ({value.deck_id: revision}, {})
    store.close()
    store = Store(root, image_search_enabled=True)
    try:
        running = store.current_image_reindex()
        assert running and running.operation_id == operation.operation_id
        assert store.image_reindex_cohort(running) == cohort
        # A new published generation requires its own higher image revision before activation.
        with store.transaction():
            deck = store._deck(value.deck_id)
            assert deck.manifest
            deck.manifest.generation_id = uuid4()
            store._save_deck(deck)
        assert store.image_reindex_cohort(running) is None
        updated = store.image_work()
        assert updated and updated.image_revision > revision and updated.image_search
        store.image_update(updated, updated.image_search.model_copy(update={"state": "failed"}))
        operation = store.exclude_image_reindex_deck(operation.operation_id, value.deck_id)
        assert store.image_reindex_cohort(operation) == ({}, {value.deck_id: updated.image_revision})
        store.update_image_reindex(operation.operation_id, "complete")
        assert store.current_image_reindex() is None
        assert store.start_image_reindex("rebuild-key", "target").state == "complete"
    finally:
        store.close()
