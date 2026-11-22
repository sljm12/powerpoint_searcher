# Folder-based image search harness

Status — CLI implemented and the pinned SigLIP 2 CPU probe passed on 2026-11-22. The owner-approved Phase 1 evaluation is pending.

Given a folder of PNG and JPEG files and a local embedding endpoint, build a reusable vector snapshot. Given a text query and that snapshot, return the best matching image paths with their ranks and cosine scores. This is the direct-retrieval experiment for Phase 1 of the [image search implementation plan](image-search-implementation.md). It follows the [image search design](image-search.md) and [constitution](../constitution.md). The [preliminary design](../design_doc.md) supplies the caption and OCR comparison baseline.

## Operator workflow

Use a Python CLI under `services/search/scripts/`, run through the Search module's `uv` environment. It runs as a foreground experiment against the model endpoint. The harness owns its local snapshots and requires no PowerPoint services, database, or schema changes.

Run these commands from `services/search/` after following the [Search setup instructions](../../services/search/README.md#search-an-image-folder).

```powershell
uv run --locked python scripts/image_search_harness.py index --images .\fixtures\graphics --profile .\siglip.local.json --out .\graphics.vectors.json
uv run --locked python scripts/image_search_harness.py search --index .\graphics.vectors.json --profile .\siglip.local.json --query "blue rocket icon" --top-k 5
```

- **Index** recursively enumerates eligible raster files in stable relative-path order, embeds each distinct source checksum once, and reports the file and vector counts. Keep one snapshot per scope when comparing Graphics and Slide images. Unsupported extensions are counted and skipped. Invalid eligible files, an empty corpus, or inference failures fail the build. Rerun index to replace a snapshot after changing files or profiles.
- **Search** loads the snapshot, validates compatibility, embeds the query once, and ranks by exact cosine similarity descending, using the relative path to break ties. Return at most the requested number of distinct images, each with rank, relative path, and score. Keep duplicate paths as aliases so results can be traced back to every occurrence. Cosine is a ranking score. Search returns the closest images even when relevance is weak. Set a score cutoff only after calibrating it on labeled examples.
- Emit machine-readable JSON results on stdout and actionable diagnostics on stderr. Use nonzero exit status for invalid input, incompatible snapshots, and inference failures. Paths are relative to the indexed folder, which the operator can relocate. The saved snapshot represents the files at build time. Rebuild after changing the folder to keep results current.

## Endpoint and snapshot contracts

The operator supplies a profile file containing the API base URL, requested embedding model name, expected response model identity and vector dimension, and pinned server, model, tokenizer, and preprocessing settings. Include the input format, text padding or prompt policy, raster limits, and transparency background. Supply any bearer token through an environment variable. Use the same configured joint encoder for both image and text input. Start with the SigLIP 2 candidate in the feature design.

OpenAI-compatible routing alone does not establish image embedding support. Implement the first request format from the pinned candidate server's verified documentation. Run a probe with one known match and one distractor through the same request path used by both commands. Require the expected returned model, finite nonzero vectors of the expected dimension, and the match above the distractor. Wrong input modality, unexpected models, and invalid vectors must produce actionable errors. Matching dimensions alone cannot establish a shared vector space or prove the deployed weights revision.

The CLI sends bounded, decoded raster input inline and preserves aspect ratio according to the profile. It sends only image pixels or query text to the configured local model endpoint. Reject redirects and remote endpoints in this first slice. Apply request deadlines and response size limits. Follow neither directory nor file symlinks, and keep credentials, pixels, and queries out of logs. The existing Search embedding client provides a reference for HTTP and vector validation. Its request interface currently accepts text strings.

Store a versioned JSON file with a profile fingerprint, nonsecret profile metadata, and a list of records. Each record contains a source SHA-256, sorted relative paths that share those bytes, and one unit-normalized float vector. The first path is the displayed path. Use a canonical fingerprint of the configured endpoint, model and revision, and input and normalization settings. Search rejects a different fingerprint even when the dimension matches. Validate schema version, size, paths, uniqueness, and vectors on load. Treat snapshots as derived data and keep them out of source control.

Write a complete snapshot to a temporary file in the destination directory and atomically replace the destination after successful validation. A failed build leaves the last successful snapshot available. Use one writer per output path. JSON and a linear scan keep the experiment portable and give an exact ranking reference. Record corpus size, load time, and memory before choosing a different store. The production Search service retains its planned PostgreSQL and pgvector architecture.

## Implementation plan

### 1. Verify the endpoint contract

- [x] Use Context7 to confirm the selected server's multimodal request and response contracts. Pin the server, model, and tokenizer. Record license, preprocessing, input limits, padding, and dimensions.
- [x] Create a sanitized match and a similar distractor. Verify image and text requests against the same endpoint, then exercise text-only support, wrong response model, malformed or wrong-dimension vectors, and timeout.
- [x] Record the working profile and the real probe result in the [Search evidence](../../services/search/evidence/image-search-harness.md).

### 2. Build, save, and search a snapshot

- [x] Implement local endpoint configuration, bounded raster handling, and validated embedding responses.
- [x] Implement deterministic folder scanning, checksum deduplication, and atomic snapshot publication.
- [x] Implement snapshot loading, profile checks, exact cosine ranking, and ranked JSON results.
- [x] Drive both commands as separate processes against a deterministic local endpoint fixture. Confirm that a saved snapshot loads in a new process, search calls the endpoint only for the text query, duplicate bytes are embedded once, ties are stable, mismatched profiles and corrupt snapshots fail, and a failed rebuild preserves the previous file.
- [x] Run the two commands with a pinned real endpoint and a known pair. Record the expected and observed rankings and confirm the returned path opens the expected image. Document how to run the harness in the Search README.

### 3. Use the harness in Phase 1 evaluation

- [ ] With the owner, prepare sanitized Graphics and Slide images folders and deck-separated development and held-out cases. Label relevant assets and source slides, duplicate equivalents, similar distractors, and queries whose terms are absent from slide text. Include the image types and applicable languages in the parent plan.
- [ ] Run the same labeled queries against direct retrieval and the local caption plus OCR baseline. Use existing slide-text results as a slide-level control. Record Recall@5 and MRR@10 by scope and query type, with a consistent duplicate policy and failure and timeout counts. If dense-slide misses are material, test the stronger candidate from the parent design.
- [ ] Record the profile, corpus size, cold and warm latency, indexing throughput, and peak VRAM and RAM on target-class hardware. Confirm the model scheduling constraint. Agree on gates after reviewing development results, then run the held-out cases.
- [ ] Carry the selected profile, reproducible probe, and comparison into the parent plan's Phase 1 exit decision. Resolve unacceptable results before committing to production schema or API work.
