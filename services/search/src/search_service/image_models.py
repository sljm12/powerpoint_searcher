from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictInt, StrictStr, field_validator, model_validator

from .models import Record

Scope = Literal["graphics", "slide_images"]
Role = Literal["slide_preview", "original_picture", "isolated_render", "group_render", "contextual_crop"]


class ImageAsset(Record):
    asset_id: UUID
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    byte_length: StrictInt = Field(gt=0, le=32 * 1024**2)
    media_type: Literal["image/png", "image/jpeg"]
    role: Role
    slide_number: StrictInt = Field(gt=0, le=100)
    occurrence_id: StrictStr | None = Field(default=None, max_length=500)
    scope: Scope

    @model_validator(mode="after")
    def scope_role(self) -> ImageAsset:
        if (self.scope == "slide_images") != (self.role == "slide_preview"):
            raise ValueError("Asset role does not match scope")
        if (self.scope == "graphics") != (self.occurrence_id is not None):
            raise ValueError("Graphics require an occurrence; slides cannot have one")
        return self


class ImageIndexRequest(Record):
    library_id: UUID
    deck_id: UUID
    generation_id: UUID
    source_revision: StrictInt = Field(gt=0, le=9_999_999_999)
    index_revision: StrictInt = Field(gt=0, le=9_999_999_999)
    profile_id: StrictStr = Field(min_length=1, max_length=128)
    assets: list[ImageAsset] = Field(max_length=20000)

    @model_validator(mode="after")
    def unique_associations(self) -> ImageIndexRequest:
        keys = [(a.asset_id, a.slide_number, a.occurrence_id, a.scope) for a in self.assets]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate asset associations")
        by_id: dict[UUID, tuple[str, int, str, str]] = {}
        by_checksum: dict[str, tuple[int, str]] = {}
        for asset in self.assets:
            byte_identity = (asset.byte_length, asset.media_type)
            if asset.sha256 in by_checksum and by_checksum[asset.sha256] != byte_identity:
                raise ValueError("Conflicting checksum metadata")
            by_checksum[asset.sha256] = byte_identity
            identity = (asset.sha256, asset.byte_length, asset.media_type, asset.role)
            if asset.asset_id in by_id and by_id[asset.asset_id] != identity:
                raise ValueError("Conflicting asset metadata")
            by_id[asset.asset_id] = identity
        return self


class ImageQuery(Record):
    library_id: UUID
    profile_id: StrictStr = Field(min_length=1, max_length=128)
    query: StrictStr = Field(min_length=1, max_length=2000)
    scope: Scope
    deck_id: UUID | None = None
    limit: StrictInt = Field(default=100, ge=1, le=100)
    candidate_offset: StrictInt = Field(default=0, ge=0, le=20000)
    query_id: UUID | None = None

    @field_validator("query")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Query must not be blank")
        return value
