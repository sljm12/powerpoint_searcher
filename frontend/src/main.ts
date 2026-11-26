import { LibraryClient, type Deck, type DeckState, type SearchGroup, type SearchMatch, type SearchPolicy, type ImageMatch, type ImageScope } from "./client";
import { openGallery, type Gallery } from "./gallery";
import "./style.css";

function requiredElement<T extends HTMLElement>(selector: string): T {
  const element = document.querySelector<T>(selector);
  if (element === null) throw new Error(`The library page is missing ${selector}.`);
  return element;
}

const tokenInput = requiredElement<HTMLInputElement>("#passphrase");
const connectForm = requiredElement<HTMLFormElement>("#connect-form");
const retryConnection = requiredElement<HTMLButtonElement>("#retry-connection");
const signOutButton = requiredElement<HTMLButtonElement>("#sign-out");
const uploadForm = requiredElement<HTMLFormElement>("#upload-form");
const fileInput = requiredElement<HTMLInputElement>("#deck-file");
const fileName = requiredElement<HTMLElement>("#file-name");
const notesPolicy = requiredElement<HTMLElement>("#notes-policy");
const status = requiredElement<HTMLElement>("#status");
const library = requiredElement<HTMLElement>("#library");
const deckList = requiredElement<HTMLElement>("#decks");
const cleanup = requiredElement<HTMLElement>("#cleanup");
const deletionList = requiredElement<HTMLElement>("#deletion-list");
const refreshButton = requiredElement<HTMLButtonElement>("#refresh");
const searchForm = requiredElement<HTMLFormElement>("#search-form");
const searchInput = requiredElement<HTMLInputElement>("#search-query");
const searchScope = requiredElement<HTMLSelectElement>("#search-scope");
const searchDeck = requiredElement<HTMLSelectElement>("#search-deck");
const searchQueryLabel = requiredElement<HTMLLabelElement>("#search-query-label");
const searchButton = requiredElement<HTMLButtonElement>("#search-submit");
const searchDisclosure = requiredElement<HTMLElement>("#search-disclosure");
const searchStatus = requiredElement<HTMLElement>("#search-status");
const searchResults = requiredElement<HTMLElement>("#search-results");

let client: LibraryClient | null = null;
let refreshTimer: number | undefined;
let gallery: Gallery | null = null;
let searchPolicy: SearchPolicy | null = null;
let imageSearchPolicy: SearchPolicy | null = null;
const resultVersions = new Map<string, { generation: string; revision: number; image: boolean }>();
let searchController: AbortController | null = null;
let searchSequence = 0;
let searchOffset: number | null = null;
const searchImageUrls = new Set<string>();
const libraryPage = requiredElement<HTMLElement>("#app");

function showStatus(message: string, kind: "info" | "error" = "info"): void {
  status.textContent = message;
  status.className = `status status-${kind}`;
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, className: string, text = ""): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function actionButton(label: string, action: (button: HTMLButtonElement) => void | Promise<void>, className = "button button-quiet"): HTMLButtonElement {
  const button = el("button", className, label);
  button.type = "button";
  button.addEventListener("click", () => void Promise.resolve(action(button)).catch(reportError));
  return button;
}

function reportError(error: unknown): void {
  showStatus(error instanceof Error ? error.message : "The request failed.", "error");
}

function showNotesPolicy(includeNotes: boolean): void {
  notesPolicy.textContent = includeNotes
    ? "Speaker notes are included in extracted content and can be read by library users. The original deck keeps its notes."
    : "Speaker notes are excluded from extracted content. The original deck keeps its notes.";
}

function selectedScope(): "slide_text" | ImageScope {
  return searchScope.value === "graphics" || searchScope.value === "slide_images" ? searchScope.value : "slide_text";
}

function activeSearchPolicy(): SearchPolicy | null {
  return selectedScope() === "slide_text" ? searchPolicy : imageSearchPolicy;
}

function showSearchPolicy(policy: SearchPolicy, images: SearchPolicy): void {
  const previous = activeSearchPolicy();
  searchPolicy = policy;
  imageSearchPolicy = images;
  const current = activeSearchPolicy();
  if (current?.maintenance || (previous !== null && previous.profile_id !== current?.profile_id)) resetSearch();
  for (const option of Array.from(searchScope.options)) {
    if (option.value !== "slide_text") option.disabled = images.state === "not_configured";
  }
  updateSearchMode();
}

function updateSearchMode(): void {
  const policy = activeSearchPolicy();
  const scope = selectedScope();
  searchQueryLabel.textContent = scope === "slide_text" ? "Search slide text and included speaker notes"
    : scope === "graphics" ? "Describe a graphic" : "Describe a slide image";
  searchButton.textContent = scope === "graphics" ? "Search graphics" : "Search slides";
  searchDisclosure.textContent = policy?.disclosure ?? "Search is not configured.";
  searchButton.disabled = policy?.state !== "ready" || policy.maintenance;
  if (policy?.maintenance) searchStatus.textContent = `${scope === "slide_text" ? "Slide-text" : "Image"} search is paused for profile maintenance. Refresh for current availability.`;
  else if (policy?.state !== "ready") searchStatus.textContent = policy?.state === "unavailable"
    ? "Search is temporarily unavailable. Your library remains available."
    : scope === "slide_text" ? "Text search is not configured." : "Image search is not configured.";
  else if (!searchResults.hasChildNodes()) searchStatus.textContent = "";
}

function stateLabel(state: DeckState): string {
  switch (state) {
    case "queued": return "Queued";
    case "processing": return "Extracting";
    case "extracted": return "Extracted";
    case "failed": return "Failed";
    case "deleting": return "Removing";
    case "deleted": return "Deleted";
    default: {
      const exhaustive: never = state;
      return exhaustive;
    }
  }
}

async function renderDecks(force = false): Promise<void> {
  const connected = client;
  if (connected === null) return;
  const [decks, deletions] = await Promise.all([connected.decks(), connected.deletions()]);
  if (connected !== client) return;
  for (const [deckId, version] of resultVersions) {
    const current = decks.find((deck) => deck.deck_id === deckId);
    const indexing = version.image ? current?.image_search : current?.search;
    if (!current || current.generation_id !== version.generation || indexing?.index_revision !== version.revision || indexing.state !== "ready") {
      resetSearch();
      searchStatus.textContent = "The library changed. Search again for current results.";
      break;
    }
  }
  const deckSelection = searchDeck.value;
  const desiredDecks = decks.filter((deck) => deck.generation_id !== null && deck.state !== "deleting" && deck.state !== "deleted");
  if (Array.from(searchDeck.options).slice(1).map((option) => `${option.value}:${option.textContent}`).join("|") !== desiredDecks.map((deck) => `${deck.deck_id}:${deck.filename}`).join("|")) {
    searchDeck.replaceChildren(new Option("All decks", ""), ...desiredDecks.map((deck) => new Option(deck.filename, deck.deck_id)));
    if (desiredDecks.some((deck) => deck.deck_id === deckSelection)) searchDeck.value = deckSelection;
    else if (deckSelection) resetSearch();
  }
  const pendingDeletions = deletions.filter((deletion) => deletion.state === "deleting");
  cleanup.hidden = pendingDeletions.length === 0;
  deletionList.replaceChildren(...pendingDeletions.map((deletion) => {
    const row = el("p", "deletion-row", `Deck ${deletion.deck_id} cleanup is in progress.`);
    row.dataset.operationId = deletion.operation_id;
    return row;
  }));

  if (!force && updateExistingDecks(decks)) {
    scheduleRefresh(decks, pendingDeletions.length);
    return;
  }
  deckList.replaceChildren();
  for (const deck of decks) {
    const article = el("article", "deck-card card");
    article.dataset.deckId = deck.deck_id;
    article.dataset.state = deck.state;
    article.dataset.generationId = deck.generation_id ?? "";
    article.dataset.searchState = deck.search?.state ?? "";
    article.dataset.searchProgress = `${deck.search?.completed_segments ?? 0}/${deck.search?.total_segments ?? 0}`;
    article.dataset.imageState = deck.image_search?.state ?? "";
    article.dataset.imageProgress = `${deck.image_search?.index_revision ?? 0}:${deck.image_search?.completed_assets ?? 0}/${deck.image_search?.total_assets ?? 0}`;
    const top = el("div", "deck-top");
    const title = el("div", "deck-title");
    title.append(el("h3", "", deck.filename));
    title.append(el("span", `state state-${deck.state}`, stateLabel(deck.state)));
    top.append(title);
    top.append(el("p", "deck-meta", `${deck.byte_length.toLocaleString()} bytes · Revision ${deck.source_revision}`));
    article.append(top);
    if (deck.search?.state === "queued" || deck.search?.state === "processing") {
      article.append(el("p", "search-index-status", `Search indexing ${deck.search.completed_segments} of ${deck.search.total_segments} text segments.`));
    } else if (deck.search?.state === "ready") {
      article.append(el("p", "search-index-status", `Search ready · ${deck.search.searchable_slides} searchable, ${deck.search.blank_slides} blank, ${deck.search.hidden_slides} hidden slides.`));
    } else if (deck.search?.state === "failed") {
      article.append(el("p", "error-copy", deck.search.error?.message ?? "Search indexing failed. Reprocess this deck to retry."));
      if (deck.search.error?.retryable) article.append(actionButton("Retry search indexing", async () => {
        await client?.retrySearch(deck.deck_id);
        await renderDecks(true);
      }, "button button-accent"));
    }

    if (deck.image_search?.state === "queued" || deck.image_search?.state === "processing") {
      article.append(el("p", "search-index-status", `Image indexing ${deck.image_search.completed_assets} of ${deck.image_search.total_assets} assets.`));
    } else if (deck.image_search?.state === "ready") {
      article.append(el("p", "search-index-status", `Image search ready · ${deck.image_search.total_assets} assets.`));
    } else if (deck.image_search?.state === "failed") {
      article.append(el("p", "error-copy", deck.image_search.error?.message ?? "Image indexing failed."));
      if (deck.image_search.error?.retryable) article.append(actionButton("Retry image indexing", async () => {
        await client?.retryImageSearch(deck.deck_id);
        await renderDecks(true);
      }, "button button-accent"));
    }

    if (deck.state === "queued" || deck.state === "processing") {
      article.append(el("p", "progress-copy", `${deck.stage} · ${deck.completed_slides} of ${deck.total_slides} slides`));
      const progress = el("progress", "progress");
      progress.max = Math.max(deck.total_slides, 1);
      progress.value = deck.completed_slides;
      progress.setAttribute("aria-label", `Processing ${deck.filename}`);
      article.append(progress);
    }
    if (deck.state === "failed" && deck.error) {
      article.append(el("p", "error-copy", deck.error.message));
      if (deck.error.retryable) article.append(actionButton("Retry extraction", async () => {
        await client?.act(deck.deck_id, "retry");
        await renderDecks(true);
      }, "button button-accent"));
    }
    if (deck.warnings.length > 0) for (const warning of deck.warnings) article.append(el("p", "warning", warning.message));

    if (deck.state !== "deleting" && deck.state !== "deleted") {
      article.append(actionButton("Download original deck", () => client?.download(deck.original_url, deck.filename), "button button-dark"));
      if (deck.generation_id !== null) {
        const previous = deck.state !== "extracted";
        const galleryButton = actionButton(previous ? "View previous generation" : "View slides and graphics", (opener) => {
          if (client === null) return;
          gallery?.close();
          gallery = openGallery({ client, deck, opener, libraryPage, onClose: () => {
            gallery = null;
            if (!opener.isConnected) {
              const replacement = deckList.querySelector<HTMLButtonElement>(`[data-gallery-deck="${deck.deck_id}"]`);
              (replacement ?? refreshButton).focus({ preventScroll: true });
            }
          } });
        }, "button button-quiet");
        galleryButton.dataset.galleryDeck = deck.deck_id;
        article.append(galleryButton);
      }
      if (deck.state === "extracted" && deck.generation_id !== null) {
        article.append(actionButton("Reprocess deck", async () => {
          await client?.act(deck.deck_id, "reprocess");
          resetSearch();
          searchStatus.textContent = "Search again for current results.";
          await renderDecks(true);
        }, "button button-quiet"));
      }
      article.append(actionButton("Delete deck", async () => {
        if (!window.confirm(`Delete ${deck.filename} and its extracted files?`)) return;
        const accepted = await client?.remove(deck.deck_id);
        if (accepted) {
          resetSearch();
          searchStatus.textContent = "Search again for current results.";
          void followDeletion(accepted).catch(reportError);
        }
        showStatus("Deck removed from the active library. Cleanup will finish in the background.");
        await renderDecks(true);
      }, "button button-danger"));
    } else {
      article.append(el("p", "hint", "Downloads are disabled while cleanup finishes."));
    }
    deckList.append(article);
  }
  if (decks.length === 0) deckList.append(el("div", "empty-state card", "Your library is ready for its first deck."));
  if (gallery !== null) {
    const openDeck = decks.find((deck) => deck.deck_id === gallery?.deckId);
    if (!openDeck || openDeck.state === "deleting" || openDeck.state === "deleted" || openDeck.generation_id !== gallery.generationId) gallery.close();
  }
  scheduleRefresh(decks, pendingDeletions.length);
}

function updateExistingDecks(decks: Deck[]): boolean {
  const cards = Array.from(deckList.querySelectorAll<HTMLElement>(".deck-card"));
  if (cards.length !== decks.length) return false;
  for (const deck of decks) {
    const card = cards.find((item) => item.dataset.deckId === deck.deck_id);
    if (!card || card.dataset.state !== deck.state || card.dataset.generationId !== (deck.generation_id ?? "") ||
        card.dataset.searchState !== (deck.search?.state ?? "") ||
        card.dataset.searchProgress !== `${deck.search?.completed_segments ?? 0}/${deck.search?.total_segments ?? 0}` ||
        card.dataset.imageState !== (deck.image_search?.state ?? "") ||
        card.dataset.imageProgress !== `${deck.image_search?.index_revision ?? 0}:${deck.image_search?.completed_assets ?? 0}/${deck.image_search?.total_assets ?? 0}`) return false;
  }
  for (const deck of decks) {
    const card = cards.find((item) => item.dataset.deckId === deck.deck_id);
    if (card && (deck.state === "queued" || deck.state === "processing")) {
      const text = card.querySelector<HTMLElement>(".progress-copy");
      const progress = card.querySelector<HTMLProgressElement>("progress");
      if (text) text.textContent = `${deck.stage} · ${deck.completed_slides} of ${deck.total_slides} slides`;
      if (progress) {
        progress.max = Math.max(deck.total_slides, 1);
        progress.value = deck.completed_slides;
      }
    }
  }
  return true;
}

function scheduleRefresh(decks: Deck[], pendingDeletions: number): void {
  window.clearTimeout(refreshTimer);
  if (pendingDeletions > 0 || decks.some((deck) => deck.state === "queued" || deck.state === "processing"
      || deck.search?.state === "queued" || deck.search?.state === "processing"
      || deck.image_search?.state === "queued" || deck.image_search?.state === "processing")) {
    refreshTimer = window.setTimeout(() => void renderDecks().catch(reportError), 1500);
  }
}

async function followDeletion(accepted: { operation_id: string }): Promise<void> {
  while (client !== null) {
    const operation = await client.operation(accepted.operation_id);
    if (operation.state === "succeeded") {
      showStatus("Deck and extracted files were removed.");
      return;
    }
    if (operation.state === "failed") {
      showStatus(operation.error?.message ?? "Deletion needs attention. Check cleanup status.", "error");
      return;
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1500));
  }
}

async function loadSession(): Promise<void> {
  try {
    const response = await fetch("/auth/session", { credentials: "same-origin", cache: "no-store" });
    if (response.status === 401) {
      client = null; library.hidden = true; connectForm.hidden = false; retryConnection.hidden = true;
      showStatus("Sign in to open the shared library.");
      return;
    }
    if (!response.ok) throw new Error(`Gateway connection failed (${response.status}). Retry when it is available.`);
    const state: unknown = await response.json();
    if (typeof state !== "object" || state === null || !("csrf_token" in state) || typeof state.csrf_token !== "string") throw new Error("Invalid gateway session response.");
    const connectedClient = new LibraryClient(state.csrf_token);
    const policy = await connectedClient.uploadPolicy();
    client = connectedClient;
    showNotesPolicy(policy.include_notes);
    showSearchPolicy(policy.search, policy.image_search);
    await renderDecks(true);
    library.hidden = false;
    connectForm.hidden = true;
    retryConnection.hidden = true;
    showStatus("Connected to the shared library.");
  } catch (error) { client = null; library.hidden = true; retryConnection.hidden = false; reportError(error); }
}

connectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = connectForm.querySelector<HTMLButtonElement>("button");
  if (button) button.disabled = true;
  try {
    const response = await fetch("/auth/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase: tokenInput.value }) });
    tokenInput.value = "";
    if (!response.ok) throw new Error(response.status === 429 ? "Too many attempts. Try again later." : "Sign-in failed. Check the passphrase and try again.");
    await loadSession();
  } catch (error) { reportError(error); }
  finally { if (button) button.disabled = false; }
});

retryConnection.addEventListener("click", () => void loadSession());
function endSession(message: string, kind: "info" | "error" = "info"): void {
  window.clearTimeout(refreshTimer);
  resetSearch();
  gallery?.close();
  gallery = null;
  searchStatus.textContent = "";
  deckList.replaceChildren();
  searchDeck.replaceChildren(new Option("All decks", ""));
  searchPolicy = null;
  imageSearchPolicy = null;
  library.hidden = true;
  client = null;
  connectForm.hidden = false;
  tokenInput.focus();
  showStatus(message, kind);
}

signOutButton.addEventListener("click", async () => {
  try { if (client) await client.request("/auth/logout", { method: "POST" }); }
  catch (error) { reportError(error); return; }
  endSession("Signed out.");
});
window.addEventListener("library-session-expired", (event) => {
  if (event instanceof CustomEvent && event.detail === client) {
    endSession("Your session expired. Sign in again.", "error");
  }
});

uploadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (client === null) return;
  const file = fileInput.files?.item(0);
  if (!file) return;
  try {
    const policy = await client.uploadPolicy();
    showNotesPolicy(policy.include_notes);
    showSearchPolicy(policy.search, policy.image_search);
    showStatus(`Uploading ${file.name}…`);
    await client.upload(file);
    fileInput.value = "";
    fileName.textContent = "No file selected";
    showStatus("Upload accepted. Extraction is queued.");
    await renderDecks(true);
  } catch (error) {
    reportError(error);
  }
});

refreshButton.addEventListener("click", () => void (async () => {
  if (client === null) return;
  const policy = await client.uploadPolicy();
  showNotesPolicy(policy.include_notes);
  showSearchPolicy(policy.search, policy.image_search);
  await renderDecks(true);
  showStatus("Library refreshed.");
})().catch(reportError));

function clearSearchResults(): void {
  for (const url of searchImageUrls) URL.revokeObjectURL(url);
  searchImageUrls.clear();
  searchResults.replaceChildren();
}

function resetSearch(): void {
  searchController?.abort();
  searchController = null;
  searchSequence += 1;
  resultVersions.clear();
  searchOffset = null;
  clearSearchResults();
}

function renderMatch(group: SearchGroup, match: SearchMatch, sequence: number): HTMLElement {
  resultVersions.set(group.deck_id, { generation: match.generation_id, revision: match.index_revision, image: false });
  const article = el("article", "search-match card");
  const preview = el("div", "search-preview");
  preview.append(el("p", "preview-message", "Loading slide preview…"));
  const details = el("div", "search-match-copy");
  details.append(el("p", "eyebrow", `SLIDE ${match.slide_number} · ${match.matched_channel === "notes" ? "SPEAKER NOTES" : "SLIDE TEXT"}`));
  details.append(el("p", "search-snippet", match.snippet));
  for (const warning of match.warning_metadata) details.append(el("p", "warning", warning.message));
  const open = actionButton(`Open slide ${match.slide_number}`, async (button) => {
    const connected = client;
    if (!connected) return;
    let current: Deck;
    try {
      current = await connected.deck(group.deck_id);
    } catch (error) {
      if (sequence !== searchSequence) return;
      resetSearch();
      searchStatus.textContent = "This slide could not be opened. Search again to refresh the results.";
      throw error;
    }
    if (sequence !== searchSequence) return;
    if (current.generation_id !== match.generation_id || current.search?.index_revision !== match.index_revision || current.search?.state !== "ready") {
      resetSearch();
      searchStatus.textContent = "This search result changed while you were browsing. Search again for the current slide.";
      return;
    }
    gallery?.close();
    gallery = openGallery({ client: connected, deck: current, opener: button, libraryPage, initialSlide: match.slide_number,
      onClose: () => { gallery = null; if (!button.isConnected) refreshButton.focus({ preventScroll: true }); } });
  }, "button button-quiet");
  details.append(open);
  article.append(preview, details);
  void (async () => {
    try {
      if (!client || sequence !== searchSequence) return;
      const url = await client.image(match.preview_url);
      if (!preview.isConnected || sequence !== searchSequence) { URL.revokeObjectURL(url); return; }
      searchImageUrls.add(url);
      const image = el("img", "search-slide-image");
      image.src = url;
      image.alt = `Slide ${match.slide_number} preview from ${group.filename}`;
      preview.replaceChildren(image);
    } catch {
      if (preview.isConnected && sequence === searchSequence) preview.replaceChildren(el("p", "preview-message", "Preview unavailable"));
    }
  })();
  return article;
}

function renderSearchGroups(groups: SearchGroup[], query: string, sequence: number, append = false): void {
  if (!append) clearSearchResults();
  for (const group of groups) {
    const section = el("section", "search-deck-group");
    section.append(el("h3", "search-deck-title", group.filename));
    section.append(actionButton("Download original deck",
      () => client?.download(`/v1/decks/${group.deck_id}/original`, group.filename), "button button-quiet"));
    for (const match of group.matches) section.append(renderMatch(group, match, sequence));
    const best = group.matches[0];
    if (group.has_more_matches && best) {
      let matchOffset = 0;
      const shownSlides = new Set(group.matches.map((match) => match.slide_number));
      const more = actionButton(`More matches in ${group.filename}`, async (button) => {
        if (!client) return;
        button.disabled = true;
        try {
          const response = await client.search(query, { deckId: group.deck_id, limit: 20,
            offset: matchOffset, ...(searchController ? { signal: searchController.signal } : {}) });
          if (sequence !== searchSequence) return;
          const additional = response.decks[0]?.matches ?? [];
          if (additional.some((match) => match.generation_id !== best.generation_id || match.index_revision !== best.index_revision)) {
            resetSearch();
            searchStatus.textContent = "This deck changed while you were browsing. Search again for current results.";
            return;
          }
          for (const match of additional) {
            if (shownSlides.has(match.slide_number)) continue;
            shownSlides.add(match.slide_number);
            section.insertBefore(renderMatch(group, match, sequence), button);
          }
          matchOffset = response.next_offset ?? matchOffset + additional.length;
          if (!response.decks[0]?.has_more_matches && response.next_offset === null) button.remove();
        } catch (error) {
          if (sequence === searchSequence) throw error;
        } finally {
          button.disabled = false;
        }
      }, "button button-small");
      section.append(more);
    }
    searchResults.append(section);
  }
}

function renderImageMatch(match: ImageMatch, sequence: number): HTMLElement {
  resultVersions.set(match.deck_id, { generation: match.generation_id, revision: match.index_revision, image: true });
  const article = el("article", "search-match image-search-match card");
  const preview = el("div", "search-preview");
  preview.append(el("p", "preview-message", "Loading matched image…"));
  const details = el("div", "search-match-copy");
  const role = match.role === "original_picture" ? "Original embedded picture" : match.role === "contextual_crop" ? "Slide crop"
    : match.role === "group_render" ? "Rendered group" : match.role === "slide_preview" ? "Slide image" : "Rendered graphic";
  details.append(el("h3", "search-deck-title", match.filename), el("p", "eyebrow", `SLIDE ${match.slide_number} · ${role}`));
  if (match.role === "contextual_crop") details.append(el("p", "warning", "Slide crop. It may include surrounding objects or the slide background. It is not an isolated graphic."));
  if (match.role === "original_picture") details.append(el("p", "hint", "The original embedded picture can include pixels cropped out on the slide."));
  for (const warning of match.warnings) details.append(el("p", "warning", warning.message));
  details.append(actionButton(match.occurrence_id === null ? `Open slide ${match.slide_number}` : `Open graphic on slide ${match.slide_number}`, async (button) => {
    const connected = client;
    if (!connected) return;
    let current: Deck;
    try {
      current = await connected.deck(match.deck_id);
    } catch (error) {
      if (connected !== client || sequence !== searchSequence) return;
      resetSearch();
      searchStatus.textContent = "This image could not be opened. Search again for current results.";
      throw error;
    }
    if (connected !== client || sequence !== searchSequence) return;
    if (current.generation_id !== match.generation_id || current.image_search?.index_revision !== match.index_revision ||
        current.image_search.state !== "ready" || current.image_search.profile_id !== imageSearchPolicy?.profile_id) {
      resetSearch();
      searchStatus.textContent = "This image result changed. Search again for the current asset.";
      return;
    }
    gallery?.close();
    gallery = openGallery({ client: connected, deck: current, opener: button, libraryPage,
      initialSlide: match.slide_number, ...(match.occurrence_id !== null ? { initialOccurrence: match.occurrence_id } : {}),
      onClose: () => { gallery = null; if (!button.isConnected) refreshButton.focus({ preventScroll: true }); } });
  }, "button button-quiet"));
  details.append(actionButton("Download matched image", () => client?.download(match.download_url,
    `${match.filename}-slide-${match.slide_number}-${match.role}.${match.media_type === "image/jpeg" ? "jpg" : "png"}`), "button button-dark"));
  details.append(actionButton("Download original deck", () => client?.download(`/v1/decks/${match.deck_id}/original`, match.filename), "button button-quiet"));
  article.append(preview, details);
  void (async () => {
    const connected = client;
    if (!connected || sequence !== searchSequence) return;
    try {
      const url = await connected.image(match.preview_url);
      if (!preview.isConnected || sequence !== searchSequence || connected !== client) { URL.revokeObjectURL(url); return; }
      searchImageUrls.add(url);
      const image = el("img", "search-slide-image");
      image.alt = `${role} from ${match.filename}, slide ${match.slide_number}`;
      image.addEventListener("error", () => {
        URL.revokeObjectURL(url);
        searchImageUrls.delete(url);
        if (preview.isConnected && sequence === searchSequence) preview.replaceChildren(el("p", "preview-message", "Preview unavailable"));
      }, { once: true });
      image.src = url;
      preview.replaceChildren(image);
    } catch {
      if (preview.isConnected && sequence === searchSequence) preview.replaceChildren(el("p", "preview-message", "Preview unavailable"));
    }
  })();
  return article;
}

async function submitImageSearch(query: string, scope: ImageScope, sequence: number): Promise<void> {
  const connected = client;
  if (!connected) return;
  searchStatus.textContent = scope === "graphics" ? "Searching indexed graphics…" : "Searching indexed slide images…";
  try {
    const result = await connected.imageSearch(query, scope, { limit: 20,
      ...(searchDeck.value ? { deckId: searchDeck.value } : {}), ...(searchController ? { signal: searchController.signal } : {}) });
    if (sequence !== searchSequence || connected !== client) return;
    if (result.profile_id !== imageSearchPolicy?.profile_id) {
      resetSearch();
      searchStatus.textContent = "The image model changed. Refresh the library and search again.";
      return;
    }
    searchStatus.textContent = `${result.coverage.ready_decks} of ${result.coverage.total_decks} decks are ready for image search. Showing up to 20 images. Results are ranked visual matches, not confidence scores.`;
    clearSearchResults();
    if (!result.matches.length) searchResults.append(el("p", "empty-state card", result.coverage.ready_decks < result.coverage.total_decks
      ? "Image indexing is still in progress. Try again as more decks become ready."
      : "No matching images were found in the indexed library."));
    else for (const match of result.matches) searchResults.append(renderImageMatch(match, sequence));
  } catch (error) {
    if (sequence !== searchSequence || connected !== client || (error instanceof DOMException && error.name === "AbortError")) return;
    searchStatus.textContent = error instanceof Error ? error.message : "Image search failed. Try again.";
    searchResults.append(el("p", "error-copy", "Image search could not be completed. Check model availability and try again."));
  }
}

async function submitSearch(query: string, offset = 0, append = false): Promise<void> {
  const policy = activeSearchPolicy();
  if (!client || policy?.state !== "ready" || policy.maintenance) return;
  if (!append) {
    resetSearch();
    searchController = new AbortController();
  }
  const sequence = searchSequence;
  const scope = selectedScope();
  if (scope !== "slide_text") {
    await submitImageSearch(query, scope, sequence);
    return;
  }
  searchStatus.textContent = "Searching indexed slides…";
  try {
    const result = await client.search(query, { ...(searchDeck.value ? { deckId: searchDeck.value } : {}), limit: 20, offset, ...(searchController ? { signal: searchController.signal } : {}) });
    if (sequence !== searchSequence) return;
    searchOffset = result.next_offset;
    const notes = result.warnings.map((warning) => warning.message);
    if (result.mode === "lexical") notes.unshift("Semantic matching is unavailable. These results use slide text only; cross-language and meaning-based matches may be missing.");
    searchStatus.textContent = [result.degraded ? "Search is degraded." : "", ...notes,
      `${result.coverage.searchable_slides ?? 0} of ${result.coverage.eligible_slides ?? 0} visible slides are searchable. ${result.coverage.blank_slides ?? 0} are blank and ${result.coverage.hidden_slides ?? 0} are hidden.`].filter(Boolean).join(" ");
    if (!result.decks.length && result.mode === "lexical") searchResults.append(el("p", "empty-state card", "No lexical matches were found. Semantic matching is currently unavailable."));
    else if (!result.decks.length) {
      const pending = deckList.querySelector('[data-state="queued"],[data-state="processing"],[data-search-state="queued"],[data-search-state="processing"]');
      const empty = pending ? "Indexing is still in progress. Try again after the decks are ready."
        : !deckList.querySelector(".deck-card") ? "The library is empty. Upload a deck to start searching."
        : !result.coverage.searchable_slides ? "The library has no searchable slide text or speaker notes yet."
        : "No matching slides were found in the indexed library.";
      searchResults.append(el("p", "empty-state card", empty));
    }
    else renderSearchGroups(result.decks, query, sequence, append);
    searchResults.querySelector(".more-decks")?.remove();
    if (searchOffset !== null) searchResults.append(actionButton("More matching decks", () => submitSearch(query, searchOffset ?? 0, true), "button button-quiet more-decks"));
  } catch (error) {
    if (sequence !== searchSequence || (error instanceof DOMException && error.name === "AbortError")) return;
    searchStatus.textContent = error instanceof Error ? error.message : "Search request failed.";
    if (!append) searchResults.append(el("p", "error-copy", "Search could not be completed. Check the connection and try again."));
  }
}

for (const control of [searchScope, searchDeck]) control.addEventListener("change", () => {
  resetSearch();
  updateSearchMode();
});

searchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void submitSearch(searchInput.value.trim());
});
fileInput.addEventListener("change", () => {
  fileName.textContent = fileInput.files?.item(0)?.name ?? "No file selected";
});

void loadSession();
