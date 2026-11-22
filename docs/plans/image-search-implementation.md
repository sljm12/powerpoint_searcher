# Image search implementation plan

Status — Planning only. Begin execution after the design checkpoint is approved and implementation is requested.

Deliver text queries in **Graphics** and **Slide images**. A team member can preview and download the matched asset and open its exact source slide or graphic. Existing decks become searchable from their published manifests. Image indexing exposes its own progress and retry. Deletion revokes results and assets immediately and completes after both search indexes are cleaned.

Follow the [image search design](image-search.md) and the [project constitution](../constitution.md). No constitutional exception is needed. This plan follows the feature design’s direct-embedding evaluation ahead of the caption-first sequence in the [preliminary design](../design_doc.md). It uses the existing Search PostgreSQL database and pgvector, Library metadata in either supported backend, and the current Extraction API. The release slice uses exact cosine ranking and a bounded results page.

Run the phases in order. Check off a task when its evidence is recorded. Revisit downstream tasks if the model evaluation changes the proposed retrieval path.

## 1. Qualify the model and define acceptance

Use the [folder-based image search harness plan](image-search-harness.md) for the direct-embedding probe and reusable local snapshots.

**Input.** Recommended retrieval approach and existing extraction fixtures and text-search evaluation.

- [ ] Build an owner-approved sanitized corpus with development and held-out splits by deck. Label relevant graphic assets and source slides, equivalent duplicates, and similar-looking distractors. Include photos, icons, groups, contextual crops, dense diagrams, screenshot text, and image-only slides. Include English, Spanish, and Simplified Chinese where applicable and queries whose terms are absent from native text.
- [ ] Verify current pgvector and model-serving documentation through the project's Context7 workflow. Pin the candidate server, model, and tokenizer revisions. Record license, preprocessing and transparent background, text padding, dimensions, normalization, and input limits in the profile.
- [ ] Probe image and text inference against the same local OpenAI-compatible endpoint. Verify returned model identity and vector shape and that a known match ranks above a distractor. Exercise mismatched dimensions and unavailable inference. Use only sanitized fixture input for development.
- [ ] Compare SigLIP 2 with local per-asset captions plus OCR on the same assets and use existing slide-text results as a slide-level control. Record Recall@5 and MRR@10 by scope and query type, with failures and timeouts included. If dense-slide misses are material, test the stronger bounded model identified in the design.
- [ ] Record the representative asset count, cold and warm latency, indexing throughput, and peak VRAM and RAM. Test on the target class of machine with at least 8 GB VRAM and confirm the visual and text models can be placed or scheduled without requiring simultaneous GPU residency. Agree on quality and latency gates after reviewing development baselines, then apply them to the held-out evaluation.

**Exit.** Record the selected local profile, reproducible probe, and scored comparison. If no candidate meets the agreed gates, revisit the retrieval design before committing production schema or API code. Evaluation uses disposable fixtures and storage.

## 2. Build and verify Search

**Input.** A qualified profile and approved quality gates from Phase 1.

- [ ] Freeze the boundary schemas from the design in the owning API docs. Specify image index submit, status, and keyed retry, the internal byte pull, and candidate query including rank continuation. Specify IDs, error codes, request and result bounds, and deadlines. Keep candidate refill under the original deadline and avoid repeating model inference solely to retrieve another batch.
- [ ] Add a transactional additive migration in [Search](../../services/search/README.md). Store image profiles, builds keyed by library, deck, and monotonic image revision, vectors keyed by checksum within a build, and separate slide and occurrence associations. Enforce uniqueness and profile dimensions using the existing schema pattern. Check the migration against a populated schema with text jobs, vectors, revisions, and deletion fences.
- [ ] Add durable image jobs and a bounded worker. Bind the submission key to the immutable request, fetch verified raster bytes from the configured Library origin without redirects, and filter and decode under byte and pixel limits. Normalize according to the pinned profile, validate the model response, and encode identical bytes once per build. Keep durable job snapshots free of image bytes.
- [ ] Publish the complete build in a transaction only if its revision, generation, profile, and deck fence still permit it. Reuse the Search deck fence and establish a consistent transaction lock order across submission, publication, and deletion. Extend the existing Search delete operation to cancel jobs and remove visual derivatives, including for decks with no text index.
- [ ] Add exact scoped cosine ranking with a stable tie-breaker. Return candidate identities and current build information. Keep model unavailability and timeouts distinguishable from an empty success. Bound worker concurrency and prove that image jobs leave capacity for text queries.
- [ ] Extend the existing Search checks with deterministic endpoint and Library fixtures. Exercise request replay and conflict, interruption and retry, no partial publication, stale revision rejection, corrupt bytes or vectors, query deadlines and stable ordering, and deletion during publication. Update Search API, README, and sample configuration.

**Exit.** A real PostgreSQL test finds the expected candidate independently in each scope and proves a fenced deck cannot republish. Existing text checks pass against the upgraded schema. Stop here with the image capability disabled in shared deployments.

## 3. Connect Library and the gateway

**Input.** Search endpoints and lifecycle checks from Phase 2.

- [ ] Select assets once from the validated manifest and reuse those rules for indexing, authorized asset reads, and match validation. Cover visible slide previews, isolated and group renders, independently rendered children, crops, and eligible PNG or JPEG originals. Check hidden, invisible, inherited, unsupported, duplicate, and historical manifest cases with fixtures.
- [ ] Add the generation-scoped internal asset route using the existing integrity checks. Accept a distinct read-only credential only on that route. Test wrong credentials, stale or deleted generations, and denied access through the gateway. Keep the public route on the existing session, origin, and CSRF path.
- [ ] Record a durable image intent in the Library manifest-publication transaction. Add optional image status fields compatible with stored decks in SQLite and PostgreSQL. Reuse the normal job reconciliation path for upload, keyed retry, restart recovery, and backfill directly from current manifests. Include image-only indexes in durable Search cleanup even when image dispatch is disabled.
- [ ] Add the public query and policy contracts. Validate every Search candidate against the current ready image revision, manifest generation, exact asset association, and Library fence. Collapse identical eligible hits after validation and refill the bounded result when possible. Use Library metadata for coverage and build public URLs from the current manifest. Return explicit availability, failures, and progress.
- [ ] Update [Library API](../../services/library/API.md), README, and sample configuration. Extend existing Library and gateway tests for the new credential boundary, lost responses, duplicate backfills, restart, replacement during indexing, deletion while an asset fetch is running, stale candidate refill, and backend compatibility.

**Exit.** On the running HTTP services, index a pre-existing manifest and a new upload. Both scopes return valid asset URLs. Reprocess and delete a test deck while work is in flight. Old results and asset routes disappear and cleanup converges. The public feature can remain disabled while the frontend is built.

## 4. Deliver the authenticated browser workflow

**Input.** Verified Library query, policy, asset, and status contracts from Phase 3.

- [ ] Add the scope selector, deck filter, and bounded result list to the existing search entry point. Reuse authenticated previews and downloads. Show filename, slide number, asset role, and contextual crop warning. Open the current slide and focus the matching occurrence when present.
- [ ] Show independent image indexing progress, coverage during backfill, retries, and model or maintenance errors. Keep controls and status keyboard-accessible. Discard stale responses after scope changes, manifest replacement, or sign-out and release downloaded preview URLs.
- [ ] Extend the strict frontend response parsers and existing client and browser fixtures. Keep slide-text search, its navigation, and existing gallery downloads covered. Run the [frontend checks](../../frontend/README.md).

**Exit.** Through an authenticated browser session, find a graphic and a complete slide using text absent from the extracted slide text. Open the exact source, verify keyboard navigation and focus return, and compare matched downloads against manifest checksums and the original deck against the upload checksum. Keep release enablement pending Phase 5.

## 5. Verify rebuild, rollout, and recovery

**Input.** Both browser scopes work on real extracted fixtures and the qualified local model is available.

- [ ] Add an admin-only image-profile rebuild following the existing Search rebuild pattern. Enter image-only maintenance, stage target builds from current manifests, and reconcile uploads, replacements, and deletions before activation. Activate a single image profile atomically when each current revision is ready or explicitly excluded. Retry failed jobs or record explicit exclusions. Prove that old-profile vectors cannot contribute to results and are retired after activation.
- [ ] Run each affected Python module’s documented `uv` checks and the cross-service workflows. Use a real model to verify outage and recovery, retry after restart, deletion during publication, profile switching, and continued text search during image maintenance. Test local operation with external network access disabled after model provisioning.
- [ ] Run the initial capacity workload of about 100 decks and 2,000 slides with representative graphics. Record actual selected asset and vector counts, duplicates, storage including build overlap, warm and cold latency, throughput, peak VRAM and RAM, and failures under the agreed workload. Compare with the Phase 1 gates before enabling.
- [ ] Update operational docs with local model provisioning, service credentials and limits, additive migration order, enablement and backfill, operator retry and rebuild, and backup and restore. Verify restored deletion-fence replay before reopening queries. Test rollback by disabling image queries and dispatch while retaining Search's image cleanup. Purge visual derivatives before rolling back to Search code without that cleanup.

**Exit.** Record the real workflow, evaluation, capacity, and recovery evidence and obtain owner acceptance of the agreed search-quality criteria. Enable image search after the gates pass.

## Planning checkpoint

This task list is ready for review. The model probe, runtime evaluation, implementation, and verification runs are execution tasks. Text queries in both scopes are in scope for this plan. Image-file queries, screenshot-region localization, production caption and OCR pipelines, and approximate indexes remain follow-up candidates.
