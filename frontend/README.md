# PowerPoint library frontend

The TypeScript frontend uploads PowerPoint decks through the web gateway. It shows extraction and search status, ranked slide previews, graphic renditions, warnings, and authenticated downloads. It does not call backend services directly or handle their credentials.

## Configure and run

Install Node.js 22.6 or later. Copy `.env.example` to `.env.local`; `VITE_GATEWAY_URL` points Vite's development proxy at the gateway. Configure and start the gateway as described in [its README](../services/web-gateway/README.md).

```powershell
npm ci
npm run dev
```

Open the local URL printed by Vite. Sign in with the shared team passphrase. The gateway keeps its library credential server-side and gives the browser an HttpOnly session cookie. The frontend keeps the session CSRF token in memory.

After connection, the upload form shows whether speaker notes will be included. The frontend refreshes this policy before upload. The original deck keeps its notes in either policy.

Build static files with:

```powershell
npm run build
```

The build writes `dist/`. The gateway serves these files and proxies `/v1` to the library. Build and deploy the frontend with the gateway.

## Browse slides

Choose **View slides and graphics** on a deck to open its gallery. Previews load automatically. Use **Slides per row** to choose one to six columns. On narrow screens, the gallery scrolls horizontally when the selected columns do not fit.

Select a slide to open its full preview, speaker notes, and extracted components in a modal. Excluded notes, slides without notes, and older manifests without note data are identified. Slide PNG, rendered graphic, and original embedded picture downloads retain their existing behavior and warnings. Close the modal with **Close slide** or Escape. Choose **Back to library** to return to the deck list. The row setting lasts for the current gallery visit.

## Search slides and images

Choose **Slide text**, **Graphics**, or **Slide images**, optionally select a deck, then enter a phrase or question. Graphics and Slide images are available when the administrator enables image search and its local model is configured. Each scope uses its own readiness and processing disclosure. For Slide text, submit the search form when text search is ready. Results group slides by deck, show the best matching slide first, identify whether slide text or speaker notes matched, and offer more matches from that deck. Choose **Open slide** to enter the existing gallery at that slide. Reprocessing, replacement, and deletion are checked against the current generation before a result opens.

The Slide text policy notice names the configured model and processing location. Native slide text, included notes, and query text are sent to that configured text embedding endpoint. If semantic inference is unavailable after indexing, results are labelled lexical-only and the interface explains that cross-language and meaning-based matches may be missing.

For Graphics and Slide images, results show the matched rendition, source filename and slide number, asset role, authenticated download, and an action to open the source. **Open graphic** focuses the exact occurrence in the slide dialog. Contextual crops carry a surrounding-content warning. Original embedded pictures are labelled because their bytes can include pixels cropped out on the slide. Download the original deck to reuse editable source content where available.

Image indexing status and retry are shown separately on each deck. Query results report ready-deck coverage during backfill. The initial image result page is bounded to 20 matches; use the deck filter to narrow it. Image results use local visual embeddings of selected pixels and query text. Ranking distances are not confidence estimates. Model failures display actionable errors instead of an empty successful search. Image maintenance does not disable Slide text.

Changing the scope or deck filter cancels the active request and clears old previews. Sign-out, generation replacement and index revision changes discard stale results and release browser preview URLs. Opening a result rechecks current deck, generation and image revision before loading its gallery.

## Verify

```powershell
npm run check
npm test
npm run build
```

The TypeScript compiler checks strict types before Vite builds the page. `npm test` checks runtime parsing of deck, manifest and search responses, image asset-route confinement, scope identities, image progress and uncertain keyed retry. The live upload, download, warning, retry, and deletion workflows require the library and extraction services. Their commands and limits are documented in their own READMEs.

With Vite and the gateway running, open `/tests/gallery.html` for browser assertions against the actual gallery module and synthetic local previews. The page reports `PASS` after checking automatic previews, adjustable columns, the selected slide modal, download routes, warnings, failure retry, focus restoration, and late image cleanup. It then leaves a sample gallery open for visual and keyboard checks. The fixture is not included in the production build.

Open `/tests/search.html` with Vite running for deterministic browser checks through the actual search UI and client. It exercises text search and both image scopes, deck filtering, independent progress, authenticated matched previews/downloads, crop warnings, coverage, exact graphic focus and focus return, and stale request and URL cleanup. Both browser fixtures report `PASS` when complete and require no private deck content. They verify UI behavior with controlled HTTP responses; real model relevance and cross-service deletion remain integration checks.
