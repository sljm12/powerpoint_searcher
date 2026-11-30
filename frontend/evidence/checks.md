# Frontend checks

Run on Windows with Node.js 22.17.1 on 2026-11-07 from `frontend/`.

| Command | Result |
| --- | --- |
| `npm run check` | Passed. |
| `npm test` | 7 passed. Node emitted its documented experimental type-stripping warning. |
| `npm run build` | Passed with Vite 7.3.7. |

The tests exercise runtime parsing of deck and manifest responses, malformed checksums, asset URL confinement to the expected deck generation, retained-generation validation during reprocessing, and upload-key replay after network loss or an uncertain 502 response. No live browser workflow, screenshot, video, or keyboard-only interaction run was performed. Browser-control app approval timed out.

## Text-search continuation check

On 2026-11-14, `npm run check`, `npm test` (9 passed), and `npm run build` passed. A fresh browser inventory found no browser automation surface because the browser access host was unavailable. No live page, responsive layout, keyboard flow, or screenshot was verified.

## Image-search browser workflow — 2026-11-26

On Linux x86-64 with Node.js 26.12.0, `npm run check`, `npm test` (13 passed), and `npm run build` passed. No frontend dependency was added.

Headless Chromium ran `/tests/search.html` through Vite and reported `PASS`. The fixture drives the actual frontend modules with controlled HTTP responses. It checks the existing text search workflow plus Graphics and Slide images, the deck filter, independent image progress, local processing disclosure, ready-deck coverage, authenticated matched previews/downloads, crop warnings, exact source occurrence focus, focus return, late responses after scope changes and sign-out, and old preview URL release. The `/tests/gallery.html` regression fixture also reported `PASS`, including gallery integration, previews, row controls, notes/modal content, downloads, warnings, retry, focus and asynchronous URL cleanup. Its integration hook now follows Vite's timestamped module imports so it exercises the same client class after hot reloads.

The browser fixtures contain only synthetic content. They establish UI and client behavior; representative model relevance, hardware capacity, and real cross-service publication/deletion require the separate running-system checks. Image search stays unavailable in the UI when its policy is absent or disabled; its status does not block Slide text.
