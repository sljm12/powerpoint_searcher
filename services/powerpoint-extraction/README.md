# PowerPoint extraction service

This independently startable Python service validates `.pptx` uploads, extracts source text and picture bytes, renders slides and drawable objects with LibreOffice, and publishes a durable, versioned manifest. It owns its jobs, private work copies, metadata, and output assets. It does not perform embeddings or search indexing.

## Install and run

Use Python 3.12 or later and `uv`. Install LibreOffice Impress and its UNO bridge for the same operating system. Linux also needs bubblewrap, a systemd user manager with delegated cgroup v2 memory and process limits, and fonts. Use a dedicated NTFS directory on Windows or a private Linux filesystem directory. The repository is on exFAT and is not suitable for service data.

```powershell
uv sync --locked
$env:EX1_TOKEN = '<random secret of at least 32 bytes>'
$env:EX1_DATA_DIR = "$env:LOCALAPPDATA\PowerPointSearcher\extraction"
uv run python -m powerpoint_extraction
```

### Run in WSL2

The verified Linux deployment uses Ubuntu 24.04 in WSL2. Native Windows rendering is unavailable, so run the service inside WSL even when the rest of the application runs on Windows.

1. In Windows PowerShell, install and start the Ubuntu 24.04 distribution:

   ```powershell
   wsl --install -d Ubuntu-24.04
   wsl -d Ubuntu-24.04
   ```

2. In the Ubuntu shell, install the Linux renderer dependencies and fonts:

   ```sh
   sudo apt update
   sudo apt install bubblewrap fonts-liberation2 libreoffice-impress python3-uno
   ```

   WSL must run systemd, and its user manager must have delegated cgroup v2 memory and process limits. If systemd is not enabled, add this to `/etc/wsl.conf`:

   ```ini
   [boot]
   systemd=true
   ```

   Then run `wsl --shutdown` from PowerShell and reopen Ubuntu. The service fails closed at startup if bubblewrap or the required cgroup limits are unavailable.

3. Clone the repository inside the WSL Linux filesystem, or use an existing checkout. Keep the virtual environment and service data under your Linux home directory. Do not place them under `/mnt/d`; the repository's exFAT-backed drive does not support the required private-file permissions.

4. From the repository root in Ubuntu, install the service and start it:

   ```sh
   cd services/powerpoint-extraction
   export UV_PROJECT_ENVIRONMENT="$HOME/.cache/powerpoint-extraction-venv"
   uv sync --locked
   export EX1_TOKEN="$(openssl rand -hex 32)"
   export EX1_DATA_DIR="$HOME/.local/share/powerpoint-extraction"
   export EX1_BRIDGE=/usr/bin/python3
   export EX1_OFFICE=/usr/bin/soffice
   uv run python -m powerpoint_extraction
   ```

   Keep the exported token in this shell. The service listens on `127.0.0.1:8001`; from Windows, WSL forwards that loopback port to `http://localhost:8001`. Check readiness with `curl http://localhost:8001/health`. Stop the service with `Ctrl+C`.

To run the automated checks instead, use `uv run --locked pytest -q`, `uv run --locked mypy src`, and `uv run --locked ruff check src tests` from the service directory. WSL2 test results are recorded in [evidence/checks.md](evidence/checks.md).

The service binds to `127.0.0.1:8001` by default. `EX1_HOST` and `EX1_PORT` configure the listener. The renderer initializes during startup. `/health` reports whether the configured confined runtime is ready. Native Windows rendering currently fails closed because LibreOffice's UNO pipe cannot be reached inside the tested zero-capability AppContainer. Linux rendering requires the documented bubblewrap and cgroup setup. There is no unconfined fallback.

The service reads speaker notes by default when the library submits `include_notes=true`. `EX1_NOTES_TEXT_LIMIT` sets the per-slide character cap and defaults to 4096. Values must be between 1 and 4096. The service stores the cap with each job, so queued work and retries keep the same limit after restart or configuration changes.

Jobs stored before notes-policy capture default to exclusion when retried. Reprocess the deck at a new revision to apply inclusion or the current text cap. Existing idempotency keys still return their original jobs.

`EX1_DATA_DIR` must be an empty, dedicated directory. Windows startup protects it with a current-user-only ACL and rejects links. Linux requires owner-only permissions. One service process owns the directory through an exclusive lifetime lock. Run one server worker and one instance per directory.

The `run.sh` helper defaults to port `8501`: run `bash run.sh` from this service directory. Override it with `EX1_PORT=8502 bash run.sh`, or edit the default in the script.

## API and behavior

All content routes require `Authorization: Bearer $EX1_TOKEN`. The service accepts multipart uploads at `POST /v1/decks/{deck_id}/extractions`, then exposes job status, a validated source and rendition manifest, authenticated asset downloads, retry, and deletion. The complete contract, schemas, errors, and limits are in [API.md](API.md). Public OpenAPI routes are disabled; `create_app(...).openapi()` generates the contract for local checks.

Extraction is complete only when every required slide preview and drawable occurrence has a valid rendition or explicit supported outcome. Original embedded picture bytes remain separately downloadable. Failed conversions do not replace a previous complete generation. Deletion fences jobs and publication before removing content. Linux confinement currently covers LibreOffice conversion; Python package inspection still runs in the service process. See [LIMITATIONS.md](LIMITATIONS.md) for unresolved security, platform, and fidelity gates.

## Remove external hyperlinks

To remove external hyperlinks from a presentation that upload validation rejects, run this from the service directory:

```sh
uv run --locked python scripts/strip_hyperlinks.py input.pptx output.pptx
```

The command writes a new file and reports the number of hyperlink relationships removed from slides, notes, and other presentation parts. It preserves the original, visible text, and internal slide navigation. Other external relationships, such as linked media, still require separate handling before upload.

## Verify independently

```powershell
uv run --locked pytest -q
uv run mypy src
uv run ruff check src tests
```

Linux renderer and live HTTP evidence is retained under [evidence](evidence/README.md). The renderer proof uses trusted fixtures and demonstrates source-to-renderer coverage; it is not a general guarantee of PowerPoint pixel fidelity. The automated suite checks source validation, lifecycle behavior, API boundaries, and renderer adapter behavior. Linux-only confinement and real LibreOffice tests skip on Windows. Exact cross-platform commands and results are in [evidence/checks.md](evidence/checks.md).

The repeatable Linux capacity probe is documented in [probes/CAPACITY.md](probes/CAPACITY.md). It checks 20-slide coverage and 100 sequential deck identities through the HTTP API. Run it on a fresh, private Linux data directory before making deployment capacity claims.

## Dependencies

Python dependencies are pinned by `uv.lock`. LibreOffice and its Python UNO bridge are OS dependencies, not downloaded by `uv`. The Linux bridge must match the system LibreOffice installation. Renderer and archive limits are documented in `LIMITATIONS.md` and the API contract.
