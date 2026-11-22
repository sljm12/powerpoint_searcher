# Search for images by text

Status — Proposed for owner review, 2026-11-22.

## Recommendation

Add **Graphics** and **Slide images** scopes alongside the existing **Slide text** search. A query such as “blue rocket icon” can return the extracted graphic. “Circular process diagram” can return the complete slide image when the arrangement of shapes conveys the meaning. Results show the matched image, source deck and slide number, and actions to open the slide or download the asset. The existing gallery supplies original-picture, slide-image, and original-deck downloads.

Start with a local joint image and text encoder. Embed each selected asset once per image-search profile, embed the query with the same model's text encoder, and rank by cosine distance in the Search service's existing PostgreSQL database with pgvector. Evaluate SigLIP 2 first. Compare it with a local caption and OCR baseline before selecting a shipping model. Keep the choice of model and any additional retrieval channel conditional on measured quality.

The [constitution](../constitution.md) sets the shared-library, local deployment, deletion, and verification requirements. The [preliminary design](../design_doc.md) puts captions and OCR first and defers direct retrieval. This proposal brings that experiment forward because users need to find reusable images by visual appearance even when extracted text is absent. It fits the existing separate services and authenticated REST boundaries. Initial capacity is approximately 2,000 slides on a machine with at least 8 GB VRAM. Corpus sizing must include the individual graphics as well.

## Retrieval options

| Option | Fit for this library | Cost or limitation |
| --- | --- | --- |
| Joint image and text embeddings | Directly searches pictures, shapes, and full slides through a common vector space. A query costs one text embedding. | Small visual encoders may lose fine text or relationships when a full slide is resized. Quality on PowerPoint material needs measurement. |
| Local vision captions plus text embeddings | Descriptions can express labels and relationships when they are correctly identified. Can reuse text retrieval techniques over per-asset captions. | Generates text for every selected image, adds indexing work, and can omit or invent details. Captions are sensitive derived content. |
| OCR plus lexical matching | Useful for exact words in screenshots and charts. | Queries such as “blue rocket icon” may have no visible words to match. |

Use [SigLIP 2 Base 224](https://huggingface.co/google/siglip2-base-patch16-224) as the first direct-retrieval candidate. The authors report multilingual image–text retrieval and offer several model sizes and resolutions. The base checkpoint is a starting point for a local deployment. If misses cluster on dense slides, test [Qwen3-VL-Embedding-2B](https://huggingface.co/Qwen/Qwen3-VL-Embedding-2B) with bounded image inputs before adding another production channel. Compare captions and OCR on the same assets. Add a second channel only if the evaluation shows sufficient improvement on important queries to justify its operational cost. [SigLIP 2 paper](https://arxiv.org/abs/2502.14786) · [Qwen multimodal retrieval paper](https://arxiv.org/abs/2601.04720)

vLLM documents SigLIP 2 support and an OpenAI-compatible embedding API with a multimodal `messages` extension. It also documents the fixed-length text padding needed by SigLIP. A production profile must pass image and text requests against the same pinned endpoint and prove that a known match ranks above a distractor. Pin the server and model revisions, tokenizer, preprocessing, prompt formatting, expected dimension, and normalization. A text-only embeddings endpoint cannot supply this profile. Confirm the tested deployment fits the target machine with the text and image models scheduled or placed so GPU co-residency is optional. [vLLM model support](https://docs.vllm.ai/en/stable/models/pooling_models/scoring/#multimodal-models) · [vLLM embedding API](https://docs.vllm.ai/en/stable/models/pooling_models/embed/#openai-compatible-embeddings-api) · [vLLM SigLIP example](https://docs.vllm.ai/en/latest/examples/pooling/embed/#vision-embedding-online)

## Searchable images

Use the Library's published [extraction manifest](../../services/powerpoint-extraction/API.md#manifests-and-downloads). It already maps each slide preview and occurrence rendition to an asset and records the asset's role, checksum, and warnings.

| Scope | Manifest selection | Result behavior |
| --- | --- | --- |
| Slide images | One `slide_preview` per visible slide, including image-only slides. | Preview and download the slide PNG, or open the slide in the gallery. |
| Graphics | Visible slide-owned occurrences with an `isolated_render`, `group_render`, or `contextual_crop`. Include independently rendered group children when present. | Preview and download the matched rendition. Label contextual crops and carry through the extraction warning about surrounding content. |
| Graphics | PNG and JPEG `original_picture` assets associated with an eligible visible occurrence. The original can contain pixels intentionally cropped on the slide. | Label as an original embedded picture and open the owning slide and occurrence. |

Exclude hidden slides, `not_visible` occurrences, and inherited master or layout occurrences from Graphics. Visible inherited content can still match through the slide preview. Other original formats stay accessible through the gallery under its existing download rules. Use available raster renditions to cover SVG, charts, and SmartArt when they render. Use the checksum to avoid re-encoding identical bytes within a build and to collapse identical visible matches within the selected scope. Keep occurrence associations so deck-scoped queries and gallery navigation can still identify the matching source.

## Ownership and contracts

| Owner | Responsibility |
| --- | --- |
| Extraction | Produce, serve, and retire manifests and assets through the existing API. |
| Library | Select eligible assets from validated manifests, queue durable indexing intents, serve generation-scoped bytes, and authorize current results and downloads. |
| Search | Own image jobs, profiles, vectors, and ranking in the existing Search database. Extend its existing deck deletion transaction to clean up image derivatives. |
| Gateway and frontend | Apply the existing session and CSRF rules to the public Library route. Reuse authenticated preview loading and the gallery for slide navigation. |

Use a durable **pull** job. Library submits asset identities and checksums. The Search worker fetches bounded batches through a dedicated Library route using a read-only service credential. This reuses Library's manifest, byte integrity, and generation checks. Pushing images with a job would require staging bulk bytes for retry after a lost submission response. Fetching directly from Extraction would give Search access outside Library's published-generation checks.

| Boundary | Proposed contract |
| --- | --- |
| Library → Search | `POST /v1/image-index-jobs` with an idempotency key and a snapshot of library, deck, source revision, generation, image index revision, image profile, and eligible asset associations. Each association has slide number, optional occurrence ID, asset ID, role, expected media type, byte length, and SHA-256. Return `202` with job ID and status URL. Provide status and keyed retry routes that mirror the existing text jobs. |
| Search → Library | `GET /internal/v1/image-index/decks/{deck_id}/generations/{generation_id}/assets/{asset_id}`. Serve only assets eligible in the current published manifest. Use a dedicated bearer token accepted only on this route, a configured origin, fixed route construction, and no redirects. The gateway proxies public `/v1/` routes. Keep this route outside that prefix and test that it cannot be reached through the gateway. |
| Browser → Library | `POST /v1/image-search` with JSON `{query, scope, deck_id?, limit?}`. Require `graphics` or `slide_images`, bound the query and limit, and return the top matches with source labels, rendition role and warnings, generation-bound preview and download routes, and current indexing coverage. The initial UI shows a bounded page and a deck filter. |
| Library → Search | `POST /v1/image-search` with library ID, active image profile, query, scope, and optional deck UUID. Return ordered candidate identities, generation and image revision, and ranking distance. Allow Library to continue from a stable ranking position within the request budget when it filters stale or repeated candidates. |

Reuse the existing structured error shape. Invalid requests return `400`, requests exceeding the size limit return `413`, and stale revisions or conflicting job submissions return `409`. Deleted decks reject late submissions with `410`. Model or database unavailability returns a retryable `503` when recoverable, and expired query deadlines return `504`. A failed model call never produces a successful empty result. Index job status exposes assets completed, skipped with reason, and total selected, plus sanitized warnings and errors. A generation becomes image-ready after all selected assets are indexed or accounted for under the explicit eligibility rules. Unexpected byte, decode, or inference failure fails the build and exposes its retry status.

Search reads the bounded, verified raster bytes into memory and passes a normalized raster to the local model as an inline image. Preserve aspect ratio and handle transparency with a profile-defined background before model preprocessing. Bound compressed bytes, decoded pixels, model input size, and in-flight work. Validate the returned model identity, finite nonzero vector, and profile dimension. Send only the selected pixels and query text to the visual endpoint. Disable cloud processing for this slice. Expose model identity, readiness, and processing disclosure through Library policy. Exclude queries, pixels, and service credentials from logs.

## pgvector and ranking

Add Search-owned image profile, build, and asset association records to its existing database. Use stable build identity `(library_id, deck_id, image_index_revision)` and store generation, source revision, profile, job state, and progress. Within a build, key indexed vectors by asset checksum and reference them from slide and occurrence associations. Enforce uniqueness and profile–dimension consistency in PostgreSQL using the same pattern as [Search schema version 3](../../services/search/src/search_service/migrations/002.sql). Text and image embeddings use their own profiles and vector tables.

Filter by library, current published image build, profile, scope, and optional deck, then sort by exact cosine distance with stable identifiers as tie-breakers. Evaluate each scope independently so full-slide and individual-image scores need no calibration against one another. Before returning results, Library rechecks the current manifest, deletion fence, generation, ready image revision, and exact slide/occurrence/asset membership. Only then collapse exact duplicate images and build public asset URLs. Derive coverage from current Library status so stale Search builds cannot inflate it.

For sizing, pgvector uses `4 × dimensions + 8` bytes per vector. An illustrative 20,000 vectors at 768 dimensions would occupy about 59 MiB for vectors alone. Measure the actual eligible asset count and database size, including build overlap and row overhead. Reuse exact search until measurements justify approximate indexing, then compare its filtered recall and latency against the exact results. [pgvector distance, storage and indexing](https://github.com/pgvector/pgvector)

## Lifecycle and rollout

- **Upload and backfill.** Commit the image intent with the published manifest when the feature is enabled. Backfill existing current manifests through the same intent path without re-extracting decks. Show image indexing status independently of text readiness. During initial backfill, search the ready cohort and display its coverage.
- **Retry and reprocess.** Reuse the same job identity and input snapshot after interruption. A new manifest or image profile gets a higher image index revision independent of the text revision. At commit, Search checks the requested image revision, active or staged profile, and shared deck deletion fence. Publish the complete image build in one transaction. Library stops serving old image hits as soon as it publishes a new manifest. A failed replacement extraction leaves the last published manifest eligible.
- **Profile change.** Use the existing admin-only rebuild pattern with an image-specific operation. Pause image queries during rebuild and activate the target profile after current decks are ready or explicitly excluded with a recorded reason. Reconcile uploads, replacements, and pending deletions before activation. Retire superseded vectors after activation.
- **Deletion.** The Library fence revokes results and asset reads immediately and cancels pending image intents. The existing durable Search delete request also fences and removes image associations, vectors, staged inputs, and jobs for that deck. Serialize image submission and publication with the same Search deck row used for deletion, including for decks with no text index. Keep Library cleanup pending until Search acknowledges both indexes have been cleaned. An already-authorized response can finish, as with current downloads.
- **Enable and roll back.** Apply an additive Search schema migration and deploy the contracts before enabling image search and backfill. Disable query and indexing dispatch to roll back the feature while keeping image cleanup in the deployed delete path. Purge image derivatives before rolling Search back to code that cannot delete them. Use the existing coordinated backup and replay newer Library deletion fences before reopening queries.

## Design checkpoint

Approve one coherent slice covering text queries against both scopes, authenticated previews and downloads, backfill from published manifests, visible job status and retry, and generation-safe deletion. Scope stops at a bounded results page. Image uploads as queries, screenshot-region localization, automatic caption and OCR pipelines, and approximate vector indexes are follow-up candidates.

Before selecting a shipping profile, assemble a small owner-approved evaluation set drawn from representative sanitized decks. Label relevant assets and source slides separately, include visually similar distractors, and cover photos, icons, grouped graphics, crops, dense diagrams, exact screenshot labels, and image-only slides. Include English, Spanish, and Simplified Chinese queries where applicable, matching the existing text evaluation languages. Include queries absent from native slide text and use separate development and held-out cases.

Compare existing slide-text retrieval as a slide-level control, SigLIP 2 direct retrieval in both image scopes, and per-asset local captions plus OCR. Record Recall@5 and MRR@10 by scope and query type, including failures and timeouts. Count equivalent duplicate occurrences consistently in the labels. Measure warm and cold query latency, indexing throughput, peak VRAM and RAM, actual asset counts and database size at the initial capacity. Agree on quality and latency gates with the owner after reviewing baselines. Use the higher-cost model or a second channel only if it closes a material gap on those cases.

After approval, verify the authenticated workflow on the running application with real extracted fixtures and the selected local model. Upload, search both scopes, open the exact slide and graphic, and compare download checksums with the manifest. Exercise a model outage, retry after restart, concurrent deletion and publication, stale asset access after reprocessing, restored deletion-fence replay, and profile switching. Confirm slide-text search remains usable during image indexing and maintenance. Confirm local operation with external network access disabled.

Checkpoint evidence covers the current repository contracts and upstream documentation. Model compatibility, retrieval quality, and target-hardware performance are open. Approval of this design precedes implementation and runtime model evaluation.
