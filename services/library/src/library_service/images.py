"""Image-search contracts and manifest eligibility shared by Library workflows."""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field

from .models import ImageSearchStatus, Manifest, Record, SearchQuery, SearchNotice


ImageScope = Literal["graphics", "slide_images"]


class ImageAsset(Record):
    asset_id: UUID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_length: int = Field(gt=0)
    media_type: Literal["image/png", "image/jpeg"]
    role: Literal["slide_preview", "original_picture", "isolated_render", "group_render", "contextual_crop"]
    slide_number: int = Field(ge=1)
    occurrence_id: str | None = None
    scope: ImageScope


ImageStatus = ImageSearchStatus

class ImageQuery(SearchQuery):
    scope: ImageScope


class ImageCandidate(Record):
    asset_id: UUID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    role: Literal["slide_preview", "original_picture", "isolated_render", "group_render", "contextual_crop"]
    slide_number: int = Field(ge=1)
    occurrence_id: str | None = None
    scope: ImageScope
    deck_id: UUID
    generation_id: UUID
    index_revision: int = Field(gt=0)
    distance: float


class ImageCandidates(Record):
    profile_id: str
    query_id: UUID
    matches: list[ImageCandidate] = Field(max_length=100)
    next_offset: int | None = Field(default=None, ge=0)


class ImageMatch(Record):
    deck_id: UUID
    generation_id: UUID
    index_revision: int
    asset_id: UUID
    sha256: str
    slide_number: int
    occurrence_id: str | None
    scope: ImageScope
    role: str
    distance: float
    filename: str
    media_type: Literal["image/png", "image/jpeg"]
    preview_url: str
    download_url: str
    warnings: list[SearchNotice]


class ImageResult(Record):
    profile_id: str
    matches: list[ImageMatch]
    coverage: dict[str, int]


def eligible_assets(manifest: Manifest) -> list[ImageAsset]:
    assets = {asset.local_id: asset for asset in manifest.assets}
    selected: list[ImageAsset] = []
    for slide in manifest.content.slides:
        if slide.source.hidden:
            continue
        references: list[tuple[str | None, str | None, ImageScope]] = [
            (slide.preview.asset_local_id, None, "slide_images")]
        for occurrence in slide.occurrences:
            source = occurrence.source
            if (source.inherited or source.source_scope != "slide"
                    or occurrence.rendition.status != "rendered"):
                continue
            references.append((occurrence.rendition.asset_local_id, source.id, "graphics"))
            if occurrence.original_available:
                references.append((occurrence.original_asset_local_id, source.id, "graphics"))
        for local_id, occurrence_id, scope in references:
            asset = assets.get(local_id or "")
            if asset is None or asset.media_type not in ("image/png", "image/jpeg"):
                continue
            selected.append(ImageAsset(asset_id=asset.asset_id, sha256=asset.sha256,
                byte_length=asset.byte_length, media_type=asset.media_type, role=asset.role,
                slide_number=slide.source.number, occurrence_id=occurrence_id, scope=scope))
    return selected
