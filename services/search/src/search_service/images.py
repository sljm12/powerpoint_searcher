from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import psycopg

from .image_embeddings import (HarnessError, QwenProfile, SiglipProfile, embed, fingerprint,
                               load_profile, qwen_messages, raster_png, text_tokens)
from .image_models import ImageAsset, ImageIndexRequest, ImageQuery
from .image_store import ImageStore
from .models import ReindexActivation, ReindexRequest
from .settings import Settings
from .store import SearchError, SearchStore


class Images:
    def __init__(self, settings: Settings, store: SearchStore,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.profile_path = Path(settings.image_profile)
        self.profile = load_profile(self.profile_path)
        self.profile_id = fingerprint(self.profile.metadata())
        self.store = ImageStore(store)
        origin = urlsplit(settings.image_library_url)
        if (origin.scheme != "http" or origin.hostname not in ("127.0.0.1", "localhost", "::1")
                or origin.username or origin.password or origin.query or origin.fragment
                or origin.path not in ("", "/") or not origin.port or not settings.image_library_token):
            raise ValueError("Image asset pull requires a configured local Library origin and read-only credential")
        if settings.image_library_token == settings.token:
            raise ValueError("Image read credential must differ from the Search service credential")
        self.library = httpx.AsyncClient(base_url=settings.image_library_url.rstrip("/"),
            headers={"Authorization": "Bearer " + settings.image_library_token, "Accept-Encoding": "identity"},
            timeout=self.profile.timeout_seconds, follow_redirects=False, trust_env=False, transport=transport)
        key = os.environ.get("SEARCH_IMAGE_API_KEY", "")
        if any(ord(char) < 33 or ord(char) > 126 for char in key):
            raise ValueError("Invalid image endpoint credential")
        headers = {"Accept-Encoding": "identity"}
        if key:
            headers["Authorization"] = "Bearer " + key
        self.model = httpx.AsyncClient(base_url=self.profile.api_base_url + "/", headers=headers,
            timeout=self.profile.timeout_seconds, follow_redirects=False, trust_env=False, transport=transport)
        self.wake = asyncio.Event()
        self.cache: OrderedDict[UUID, tuple[float, dict[str, Any], list[float]]] = OrderedDict()

    async def start(self) -> None:
        await asyncio.to_thread(self.store.register, self.profile_id, self.profile.metadata(), self.profile.dimensions)
        if isinstance(self.profile, SiglipProfile):
            # Validate and pin the local tokenizer before accepting work.
            await asyncio.to_thread(text_tokens, "image profile validation", self.profile, self.profile_path)

    async def close(self) -> None:
        await self.model.aclose()
        await self.library.aclose()
        self.cache.clear()

    async def policy(self) -> dict[str, Any]:
        state = await asyncio.to_thread(self.store.state)
        return {"state": "ready", "profile_id": self.profile_id, "model": self.profile.model,
                "maintenance": state["maintenance"] or state["active_profile"] not in (None, self.profile_id),
                "location": "local", "disclosure": "Selected slide and graphic pixels and image-search query text are sent only to the configured local image embedding model."}

    def check_profile(self, profile_id: str) -> None:
        if profile_id != self.profile_id:
            raise SearchError(409, "profile_conflict", "Image request does not match the configured profile.")

    async def submit(self, key: str, request: ImageIndexRequest) -> dict[str, Any]:
        self.check_profile(request.profile_id)
        result = await asyncio.to_thread(self.store.submit, key, request)
        self.wake.set()
        return result

    async def raster(self, request: ImageIndexRequest, asset: ImageAsset) -> bytes:
        path = (f"/internal/v1/image-index/decks/{request.deck_id}/generations/{request.generation_id}"
                f"/assets/{asset.asset_id}")
        if asset.byte_length > self.profile.max_source_bytes:
            raise SearchError(413, "image_too_large", "Image exceeds the profile byte bound.")
        try:
            async with asyncio.timeout(self.profile.timeout_seconds), self.library.stream("GET", path) as response:
                if not response.is_success:
                    retry = response.status_code >= 500 or response.status_code == 429
                    raise SearchError(503 if retry else 409, "image_asset_unavailable", "Current image bytes are unavailable.", retry)
                if response.headers.get("content-type", "").split(";", 1)[0] != asset.media_type:
                    raise SearchError(409, "image_asset_corrupt", "Asset media type differs from its manifest.")
                length = response.headers.get("content-length")
                if length is not None and (not length.isdigit() or int(length) != asset.byte_length):
                    raise SearchError(409, "image_asset_corrupt", "Asset length differs from its manifest.")
                data = bytearray()
                async for chunk in response.aiter_raw(64 * 1024):
                    if len(data) + len(chunk) > asset.byte_length:
                        raise SearchError(409, "image_asset_corrupt", "Asset exceeded its manifest byte bound.")
                    data.extend(chunk)
            if len(data) != asset.byte_length or hashlib.sha256(data).hexdigest() != asset.sha256:
                raise SearchError(409, "image_asset_corrupt", "Asset checksum differs from its manifest.")
            return await asyncio.to_thread(raster_png, bytes(data), "PNG" if asset.media_type == "image/png" else "JPEG", self.profile)
        except (httpx.HTTPError, TimeoutError):
            raise SearchError(503, "image_asset_unavailable", "Library image fetch failed or timed out.", True) from None
        except (HarnessError, ValueError, OSError):
            raise SearchError(409, "image_decode_failed", "Image could not be safely decoded.") from None

    async def process_one(self) -> bool:
        job = await asyncio.to_thread(self.store.claim, self.profile_id)
        if job is None:
            return False
        try:
            request = ImageIndexRequest.model_validate(job["payload"])
            self.check_profile(request.profile_id)
            completed = await asyncio.to_thread(self.store.existing, job["id"])
            for asset in request.assets:
                if asset.sha256 in completed:
                    continue
                png = await self.raster(request, asset)
                content: dict[str, object] = {"type": "image_url", "image_url": {
                    "url": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}}
                payload: dict[str, object] = qwen_messages([content, {"type": "text", "text": ""}]) if isinstance(self.profile, QwenProfile) else {
                    "messages": [{"role": "user", "content": [content]}]}
                vector = await embed(self.model, self.profile, "image", payload)
                if not await asyncio.to_thread(self.store.save_vector, job, asset.sha256, vector):
                    return True
                completed.add(asset.sha256)
                await asyncio.sleep(0)
            await asyncio.to_thread(self.store.publish, job, request)
        except SearchError as error:
            await asyncio.to_thread(self.store.fail, job["id"], error.code, error.retryable)
        except HarnessError:
            await asyncio.to_thread(self.store.fail, job["id"], "image_inference_failed", True)
        except Exception:
            await asyncio.to_thread(self.store.fail, job["id"], "image_index_failed", True)
        return True

    async def run(self) -> None:
        while True:
            self.wake.clear()
            try:
                worked = await self.process_one()
            except (psycopg.Error, SearchError):
                worked = False
            if not worked:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=0.5)
                except TimeoutError:
                    pass

    async def query(self, request: ImageQuery) -> dict[str, Any]:
        self.check_profile(request.profile_id)
        identity = request.model_dump(exclude={"query_id", "candidate_offset", "limit"})
        now = time.monotonic()
        self.cache = OrderedDict((key, value) for key, value in self.cache.items() if value[0] > now)
        if request.query_id:
            cached = self.cache.get(request.query_id)
            if cached is None or cached[1] != identity:
                raise SearchError(409, "query_expired", "Image query continuation expired or changed. Retry the query.", True)
            deadline, _, vector = cached
            query_id = request.query_id
        else:
            if request.candidate_offset:
                raise SearchError(400, "invalid_continuation", "A nonzero image offset requires a query identifier.")
            deadline = now + self.settings.query_timeout
            query_id = uuid4()
            vector = []
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                state = await asyncio.to_thread(self.store.state, request.library_id)
                if state["maintenance"] or state["active_profile"] not in (None, self.profile_id):
                    raise SearchError(503, "image_reindex_required", "Image search is paused for profile maintenance.", True)
                if not request.query_id:
                    if isinstance(self.profile, SiglipProfile):
                        tokens = await asyncio.to_thread(text_tokens, request.query, self.profile, self.profile_path)
                        payload: dict[str, object] = {"input": tokens, "add_special_tokens": False}
                    else:
                        payload = qwen_messages([{"type": "text", "text": request.query}])
                    vector = await embed(self.model, self.profile, "text", payload)
                    self.cache[query_id] = (deadline, identity, vector)
                    while len(self.cache) > 128:
                        self.cache.popitem(last=False)
                matches = await asyncio.to_thread(self.store.search, request, vector, deadline)
                more = len(matches) > request.limit
                return {"query_id": query_id, "profile_id": self.profile_id, "matches": matches[:request.limit],
                        "next_offset": request.candidate_offset + request.limit if more else None}
        except (TimeoutError, psycopg.errors.QueryCanceled):
            raise SearchError(504, "image_search_timeout", "Image query exceeded its overall deadline.", True) from None
        except HarnessError as error:
            code = "image_search_timeout" if "timed out" in str(error) else "image_inference_unavailable"
            status = 504 if code == "image_search_timeout" else 503
            raise SearchError(status, code, "Local image inference failed. Check the endpoint and pinned profile.", True) from None

    async def reindex(self, request: ReindexRequest, activation: ReindexActivation | None = None) -> dict[str, Any]:
        self.check_profile(request.profile_id)
        if activation and any(revision < 1 or revision > 9_999_999_999 for revision in (activation.ready | activation.excluded).values()):
            raise SearchError(400, "invalid_revision", "Image rebuild revisions must be positive bounded integers.")
        self.cache.clear()
        return await asyncio.to_thread(self.store.reindex, request, activation)
