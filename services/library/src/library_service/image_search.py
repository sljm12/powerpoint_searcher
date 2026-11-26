"""Durable image intents and authorization over Search-owned retrieval."""
from __future__ import annotations

import asyncio
from typing import Literal, cast

from .images import ImageCandidates, ImageMatch, ImageQuery, ImageResult, ImageStatus, eligible_assets
from .models import ErrorDetail, SearchNotice, SearchPolicy, ServiceError
from .search import SearchClient, SearchError
from .store import Store


class ImageSearch:
    def __init__(self, store: Store, client: SearchClient, poll_interval: float) -> None:
        self.store, self.client, self.poll_interval = store, client, poll_interval

    async def policy(self) -> SearchPolicy:
        try:
            remote = await self.client.image_policy()
            if self.store.current_image_reindex() is not None:
                remote.maintenance = True
            return remote
        except SearchError:
            return SearchPolicy(state="unavailable", location="local", disclosure="Image search is temporarily unavailable. Only selected pixels and query text are sent to the configured local visual model.")

    async def reconcile(self) -> bool:
        await self.reconcile_reindex()
        if not self.store.image_search_enabled:
            return False
        await asyncio.to_thread(self.store.image_backfill)
        deck = await asyncio.to_thread(self.store.image_work)
        if deck is None or deck.image_search is None:
            return False
        previous = deck.image_search
        try:
            if deck.image_payload is not None and deck.image_key:
                payload = dict(deck.image_payload)
                if previous.profile_id is None:
                    policy = await self.client.image_policy()
                    if policy.state != "ready" or not policy.profile_id:
                        raise SearchError("image_unavailable", "Image model is not configured or available.", True)
                    if policy.maintenance and self.store.current_image_reindex() is None:
                        raise SearchError("reindex_required", "Image search requires an administrator profile rebuild.", True)
                    pinned = previous.model_copy(update={"profile_id": policy.profile_id})
                    if not await asyncio.to_thread(self.store.image_update, deck, pinned):
                        return True
                    deck.image_search, previous = pinned, pinned
                payload["profile_id"] = previous.profile_id
                job = await self.client.image_submit(payload, deck.image_key)
                status = previous.model_copy(update={"job_id": job.job_id,
                    "state": "queued" if job.state == "queued" else "processing", "error": None})
                await asyncio.to_thread(self.store.image_update, deck, status, self.poll_interval)
            elif previous.job_id and deck.image_retry_key:
                job = await self.client.image_retry(previous.job_id, deck.image_retry_key)
                if job.job_id != previous.job_id:
                    raise SearchError("invalid_search_response", "Image retry changed job identity.")
                status = previous.model_copy(update={"state": "queued", "error": None})
                await asyncio.to_thread(self.store.image_update, deck, status, self.poll_interval, True)
            elif previous.job_id:
                remote = await self.client.image_job(previous.job_id)
                assert self.store.metadata is not None
                if (remote.library_id != self.store.metadata.library_id or remote.deck_id != deck.deck_id
                    or remote.generation_id != previous.generation_id or remote.source_revision != previous.source_revision
                    or remote.index_revision != previous.index_revision or remote.profile_id != previous.profile_id
                    or remote.job_id != previous.job_id
                    or remote.total_assets != previous.total_assets
                    or remote.completed_assets > remote.total_assets):
                    raise SearchError("invalid_search_response", "Image indexing job identity changed.")
                state = cast(Literal["queued", "processing", "ready", "failed"], remote.state) if remote.state in ("queued", "processing", "ready", "failed") else "failed"
                error = ErrorDetail(code=str(remote.error.get("code", "image_indexing_failed")),
                    message="Image indexing failed. Check the local model and retry.",
                    retryable=bool(remote.error.get("retryable", False))) if remote.error else None
                status = ImageStatus(state=state, index_revision=remote.index_revision, source_revision=remote.source_revision,
                    generation_id=remote.generation_id, profile_id=remote.profile_id, job_id=remote.job_id,
                    completed_assets=remote.completed_assets, total_assets=remote.total_assets, error=error)
                await asyncio.to_thread(self.store.image_update, deck, status, self.poll_interval)
        except SearchError as error:
            status = previous.model_copy(update={"state": "queued" if error.retryable else "failed",
                "error": ErrorDetail(code=error.code, message=error.message, retryable=error.retryable)})
            await asyncio.to_thread(self.store.image_update, deck, status, min(30, 2 ** min(deck.image_attempts + 1, 5)))
        return True

    def validate(self, candidates: ImageCandidates, request: ImageQuery) -> list[ImageMatch]:
        result = []
        with self.store.lock:
            if self.store.current_image_reindex() is not None:
                raise ServiceError(503, "reindex_required", "Image search is paused for maintenance.", True)
            for candidate in candidates.matches:
                if request.deck_id and candidate.deck_id != request.deck_id:
                    continue
                try:
                    deck = self.store._deck(candidate.deck_id)
                except ServiceError as error:
                    if error.status in (404, 410):
                        continue
                    raise
                manifest, status = deck.manifest, deck.image_search
                if (manifest is None or status is None or status.state != "ready"
                    or manifest.generation_id != candidate.generation_id or status.generation_id != candidate.generation_id
                    or status.index_revision != candidate.index_revision or status.profile_id != candidates.profile_id
                    or candidate.scope != request.scope):
                    continue
                eligible = next((asset for asset in eligible_assets(manifest) if
                    (asset.asset_id, asset.sha256, asset.slide_number, asset.occurrence_id, asset.scope, asset.role) ==
                    (candidate.asset_id, candidate.sha256, candidate.slide_number, candidate.occurrence_id, candidate.scope, candidate.role)), None)
                if eligible is None:
                    continue
                url = f"/v1/decks/{deck.deck_id}/generations/{manifest.generation_id}/assets/{eligible.asset_id}"
                warnings = [warning for warning in manifest.warnings if not warning.affected_occurrence_ids
                            or candidate.occurrence_id in warning.affected_occurrence_ids]
                slide = next(slide for slide in manifest.content.slides if slide.source.number == eligible.slide_number)
                if eligible.occurrence_id:
                    occurrence = next(item for item in slide.occurrences if item.source.id == eligible.occurrence_id)
                    warnings += occurrence.rendition.warnings
                result.append(ImageMatch(deck_id=deck.deck_id, generation_id=manifest.generation_id,
                    index_revision=status.index_revision, asset_id=eligible.asset_id, sha256=eligible.sha256,
                    slide_number=eligible.slide_number, occurrence_id=eligible.occurrence_id, scope=eligible.scope,
                    role=eligible.role, distance=candidate.distance, filename=deck.filename or "presentation.pptx",
                    preview_url=url, download_url=url, media_type=eligible.media_type, warnings=[SearchNotice(code=w.code, message=w.message) for w in warnings]))
        return result

    async def query(self, request: ImageQuery) -> ImageResult:
        policy = await self.policy()
        if policy.state != "ready" or not policy.profile_id or policy.maintenance:
            raise ServiceError(503, "image_unavailable", "Image search is unavailable or requires a profile rebuild.", True)
        assert self.store.metadata is not None
        payload: dict[str, object] = {"library_id": str(self.store.metadata.library_id),
            "profile_id": policy.profile_id, "query": request.query, "scope": request.scope,
            "deck_id": str(request.deck_id) if request.deck_id else None, "limit": 100, "candidate_offset": 0}
        matches: list[ImageMatch] = []
        checksums: set[str] = set()
        try:
            async with asyncio.timeout(self.client.timeout):
                while True:
                    page = await self.client.image_query(payload)
                    if (page.profile_id != policy.profile_id or ("query_id" in payload
                            and str(page.query_id) != payload["query_id"])):
                        raise SearchError("image_profile_changed", "Image profile changed during search.", True)
                    for candidate in self.validate(page, request):
                        if candidate.sha256 not in checksums:
                            matches.append(candidate)
                            checksums.add(candidate.sha256)
                            if len(matches) == request.limit:
                                break
                    offset = payload["candidate_offset"]
                    assert isinstance(offset, int)
                    if len(matches) >= request.limit or page.next_offset is None:
                        break
                    if page.next_offset <= offset:
                        raise SearchError("invalid_search_response", "Image continuation did not advance.")
                    payload.update(candidate_offset=page.next_offset, query_id=str(page.query_id))
        except SearchError as error:
            raise ServiceError(error.status, error.code, error.message, error.retryable) from None
        except TimeoutError:
            raise ServiceError(504, "search_timeout", "Image search timed out. Try again.", True) from None
        # Recheck after refill: a deletion or replacement may have occurred between pages.
        final: list[ImageMatch] = []
        with self.store.lock:
            if self.store.current_image_reindex() is not None:
                raise ServiceError(503, "reindex_required", "Image search is paused for maintenance.", True)
            for match in matches:
                try:
                    deck = self.store._deck(match.deck_id)
                    if (deck.manifest and deck.image_search and deck.image_search.state == "ready"
                        and deck.manifest.generation_id == match.generation_id
                        and deck.image_search.index_revision == match.index_revision
                        and deck.image_search.profile_id == policy.profile_id):
                        final.append(match)
                except ServiceError as error:
                    if error.status not in (404, 410):
                        raise
            decks = [deck for deck in self.store.decks() if deck.generation_id is not None
                     and (request.deck_id is None or deck.deck_id == request.deck_id)]
            ready = sum(deck.image_search is not None and deck.image_search.state == "ready"
                        and deck.image_search.generation_id == deck.generation_id
                        and deck.image_search.profile_id == policy.profile_id for deck in decks)
        return ImageResult(profile_id=policy.profile_id, matches=final,
                           coverage={"ready_decks": ready, "total_decks": len(decks)})

    async def reconcile_reindex(self) -> None:
        operation = self.store.current_image_reindex()
        if operation is None:
            return
        assert self.store.metadata is not None
        try:
            if operation.state == "queued":
                status = await self.client.image_reindex("begin", self.store.metadata.library_id,
                                                         operation.operation_id, operation.profile_id)
                self.store.update_image_reindex(operation.operation_id, status.state)
                return
            cohort = self.store.image_reindex_cohort(operation)
            if cohort is None:
                return
            status = await self.client.image_reindex("activate", self.store.metadata.library_id,
                operation.operation_id, operation.profile_id, cohort)
            if status.state == "complete" and self.store.image_reindex_cohort(operation) == cohort:
                self.store.update_image_reindex(operation.operation_id, "complete")
        except SearchError as error:
            self.store.update_image_reindex(operation.operation_id, operation.state,
                ErrorDetail(code=error.code, message=error.message, retryable=error.retryable))
