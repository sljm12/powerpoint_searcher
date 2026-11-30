# Image search implementation verification — 2026-11-26

Graphics and Slide images are implemented across Search, Library, gateway and frontend on `feature/image-search`. The owner authorized continuing implementation before model qualification. Image search remains disabled by default; representative retrieval acceptance and hardware/capacity qualification remain release gates.

## Running system

Verification used the PostgreSQL server described by the local setup, with a newly created disposable Search database. The original running application's database, data root, configuration and processes were preserved. After verification, synthetic decks were deleted through Library, downstream cleanup completed, and the temporary stack, disposable database and credentials were removed. Updated services ran separately: Library `8510`, gateway `8511`, Search `8512`, and a deterministic local text-embedding fixture `8513`. Extraction used the existing ready service at `8501`. Image inference used the provisioned real vLLM 0.23.0 CPU SigLIP 2 Base 224 endpoint at `8765`, with its existing pinned profile and weights. No slide data was sent to the configured cloud text endpoint during these checks; the isolated text client used only the local fixture. A deterministic text model tests continued API availability, not text relevance or GPU coexistence.

The sanitized PowerPoint fixture contained the existing generated blue rocket and blue airplane PNGs on separate image-only slides. Native slide text was empty; the successful query `blue rocket icon` therefore did not match native text. The fixture was authored using Extraction's installed python-pptx environment and then uploaded through the Library HTTP API. Test orchestration did not read extraction storage or bypass service APIs.

## Observable results

- [Final HTTP workflow](image-search/workflow.json): keyed upload replay, both scopes, exact manifest/occurrence association, authenticated preview/download SHA-256 checks, unchanged original-deck checksum, replacement, stale asset revocation, deletion racing another reprocess, immediate search revocation and eventual cleanup completion. Graphics returned four distinct eligible assets; Slide images returned two previews. The checker accepts the existing 410 response for a deleted manifest as well as 404.
- [Model outage and recovery](image-search/recovery.json): a stopped real image endpoint caused retryable HTTP 503 rather than successful empty results; text query still returned 200; indexing failed visibly and became ready after endpoint restart and replay-safe keyed retry.
- [Backfill](image-search/backfill.json): a deck was extracted with image dispatch disabled. After restarting with dispatch enabled, it became image-ready without changing its extraction generation.
- [Profile rebuild](image-search/rebuild.json): changed the pinned transparency background to produce a new profile fingerprint. Image queries returned 503 during maintenance while text queries returned 200. Keyed rebuild replay retained the operation; target-profile builds activated and returned results. PostgreSQL tests additionally verify old vectors are retired and exclusions fence late submissions, including exclusions before Search accepted a job.
- [Authenticated Chromium workflow](image-search/browser.json), [screenshot](image-search/browser.png): signed in through the actual gateway, searched both scopes, loaded session-authenticated previews, ranked the rocket slide first, opened and focused the exact source occurrence, closed with Escape, and returned to the search controls. Frontend browser fixtures additionally check the deck filter, crop warnings, downloads, stale responses, URL cleanup and gallery regressions.

The first browser attempt correctly reported a model dependency error after the temporary restarted model's parent test process exited. The model was relaunched in a managed execution session and the browser check then passed. This was test-process lifetime, not a masked application failure. An initial checker assertion expected 404 after deletion; it was corrected to accept Library's existing 410 semantics.

## Automated checks

| Module | Verification |
| --- | --- |
| Search | `uv run --locked --project services/search pytest services/search/tests -q` with `SEARCH_REINDEX_VALIDATION_DSN`: **43 passed**. Random schemas roll back; the running verification library binding was preserved. |
| Library | `uv run --locked --extra postgres --project services/library pytest services/library/tests -q` with `LIBRARY_TEST_POSTGRES_DSN`: **47 passed**, SQLite and disposable PostgreSQL databases. |
| Gateway | `uv run --locked --project services/web-gateway pytest services/web-gateway/tests -q`: **1 passed**. Mypy source check passed. |
| Frontend | Strict TypeScript, **13 client tests**, production build and Chromium search/gallery fixtures passed. |
| Static checks | Search Ruff and strict mypy source/harness/evaluation scripts passed. Library Ruff and strict mypy source/workflow checker passed. Git diff whitespace and new local document links checked. |

Gateway Ruff also reports four pre-existing style findings in its entrypoint, imports, broad JSON-error catch, and test imports; the gateway behavior change only rejects internal routes from the SPA fallback. FastAPI's existing httpx TestClient deprecation warning is unchanged. The first PostgreSQL Library test invocation omitted its optional driver extra; rerunning with documented `--extra postgres` passed all cases.

## Scope and limits

Implementation includes durable image jobs, safe raster/model boundaries, exact scoped cosine retrieval, current-generation validation, independent progress and retry, backfill, image-only profile rebuild, shared permanent deletion fencing and browser reuse. Text and image models need not be GPU-resident together; this CPU run does not validate target GPU scheduling.

No 100-deck/2,000-slide workload, representative caption/OCR comparison, target GPU memory test, externally blocked-network run, or coordinated backup/restore drill was completed. The owner has not accepted release search quality. These remain unchecked plan gates; synthetic success is not representative quality evidence.

For deployment, apply Search migration v4, configure the image profile and dedicated read credential, then enable Library image dispatch. Keep extended Search deletion cleanup deployed when disabling image search. See [Search configuration](../../search/README.md#optional-production-image-indexing), [Library configuration](../README.md#local-image-search) and the [feature plan](../../../docs/plans/image-search-implementation.md).
