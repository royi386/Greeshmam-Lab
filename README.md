# Stemroom Audio Portal

A self-hosted audio workspace built with React, FastAPI, PostgreSQL, Redis, and Docker Compose. It includes YouTube-first intake, token-protected jobs, live progress and queue estimates, six-stem preview controls, FFmpeg mix export, and Android-installable PWA support.

## Deploy with Docker Desktop

1. On a PC with Docker Desktop, clone this repository and open its folder:

   ```powershell
   git clone https://github.com/royi386/auxmix.git
   cd auxmix
   Copy-Item .env.example .env
   ```

2. Set a unique `POSTGRES_PASSWORD` in `.env`.
3. Start Docker Desktop and make sure its Linux engine is running. Run `docker compose up -d`; Compose pulls the published portal images from GHCR.
4. Open `http://localhost:4444`. Manage the project, inspect containers, and view logs in Docker Desktop's Containers view.

The `Test and publish Docker images` GitHub Actions workflow runs the backend tests and builds the frontend on each push to `main`, then publishes both images to `ghcr.io/royi386/auxmix`. It also runs validation for pull requests. The backend image is shared by the API and worker. The workflow publishes `backend-latest` and `frontend-latest` for `main`, plus commit-specific tags.

The published `auxmix` container package is public. Its images support anonymous GHCR pulls, so another PC does not need a GitHub login.

The API, PostgreSQL, Redis, and both StemDeck workers have no published host ports. Only the frontend is exposed on port 4444. Uploaded files and copied stems are stored in the `audio_data` volume and automatically removed after 24 hours by the worker. Database, each StemDeck job store, and the shared model cache use persistent volumes.

Compose tracks StemDeck's `latest` image tag and checks it during `docker compose up`; the current upstream release is `0.21.0`, which matches the API contract tested by this adapter. StemDeck's published CPU image is approximately 3.4 GB. It is configured CPU-only with WAV stem output to match the portal's preview and export routes. Its model cache persists in the `stemdeck_models` volume.

## Implemented API

- `GET /api/health/live` — process liveness.
- `GET /api/health/ready` — PostgreSQL and Redis readiness.
- `POST /api/jobs` — validates and stores an audio upload, then queues a job. Returns a one-time access token.
- `POST /api/jobs/youtube` — accepts an HTTPS YouTube watch, short, shorts, or embed URL, canonicalizes it to the fixed `youtube.com` host, and queues it with a one-time access token.
- `GET /api/jobs/{job_id}` — reads job status with the `X-Job-Token` header.
- `GET /api/jobs/{job_id}/events` — token-protected Server-Sent Events status stream consumed by the frontend.
- `GET /api/jobs/{job_id}/stems/{name}.wav` — token-protected individual stem download (`vocals`, `drums`, `bass`, `guitar`, `piano`, or `other`).
- `POST /api/jobs/{job_id}/mix` — token-protected FFmpeg export of selected stems and gains as WAV, MP3, or FLAC.

Anonymous job access uses a random capability token; only its SHA-256 digest is stored. The API enforces a 400 MiB and 10-minute limit, extension and FFprobe content validation, a per-client rate limit, two active processing lanes, and two waiting slots. Each lane has its own StemDeck instance because StemDeck processes one separation at a time per instance. Audio files are addressed on disk by a generated UUID, not by the supplied filename.

## Current limitation

The workers integrate with StemDeck's internal HTTP API (`POST /api/jobs` for files or validated YouTube URLs, SSE job events, and six `/stems/{name}.wav` routes). The current upstream release is 0.21.0; review the adapter before accepting a new floating `latest` image. StemDeck is AGPL-3.0-only; network deployments must meet its source-offer requirements. Only submit YouTube content you are authorized to process and comply with applicable platform terms.

The mixer offers individual stem preview, enable/solo/mute/volume controls, and aligned FFmpeg export. YouTube URLs pass a strict host/ID allowlist and are handed to StemDeck's own URL validator/downloader. To install the PWA on Android, open the portal through an HTTPS domain in Chrome and choose **Install app** from the portal or browser menu; plain HTTP access by LAN IP is not an installable secure origin. Behind Nginx Proxy Manager, set `TRUSTED_PROXY_HOPS=2` only when the proxy overwrites/extends `X-Forwarded-For` as expected; local development defaults to trusting no forwarded hops. This is a development stack, not a public-ready service.

## Tests

Run the backend tests in Docker:

```powershell
docker compose run --build --rm backend-tests
```

The GitHub Actions workflow runs those tests and builds the frontend image before publishing. The frontend is type-checked and bundled during its Docker build.
