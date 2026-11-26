# Search service API

All routes except `GET /health` require `Authorization: Bearer <SEARCH_TOKEN>`. The service returns JSON and does not log query or slide text. Request sizes and text fields are bounded by the Pydantic request models and the configured tokenizer limits.

| Route | Request | Success | Errors |
| --- | --- | --- | --- |
| `GET /health` | None | `200` with `live`, `ready`, and a safe error code | Always responds while the process is alive |
| `GET /v1/policy` | None | `200` with active profile, model label, processing location, and content disclosure | `401`, `503` |
| `POST /v1/index-jobs` | `Idempotency-Key`; library, deck, generation, source and index revisions, profile, ordered slide text | `202` with job ID and status URL | `400`, `401`, `409`, `410`, `413`, `503` |
| `GET /v1/index-jobs/{job_id}` | None | `200` with state, segment progress, eligible/searchable/blank/hidden slide counts, warnings, and safe error | `401`, `404`, `503` |
| `POST /v1/index-jobs/{job_id}/retry` | `Idempotency-Key` | `202` with the existing job ID | `401`, `404`, `409`, `410`, `503` |
| `POST /v1/search` | Library, active profile, query, optional deck, result limit and continuation offset | `200` with ranked deck groups and slide evidence | `400`, `401`, `409`, `413`, `503`, `504` |
| `POST /v1/reindex/begin` | JSON with `library_id`, `operation_id`, and the configured `profile_id` | `200` with the same identity and state `building` or `complete` | `400`, `401`, `409`, `503` |
| `POST /v1/reindex/activate` | Rebuild identity plus `ready` and `excluded` maps from deck UUID to index revision | `200` with the same identity and state `complete` | `400`, `401`, `409`, `503` |
| `DELETE /v1/decks/{deck_id}?library_id={uuid}` | Library identity | `200` after the permanent fence and derivative cleanup commit | `401`, `503` |

Index retries preserve the original snapshot, profile, and index revision. A repeated key and identical payload returns the same job. A repeated key with different input returns `409`. A later revision supersedes older work. A permanent deletion fence rejects later submissions, including submissions for UUIDs not previously indexed.

Search responses label `mode` as `hybrid` or `lexical`, set `degraded` when embedding inference failed, and return eligible, searchable, blank, and hidden slide counts. Each slide result includes its generation and index revision, ranked score kind, matching path, native or notes channel, plain-text snippet, and extraction warning metadata. Scores are ranking values, not confidence estimates. The library must validate every identity against current metadata and create asset URLs itself.

Search policy reports `maintenance` while a rebuild runs or when the loaded configuration differs from the active profile. During maintenance, query returns `503 reindex_required` and the worker accepts the staged profile. Activation atomically switches the profile after verifying every current deck is ready at the stated revision or explicitly excluded. A deletion fence takes precedence over an index submission or an exclusion. Replaying a completed rebuild returns its terminal state without reopening maintenance.

Search errors use `{ "error": { "code": "...", "message": "...", "retryable": false } }`. Database failures return `503`; they never become an empty success. A query that exceeds the overall search deadline returns retryable `504 search_timeout`. Query inference failures return labelled lexical results only after a corpus profile is ready. Invalid model identity, invalid vector shape, and unsafe configuration never publish an index.

## Image indexing and retrieval

Image operations use the same Search service bearer token; image asset pulls use a distinct read-only Library credential. All image endpoints return 503 when image configuration is absent or invalid, except policy which reports `not_configured` or `unavailable`. Image configuration failure does not prevent text search. The [version 1 contract](../../docs/contracts/image-search-v1.md) defines the full request/result fields and corresponding Library routes.

| Route | Success | Contract |
| --- | --- | --- |
| `GET /v1/image-policy` | 200 | State, profile ID, model, image-only maintenance, local processing disclosure |
| `POST /v1/image-index-jobs` | 202 | Idempotency-Key; immutable manifest identities and bounded eligible asset metadata |
| `GET /v1/image-index-jobs/{job_id}` | 200 | Identity, queued/processing/ready/failed/cancelled state, completed/total unique raster counts and safe error |
| `POST /v1/image-index-jobs/{job_id}/retry` | 202 | Idempotency-Key; retains original job ID, profile, revision and input |
| `POST /v1/image-search` | 200 | Scoped candidates, exact cosine distance, query ID and next offset |
| `POST /v1/image-reindex/begin` | 200 | Existing rebuild identity `{library_id,operation_id,profile_id}`; state `building` or `complete` |
| `POST /v1/image-reindex/activate` | 200 | Rebuild identity and ready/excluded revision maps; atomic image profile activation |

Only Library should call these private service endpoints. Rebuild authorization for an operator is enforced by Library's separate administrator credential; Search's service credential must never reach the browser. Requests/results are bounded by the existing 8 MiB transport limit. Image index requests permit at most 20,000 unique slide/occurrence/scope/asset associations, raster bytes at most 32 MiB (and the profile's lower bound), slide numbers 1..100, and SHA-256 identities. Only PNG and JPEG are accepted. Asset IDs are UUIDs. Graphic associations require an occurrence ID; slide images require a slide-preview role and no occurrence. Same checksum can have many associations, but is encoded once per build. Zero selected assets publish a ready zero-count build.

Keys follow `[A-Za-z0-9_.:-]{1,128}`. Identical key/input returns the original job; changed input returns 409. Conflicting input at a previously used deck image revision returns 409. Superseded revisions cannot publish or retry. Deleted UUIDs reject every later submission/retry with 410, including UUIDs with no text jobs. The existing deck DELETE transaction cancels image work, erases payloads/vectors/associations and revokes the image active pointer even if image dispatch is disabled. Minimal job identities remain for terminal status; no pixels are stored in durable jobs.

Image revisions and active pointers are independent of text revisions. Image work is staged until all selected checksums and associations are verified. A single transaction publishes the complete build under the shared deck deletion fence and image profile state. A newer image revision invalidates the previous build and deletes its vectors. Recovery resumes queued/interrupted work using already verified vectors. Byte-integrity/decode failures fail a build; no partially indexed success is returned.

Image queries permit nonblank text up to 2,000 characters (also subject to the model's token bound), a graphics/slide_images scope, optional deck UUID, limit 1..100 and candidate offset 0..20,000. Results include deck/generation/image-revision/asset/occurrence identity, scope, role, checksum and cosine distance. Ranking filters the current complete image revision, active profile, library and deck before sorting, with deterministic source tie-breakers. Library must validate candidates against its current manifest and fence before deduplicating checksums and exposing authenticated URLs.

Continuation sends the same query/library/profile/scope/deck plus returned `query_id` and `candidate_offset`; it reuses the embedding and the original query deadline. A bounded 128-entry in-memory cache lasts only for the overall query deadline. Changed or expired continuation returns retryable 409 `query_expired`. Restart invalidates continuation IDs. The query budget covers inference, database work and subsequent refills. A timeout returns 504; model or database failure returns 503, never a successful empty result. Query cache contains no pixels and is cleared on process shutdown or profile maintenance.

Image profile rebuild pauses only image queries. Submissions accept the staged profile during maintenance. Activation verifies every nondeleted image deck is ready at its stated current revision or explicitly excluded after failure. Exclusions can fence a failed Library revision that was never accepted by Search; they may advance the image revision but cannot override a deletion fence. Excluded revisions are fenced against retries and late submissions. Old profiles and excluded vectors are retired on activation. Replaying a completed rebuild never reopens maintenance. Text query, indexing and maintenance state remain independent.
