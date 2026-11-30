# PowerPoint search service

This service owns text indexing, exact vector retrieval, lexical retrieval, and slide ranking. It does not read library files or tables. The library sends bounded slide text over HTTP and supplies current preview and download URLs.

## Configure and run

Use a dedicated PostgreSQL 18 database with pgvector 0.8.7 installed by a database administrator. This pairing was verified against PostgreSQL 18.6 and pgvector 0.8.7 in the dedicated database configured through `set_db.bat`. Do not reuse the library metadata database. Copy `.env.example` to `.env`; `.env` is ignored by Git. Values already present in the process environment take precedence over values in `.env`.

The service uses an OpenAI-compatible embeddings API. Before enabling cloud mode, account for native slide text, included speaker notes, and search queries being sent to the configured provider. Local mode requires a loopback HTTP endpoint. Cloud mode requires HTTPS and both `SEARCH_EMBEDDING_LOCATION=cloud` and `SEARCH_EMBEDDING_ALLOW_CLOUD=true`.

### Environment settings

“Required” means the service needs a meaningful value for that setting to run the relevant workflow. Defaults shown here are applied by the service when the variable is omitted or blank. The embedding worker becomes ready only when its endpoint, model, revision, expected dimensions, input limit, and tokenizer file are configured and the tokenizer file exists. Migration additionally probes the endpoint and checks the returned vector dimension before changing the database.

| Variable | Purpose | Mandatory? | Default / guidance |
| --- | --- | --- | --- |
| `SEARCH_HOST` | HTTP listen address. | No | `127.0.0.1`; must remain loopback. |
| `SEARCH_PORT` | HTTP listen port. | No | `8002`. |
| `SEARCH_TOKEN` | Shared service credential used by the library when calling search. | Yes for authenticated API use | Set a long random secret; do not expose it to the browser. |
| `SEARCH_DATABASE_URL` | PostgreSQL connection URL for the search-owned database. | Yes for search and migration | Use a dedicated database, not the library metadata database. |
| `SEARCH_DATABASE_CONNECT_TIMEOUT_SECONDS` | Maximum time to establish a database connection. | No | `5` seconds. |
| `SEARCH_DATABASE_STATEMENT_TIMEOUT_SECONDS` | Maximum PostgreSQL statement timeout for operations outside a search request. Search statements are capped by the remaining request deadline. | No | `5` seconds (converted to milliseconds). |
| `SEARCH_QUERY_TIMEOUT_SECONDS` | Overall query time budget, including embedding and retrieval. | No | `10` seconds. |
| `SEARCH_EMBEDDING_BASE_URL` | OpenAI-compatible API base URL; the client appends the embeddings route. | Yes for readiness and migration | Local mode: loopback HTTP. Cloud mode: HTTPS base URL, without credentials, query, fragment, or `/embeddings` suffix. |
| `SEARCH_EMBEDDING_API_KEY` | Bearer credential for the embedding endpoint. | Conditional | Required by authenticated providers such as OpenRouter; may be blank for a local endpoint that needs no key. |
| `SEARCH_EMBEDDING_MODEL` | Model identifier sent in embedding requests. | Yes for readiness and migration | Must be accepted by the endpoint. |
| `SEARCH_EMBEDDING_EXPECTED_MODEL` | Model identifier expected in the API response. | No | Blank uses `SEARCH_EMBEDDING_MODEL`. Set only to the exact response model name if the endpoint reports a different identifier. |
| `SEARCH_EMBEDDING_REVISION` | Immutable model revision included in the search profile identity. | Yes for readiness and migration | Use a pinned revision where the provider exposes one; changing it creates a different profile. |
| `SEARCH_EMBEDDING_EXPECTED_DIMENSIONS` | Expected vector length; validates endpoint responses and sets pgvector column size. | Yes for readiness and migration | Must match the endpoint response. Migration probes this before applying schema changes. Use digits only. |
| `SEARCH_EMBEDDING_REQUEST_DIMENSIONS` | Optional `dimensions` request argument to ask the provider for a particular output size. | No | Blank lets the provider use its default. If set, endpoint must support it and output must equal expected dimensions. |
| `SEARCH_EMBEDDING_QUERY_PREFIX` | Text prepended to each search query before tokenization and embedding. | No | Blank; set only if the selected model requires a query instruction. |
| `SEARCH_EMBEDDING_DOCUMENT_PREFIX` | Text prepended to slide text before tokenization and embedding. | No | Blank; set only if the selected model requires a document instruction. |
| `SEARCH_EMBEDDING_TOKENIZER_PATH` | Local tokenizer JSON used to count tokens and split slide text into chunks. | Yes for readiness | File must exist on the search service machine, including when embeddings are cloud-hosted. Use forward slashes in `.env` paths. |
| `SEARCH_EMBEDDING_MAX_INPUT_TOKENS` | Maximum tokens accepted by the selected model for one input. | Yes for readiness and migration | Set to the verified model/provider limit. |
| `SEARCH_EMBEDDING_CHUNK_TOKENS` | Maximum tokenizer tokens in each slide text chunk before adding the document prefix. | No | `256`; must be positive and no larger than the model input limit. |
| `SEARCH_EMBEDDING_CHUNK_OVERLAP` | Number of tokenizer tokens repeated between adjacent chunks. | No | `32`; must be smaller than chunk size. |
| `SEARCH_EMBEDDING_BATCH_SIZE` | Maximum number of inputs grouped into one embedding request. | No | `1`. |
| `SEARCH_EMBEDDING_MAX_BATCH_TOKENS` | Token budget used when grouping embedding inputs into a request. | No | `256`. |
| `SEARCH_EMBEDDING_TIMEOUT_SECONDS` | Timeout for each embedding API request. | No | `30` seconds. |
| `SEARCH_EMBEDDING_MAX_ATTEMPTS` | Maximum attempts for retryable indexing requests. Queries are attempted once. | No | `3`. |
| `SEARCH_EMBEDDING_MAX_RESPONSE_BYTES` | Maximum accepted embedding API response body size. | No | `8388608` bytes (8 MiB). |
| `SEARCH_EMBEDDING_LOCATION` | Declares whether embedding processing uses a local or cloud endpoint. | No | `local`; allowed values are `local` and `cloud`. |
| `SEARCH_EMBEDDING_ALLOW_CLOUD` | Explicit administrator opt-in required for cloud embedding mode. | Conditional | `false`; set `true` only together with `SEARCH_EMBEDDING_LOCATION=cloud`. |

Install and run the owned schema migration from this directory:

```powershell
uv sync --locked
uv run --env-file .env --locked python -m search_service.migrate
.\scripts\run.ps1
```

On Linux or macOS, use `./run.sh` instead of `.\scripts\run.ps1` after the same setup and migration commands.

Both launchers read `services/search/.env` automatically; values already present in the process environment take precedence. They can be invoked from any working directory.

Check the configured embedding endpoint and returned vector dimension before migrating the database:

```powershell
uv run --env-file .env --locked python scripts/test_openrouter_embeddings.py
```

The migration checks that pgvector is already installed and upgrades the search-owned schema transactionally. The runtime database user needs access to the `search` schema and tables. It does not need permission to install extensions. Search binds to loopback by default. Give the library `SEARCH_TOKEN` as its service credential; never expose it to the browser.

Schema version 3 associates each vector with a registered profile and enforces its dimension with a database constraint. Stop Search and Library workers and take the coordinated backup before applying the migration on a deployed instance. The migration rewrites the existing embeddings column and checks the profile/dimension pairs. Schema version 3 lets a staged rebuild use a different dimension. Search remains in maintenance until the library activates the new profile. See the [library maintenance commands](../library/README.md#backfill-and-rebuild-search).

For the configured Qwen3 Embedding 8B tokenizer, run `uv run --locked python scripts/install_tokenizer.py` and set `SEARCH_EMBEDDING_TOKENIZER_PATH=tokenizer/qwen3-embedding-8b/tokenizer.json`. The installer pins the upstream revision and verifies the SHA-256 digest. Run it with `--verify` to check an existing local artifact without downloading. The provider's token and batching limits still require endpoint verification. [Pinned tokenizer](https://huggingface.co/Qwen/Qwen3-Embedding-8B/blob/4e423935c619ae4df87b646a3ce949610c66241c/tokenizer.json) · [Apache-2.0 license](https://huggingface.co/Qwen/Qwen3-Embedding-8B/blob/main/LICENSE).

## Search an image folder

The foreground harness uses the Search `uv` environment and a joint image and text encoder on loopback. Copy the example profile to `siglip2.local.json` in this directory and place the pinned tokenizer at `tokenizer/siglip2/tokenizer.json`. Search checks its SHA-256 before sending the query. Set `IMAGE_SEARCH_HARNESS_API_KEY` in the environment if your server requires a bearer token. [Example profile](siglip2.local.example.json) · [Pinned tokenizer](https://huggingface.co/google/siglip2-base-patch16-224/resolve/75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2/tokenizer.json)

Start the pinned SigLIP 2 endpoint, then run the commands from `services/search/`. The [isolated SigLIP 2 service](../siglip2/README.md) provides CPU/CUDA install and launch scripts and generates ready-to-use profiles; with that setup, use `--profile ../siglip2/profiles/cpu.json` or `--profile ../siglip2/profiles/cuda.json` instead of copying a tokenizer. [Earlier server setup and probe evidence](evidence/image-search-harness.md)

```powershell
uv run --locked python scripts/image_search_harness.py index --images tests/fixtures/image-search-probe --profile siglip2.local.json --out probe.vectors.json
uv run --locked python scripts/image_search_harness.py search --index probe.vectors.json --profile siglip2.local.json --query "blue rocket icon" --top-k 2
```

Index scans recursively for PNG, JPG, and JPEG files and skips links and junctions. It reports `files`, `vectors`, and `skipped_unsupported` as JSON. Keep the folder stable during indexing and use one writer per output path. Rebuild after changing the folder or the embedding profile. A failed build preserves the previous snapshot. Use the ignored `*.vectors.json` suffix and store snapshots privately because they contain derived vectors and relative filenames. Build a separate snapshot for each evaluation scope.

Search returns a JSON `results` array with `rank`, `path`, cosine `score`, and other byte-identical paths in `aliases`. Resolve these paths against the image folder. Path order breaks cosine ties. The rankings can include weak matches. An error writes a diagnostic to stderr and exits nonzero.

The profile specifies the local API base URL, request and response model, server build and dtype, model and tokenizer revisions, raster and text policies, and expected dimension. The example allows 16 MiB per source file and 16 million decoded pixels. The CLI applies EXIF orientation, composites transparency over white, and resizes to fit within 1024 pixels per side without changing aspect ratio. Images go to `POST /v1/embeddings` as metadata-free inline RGB PNGs. For SigLIP 2, text goes to the same route as 64 padded token IDs. The CLI rejects redirects and caps each response at 1 MiB and each snapshot at 256 MiB. Moving the SigLIP tokenizer or adjusting the request deadline keeps the same fingerprint. Changing the endpoint, model, tokenizer digest, or preprocessing settings requires a rebuild.

### Qwen3-VL-Embedding-2B

Start the pinned Qwen vLLM server on `127.0.0.1:8766`. Its profile uses the tokenizer and chat template from the server's pinned checkpoint. The harness sends the query text or an inline image using vLLM's Qwen embedding messages, so a client tokenizer file is unnecessary. Each model needs its own snapshot. [Qwen vLLM setup](evidence/image-search-harness.md#qwen3-vl-embedding-2b) · [Qwen example profile](qwen3-vl-embedding-2b.local.example.json)

```powershell
uv run --locked python scripts/image_search_harness.py index --images tests/fixtures/image-search-probe --profile qwen3-vl-embedding-2b.local.example.json --out qwen-probe.vectors.json
uv run --locked python scripts/image_search_harness.py search --index qwen-probe.vectors.json --profile qwen3-vl-embedding-2b.local.example.json --query "blue rocket icon" --top-k 2
```

## Verify

```powershell
uv run --locked pytest -q
uv run --locked mypy src scripts/image_search_harness.py
uv run --locked ruff check src tests scripts
```

Use a disposable search database for migration, restart, deletion, and concurrency checks. A unit test with a fake embedding endpoint does not establish multilingual relevance or GPU capacity. Record real endpoint compatibility and evaluation evidence under `evidence/` before declaring those gates complete.

## Data and recovery

PostgreSQL stores immutable job snapshots, generated `simple` text vectors, exact pgvector embeddings, active revisions, and permanent deletion fences. Snapshots and segments contain sensitive slide and speaker-note text. Keep the search database private and back it up with the library metadata and originals under a coordinated stopped-service procedure. Restore the library's newest deletion fences before reopening queries. Search vectors can be rebuilt from current manifests, but a restored database must not be exposed until fence replay is complete.

Back up the search database with `pg_dump --format=custom --file=search.dump <database>` after stopping the library and search workers. Restore into a separate database with `pg_restore --dbname=<database> search.dump`, confirm the `vector` extension and schema version, then replay newer library deletion identities before connecting clients. Retain database WAL and backups under the site's separate retention policy.

## Synthetic workflow and relevance checks

From `services/search`, load protected connection settings through the service environment.

```sh
uv run --locked python scripts/check_search_workflow.py --base-url http://127.0.0.1:8502 --real-endpoint
uv run --locked python scripts/evaluate_search.py --held-out --real-endpoint --compare-paths
```

The workflow creates synthetic index jobs and deletes their deck IDs after the check. Use `--capacity` only on a development stack provisioned for 100 decks and 2,000 slides. The evaluator scores 30 labelled English, Spanish, and Simplified Chinese queries. Its path comparison uses a read-only database connection scoped to the synthetic decks and reuses each comparison vector for vector-only and fused ranking. Both commands support `--self-check`. Set `--real-endpoint` to authorize sending these synthetic fixtures to a configured cloud embedding endpoint.

## Limits

This milestone indexes visible native slide text and included notes. It does not index OCR text, captions, image content, or object geometry. The `simple` dictionary supports token matching without English stemming, not substring matching or guaranteed segmentation for every script. Retrieval quality and proposed latency limits remain unmeasured until the owner chooses languages and the local model is evaluated.

## Evaluate image retrieval

The proposed [synthetic starter set](tests/fixtures/image-evaluation/README.md) and evaluator support Phase 1 of the [image search plan](../../docs/plans/image-search-implementation.md). They do not enable production image search or qualify a model. Use the provisioned local model and the same pinned profile for indexing and querying. From this module:

```sh
uv run --locked python scripts/image_search_harness.py index \
  --images tests/fixtures/image-evaluation --profile ../siglip2/profiles/cpu.json \
  --out /tmp/image-evaluation.vectors.json
uv run --locked python scripts/evaluate_image_search.py \
  --suite tests/fixtures/image-evaluation/suite.json --profile ../siglip2/profiles/cpu.json \
  --index /tmp/image-evaluation.vectors.json --scope graphics --split development
```

Repeat with `--scope slide_images`. The snapshot may include both scopes and splits; each query ranks only its selected scope and split. Every cohort asset, including distractors, must be indexed. Snapshot aliases must agree on split, scope and equivalence. Queries reuse saved vectors and invoke only text inference. Stdout contains JSON scores and outcomes identified by case ID; query text, endpoint credentials, and image pixels are omitted. Failed inference returns a report with a zero score and nonzero exit status. Invalid inputs produce a safe stderr error and nonzero exit status.

Scores are macro Recall@5 and MRR@10 grouped overall, by scope, language, query type, and scope plus type. Equivalent duplicates count once. Failures and timeouts remain in denominators. Durations include serial text inference and ranking; they exclude snapshot loading and do not establish cold-model latency. No quality threshold is assumed. Use `--split held_out` only after development gates and corpus labels have been approved.

To score another channel (local captions plus OCR, or the slide-text control), use `--rankings results.json` instead of profile, index and scope. Supply exactly one object for **every case in the selected split**, including failures:

```json
[{"case_id":"development-graphics-circular-en","paths":["development/graphics/circular.png"],"error":null,"seconds":0.1}]
```

This one-row example illustrates the format; a real rankings file must cover all selected cases. Paths must match suite assets in the case's scope and split. Failed rows have empty `paths`, an error of `inference_failed`, `timeout`, or `unavailable`, and elapsed `seconds`. The comparison adapter scores existing results; it does not provision a caption or OCR pipeline. Keep those comparison models local and send only sanitized inputs.

Verify this tooling with the module's documented `uv` checks, adding `scripts/evaluate_image_search.py` and `scripts/make_image_evaluation_fixture.py` to the mypy command. The tests exercise the CLI, endpoint failures, saved-vector reuse, scoring, fixture regeneration and split validation. [Development baseline and remaining gates](evidence/image-evaluation/README.md).

## Optional production image indexing

The image backend is disabled by default. Run the Search-owned migration before starting upgraded code; migration version 4 is additive to text schema version 3 and preserves text profiles, vectors, jobs and permanent deletion fences. Pillow is now a production dependency because image bytes are decoded at the Search boundary. Model weights remain owned by the independently startable SigLIP service. No cloud image endpoint is accepted.

Configure these environment settings together:

| Setting | Purpose |
| --- | --- |
| `SEARCH_IMAGE_PROFILE` | Path to a pinned harness-compatible SigLIP or Qwen profile JSON |
| `SEARCH_IMAGE_LIBRARY_URL` | Fixed local Library HTTP origin, such as `http://127.0.0.1:8500` |
| `SEARCH_IMAGE_LIBRARY_TOKEN` | Dedicated read-only secret accepted only by Library's internal image route; distinct from `SEARCH_TOKEN` |
| `SEARCH_IMAGE_API_KEY` | Optional local model endpoint bearer credential; never returned in policy |

The Library must also enable image search and configure its matching read token. Start Library and the local model endpoint independently. Search's one image worker pulls generation-scoped raster bytes through the Library API, checks exact media type, length and SHA-256, decodes under profile byte/pixel limits, removes metadata and composites transparency using the pinned background. It sends only bounded inline raster pixels to the local encoder. A separate text worker and async model clients allow text requests while image jobs await inference. One Search process owns these workers; multi-process worker leasing is outside this release.

Uploads, backfill and retry use durable Library intents and Search jobs. Queries independently rank graphics and complete slide images. Job completion counts unique checksums, not occurrence associations. Failed asset/model processing stays failed until a safe keyed retry; interruption resumes verified vectors without duplication. Replacing a manifest requests a new monotonic image revision. Query outage is explicit and does not downgrade to empty success.

Use the [API contract](API.md#image-indexing-and-retrieval) for private routes, progress, continuation, rebuild and errors. Model compatibility has been probed; representative image relevance, 2,000-slide capacity, GPU scheduling and acceptance gates remain release requirements. The feature must not be advertised as model-qualified before those measurements and owner acceptance exist.

For verification against local PostgreSQL, set `SEARCH_REINDEX_VALIDATION_DSN` to an authorized database with pgvector, then run `uv run --locked pytest tests/test_images.py tests/test_reindex.py`. These checks create a random schema inside a forced-rollback transaction and leave the active Search schema and library binding untouched. They cover populated migration, independent text/image revisions, duplicate vectors, checksum associations, dimension constraints, replay/conflict, restart/retry, zero-image completion, stale publication, profile activation and deletion of UUIDs with no previous text index.

Backup the Search database with its image profiles, image jobs, associations and vectors as part of the coordinated Library/Extraction backup. Restore does not waive newer Library deletion fences: replay them before queries resume. Disable Library image query/dispatch to roll back feature enablement, retaining upgraded Search deletion cleanup. Purge image derivatives before rolling Search code back to a version that cannot clean them up. Do not remove the shared deck fences.
