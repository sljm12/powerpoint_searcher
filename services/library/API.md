# Library HTTP API v1

Content routes require `Authorization: Bearer <LIBRARY_TOKEN>`. `/health` is public and reports ready only while the worker runs and the selected database responds. Authentication precedes request-body reads. Responses use `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and a UUID `X-Request-ID`. Public OpenAPI routes are disabled. `create_app(...).openapi()` remains available for local contract checks.

| Method and path | Request | Success |
| --- | --- | --- |
| `GET /v1/policy` | None | 200 notes policy and sanitized search readiness, model, location, and disclosure |
| `GET /health` | None | 200 `{"ready": true}` when the worker and database are available; otherwise `{"ready": false}` |
| `POST /v1/decks` | Multipart `file` exactly once; `Idempotency-Key` header | 202 `Accepted` |
| `GET /v1/decks` | None | 200 array of active `Deck` records, newest first |
| `GET /v1/deletions` | None | 200 minimal deletion fence records, newest first |
| `GET /v1/decks/{deck_id}` | None | 200 `Deck`, including deletion state |
| `POST /v1/search` | JSON `{query, deck_id?, limit?, offset?}` | 200 ranked current-generation slide groups |
| `POST /v1/search/reindex` | Empty body, `Idempotency-Key`, and `X-Search-Admin-Token` | 202 durable `SearchReindex` for the configured profile |
| `GET /v1/search/reindex/{operation_id}` | `X-Search-Admin-Token` | 200 `SearchReindex` status |
| `PUT /v1/search/reindex/{operation_id}/excluded/{deck_id}` | Empty body and `X-Search-Admin-Token` | 200 `SearchReindex` with the failed deck revision recorded |
| `POST /v1/decks/{deck_id}/search/retry` | Empty body and `Idempotency-Key` | 200 durable search retry status, when the failed job is retryable |
| `GET /v1/operations/{operation_id}` | None | 200 stable `Operation` record |
| `POST /v1/decks/{deck_id}/retry` | Empty body; `Idempotency-Key` header | 202 `Accepted` |
| `POST /v1/decks/{deck_id}/reprocess` | Empty body; `Idempotency-Key` header | 202 `Accepted` |
| `GET /v1/decks/{deck_id}/manifest` | Optional UUID `generation` query | 200 validated extraction `Manifest` snapshot |
| `GET /v1/decks/{deck_id}/original` | None | 200 canonical `.pptx` bytes |
| `GET /v1/decks/{deck_id}/generations/{generation_id}/assets/{asset_id}` | None | 200 authenticated asset bytes |
| `DELETE /v1/decks/{deck_id}` | None | 202 `Accepted` for durable cleanup or a deletion fence for an unknown UUID |
| `GET /v1/decks/{deck_id}/deletion` | None | 200 `Deck` in `deleting` or `deleted` state |

All identifiers are UUIDs. Keys contain 1 to 128 ASCII letters, digits, underscore, period, colon, or hyphen. Upload filenames must end in `.pptx`. Both slash styles are stripped to their basename. Empty files, control characters, and names longer than 255 characters are rejected. Extraction validates the actual OOXML content asynchronously; a library upload acknowledgment does not certify valid presentation content.

## Accepted work and status

`Accepted` contains `deck_id`, `operation_id`, `status_url`, and `operation_url`. Mutation responses retain stable operation identifiers. Repeating a keyed upload with identical filename and bytes returns the original accepted operation. Reusing its key with different input returns 409. Retry and reprocess keys bind the action and deck. A repeated key returns its original operation, even after a newer one exists. Keys are global within this library.

`Deck` contains `deck_id`, nullable `filename`, nullable `source_sha256`, nullable `byte_length`, `source_revision`, `state`, `operation_id`, nullable `generation_id`, `completed_slides`, `total_slides`, `stage`, nullable `error`, `warnings`, `status_url`, nullable `manifest_url`, nullable `original_url`, `updated_at`, and nullable `search` status. Search status distinguishes `not_configured`, `queued`, `processing`, `ready`, `failed`, and `deleting`, and reports independent source and index revisions, generation, profile, job, progress, warnings, and a safe error.

States are `queued`, `processing`, `extracted`, `failed`, `deleting`, and `deleted`. `extracted` means that a complete extraction generation is available. It does not mean searchable indexing has finished. Poll deck or operation status once per second, then back off for long work. Partial processing cannot publish a manifest.

`Operation` contains `operation_id`, `deck_id`, `kind` of `extract`, `retry`, or `delete`, `state` of `pending`, `processing`, `succeeded`, `failed`, or `cancelled`, `phase`, `source_revision`, progress counts, `stage`, `error`, `warnings`, timestamps, and its `status_url`. Previously accepted operation IDs remain observable after supersession.

`GET /v1/policy` reports the authenticated deployment-wide `LIBRARY_INCLUDE_NOTES` setting and sanitized text-search policy. Search configuration requires both `LIBRARY_SEARCH_URL` and `LIBRARY_SEARCH_TOKEN`. The search token stays in the library process. The policy identifies the selected model and processing location, explains which text leaves the library, and reports `search.maintenance` when the configured profile is waiting for activation or a rebuild is running. Uploads and reprocessing capture the notes setting when accepted. Retrying an operation keeps its captured value. The frontend reads this route before upload and search.

`POST /v1/search` accepts query text in the JSON body, an optional `deck_id`, a `limit` from 1 to 100, and a nonnegative `offset`. Each result must match a published manifest, the current index revision, and the active profile. The library creates preview routes from the published manifest. During profile maintenance this route returns retryable HTTP 503 with code `reindex_required`. The browser keeps query text in memory and sends it in the request body.

Retry accepts only the current failed operation with `error.retryable=true`. It preserves the revision. A failed extraction job uses extraction's keyed retry endpoint. A transport failure resumes the same recorded submission or polling request, so an uncertain response cannot duplicate attempts. Reprocessing increments the revision and submits the same immutable original with a new stable request key. Both operations retain the previous complete generation until a replacement is validated.

## Search profile rebuilds

All three rebuild routes require the library bearer credential and a separate `X-Search-Admin-Token` matching `LIBRARY_SEARCH_ADMIN_TOKEN`. Configure that token only for operators. The regular library credential by itself receives HTTP 403. The search service determines the target profile from its configuration. The start request accepts an empty body.

`SearchReindex` contains the UUID `operation_id`, target `profile_id`, `state`, an `excluded` object mapping deck UUIDs to their failed index revisions, and a nullable sanitized `error`. The states are `queued` while the library is waiting to begin the rebuild at the search service, `building` while it prepares and verifies current deck revisions, and `complete` after activation. The same idempotency key and target profile return the original operation. A conflicting key or another active rebuild returns 409. Poll the operation and individual deck statuses for progress.

Retry a retryable failed job through the deck's search retry route. An operator can explicitly exclude a failed job for the target profile while the rebuild is building. An exclusion applies to that index revision. A replacement manifest with a newer index revision must be reconciled separately. The library waits for current published manifests and pending search deletions before completing the rebuild. It resumes unfinished operations after restart.

## Manifests and downloads

The manifest follows [extraction API v1](../powerpoint-extraction/API.md). The library independently validates its schema, deck, revision, generation, source checksum, safe filename, slide notes, asset references, rendition roles, and warning references before publication. It rejects a completed new operation when the manifest's notes states do not match the captured policy. A missing or null notes value remains valid in a historical manifest and means unknown. `canonical_original_reference` becomes the library original-download route. Every asset `download_url` becomes a generation-bound library route. Extraction service credentials and private paths are absent.

One response describes one complete generation. An old generation selector returns 404 after library replacement. Extraction can retire an old generation just before library status updates, so an old asset download may return a conflict. Refresh the complete deck and manifest in that case. Do not combine old text and new images.

Downloads return attachments with a UTF-8 safe filename, media type, byte length, and quoted SHA-256 ETag. Graphic filenames include source filename, slide number, export role, and opaque asset ID. Original bytes match the upload checksum. Asset bytes are bounded and checked against their manifest length, media type, ETag, and SHA-256. The library rechecks its deletion and generation fence after receiving upstream bytes and before returning them. Bytes already authorized for an HTTP response can finish transmission after deletion begins.

Assets retain `slide_preview`, `original_picture`, `isolated_render`, `group_render`, and `contextual_crop` roles. Original embedded pictures and rendered versions are separate assets. A contextual crop must be labelled as a slide crop and show its warning before download. It can contain background and overlapping objects. Unsafe original formats, including SVG, are attachments and must not be inserted as inline page content.

## Deletion and recovery

Deletion first commits a permanent fence, revokes manifest and download access, cancels unfinished library operations, and hides the deck from listing. Cleanup removes the canonical original independently of extraction availability, then repeats extraction deletion until it reports complete. Startup resumes unfinished operations. A late worker response cannot change a fenced deck or publish a stale revision.

Repeated deletion returns the same accepted deletion operation. Deleting an unknown UUID creates a minimal fence and asks extraction to delete that UUID, so a post-snapshot deletion can be safely replayed after restoring an older backup. Deleted UUIDs cannot be reused. The fence transaction removes filenames, checksums, manifests, remote job records, and warnings from metadata. Cleanup removes original bytes. Minimal identity, deletion-fence, and operation status records remain. Upload-key replay against a deleted deck returns 410. Backups have separate administrator retention as described in the README.

`GET /v1/deletions` returns only `deck_id`, `state`, `operation_id`, and `updated_at`. It returns no filename, checksum, slide text, or asset reference. Export this list with each backup so a newer deletion can be replayed after restoring an older snapshot.

## Errors and limits

Errors have this shape:

```json
{"error":{"code":"extraction_unavailable","message":"Cannot reach extraction. Check its URL, readiness, and service token, then retry.","retryable":true,"stage":null},"request_id":"00000000-0000-0000-0000-000000000000"}
```

| Status | Meaning |
| --- | --- |
| 400 | Malformed UUID, key, fields, filename, query, body, or body timeout |
| 401 | Missing or incorrect library token |
| 403 | Missing or incorrect search administrator credential |
| 404 | Unknown deck, operation, asset, manifest, or generation |
| 409 | Conflicting request key, invalid retry, revision limit, or stale upstream asset |
| 410 | Deleted deck identity |
| 413 | Complete request or uploaded file exceeds its configured limit |
| 415 | Unsupported upload format |
| 422 | Empty upload |
| 503 | Canonical original unavailable, temporary upstream download failure, invalid persisted metadata, or library storage unavailable |

Accepted processing failures appear in a 200 status response with a safe structured error. `invalid_notes` tells the caller to correct and upload the source presentation again. No traceback, credentials, internal endpoint, private path, or slide text appears in errors. Five consecutive transient processing failures exhaust automatic retries and leave a retryable failed operation. An extraction 429 keeps work queued and waits for capacity with capped backoff. Delete operations retain their fence and retry cleanup indefinitely with capped backoff. Default limits and timeout values are in the README.

Database errors use HTTP 503 with code `storage_unavailable` and a restart instruction. The service does not replay a mutation after a connection loss because PostgreSQL may have committed it before the response was lost. Repeat the request with its original idempotency key after restart, or poll the operation URL returned by the original request. Storage credentials and connection details never appear in HTTP responses.

`LIBRARY_DB_BACKEND` selects `sqlite` or `postgresql` at startup and defaults to `sqlite`. `LIBRARY_POSTGRES_DSN` is required only for PostgreSQL and is not part of the HTTP API. Both backends keep originals, incoming uploads, the root marker, and the owner lock under `LIBRARY_DATA_DIR`. See the [library README](README.md#use-postgresql) for setup and transfer commands.

## Image search

Image search is independently enabled with `LIBRARY_IMAGE_SEARCH_ENABLED=true`. It uses the existing Search service URL and bearer token plus a distinct `LIBRARY_IMAGE_READ_TOKEN` for Search's raster pulls. The read token cannot authorize public routes; the Library bearer cannot authorize internal image reads. The gateway never proxies the `/internal/` route.

| Route | Request | Success |
| --- | --- | --- |
| `POST /v1/image-search` | `{query,scope,deck_id?,limit?}`; scope `graphics` or `slide_images`, nonblank query at most 2,000 characters, limit 1–100 | 200 `{profile_id,matches,coverage}` |
| `POST /v1/decks/{deck_id}/image-search/retry` | Empty body and `Idempotency-Key` | 200 independent image status |
| `POST /v1/image-search/reindex` | Empty body, `Idempotency-Key`, `X-Search-Admin-Token` | 202 durable image rebuild |
| `GET /v1/image-search/reindex/{operation_id}` | `X-Search-Admin-Token` | 200 image rebuild status |
| `PUT /v1/image-search/reindex/{operation_id}/excluded/{deck_id}` | Empty body, `X-Search-Admin-Token` | 200 rebuild with failed image revision excluded |
| `GET /internal/v1/image-index/decks/{deck_id}/generations/{generation_id}/assets/{asset_id}` | Dedicated read bearer token | 200 bounded, integrity-verified current eligible raster bytes |

Public image matches contain deck, generation, image index revision, asset UUID and SHA-256, one-based slide number, nullable occurrence ID, scope, rendition role, cosine distance, filename, media type, preview/download routes, and warnings containing code/message. Distances are ranking values. Library verifies each candidate against its current ready image revision and exact eligible manifest association before collapsing checksum duplicates. It refills stale pages under one overall deadline and rechecks current generations after refill. Coverage reports current `ready_decks` and `total_decks` independently of slide-text readiness. Model failures never become successful empty image results.

`GET /v1/policy` adds `image_search` policy with readiness, configured model/profile, local processing disclosure and image-only maintenance. `Deck.image_search` is nullable for old records and contains state (`queued`, `processing`, `ready`, `failed`, `deleting`, or `not_configured`), source/image index revisions, generation/profile/job identity, `completed_assets`, `total_assets`, and nullable safe error. Queuing image work happens in the manifest-publication transaction. Backfill queues current manifests once; retry preserves the accepted snapshot. A manifest with no eligible assets reaches ready at zero total. Replacement revokes old-generation hits and reads immediately; failed extraction retains the last published manifest.

Image query errors include 400 invalid input, 409 profile/input conflict, 413 bounds, retryable 503 dependency/maintenance or disabled configuration, and retryable 504 deadline. Internal reads return 401 for a wrong credential, 404 for stale/unknown/ineligible assets, and 410 for deleted decks. Errors retain the existing safe envelope. Indexing failures are exposed through independent deck image status and keyed retry.

Image rebuild uses the text rebuild's operator credential with a separate durable operation and maintenance state. Repeated start keys return the same operation. Current published generations must be ready for the target profile or explicitly excluded at their failed revision. Replacement generations are reconciled independently. Text search remains available. Deletion uses the existing durable Search cleanup and waits until both indexes are cleaned, including after image dispatch is disabled.
