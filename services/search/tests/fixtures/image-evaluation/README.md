# Proposed synthetic image evaluation set

This starter corpus is generated entirely from ordinary shapes with Pillow. It contains no customer content, photographs, or external assets. Use it to review labels and exercise the evaluation tooling. It is **not the representative, owner-approved corpus required to select a production model**.

There are 16 raster assets: four graphics and four synthetic slide images in each split. Each split has 24 query cases across English, Spanish, and Simplified Chinese. Cases cover circular and horizontal process diagrams and rising and falling bar charts. Shape-query terms are absent from the generic slide titles. Each case has a visually similar distractor. Deck IDs and slide numbers describe synthetic image groups, not extracted PowerPoint manifests. The held-out group changes geometry and placement but shares the development generator; it is not independent evidence of generalization to real decks.

`equivalent` identifies a relevance unit. Byte-identical aliases and other explicitly equivalent assets count once in both the retrieved list and relevance denominator. Keep all equivalent occurrences in one split. Labels use paths relative to this directory. `checksums.json` records source bytes for reproducibility. The evaluation command rejects deck/equivalence leakage and checks byte-identical snapshot aliases too.

Regenerate from `services/search/`:

```sh
uv run --locked --group image-harness python scripts/make_image_evaluation_fixture.py --out tests/fixtures/image-evaluation
```

Before owner approval, replace or supplement this starter with sanitized, deck-separated extracted examples covering photographs, icons, groups and independently rendered children, contextual crops, dense diagrams, exact screenshot text, and image-only slides. Include duplicate equivalents and similar distractors. Preserve real manifest provenance. Each scope needs enough distractors for meaningful Recall@5 and MRR@10: the four-item starter makes Recall@5 trivially perfect.

Do not tune against held-out rankings. Agree on corpus membership, label correctness, relevance thresholds and latency workload after reviewing representative development baselines, then run held-out evaluation once. A failed inference is a scored zero, not an omitted query. The starter has no release acceptance thresholds.
