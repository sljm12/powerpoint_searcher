from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .image_models import ImageIndexRequest, ImageQuery
from .models import ReindexActivation, ReindexRequest
from .store import SearchError, SearchStore


class ImageStore:
    def __init__(self, store: SearchStore) -> None:
        self.store = store

    def register(self, profile_id: str, metadata: dict[str, object], dimensions: int) -> None:
        with self.store.connection() as connection, connection.transaction():
            row = connection.execute("SELECT configuration FROM search.image_profiles WHERE profile_id=%s",
                                     (profile_id,)).fetchone()
            if row and row["configuration"] != metadata:
                raise SearchError(409, "profile_conflict", "Image profile metadata differs.")
            connection.execute("INSERT INTO search.image_profiles(profile_id,configuration,dimensions) "
                               "VALUES(%s,%s,%s) ON CONFLICT DO NOTHING", (profile_id, Jsonb(metadata), dimensions))
            # Startup recovery is safe with one configured Search process, as for text jobs.
            connection.execute("UPDATE search.image_jobs SET state='queued',updated_at=now() WHERE state='processing'")

    def state(self, library_id: UUID | None = None) -> dict[str, Any]:
        with self.store.connection() as connection:
            row = connection.execute("SELECT i.*,s.library_id FROM search.image_state i "
                                     "CROSS JOIN search.service_state s WHERE i.id=1 AND s.id=1").fetchone()
        if row is None:
            raise SearchError(503, "image_schema_unavailable", "Apply the Search image migration.")
        if library_id and row["library_id"] not in (None, library_id):
            raise SearchError(409, "library_conflict", "Search belongs to another library.")
        return row

    @staticmethod
    def accepted(row: dict[str, Any]) -> dict[str, Any]:
        return {"job_id": row["id"], "state": row["state"], "status_url": f"/v1/image-index-jobs/{row['id']}"}

    def submit(self, key: str, request: ImageIndexRequest) -> dict[str, Any]:
        payload = request.model_dump(mode="json")
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.store.connection() as c, c.transaction():
            # All submission/delete/rebuild paths lock service state before the shared deck fence.
            service = c.execute("SELECT library_id FROM search.service_state WHERE id=1 FOR UPDATE").fetchone()
            if service is None or service["library_id"] not in (None, request.library_id):
                raise SearchError(409, "library_conflict", "Search belongs to another library.")
            c.execute("UPDATE search.service_state SET library_id=COALESCE(library_id,%s) WHERE id=1", (request.library_id,))
            c.execute("INSERT INTO search.decks(library_id,deck_id,requested_revision) VALUES(%s,%s,0) "
                      "ON CONFLICT DO NOTHING", (request.library_id, request.deck_id))
            fence = c.execute("SELECT deleted FROM search.decks WHERE library_id=%s AND deck_id=%s FOR UPDATE",
                              (request.library_id, request.deck_id)).fetchone()
            if fence and fence["deleted"]:
                raise SearchError(410, "deck_deleted", "This deck has a permanent deletion fence.")
            existing = c.execute("SELECT * FROM search.image_jobs WHERE idempotency_key=%s", (key,)).fetchone()
            if existing:
                if existing["payload_sha256"] != digest:
                    raise SearchError(409, "idempotency_conflict", "The image request key has different input.")
                return self.accepted(existing)
            state = c.execute("SELECT * FROM search.image_state WHERE id=1 FOR UPDATE").fetchone()
            assert state
            permitted = state["target_profile"] if state["maintenance"] else state["active_profile"]
            if permitted not in (None, request.profile_id):
                raise SearchError(409, "reindex_required", "Image profile change requires a rebuild.")
            c.execute("INSERT INTO search.image_decks(library_id,deck_id,requested_revision) VALUES(%s,%s,0) "
                      "ON CONFLICT DO NOTHING", (request.library_id, request.deck_id))
            deck = c.execute("SELECT * FROM search.image_decks WHERE library_id=%s AND deck_id=%s FOR UPDATE",
                             (request.library_id, request.deck_id)).fetchone()
            assert deck
            if (request.index_revision < deck["requested_revision"]
                    or (deck["excluded_revision"] is not None and request.index_revision <= deck["excluded_revision"])):
                raise SearchError(409, "stale_revision", "A newer image revision is requested or this revision was excluded.")
            previous = c.execute("SELECT * FROM search.image_jobs WHERE library_id=%s AND deck_id=%s "
                                 "AND index_revision=%s", (request.library_id, request.deck_id, request.index_revision)).fetchone()
            if previous:
                if previous["payload_sha256"] != digest:
                    raise SearchError(409, "revision_conflict", "Image revision has different input.")
                return self.accepted(previous)
            c.execute("UPDATE search.image_decks SET requested_revision=%s,active_revision=NULL "
                      "WHERE library_id=%s AND deck_id=%s", (request.index_revision, request.library_id, request.deck_id))
            c.execute("UPDATE search.image_jobs SET state=CASE WHEN state IN ('queued','processing') THEN 'cancelled' "
                      "ELSE state END,payload=NULL WHERE library_id=%s AND deck_id=%s AND index_revision<%s",
                      (request.library_id, request.deck_id, request.index_revision))
            c.execute("DELETE FROM search.image_vectors v USING search.image_jobs j WHERE v.job_id=j.id AND "
                      "j.library_id=%s AND j.deck_id=%s AND j.index_revision<%s",
                      (request.library_id, request.deck_id, request.index_revision))
            c.execute("UPDATE search.image_state SET active_profile=COALESCE(active_profile,%s) "
                      "WHERE id=1 AND NOT maintenance", (request.profile_id,))
            job_id = uuid4()
            total = len({a.sha256 for a in request.assets})
            c.execute("INSERT INTO search.image_jobs(id,library_id,deck_id,generation_id,source_revision,index_revision,"
                      "profile_id,idempotency_key,payload_sha256,payload,state,total_assets) "
                      "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s)",
                      (job_id, request.library_id, request.deck_id, request.generation_id, request.source_revision,
                       request.index_revision, request.profile_id, key, digest, Jsonb(payload), total))
            return self.accepted({"id": job_id, "state": "queued"})

    def status(self, job_id: UUID) -> dict[str, Any]:
        with self.store.connection() as c:
            row = c.execute("SELECT id AS job_id,library_id,deck_id,generation_id,source_revision,index_revision,"
                            "profile_id,state,completed_assets,total_assets,error FROM search.image_jobs WHERE id=%s", (job_id,)).fetchone()
        if row is None:
            raise SearchError(404, "job_not_found", "Image job was not found.")
        return row

    def claim(self, profile_id: str) -> dict[str, Any] | None:
        with self.store.connection() as c, c.transaction():
            row = c.execute("SELECT j.* FROM search.image_jobs j JOIN search.image_decks i USING(library_id,deck_id) "
                            "JOIN search.decks d USING(library_id,deck_id) WHERE j.state IN ('queued','processing') AND j.profile_id=%s "
                            "AND j.index_revision=i.requested_revision AND NOT d.deleted "
                            "ORDER BY j.updated_at,j.id FOR UPDATE OF j SKIP LOCKED LIMIT 1", (profile_id,)).fetchone()
            if row:
                c.execute("UPDATE search.image_jobs SET state='processing',updated_at=now() WHERE id=%s", (row["id"],))
            return row

    @staticmethod
    def valid(c: Any, job: dict[str, Any]) -> bool:
        row = c.execute("SELECT d.deleted,i.requested_revision,j.state,s.active_profile,s.target_profile,s.maintenance "
                        "FROM search.decks d JOIN search.image_decks i USING(library_id,deck_id) "
                        "JOIN search.image_jobs j USING(library_id,deck_id) CROSS JOIN search.image_state s "
                        "WHERE j.id=%s AND s.id=1 FOR UPDATE OF d,i,j,s", (job["id"],)).fetchone()
        return bool(row and not row["deleted"] and row["requested_revision"] == job["index_revision"]
                    and row["state"] == "processing" and
                    (row["target_profile"] if row["maintenance"] else row["active_profile"]) == job["profile_id"])

    def existing(self, job_id: UUID) -> set[str]:
        with self.store.connection() as c:
            rows = c.execute("SELECT sha256 FROM search.image_vectors WHERE job_id=%s", (job_id,)).fetchall()
        return {row["sha256"] for row in rows}

    def save_vector(self, job: dict[str, Any], checksum: str, vector: list[float]) -> bool:
        with self.store.connection() as c, c.transaction():
            c.execute("SELECT id FROM search.service_state WHERE id=1 FOR UPDATE")
            if not self.valid(c, job):
                return False
            encoded = "[" + ",".join(format(value, ".9g") for value in vector) + "]"
            c.execute("INSERT INTO search.image_vectors(job_id,sha256,profile_id,embedding) VALUES(%s,%s,%s,%s::vector) "
                      "ON CONFLICT DO NOTHING", (job["id"], checksum, job["profile_id"], encoded))
            c.execute("UPDATE search.image_jobs SET completed_assets=(SELECT count(*) FROM search.image_vectors WHERE job_id=%s),"
                      "updated_at=now() WHERE id=%s", (job["id"], job["id"]))
            return True

    def publish(self, job: dict[str, Any], request: ImageIndexRequest) -> bool:
        with self.store.connection() as c, c.transaction():
            c.execute("SELECT id FROM search.service_state WHERE id=1 FOR UPDATE")
            if not self.valid(c, job):
                return False
            found = {r["sha256"] for r in c.execute("SELECT sha256 FROM search.image_vectors WHERE job_id=%s", (job["id"],))}
            if found != {a.sha256 for a in request.assets}:
                raise SearchError(409, "incomplete_image_build", "Image build is incomplete.")
            c.execute("DELETE FROM search.image_associations WHERE job_id=%s", (job["id"],))
            c.execute("INSERT INTO search.image_associations(job_id,ordinal,sha256,asset_id,slide_number,occurrence_id,scope,role) "
                      "SELECT %s,(a.ordinality-1)::integer,a.item->>'sha256',(a.item->>'asset_id')::uuid,"
                      "(a.item->>'slide_number')::integer,a.item->>'occurrence_id',a.item->>'scope',a.item->>'role' "
                      "FROM jsonb_array_elements(%s::jsonb) WITH ORDINALITY AS a(item,ordinality)",
                      (job["id"], Jsonb([asset.model_dump(mode="json") for asset in request.assets])))
            c.execute("UPDATE search.image_jobs SET state='ready',error=NULL,updated_at=now() WHERE id=%s", (job["id"],))
            c.execute("UPDATE search.image_decks SET active_revision=%s WHERE library_id=%s AND deck_id=%s",
                      (request.index_revision, request.library_id, request.deck_id))
            # Superseded builds no longer need pixels, vectors or asset associations.
            c.execute("DELETE FROM search.image_vectors v USING search.image_jobs j WHERE v.job_id=j.id AND "
                      "j.library_id=%s AND j.deck_id=%s AND j.index_revision<>%s",
                      (request.library_id, request.deck_id, request.index_revision))
            return True

    def fail(self, job_id: UUID, code: str, retryable: bool) -> None:
        with self.store.connection() as c:
            c.execute("UPDATE search.image_jobs SET state='failed',error=%s,updated_at=now() WHERE id=%s AND state='processing'",
                      (Jsonb({"code": code, "message": "Image indexing failed. Check the local model and asset service, then retry.",
                              "retryable": retryable}), job_id))

    def retry(self, job_id: UUID, key: str) -> dict[str, Any]:
        with self.store.connection() as c, c.transaction():
            c.execute("SELECT id FROM search.service_state WHERE id=1 FOR UPDATE")
            job = c.execute("SELECT * FROM search.image_jobs WHERE id=%s", (job_id,)).fetchone()
            if not job:
                raise SearchError(404, "job_not_found", "Image job was not found.")
            row = c.execute("SELECT d.deleted,i.requested_revision,i.excluded_revision FROM search.decks d "
                            "JOIN search.image_decks i USING(library_id,deck_id) WHERE d.library_id=%s AND d.deck_id=%s "
                            "FOR UPDATE OF d,i", (job["library_id"], job["deck_id"])).fetchone()
            if row and row["deleted"]:
                raise SearchError(410, "deck_deleted", "This deck has a permanent deletion fence.")
            if (not row or row["requested_revision"] != job["index_revision"] or not job["payload"]
                    or (row["excluded_revision"] is not None and job["index_revision"] <= row["excluded_revision"])):
                raise SearchError(409, "stale_revision", "This image build was superseded or excluded.")
            existing = c.execute("SELECT id FROM search.image_jobs WHERE retry_keys @> %s::jsonb", (json.dumps([key]),)).fetchone()
            if existing and existing["id"] != job_id:
                raise SearchError(409, "idempotency_conflict", "Retry key belongs to a different job.")
            state = c.execute("SELECT active_profile,target_profile,maintenance FROM search.image_state WHERE id=1").fetchone()
            if not state or (state["target_profile"] if state["maintenance"] else state["active_profile"]) != job["profile_id"]:
                raise SearchError(409, "profile_conflict", "This job belongs to an inactive image profile.")
            if key in job["retry_keys"]:
                return self.accepted(job)
            if job["state"] != "failed" or not job["error"].get("retryable"):
                raise SearchError(409, "not_retryable", "This image job cannot be retried.")
            c.execute("UPDATE search.image_jobs SET state='queued',error=NULL,retry_keys=retry_keys || %s::jsonb,updated_at=now() "
                      "WHERE id=%s", (json.dumps([key]), job_id))
            return self.accepted({"id": job_id, "state": "queued"})

    def search(self, request: ImageQuery, vector: list[float], deadline: float) -> list[dict[str, Any]]:
        encoded = "[" + ",".join(format(value, ".9g") for value in vector) + "]"
        with self.store.connection(deadline=deadline) as c, c.transaction():
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            state = c.execute("SELECT i.*,s.library_id FROM search.image_state i CROSS JOIN search.service_state s "
                              "WHERE i.id=1 AND s.id=1").fetchone()
            if not state or state["library_id"] not in (None, request.library_id):
                raise SearchError(409, "library_conflict", "Search belongs to another library.")
            if state["maintenance"] or state["active_profile"] not in (None, request.profile_id):
                raise SearchError(503, "image_reindex_required", "Image search is paused for profile maintenance.", True)
            remaining = max(1, int((deadline - time.monotonic()) * 1000))
            c.execute("SELECT set_config('statement_timeout',%s,true)", (str(remaining),))
            params: list[Any] = [encoded, request.library_id, request.profile_id, request.scope]
            deck_filter = ""
            if request.deck_id:
                deck_filter = " AND j.deck_id=%s"
                params.append(request.deck_id)
            params.extend([request.limit + 1, request.candidate_offset])
            return c.execute("SELECT j.deck_id,j.generation_id,j.index_revision,a.asset_id,a.sha256,a.slide_number,"
                             "a.occurrence_id,a.scope,a.role,v.embedding <=> %s::vector AS distance "
                             "FROM search.image_jobs j JOIN search.image_decks i USING(library_id,deck_id) "
                             "JOIN search.decks d USING(library_id,deck_id) JOIN search.image_associations a ON a.job_id=j.id "
                             "JOIN search.image_vectors v ON v.job_id=j.id AND v.sha256=a.sha256 "
                             "CROSS JOIN search.image_state s WHERE j.library_id=%s AND j.profile_id=%s AND a.scope=%s "
                             "AND j.state='ready' AND j.index_revision=i.active_revision AND j.index_revision=i.requested_revision "
                             "AND NOT d.deleted AND NOT s.maintenance AND j.profile_id=s.active_profile" + deck_filter +
                             " ORDER BY distance,j.deck_id,a.slide_number,a.asset_id,a.ordinal LIMIT %s OFFSET %s", params).fetchall()

    def reindex(self, request: ReindexRequest, activation: ReindexActivation | None = None) -> dict[str, Any]:
        with self.store.connection() as c, c.transaction():
            service = c.execute("SELECT library_id FROM search.service_state WHERE id=1 FOR UPDATE").fetchone()
            if not service or service["library_id"] not in (None, request.library_id):
                raise SearchError(409, "library_conflict", "Search belongs to another library.")
            c.execute("UPDATE search.service_state SET library_id=COALESCE(library_id,%s) WHERE id=1", (request.library_id,))
            state = c.execute("SELECT * FROM search.image_state WHERE id=1 FOR UPDATE").fetchone()
            existing = c.execute("SELECT * FROM search.image_reindexes WHERE id=%s", (request.operation_id,)).fetchone()
            if existing and (existing["library_id"] != request.library_id or existing["profile_id"] != request.profile_id):
                raise SearchError(409, "reindex_conflict", "Image rebuild identity differs.")
            result = {**request.model_dump(), "state": "complete" if existing and existing["completed"] else "building"}
            if existing and existing["completed"]:
                return result
            if activation is None:
                if state and state["maintenance"] and state["operation_id"] != request.operation_id:
                    raise SearchError(409, "reindex_in_progress", "An image rebuild is already running.")
                c.execute("INSERT INTO search.image_reindexes(id,library_id,profile_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                          (request.operation_id, request.library_id, request.profile_id))
                c.execute("UPDATE search.image_state SET maintenance=TRUE,target_profile=%s,operation_id=%s WHERE id=1",
                          (request.profile_id, request.operation_id))
                c.execute("UPDATE search.image_jobs SET state='cancelled',payload=NULL WHERE profile_id<>%s "
                          "AND state IN ('queued','processing')", (request.profile_id,))
                return result
            if not state or state["operation_id"] != request.operation_id or state["target_profile"] != request.profile_id:
                raise SearchError(409, "reindex_conflict", "Image rebuild was not begun.")
            rows = c.execute("SELECT i.*,j.profile_id,j.state AS job_state,d.deleted FROM search.image_decks i "
                             "JOIN search.decks d USING(library_id,deck_id) LEFT JOIN search.image_jobs j ON j.library_id=i.library_id "
                             "AND j.deck_id=i.deck_id AND j.index_revision=i.requested_revision WHERE i.library_id=%s AND NOT d.deleted",
                             (request.library_id,)).fetchall()
            expected = activation.ready | activation.excluded
            found = {r["deck_id"] for r in rows}
            if (activation.ready.keys() & activation.excluded.keys() or not activation.ready.keys() <= found
                    or not found <= expected.keys()):
                raise SearchError(409, "reindex_incomplete", "Image rebuild cohort differs from the current library.", True)
            for row in rows:
                deck_id = row["deck_id"]
                if deck_id in activation.ready:
                    valid = (row["active_revision"] == row["requested_revision"] == expected[deck_id]
                             and row["job_state"] == "ready" and row["profile_id"] == request.profile_id)
                else:
                    valid = (row["requested_revision"] < expected[deck_id] or
                             (row["requested_revision"] == expected[deck_id] and row["job_state"] == "failed"))
                if not valid:
                    raise SearchError(409, "reindex_incomplete", "A current image revision is not settled.", True)
            for deck_id, revision in activation.excluded.items():
                c.execute("INSERT INTO search.decks(library_id,deck_id,requested_revision) VALUES(%s,%s,0) ON CONFLICT DO NOTHING",
                          (request.library_id, deck_id))
                fence = c.execute("SELECT deleted FROM search.decks WHERE library_id=%s AND deck_id=%s FOR UPDATE",
                                  (request.library_id, deck_id)).fetchone()
                if fence and fence["deleted"]:
                    raise SearchError(409, "reindex_incomplete", "A deleted deck cannot be included in an image rebuild.", True)
                c.execute("INSERT INTO search.image_decks(library_id,deck_id,requested_revision,excluded_revision) "
                          "VALUES(%s,%s,%s,%s) ON CONFLICT(library_id,deck_id) DO UPDATE SET "
                          "requested_revision=EXCLUDED.requested_revision,excluded_revision=EXCLUDED.excluded_revision,active_revision=NULL",
                          (request.library_id, deck_id, revision, revision))
                c.execute("UPDATE search.image_jobs SET payload=NULL,state=CASE WHEN state IN ('queued','processing') "
                          "THEN 'cancelled' ELSE state END WHERE library_id=%s AND deck_id=%s AND index_revision<=%s",
                          (request.library_id, deck_id, revision))
            c.execute("UPDATE search.image_state SET active_profile=target_profile,maintenance=FALSE WHERE id=1")
            c.execute("UPDATE search.image_reindexes SET completed=TRUE WHERE id=%s", (request.operation_id,))
            c.execute("DELETE FROM search.image_vectors v USING search.image_jobs j WHERE v.job_id=j.id AND "
                      "j.library_id=%s AND (j.profile_id<>%s OR j.deck_id=ANY(%s::uuid[]))",
                      (request.library_id, request.profile_id, list(activation.excluded)))
            result["state"] = "complete"
            return result
