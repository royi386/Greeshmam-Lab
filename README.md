# Stemroom Audio Portal

A self-hosted audio workspace built with React, FastAPI, PostgreSQL, Redis, and Docker Compose. It includes upload/job intake, a pinned StemDeck adapter, per-job progress, six-stem preview controls, and FFmpeg mix export.

## Deploy with Docker Desktop

1. On a PC with Docker Desktop, clone this repository and open its folder:

   ```powershell
   git clone https://github.com/royi386/auxmix.git
   cd auxmix
   Copy-Item .env.example .env
   ```

2. Set a unique `POSTGRES_PASSWORD` in `.env`.
3. Start Docker Desktop and make sure its Linux engine is running. Run `docker compose up -d`; Compose pulls the published portal images from GHCR.
4. Open `http://localhost:8080` (or the configured `WEB_PORT`). Manage the project, inspect containers, and view logs in Docker Desktop's Containers view.

The `Test and publish Docker images` GitHub Actions workflow runs the backend tests and builds the frontend on each push to `main`, then publishes both images to `ghcr.io/royi386/auxmix`. It also runs validation for pull requests. The backend image is shared by the API and worker. The workflow publishes `backend-latest` and `frontend-latest` for `main`, plus commit-specific tags.

After the first successful publish, make the `auxmix` container package public in the repository's **Packages → auxmix → Package settings**. GHCR requires public visibility for anonymous pulls; once public, any PC can pull the images without a GitHub login. This is a one-time package setting.

The API, PostgreSQL, Redis, and StemDeck have no published host ports. Only the frontend is exposed. Uploaded files and copied stems are stored in the `audio_data` volume and automatically removed after 24 hours by the worker. Database, Redis, StemDeck jobs, and model-cache data use separate persistent volumes.

The Compose configuration pins StemDeck `0.21.0`; its published CPU image is approximately 3.4 GB. StemDeck is configured CPU-only with WAV stem output to match the portal's preview and export routes. Its model cache persists in the `stemdeck_models` volume.

## Implemented API

- `GET /api/health/live` — process liveness.
- `GET /api/health/ready` — PostgreSQL and Redis readiness.
- `POST /api/jobs` — validates and stores an audio upload, then queues a job. Returns a one-time access token.
- `POST /api/jobs/youtube` — accepts an HTTPS YouTube watch, short, shorts, or embed URL, canonicalizes it to the fixed `youtube.com` host, and queues it with a one-time access token.
- `GET /api/jobs/{job_id}` — reads job status with the `X-Job-Token` header.
- `GET /api/jobs/{job_id}/events` — token-protected Server-Sent Events status stream consumed by the frontend.
- `GET /api/jobs/{job_id}/stems/{name}.wav` — token-protected individual stem download (`vocals`, `drums`, `bass`, `guitar`, `piano`, or `other`).
- `POST /api/jobs/{job_id}/mix` — token-protected FFmpeg export of selected stems and gains as WAV, MP3, or FLAC.

Anonymous job access uses a random capability token; only its SHA-256 digest is stored. The API enforces a 400 MiB and 30-minute limit, extension and FFprobe content validation, a per-client rate limit, and one active plus two waiting queue slots. The 400 MiB ceiling is hard-coded in pinned StemDeck v0.21.0; the portal cap matches it so uploads are not accepted and then rejected downstream. Audio files are addressed on disk by a generated UUID, not by the supplied filename.

## Current limitation

The worker integrates with StemDeck 0.21.0's internal HTTP API (`POST /api/jobs` for files or validated YouTube URLs, SSE job events, and six `/stems/{name}.wav` routes). Keep the adapter aligned when deliberately upgrading the pinned image. StemDeck is AGPL-3.0-only; network deployments must meet its source-offer requirements. The current release has a hard-coded 400 MiB upload cap, so the portal cap is 400 MiB rather than the requested 500 MB. Only submit YouTube content you are authorized to process and comply with applicable platform terms.

The mixer offers individual stem preview, enable/solo/mute/volume controls, and aligned FFmpeg export. YouTube URLs pass a strict host/ID allowlist and are handed to StemDeck's own URL validator/downloader; a separate direct yt-dlp adapter and synchronized simultaneous multi-lane live preview are not implemented. HTTPS setup and full public-service abuse/security hardening remain outstanding. Behind Nginx Proxy Manager, set `TRUSTED_PROXY_HOPS=2` only when the proxy overwrites/extends `X-Forwarded-For` as expected; local development defaults to trusting no forwarded hops. This is a development stack, not a public-ready service.

## Tests

Run the backend tests in Docker:

```powershell
docker compose run --build --rm backend-tests
```

The GitHub Actions workflow runs those tests and builds the frontend image before publishing. The frontend is type-checked and bundled during its Docker build.
