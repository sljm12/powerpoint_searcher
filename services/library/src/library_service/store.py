from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
from uuid import UUID, uuid4, uuid5

from pydantic import StrictBool, model_validator

from .models import (Accepted, Deck, DeckState, DeletionStatus, ErrorDetail, Job, Manifest,
                     Operation, Record, SearchReindex, SearchStatus, ServiceError, ImageSearchStatus)
from .metadata import Metadata


def now() -> str:
    return datetime.now(UTC).isoformat()


class StoredDeck(Record):
    deck_id: UUID
    filename: str | None
    checksum: str | None
    byte_length: int | None
    source_revision: int
    fence: int = 0
    state: DeckState = "queued"
    current_operation: UUID
    deleted_at: str | None = None
    manifest: Manifest | None = None
    updated_at: str
    search: SearchStatus | None = None
    search_index_revision: int = 0
    search_payload: dict[str, object] | None = None
    search_key: str | None = None
    search_retry_key: str | None = None
    search_retry_request_key: str | None = None
    search_due: float = 0
    search_attempts: int = 0
    search_delete_pending: bool = False
    image_search: ImageSearchStatus | None = None
    image_payload: dict[str, object] | None = None
    image_key: str | None = None
    image_retry_key: str | None = None
    image_retry_request_key: str | None = None
    image_revision: int = 0
    image_due: float = 0
    image_attempts: int = 0

    @model_validator(mode="after")
    def deletion_state(self) -> StoredDeck:
        if (self.deleted_at is None) == (self.state in ("deleting", "deleted")):
            raise ValueError("Deletion timestamp and state do not match")
        if self.search_delete_pending and self.search is None:
            self.search = SearchStatus(state="deleting", index_revision=0, source_revision=self.source_revision)
        if self.search is not None:
            self.search_index_revision = max(self.search_index_revision, self.search.index_revision)
            if self.search.source_revision == 0 and self.search.state != "not_configured":
                self.search = self.search.model_copy(update={"source_revision": self.source_revision})
        return self

    def next_search_index_revision(self, source_revision: int) -> int:
        revision = max(self.search_index_revision + 1, source_revision)
        if revision > 9_999_999_999:
            raise ServiceError(409, "search_revision_limit", "Deck has reached the search revision limit.")
        return revision


class StoredOperation(Operation):
    fence: int
    remote_key: str
    include_notes: StrictBool | None = None
    parent_job: UUID | None = None
    job: Job | None = None
    retries: int = 0
    due: float

    def public(self) -> Operation:
        return Operation.model_validate(self.model_dump(exclude={
            "fence", "remote_key", "include_notes", "parent_job", "job", "retries", "due"
        }))


class Work(Record):
    deck: StoredDeck
    operation: StoredOperation


class Store:
    def __init__(self, root: Path, backend: Literal["sqlite", "postgresql"] = "sqlite",
                 dsn: str | None = None, include_notes: bool = True,
                 search_configured: bool = False, image_search_enabled: bool = False) -> None:
        self.root = root.resolve()
        self.include_notes = include_notes
        self.search_configured = search_configured
        self.image_search_enabled = image_search_enabled
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.lock_file = (self.root / "owner.lock").open("a+b")
        if self.lock_file.tell() == 0:
            self.lock_file.write(b"0")
            self.lock_file.flush()
        self.lock_file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock_file.close()
            raise RuntimeError("Library data directory already has an owner") from None
        self.metadata: Metadata | None = None
        try:
            self.metadata = Metadata(self.root, self._validate_legacy_records, backend, dsn)
            for name in ("incoming", "originals"):
                (self.root / name).mkdir(exist_ok=True, mode=0o700)
            self.recover()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _validate_legacy_records(metadata: Metadata) -> None:
        try:
            for raw in metadata.deck_records():
                StoredDeck.model_validate_json(raw)
            for raw in metadata.operation_records():
                StoredOperation.model_validate_json(raw)
        except ValueError:
            raise RuntimeError("Library metadata failed validation. Restore a consistent backup.") from None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.lock:
            assert self.metadata is not None
            with self.metadata.transaction():
                yield

    def close(self) -> None:
        if self.metadata is not None:
            self.metadata.close()
        if not self.lock_file.closed:
            if sys.platform == "win32":
                import msvcrt
                self.lock_file.seek(0)
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            self.lock_file.close()

    def storage_ready(self) -> bool:
        return self.metadata is not None and self.metadata.check_health()

    def source_path(self, deck_id: UUID) -> Path:
        return self.root / "originals" / f"{deck_id}.pptx"

    def recover(self) -> None:
        for path in (self.root / "incoming").iterdir():
            if path.is_file():
                path.unlink()
        assert self.metadata is not None
        known = set(self.metadata.deck_ids())
        for path in (self.root / "originals").glob("*.pptx"):
            if path.stem not in known:
                path.unlink()

    def _deck(self, identifier: UUID, allow_deleted: bool = False) -> StoredDeck:
        assert self.metadata is not None
        raw = self.metadata.deck_record(str(identifier))
        if raw is None:
            raise ServiceError(404, "not_found", "Deck is unavailable.")
        try:
            deck = StoredDeck.model_validate_json(raw)
        except ValueError:
            raise ServiceError(503, "metadata_unavailable", "Library metadata failed validation. Restore a consistent backup.") from None
        if deck.deleted_at is not None and not allow_deleted:
            raise ServiceError(410, "deleted", "Deck identity was deleted.")
        return deck

    def _operation(self, identifier: UUID) -> StoredOperation:
        assert self.metadata is not None
        raw = self.metadata.operation_record(str(identifier))
        if raw is None:
            raise ServiceError(404, "not_found", "Operation is unavailable.")
        try:
            return StoredOperation.model_validate_json(raw)
        except ValueError:
            raise ServiceError(503, "metadata_unavailable", "Library operation metadata failed validation. Restore a consistent backup.") from None

    def _save_deck(self, deck: StoredDeck) -> None:
        assert self.metadata is not None
        self.metadata.save_deck(str(deck.deck_id), deck.model_dump_json())

    def _save_operation(self, operation: StoredOperation) -> None:
        assert self.metadata is not None
        self.metadata.save_operation(str(operation.operation_id), str(operation.deck_id),
                                     operation.state, operation.due, operation.model_dump_json())

    def _request(self, key: str, digest: str) -> StoredOperation | None:
        assert self.metadata is not None
        row = self.metadata.request(key)
        if row is None:
            return None
        operation = self._operation(UUID(row[1]))
        self._deck(operation.deck_id)
        if row[0] != digest:
            raise ServiceError(409, "idempotency_conflict", "Idempotency key was used for different input.")
        return operation

    def _new_operation(self, deck_id: UUID, revision: int, fence: int,
                       kind: Literal["extract", "retry", "delete"],
                       phase: Literal["submit", "retry", "poll", "delete"] = "submit") -> StoredOperation:
        identifier = uuid4()
        timestamp = now()
        return StoredOperation(operation_id=identifier, deck_id=deck_id, kind=kind,
                               state="pending", phase=phase, source_revision=revision,
                               fence=fence, remote_key=str(identifier), created_at=timestamp,
                               include_notes=self.include_notes if kind == "extract" else None,
                               updated_at=timestamp, due=time.time(), status_url=f"/v1/operations/{identifier}")

    @staticmethod
    def accepted(operation: StoredOperation) -> Accepted:
        return Accepted(deck_id=operation.deck_id, operation_id=operation.operation_id,
                        status_url=f"/v1/decks/{operation.deck_id}",
                        operation_url=operation.status_url)

    def upload(self, source: Path, filename: str, key: str) -> Accepted:
        with source.open("rb") as handle:
            checksum = hashlib.file_digest(handle, "sha256").hexdigest()
        byte_length = source.stat().st_size
        digest = hashlib.sha256(f"upload:{filename}:{checksum}".encode()).hexdigest()
        with self.transaction():
            previous = self._request(key, digest)
            if previous is not None:
                return self.accepted(previous)
            identifier = uuid4()
            operation = self._new_operation(identifier, 1, 0, "extract")
            deck = StoredDeck(deck_id=identifier, filename=filename, checksum=checksum,
                              byte_length=byte_length, source_revision=1,
                              current_operation=operation.operation_id, updated_at=now())
            os.replace(source, self.source_path(identifier))
            self._save_deck(deck)
            self._save_operation(operation)
            assert self.metadata is not None
            self.metadata.save_request(key, digest, str(operation.operation_id))
            return self.accepted(operation)

    def deck(self, identifier: UUID) -> Deck:
        with self.lock:
            deck = self._deck(identifier, allow_deleted=True)
            operation = self._operation(deck.current_operation)
            available = deck.manifest is not None and deck.deleted_at is None
            return Deck(deck_id=identifier, filename=deck.filename, source_sha256=deck.checksum,
                        byte_length=deck.byte_length, source_revision=deck.source_revision,
                        state=deck.state, operation_id=operation.operation_id,
                        generation_id=deck.manifest.generation_id if available and deck.manifest else None,
                        completed_slides=operation.completed_slides, total_slides=operation.total_slides,
                        stage=operation.stage, error=operation.error, warnings=operation.warnings,
                        status_url=f"/v1/decks/{identifier}",
                        manifest_url=f"/v1/decks/{identifier}/manifest" if available else None,
                        original_url=f"/v1/decks/{identifier}/original" if deck.deleted_at is None else None,
                        updated_at=deck.updated_at, search=deck.search, image_search=deck.image_search)

    def decks(self) -> list[Deck]:
        with self.lock:
            assert self.metadata is not None
            identifiers = [UUID(identifier) for identifier in self.metadata.deck_ids(newest_first=True)]
            return [deck for identifier in identifiers if (deck := self.deck(identifier)).state not in ("deleting", "deleted")]

    def deletions(self) -> list[DeletionStatus]:
        with self.lock:
            assert self.metadata is not None
            result: list[DeletionStatus] = []
            for raw_record in self.metadata.deck_records(newest_first=True):
                deck = StoredDeck.model_validate_json(raw_record)
                if deck.deleted_at is not None and deck.state in ("deleting", "deleted"):
                    result.append(DeletionStatus(deck_id=deck.deck_id, state=deck.state,
                                                 operation_id=deck.current_operation, updated_at=deck.updated_at))
            return result

    def operation(self, identifier: UUID) -> Operation:
        with self.lock:
            return self._operation(identifier).public()

    def start(self, identifier: UUID, key: str, retry: bool) -> Accepted:
        digest = hashlib.sha256(f"{'retry' if retry else 'reprocess'}:{identifier}".encode()).hexdigest()
        with self.transaction():
            previous = self._request(key, digest)
            if previous is not None:
                if previous.deck_id != identifier:
                    raise ServiceError(409, "idempotency_conflict", "Idempotency key was used for another deck.")
                return self.accepted(previous)
            deck = self._deck(identifier)
            old = self._operation(deck.current_operation)
            if retry:
                if old.state != "failed" or old.error is None or not old.error.retryable:
                    raise ServiceError(409, "not_retryable", "Only the current retryable failed operation can be retried.")
                remote_failed = old.job is not None and old.job.state == "failed"
                remote_retry = old.phase == "retry" and old.parent_job is not None
                phase = "retry" if remote_failed or remote_retry else ("poll" if old.job else "submit")
                operation = self._new_operation(identifier, deck.source_revision, deck.fence + 1,
                                                "retry", cast(Literal["submit", "retry", "poll"], phase))
                operation.include_notes = old.include_notes
                operation.parent_job = old.job.job_id if remote_failed and old.job else old.parent_job if remote_retry else None
                operation.job = None if remote_failed or remote_retry else old.job
                if not remote_failed:
                    operation.remote_key = old.remote_key
            else:
                if deck.source_revision >= 9_999_999_999:
                    raise ServiceError(409, "revision_limit", "Deck has reached the source revision limit.")
                deck.source_revision += 1
                operation = self._new_operation(identifier, deck.source_revision, deck.fence + 1, "extract")
            if old.state in ("pending", "processing"):
                old.state, old.updated_at = "cancelled", now()
                self._save_operation(old)
            deck.fence += 1
            deck.current_operation, deck.state, deck.updated_at = operation.operation_id, "queued", now()
            self._save_operation(operation)
            self._save_deck(deck)
            assert self.metadata is not None
            self.metadata.save_request(key, digest, str(operation.operation_id))
            return self.accepted(operation)

    def delete(self, identifier: UUID) -> Accepted:
        with self.transaction():
            assert self.metadata is not None
            if not self.metadata.has_deck(str(identifier)):
                timestamp = now()
                operation = self._new_operation(identifier, 1, 1, "delete", "delete")
                deck = StoredDeck(deck_id=identifier, filename=None, checksum=None, byte_length=None,
                                  source_revision=1, fence=1, state="deleting",
                                  current_operation=operation.operation_id, deleted_at=timestamp,
                                  updated_at=timestamp,
                                  search=SearchStatus(state="deleting", index_revision=0) if self.search_configured else None,
                                  search_delete_pending=self.search_configured, search_due=time.time())
                self._save_deck(deck)
                self._save_operation(operation)
                return self.accepted(operation)
            deck = self._deck(identifier, allow_deleted=True)
            if deck.deleted_at is not None:
                return self.accepted(self._operation(deck.current_operation))
            old = self._operation(deck.current_operation)
            if old.state in ("pending", "processing"):
                old.state, old.updated_at = "cancelled", now()
                self._save_operation(old)
            deck.fence += 1
            operation = self._new_operation(identifier, deck.source_revision, deck.fence, "delete", "delete")
            deck.deleted_at, deck.state, deck.updated_at = now(), "deleting", now()
            deck.search_delete_pending = self.search_configured or (deck.search is not None and deck.search.state not in ("not_configured", "deleting"))
            deck.search_due = time.time()
            if deck.search is not None:
                deck.search = deck.search.model_copy(update={"state": "deleting", "error": None})
            if deck.image_search is not None:
                deck.search_delete_pending = True
                deck.image_search = ImageSearchStatus(state="deleting", index_revision=deck.image_revision,
                                                     source_revision=deck.source_revision)
                if deck.search is None:
                    deck.search = SearchStatus(state="deleting", index_revision=0)
            deck.image_payload, deck.image_key, deck.image_retry_key = None, None, None
            deck.image_retry_request_key = None
            deck.search_payload = None
            deck.search_key = None
            deck.search_retry_key = None
            deck.search_retry_request_key = None
            deck.manifest, deck.current_operation = None, operation.operation_id
            deck.filename, deck.checksum, deck.byte_length = None, None, None
            for operation_id in self.metadata.operation_ids(str(identifier)):
                previous = self._operation(UUID(operation_id))
                previous.job, previous.error, previous.warnings = None, None, []
                previous.remote_key, previous.parent_job = "", None
                previous.completed_slides, previous.total_slides, previous.stage = 0, 0, "deleted"
                if previous.state in ("pending", "processing"):
                    previous.state = "cancelled"
                self._save_operation(previous)
            self._save_operation(operation)
            self._save_deck(deck)
            self.metadata.delete_requests(str(identifier))
            return self.accepted(operation)

    def due(self) -> Work | None:
        with self.lock:
            assert self.metadata is not None
            pending = [self._operation(UUID(identifier))
                       for identifier in self.metadata.due_operation_ids(time.time())]
            pending.sort(key=lambda operation: operation.kind != "delete")
            for operation in pending:
                deck = self._deck(operation.deck_id, allow_deleted=True)
                if deck.current_operation == operation.operation_id and deck.fence == operation.fence:
                    return Work(deck=deck, operation=operation)
            return None

    def _current(self, work: Work) -> tuple[StoredDeck, StoredOperation] | None:
        deck = self._deck(work.deck.deck_id, allow_deleted=True)
        if (deck.current_operation != work.operation.operation_id or deck.fence != work.operation.fence
                or deck.source_revision != work.operation.source_revision
                or (deck.deleted_at is not None and work.operation.kind != "delete")):
            return None
        return deck, self._operation(work.operation.operation_id)

    def accept_job(self, work: Work, job: Job, poll_interval: float) -> None:
        with self.transaction():
            current = self._current(work)
            if current is None:
                return
            deck, operation = current
            operation.job, operation.phase, operation.state = job, "poll", "processing"
            operation.completed_slides, operation.total_slides = job.completed_slides, job.total_slides
            operation.stage, operation.warnings = job.stage, job.warnings
            operation.error, operation.retries = None, 0
            operation.due, operation.updated_at = time.time() + poll_interval, now()
            deck.state, deck.updated_at = "processing", now()
            self._save_operation(operation)
            self._save_deck(deck)

    def publish(self, work: Work, manifest: Manifest, search_payload: dict[str, object] | None = None,
                search_key: str | None = None, search_configured: bool = False, image_search_enabled: bool = False) -> None:
        with self.transaction():
            current = self._current(work)
            if current is None:
                return
            deck, operation = current
            deck.manifest, deck.state, deck.updated_at = manifest, "extracted", now()
            if search_configured and search_payload is not None and search_key is not None:
                self._queue_search(deck, manifest, search_payload, search_key)
            else:
                deck.search = SearchStatus(state="not_configured", index_revision=0,
                                           source_revision=work.operation.source_revision)
                deck.search_payload, deck.search_key = None, None
            if self.image_search_enabled:
                self._queue_image(deck, manifest)
            operation.state, operation.phase, operation.updated_at = "succeeded", "complete", now()
            operation.completed_slides = operation.total_slides = len(manifest.content.slides)
            operation.stage, operation.error, operation.warnings = "extracted", None, manifest.warnings
            self._save_operation(operation)
            self._save_deck(deck)

    @staticmethod
    def _queue_search(deck: StoredDeck, manifest: Manifest, payload: dict[str, object], key: str) -> None:
        deck.search_index_revision = deck.next_search_index_revision(manifest.source_revision)
        payload["index_revision"] = deck.search_index_revision
        deck.search = SearchStatus(state="queued", index_revision=deck.search_index_revision,
                                   source_revision=manifest.source_revision,
                                   generation_id=manifest.generation_id)
        deck.search_payload, deck.search_key = payload, f"{key}-{deck.search_index_revision}"
        deck.search_retry_key, deck.search_retry_request_key = None, None
        deck.search_due, deck.search_attempts = time.time(), 0

    def next_search_backfill(self) -> Manifest | None:
        with self.lock:
            assert self.metadata is not None
            for raw in self.metadata.deck_records():
                deck = StoredDeck.model_validate_json(raw)
                if (deck.deleted_at is None and deck.manifest is not None
                        and (deck.search is None or deck.search.state == "not_configured")):
                    return deck.manifest
        return None

    def enqueue_search_backfill(self, manifest: Manifest, payload: dict[str, object]) -> bool:
        with self.transaction():
            deck = self._deck(manifest.deck_id, allow_deleted=True)
            if (deck.deleted_at is not None or deck.manifest != manifest
                    or (deck.search is not None and deck.search.state != "not_configured")):
                return False
            self._queue_search(deck, manifest, payload, f"backfill-{deck.deck_id}")
            self._save_deck(deck)
            return True

    def search_reindex(self, identifier: UUID) -> SearchReindex:
        with self.lock:
            try:
                return SearchReindex.model_validate_json(
                    (self.root / "search-reindex" / f"{identifier}.json").read_bytes()
                )
            except FileNotFoundError:
                raise ServiceError(404, "reindex_not_found", "Search rebuild was not found.") from None

    def current_search_reindex(self) -> SearchReindex | None:
        with self.lock:
            for path in (self.root / "search-reindex").glob("*.json"):
                operation = SearchReindex.model_validate_json(path.read_bytes())
                if operation.state != "complete":
                    return operation
        return None

    def _save_search_reindex(self, operation: SearchReindex) -> None:
        directory = self.root / "search-reindex"
        directory.mkdir(exist_ok=True)
        destination = directory / f"{operation.operation_id}.json"
        temporary = destination.with_suffix(".tmp")
        with temporary.open("wb") as stream:
            stream.write(operation.model_dump_json().encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)

    def start_search_reindex(self, key: str, profile_id: str) -> SearchReindex:
        with self.lock:
            assert self.metadata is not None
            identifier = uuid5(self.metadata.library_id, f"search-reindex:{key}")
            if (self.root / "search-reindex" / f"{identifier}.json").is_file():
                operation = self.search_reindex(identifier)
                if operation.profile_id != profile_id:
                    raise ServiceError(409, "reindex_conflict", "That key identifies a different search profile rebuild.")
                return operation
            if self.current_search_reindex() is not None:
                raise ServiceError(409, "reindex_in_progress", "A search profile rebuild is already in progress.")
            operation = SearchReindex(operation_id=identifier, profile_id=profile_id)
            self._save_search_reindex(operation)
            return operation

    def update_search_reindex(self, identifier: UUID, state: Literal["queued", "building", "complete"],
                              error: ErrorDetail | None = None) -> None:
        with self.lock:
            current = self.search_reindex(identifier)
            if current.state != "complete" and (current.state != state or current.error != error):
                self._save_search_reindex(current.model_copy(update={"state": state, "error": error}))

    def exclude_search_reindex_deck(self, identifier: UUID, deck_id: UUID) -> SearchReindex:
        with self.lock:
            operation = self.search_reindex(identifier)
            if operation.state == "complete" and deck_id in operation.excluded:
                return operation
            deck = self._deck(deck_id)
            status = deck.search
            if (operation.state != "building" or status is None or status.state != "failed"
                    or status.profile_id != operation.profile_id):
                raise ServiceError(409, "reindex_exclusion_conflict", "Only a failed rebuild job can be excluded.")
            if operation.excluded.get(deck_id) == status.index_revision:
                return operation
            operation.excluded[deck_id] = status.index_revision
            self._save_search_reindex(operation)
            return operation

    def search_reindex_cohort(self, operation: SearchReindex, build_payload: Callable[[Manifest], dict[str, object]]
                              ) -> tuple[dict[UUID, int], dict[UUID, int]] | None:
        with self.transaction():
            assert self.metadata is not None
            ready: dict[UUID, int] = {}
            excluded: dict[UUID, int] = {}
            incomplete = False
            for raw in self.metadata.deck_records():
                deck = StoredDeck.model_validate_json(raw)
                if deck.search_delete_pending:
                    incomplete = True
                manifest = deck.manifest
                if manifest is None or deck.deleted_at is not None:
                    continue
                status = deck.search
                if (status is None or status.generation_id != manifest.generation_id
                        or status.profile_id != operation.profile_id):
                    payload = build_payload(manifest)
                    payload["profile_id"] = operation.profile_id
                    self._queue_search(deck, manifest, payload, f"reindex-{operation.operation_id}-{deck.deck_id}")
                    assert deck.search is not None
                    deck.search.profile_id = operation.profile_id
                    self._save_deck(deck)
                    return None
                if status.state == "ready":
                    ready[deck.deck_id] = status.index_revision
                elif status.state == "failed" and operation.excluded.get(deck.deck_id) == status.index_revision:
                    excluded[deck.deck_id] = status.index_revision
                else:
                    incomplete = True
            return None if incomplete else (ready, excluded)

    def complete_search_reindex(self, identifier: UUID, cohort: tuple[dict[UUID, int], dict[UUID, int]],
                                build_payload: Callable[[Manifest], dict[str, object]]) -> None:
        with self.lock:
            latest = self.search_reindex(identifier)
            if latest.state == "building" and self.search_reindex_cohort(latest, build_payload) == cohort:
                self.update_search_reindex(identifier, "complete")

    def search_work(self) -> tuple[UUID, dict[str, object] | None, str | None, SearchStatus, str | None, int] | None:
        with self.lock:
            assert self.metadata is not None
            for raw in self.metadata.deck_records(newest_first=True):
                deck = StoredDeck.model_validate_json(raw)
                if deck.search_delete_pending and deck.search_due <= time.time():
                    assert deck.search is not None
                    return (deck.deck_id, None, deck.search_key, deck.search,
                            deck.search_retry_key, deck.search_attempts)
                if (deck.search is not None and deck.search.state in ("queued", "processing")
                        and deck.search_due <= time.time()):
                    return (deck.deck_id, deck.search_payload, deck.search_key, deck.search,
                            deck.search_retry_key, deck.search_attempts)
        return None

    def search_submitted(self, deck_id: UUID, status: SearchStatus, *, expected_status: SearchStatus,
                         expected_key: str | None, expected_retry_key: str | None,
                         retry_after: float = 0, acknowledge_retry: bool = False) -> bool:
        with self.transaction():
            deck = self._deck(deck_id, allow_deleted=True)
            if (deck.search != expected_status or deck.search_key != expected_key
                    or deck.search_retry_key != expected_retry_key):
                return False
            deck.search = status
            deck.search_attempts += 1
            if status.job_id is not None or (status.state == "failed" and status.error is not None
                                             and not status.error.retryable):
                deck.search_payload = None
            if acknowledge_retry:
                deck.search_retry_key = None
            deck.search_due = time.time() + retry_after
            self._save_deck(deck)
            return True

    def retry_search(self, deck_id: UUID, request_key: str) -> SearchStatus:
        with self.transaction():
            deck = self._deck(deck_id)
            if deck.search_retry_request_key == request_key and deck.search is not None:
                return deck.search
            if deck.search is not None and deck.search.state in ("queued", "processing"):
                return deck.search
            if (deck.search is None or deck.search.state != "failed" or deck.search.job_id is None
                    or deck.search.error is None or not deck.search.error.retryable):
                raise ServiceError(409, "search_not_retryable", "Only retryable search failures can be retried.")
            deck.search_retry_key = f"library-retry-{uuid4()}"
            deck.search_retry_request_key = request_key
            deck.search = deck.search.model_copy(update={"state": "queued", "error": None})
            deck.search_due = time.time()
            self._save_deck(deck)
            return deck.search

    def search_deleted(self, deck_id: UUID, *, expected_status: SearchStatus,
                       expected_key: str | None, expected_retry_key: str | None) -> bool:
        with self.transaction():
            deck = self._deck(deck_id, allow_deleted=True)
            if (not deck.search_delete_pending or deck.search != expected_status
                    or deck.search_key != expected_key or deck.search_retry_key != expected_retry_key):
                return False
            deck.search_delete_pending = False
            deck.search = SearchStatus(
                state="deleting", index_revision=deck.search.index_revision if deck.search else 0,
                source_revision=deck.source_revision,
            )
            self._save_deck(deck)
            return True

    def fail(self, work: Work, error: ErrorDetail, job: Job | None = None) -> None:
        with self.transaction():
            current = self._current(work)
            if current is None:
                return
            deck, operation = current
            operation.state, operation.error, operation.updated_at = "failed", error, now()
            if job is not None:
                operation.job = job
                operation.completed_slides, operation.total_slides = job.completed_slides, job.total_slides
                operation.stage, operation.warnings = job.stage, job.warnings
            deck.state, deck.updated_at = "failed", now()
            self._save_operation(operation)
            self._save_deck(deck)

    def defer(self, work: Work, error: ErrorDetail, retry_limit: int) -> None:
        with self.transaction():
            current = self._current(work)
            if current is None:
                return
            deck, operation = current
            operation.retries += 1
            operation.error, operation.updated_at = error, now()
            operation.due = time.time() + min(30, 2 ** min(operation.retries, 5))
            if operation.kind != "delete" and error.code != "extraction_busy" and (not error.retryable or operation.retries >= retry_limit):
                operation.state, deck.state = "failed", "failed"
            deck.updated_at = now()
            self._save_operation(operation)
            self._save_deck(deck)

    def remove_original(self, work: Work) -> None:
        with self.lock:
            if self._current(work) is not None and work.operation.kind == "delete":
                self.source_path(work.deck.deck_id).unlink(missing_ok=True)

    def finish_deletion(self, work: Work) -> None:
        with self.transaction():
            current = self._current(work)
            if current is None or self.source_path(work.deck.deck_id).exists() or current[0].search_delete_pending:
                return
            deck, operation = current
            deck.state, deck.filename, deck.checksum, deck.byte_length = "deleted", None, None, None
            deck.manifest, deck.updated_at = None, now()
            operation.state, operation.phase, operation.stage = "succeeded", "complete", "deleted"
            operation.error, operation.updated_at = None, now()
            self._save_operation(operation)
            self._save_deck(deck)

    def manifest(self, identifier: UUID, generation: UUID | None = None) -> Manifest:
        with self.lock:
            deck = self._deck(identifier)
            if deck.manifest is None or (generation is not None and deck.manifest.generation_id != generation):
                raise ServiceError(404, "not_found", "Generation is unavailable. Refresh the deck status.")
            result = deck.manifest.model_copy(deep=True)
            result.canonical_original_reference = f"/v1/decks/{identifier}/original"
            for asset in result.assets:
                asset.download_url = f"/v1/decks/{identifier}/generations/{result.generation_id}/assets/{asset.asset_id}"
            return result

    def asset(self, identifier: UUID, generation: UUID, asset_id: UUID) -> tuple[Manifest, str]:
        manifest = self.manifest(identifier, generation)
        asset = next((asset for asset in manifest.assets if asset.asset_id == asset_id), None)
        if asset is None:
            raise ServiceError(404, "not_found", "Asset is unavailable.")
        slide_number = next((slide.source.number for slide in manifest.content.slides
                             if slide.preview.asset_local_id == asset.local_id
                             or any(item.original_asset_local_id == asset.local_id
                                    or item.rendition.asset_local_id == asset.local_id
                                    for item in slide.occurrences)), 0)
        return manifest, f"{Path(manifest.source_filename).stem}-slide-{slide_number}"

    def original(self, identifier: UUID) -> tuple[bytes, str, str]:
        with self.lock:
            deck = self._deck(identifier)
            try:
                data = self.source_path(identifier).read_bytes()
            except OSError:
                raise ServiceError(503, "original_unavailable", "Canonical original is unavailable. Restore the library backup.") from None
            if len(data) != deck.byte_length or hashlib.sha256(data).hexdigest() != deck.checksum:
                raise ServiceError(503, "original_unavailable", "Canonical original failed its integrity check.")
            return data, deck.filename or "presentation.pptx", deck.checksum or ""


    def _queue_image(self, deck: StoredDeck, manifest: Manifest, profile_id: str | None = None) -> None:
        from .images import eligible_assets
        assert self.metadata is not None
        deck.image_revision = max(deck.image_revision + 1, manifest.source_revision)
        if deck.image_revision > 9_999_999_999:
            raise ServiceError(409, "image_revision_limit", "Deck image revision limit reached.")
        selected = eligible_assets(manifest)
        deck.image_search = ImageSearchStatus(state="queued", index_revision=deck.image_revision,
            source_revision=manifest.source_revision, generation_id=manifest.generation_id,
            profile_id=profile_id, total_assets=len({asset.sha256 for asset in selected}))
        deck.image_payload = {"library_id": str(self.metadata.library_id), "deck_id": str(deck.deck_id),
            "generation_id": str(manifest.generation_id), "source_revision": manifest.source_revision,
            "index_revision": deck.image_revision, "profile_id": profile_id,
            "assets": [asset.model_dump(mode="json") for asset in selected]}
        deck.image_key = f"image-{deck.deck_id}-{deck.image_revision}"
        deck.image_retry_key, deck.image_retry_request_key = None, None
        deck.image_due, deck.image_attempts = time.time(), 0

    def image_backfill(self) -> bool:
        with self.transaction():
            assert self.metadata is not None
            for raw in self.metadata.deck_records():
                deck = StoredDeck.model_validate_json(raw)
                if deck.deleted_at is None and deck.manifest is not None and deck.image_search is None:
                    self._queue_image(deck, deck.manifest)
                    self._save_deck(deck)
                    return True
        return False

    def image_work(self) -> StoredDeck | None:
        with self.lock:
            assert self.metadata is not None
            for raw in self.metadata.deck_records():
                deck = StoredDeck.model_validate_json(raw)
                if (deck.deleted_at is None and deck.image_search is not None
                        and deck.image_search.state in ("queued", "processing") and deck.image_due <= time.time()):
                    return deck
        return None

    def image_update(self, expected: StoredDeck, status: ImageSearchStatus, delay: float = 0,
                     clear_retry: bool = False) -> bool:
        with self.transaction():
            deck = self._deck(expected.deck_id, allow_deleted=True)
            if (deck.deleted_at is not None or deck.image_search != expected.image_search
                    or deck.image_key != expected.image_key or deck.image_retry_key != expected.image_retry_key):
                return False
            deck.image_search = status
            deck.image_due, deck.image_attempts = time.time() + delay, deck.image_attempts + 1
            if status.profile_id and deck.image_payload is not None:
                deck.image_payload["profile_id"] = status.profile_id
            if status.job_id is not None:
                deck.image_payload = None
            if clear_retry:
                deck.image_retry_key = None
            self._save_deck(deck)
            return True

    def retry_image(self, deck_id: UUID, key: str) -> ImageSearchStatus:
        with self.transaction():
            deck = self._deck(deck_id)
            status = deck.image_search
            if status is not None and deck.image_retry_request_key == key:
                return status
            if (status is None or status.state != "failed" or status.error is None
                    or not status.error.retryable):
                raise ServiceError(409, "image_not_retryable", "Only retryable image failures can be retried.")
            deck.image_retry_request_key, deck.image_retry_key = key, f"image-retry-{uuid4()}"
            deck.image_search = status.model_copy(update={"state": "queued", "error": None})
            deck.image_due = time.time()
            self._save_deck(deck)
            return deck.image_search

    def image_reindex(self, identifier: UUID) -> SearchReindex:
        with self.lock:
            try:
                return SearchReindex.model_validate_json((self.root / "image-reindex" / f"{identifier}.json").read_bytes())
            except FileNotFoundError:
                raise ServiceError(404, "reindex_not_found", "Image rebuild was not found.") from None

    def current_image_reindex(self) -> SearchReindex | None:
        with self.lock:
            for path in (self.root / "image-reindex").glob("*.json"):
                operation = SearchReindex.model_validate_json(path.read_bytes())
                if operation.state != "complete":
                    return operation
        return None

    def _save_image_reindex(self, operation: SearchReindex) -> None:
        directory = self.root / "image-reindex"
        directory.mkdir(exist_ok=True)
        destination = directory / f"{operation.operation_id}.json"
        temporary = destination.with_suffix(".tmp")
        with temporary.open("wb") as stream:
            stream.write(operation.model_dump_json().encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)

    def start_image_reindex(self, key: str, profile_id: str) -> SearchReindex:
        with self.lock:
            assert self.metadata is not None
            identifier = uuid5(self.metadata.library_id, f"image-reindex:{key}")
            if (self.root / "image-reindex" / f"{identifier}.json").is_file():
                operation = self.image_reindex(identifier)
                if operation.profile_id != profile_id:
                    raise ServiceError(409, "reindex_conflict", "Key belongs to another image profile rebuild.")
                return operation
            if self.current_image_reindex() is not None:
                raise ServiceError(409, "reindex_in_progress", "An image rebuild is already running.")
            operation = SearchReindex(operation_id=identifier, profile_id=profile_id)
            self._save_image_reindex(operation)
            return operation

    def update_image_reindex(self, identifier: UUID, state: Literal["queued", "building", "complete"],
                             error: ErrorDetail | None = None) -> None:
        with self.lock:
            current = self.image_reindex(identifier)
            if current.state != "complete":
                self._save_image_reindex(current.model_copy(update={"state": state, "error": error}))

    def exclude_image_reindex_deck(self, identifier: UUID, deck_id: UUID) -> SearchReindex:
        with self.lock:
            operation = self.image_reindex(identifier)
            if operation.state == "complete" and deck_id in operation.excluded:
                return operation
            deck = self._deck(deck_id)
            status = deck.image_search
            if operation.state != "building" or status is None or status.state != "failed" or status.profile_id != operation.profile_id:
                raise ServiceError(409, "reindex_exclusion_conflict", "Only failed image rebuild jobs may be excluded.")
            operation.excluded[deck_id] = status.index_revision
            self._save_image_reindex(operation)
            return operation

    def image_reindex_cohort(self, operation: SearchReindex) -> tuple[dict[UUID, int], dict[UUID, int]] | None:
        with self.transaction():
            assert self.metadata is not None
            ready: dict[UUID, int] = {}
            excluded: dict[UUID, int] = {}
            incomplete = False
            for raw in self.metadata.deck_records():
                deck = StoredDeck.model_validate_json(raw)
                if deck.search_delete_pending:
                    incomplete = True
                if deck.deleted_at is not None or deck.manifest is None:
                    continue
                status = deck.image_search
                if status is None or status.generation_id != deck.manifest.generation_id or status.profile_id != operation.profile_id:
                    self._queue_image(deck, deck.manifest, operation.profile_id)
                    self._save_deck(deck)
                    return None
                if status.state == "ready":
                    ready[deck.deck_id] = status.index_revision
                elif status.state == "failed" and operation.excluded.get(deck.deck_id) == status.index_revision:
                    excluded[deck.deck_id] = status.index_revision
                else:
                    incomplete = True
            return None if incomplete else (ready, excluded)
