import assert from "node:assert/strict";
import test from "node:test";
import { LibraryClient, parseDeck, parseManifest, validateManifestForDeck } from "../src/client.ts";

const deckId = "11111111-1111-4111-8111-111111111111";
const generationId = "22222222-2222-4222-8222-222222222222";
const assetId = "33333333-3333-4333-8333-333333333333";
const checksum = "a".repeat(64);

function validDeck() {
  return {
    deck_id: deckId,
    filename: "team.pptx",
    source_sha256: checksum,
    byte_length: 42,
    source_revision: 1,
    state: "extracted",
    operation_id: generationId,
    generation_id: generationId,
    completed_slides: 1,
    total_slides: 1,
    stage: "complete",
    error: null,
    warnings: [],
    status_url: `/v1/decks/${deckId}`,
    manifest_url: `/v1/decks/${deckId}/manifest`,
    original_url: `/v1/decks/${deckId}/original`,
  };
}

function validManifest() {
  return {
    schema_version: 1,
    deck_id: deckId,
    source_revision: 1,
    generation_id: generationId,
    source_sha256: checksum,
    source_filename: "team.pptx",
    canonical_original_reference: `/v1/decks/${deckId}/original`,
    content: {
      schema_version: 1,
      slides: [{
        source: { number: 1, source_slide_id: 4, hidden: false, width: 1000, height: 500 },
        notes: { state: "present", paragraphs: ["Speaker note text"], truncated: false },
        preview: { asset_local_id: "slide-1", status: "rendered", method: "slide_render", warnings: [] },
        occurrences: [],
      }],
    },
    assets: [{
      asset_id: assetId,
      local_id: "slide-1",
      media_type: "image/png",
      role: "slide_preview",
      byte_length: 9,
      sha256: checksum,
      pixel_size: [100, 50],
      download_url: `/v1/decks/${deckId}/generations/${generationId}/assets/${assetId}`,
    }],
    warnings: [],
  };
}

test("parses an extracted deck and its source identity", () => {
  assert.equal(parseDeck(validDeck()).state, "extracted");
});

test("rejects a deck with a malformed checksum", () => {
  const deck = validDeck();
  deck.source_sha256 = "bad";
  assert.throws(() => parseDeck(deck), /deck identity/);
});

test("accepts a generation manifest whose preview references its asset", () => {
  const slide = parseManifest(validManifest()).content.slides[0];
  assert.equal(slide.source.number, 1);
  assert.deepEqual(slide.notes, { state: "present", paragraphs: ["Speaker note text"], truncated: false });
});

test("reads policy without exposing a backend authorization header", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    assert.match(String(url), /\/v1\/policy$/);
    assert.equal(new Headers(init.headers).get("Authorization"), null);
    assert.equal(new Headers(init.headers).get("X-CSRF-Token"), null);
    return new Response(JSON.stringify({ include_notes: false }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  try {
    assert.deepEqual(await new LibraryClient("csrf-token").uploadPolicy(), {
      include_notes: false,
      search: { state: "not_configured", profile_id: null, model: null, location: null, disclosure: "Text search is not configured.", maintenance: false },
      image_search: { state: "not_configured", profile_id: null, model: null, location: null, disclosure: "Image search is not configured.", maintenance: false },
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("accepts a retained generation while its deck is being reprocessed", () => {
  const deck = { ...validDeck(), state: "processing", source_revision: 2 };
  assert.equal(validateManifestForDeck(deck, parseManifest(validManifest())).source_revision, 1);
});

test("rejects a manifest that redirects a binary download outside its generation", () => {
  const manifest = validManifest();
  manifest.assets[0].download_url = "https://example.invalid/image.png";
  assert.throws(() => parseManifest(manifest), /asset URL/);
});

test("reuses an upload key after a lost response for the same file", async () => {
  const originalFetch = globalThis.fetch;
  const keys = [];
  let requests = 0;
  globalThis.fetch = async (_url, init) => {
    keys.push(new Headers(init.headers).get("Idempotency-Key"));
    requests += 1;
    if (requests === 1) throw new TypeError("connection lost after upload");
    return new Response(JSON.stringify({
      deck_id: deckId,
      operation_id: generationId,
      status_url: `/v1/decks/${deckId}`,
      operation_url: `/v1/operations/${generationId}`,
    }), { status: 202, headers: { "content-type": "application/json" } });
  };
  try {
    const client = new LibraryClient("csrf-token");
    const file = new File(["deck"], "team.pptx", { lastModified: 1 });
    await assert.rejects(client.upload(file), /connection lost/);
    await client.upload(file);
    assert.equal(keys[0], keys[1]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("reuses an upload key after an uncertain server error", async () => {
  const originalFetch = globalThis.fetch;
  const keys = [];
  let requests = 0;
  globalThis.fetch = async (_url, init) => {
    keys.push(new Headers(init.headers).get("Idempotency-Key"));
    requests += 1;
    if (requests === 1) return new Response("upstream error", { status: 502 });
    return new Response(JSON.stringify({
      deck_id: deckId,
      operation_id: generationId,
      status_url: `/v1/decks/${deckId}`,
      operation_url: `/v1/operations/${generationId}`,
    }), { status: 202, headers: { "content-type": "application/json" } });
  };
  try {
    const client = new LibraryClient("csrf-token");
    const file = new File(["deck"], "team.pptx", { lastModified: 1 });
    await assert.rejects(client.upload(file), /Library request failed \(502\)/);
    await client.upload(file);
    assert.equal(keys[0], keys[1]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("validates library search responses and keeps snippets as plain text", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    assert.match(String(url), /\/v1\/search$/);
    assert.equal(new Headers(init.headers).get("Authorization"), null);
    assert.equal(new Headers(init.headers).get("X-CSRF-Token"), "csrf-token");
    assert.equal(JSON.parse(init.body).query, "battery safety");
    return new Response(JSON.stringify({
      query_id: generationId, profile_id: "profile", mode: "hybrid", degraded: false,
      warnings: [], coverage: { eligible_slides: 1 }, next_offset: null,
      decks: [{ deck_id: deckId, filename: "team.pptx", has_more_matches: false, matches: [{
        slide_number: 1, generation_id: generationId, index_revision: 1, score: 0.04,
        score_kind: "rrf", retrieval_paths: ["lexical", "semantic"], matched_channel: "native",
        snippet: "<img src=x onerror=alert(1)>", preview_url: `/v1/decks/${deckId}/preview`, warning_metadata: [],
      }] }],
    }), { status: 200, headers: { "content-type": "application/json" } });
  };
  try {
    const result = await new LibraryClient("csrf-token").search("battery safety");
    assert.equal(result.decks[0].matches[0].snippet, "<img src=x onerror=alert(1)>");
  } finally {
    globalThis.fetch = originalFetch;
  }
});


function imageStatus() {
  return { state: "ready", index_revision: 1, source_revision: 1, generation_id: generationId,
    profile_id: "image-profile", job_id: generationId, completed_assets: 1, total_assets: 1, error: null };
}

function imageResponse() {
  return { profile_id: "image-profile", coverage: { ready_decks: 1, total_decks: 2 }, matches: [{
    deck_id: deckId, generation_id: generationId, index_revision: 1, asset_id: assetId, sha256: checksum,
    slide_number: 1, occurrence_id: "slide-1-shape-1", scope: "graphics", role: "contextual_crop",
    distance: 0.2, filename: "team.pptx", media_type: "image/png",
    preview_url: `/v1/decks/${deckId}/generations/${generationId}/assets/${assetId}`,
    download_url: `/v1/decks/${deckId}/generations/${generationId}/assets/${assetId}`,
    warnings: [{ code: "crop", message: "Surrounding content may be present." }],
  }] };
}

test("parses image indexing separately from slide text and rejects impossible progress", () => {
  assert.equal(parseDeck({ ...validDeck(), image_search: imageStatus() }).image_search.state, "ready");
  assert.throws(() => parseDeck({ ...validDeck(), image_search: { ...imageStatus(), completed_assets: 2 } }), /progress/);
  assert.throws(() => parseDeck({ ...validDeck(), image_search: { ...imageStatus(), generation_id: "other" } }), /generation/);
});

test("image query uses the session and validates generation-bound matched downloads", async () => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  let fixture = imageResponse();
  globalThis.fetch = async (url, init) => {
    assert.equal(url, "/v1/image-search");
    assert.equal(init.signal, controller.signal);
    assert.equal(new Headers(init.headers).get("X-CSRF-Token"), "csrf-token");
    assert.equal(new Headers(init.headers).get("Authorization"), null);
    assert.deepEqual(JSON.parse(init.body), { query: "circular process", scope: "graphics", deck_id: deckId, limit: 1 });
    return Response.json(fixture);
  };
  try {
    const client = new LibraryClient("csrf-token");
    const query = () => client.imageSearch("circular process", "graphics", { deckId, limit: 1, signal: controller.signal });
    const result = await query();
    assert.equal(result.matches[0].warnings[0].code, "crop");
    for (const update of [
      { preview_url: "https://example.invalid/image.png" },
      { download_url: `/v1/decks/${deckId}/generations/${generationId}/assets/${generationId}` },
      { generation_id: assetId }, { scope: "slide_images" }, { role: "slide_preview" },
      { occurrence_id: null }, { distance: "0.2" }, { sha256: "bad" },
    ]) {
      fixture = imageResponse();
      Object.assign(fixture.matches[0], update);
      await assert.rejects(query(), /Invalid/);
    }
    fixture = imageResponse();
    fixture.matches.push({ ...fixture.matches[0] });
    await assert.rejects(query(), /Duplicate|limit/);
    fixture = imageResponse();
    fixture.coverage.ready_decks = 3;
    await assert.rejects(query(), /coverage/);
  } finally { globalThis.fetch = originalFetch; }
});

test("slide-image results require a slide preview and no graphic occurrence", async () => {
  const originalFetch = globalThis.fetch;
  const fixture = imageResponse();
  Object.assign(fixture.matches[0], { scope: "slide_images", role: "slide_preview", occurrence_id: null });
  globalThis.fetch = async () => Response.json(fixture);
  try {
    assert.equal((await new LibraryClient("csrf-token").imageSearch("whole slide", "slide_images")).matches[0].scope, "slide_images");
    fixture.matches[0].role = "original_picture";
    await assert.rejects(new LibraryClient("csrf-token").imageSearch("whole slide", "slide_images"), /identity/);
  } finally { globalThis.fetch = originalFetch; }
});

test("uncertain image retry keeps its idempotency key and parses the independent status", async () => {
  const originalFetch = globalThis.fetch;
  const keys = [];
  globalThis.fetch = async (url, init) => {
    assert.equal(url, `/v1/decks/${deckId}/image-search/retry`);
    keys.push(new Headers(init.headers).get("Idempotency-Key"));
    if (keys.length === 1) throw new TypeError("response lost");
    return Response.json(imageStatus());
  };
  try {
    const client = new LibraryClient("csrf-token");
    await assert.rejects(client.retryImageSearch(deckId), /response lost/);
    assert.equal((await client.retryImageSearch(deckId)).completed_assets, 1);
    assert.equal(keys[0], keys[1]);
  } finally { globalThis.fetch = originalFetch; }
});
