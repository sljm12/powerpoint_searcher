# PowerPoint Searcher

PowerPoint Searcher is a local application for a team to upload `.pptx` decks, index their slide content, and find slides to reuse. Search results include slide previews and source details; the original deck remains available for download.

The repository contains a TypeScript frontend and independently startable Python services. The library owns uploaded decks and coordinates extraction. The extraction service validates and renders presentations. The search service indexes extracted slide text and speaker notes using PostgreSQL full-text search and vector search. This milestone provides text search; visual-meaning search remains future work. See the [project constitution](docs/constitution.md) and [text search design](docs/text-search-design.md) for scope and decisions.

## Run locally

Use Node.js 22.6 or later, Python 3.12 or later, `uv`, and LibreOffice Impress with its UNO bridge. The extraction renderer is verified in WSL2/Linux; native Windows rendering is unavailable. Start each service in its own terminal and follow its README for required private data directories and configuration.

1. Start the extraction service by following [services/powerpoint-extraction/README.md](services/powerpoint-extraction/README.md). It listens on `http://127.0.0.1:8001` by default.
2. Start the library service by following [services/library/README.md](services/library/README.md). It listens on `http://127.0.0.1:8000` by default and needs an `EX1_TOKEN` matching the extraction service token.
3. Start the search service by following [services/search/README.md](services/search/README.md). It requires its configured PostgreSQL/pgvector database and embedding endpoint. The library and search service must be configured to communicate with each other as documented in their service READMEs.
4. In `services/web-gateway/`, configure the gateway as described in its README and start it. In `frontend/`, copy `.env.example` to `.env.local` and run:

   ```powershell
   npm ci
   npm run dev
   ```

Start the web gateway in [services/web-gateway](services/web-gateway/README.md), then open the frontend's local Vite URL. Sign in with the configured team passphrase; the browser does not receive the library token. Generate and store service tokens and model credentials in protected local configuration; do not commit them. Speaker notes are indexed by default, and the active policy is shown before upload.

Service launchers have adjacent `run.sh.example` files without deployment credentials. Run an example with Bash, such as `bash services/library/run.sh.example`, after exporting the required secrets from private configuration. Use matching tokens between services. The Search example reads its private `.env` file; the SigLIP 2 example takes `cpu` or `cuda` as its argument. Follow each module's README for dependency installation and configuration, including gateway passphrase hash and salt generation. The Library, extraction, and gateway examples use local ports 8500, 8501, and 8081 respectively; Search reads its port from configuration, and SigLIP 2 defaults to 8765.

## Local pgvector database

The root Compose service runs PostgreSQL 18 with pgvector 0.8.7 for Search,
bound to `127.0.0.1:5434`. The private, Git-ignored `.env.pgvector` contains
`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `POSTGRES_PORT`,
populated from `set_db.bat`. On a new machine, create `.env.pgvector` with
those four settings before starting. Keep both files private.

From the repository root (Bash):

```sh
docker compose --env-file .env.pgvector up -d --wait pgvector
docker compose --env-file .env.pgvector exec -T pgvector sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "SELECT extname, extversion FROM pg_extension;"'
docker compose --env-file .env.pgvector stop pgvector
```

The initialization script enables `vector` when the volume is first created.
The named `pgvector-data` volume persists across container restarts and
`docker compose down`; `docker compose down -v` deletes it. Changing the
environment settings does not change existing database credentials or data.
Use the connection URL from `set_db.bat` as `SEARCH_DATABASE_URL` in private
Search configuration, then follow the service's migration instructions.
Keep library metadata in a separate database. Search owns its application
schema migrations; this setup provisions only the database and extension.
Follow the coordinated backup and restore guidance in the
[Search README](services/search/README.md).

## Module documentation

Each module documents its own configuration, API, dependencies, and independent verification commands:

- [Frontend](frontend/README.md)
- [PowerPoint extraction](services/powerpoint-extraction/README.md)
- [Library](services/library/README.md)
- [Search](services/search/README.md)
- [Local SigLIP 2 endpoint](services/siglip2/README.md): isolated CPU/CUDA environments for the image-search experiment.
- [Local PaddleOCR-VL endpoint](services/paddleocr-vl/README.md) provides CPU and CUDA launchers for image recognition.

## Project documents

- [Constitution](docs/constitution.md): durable product, architecture, and data-protection requirements.
- [Preliminary design](docs/design_doc.md): provisional architecture guidance.
- [Plans](docs/plans/): implementation details and feature-specific decisions.
