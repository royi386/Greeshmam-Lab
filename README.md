# Greeshmam Lab Audio Portal

A self-hosted audio workspace built with React, FastAPI, PostgreSQL, Redis, and Docker Compose. It includes YouTube-first intake, token-protected jobs, live progress and queue estimates, six-stem preview controls, FFmpeg mix export, and Android-installable PWA support.

## Deploy with Docker Desktop

1. On a PC with Docker Desktop, clone this repository and open its folder:

   ```powershell
   git clone https://github.com/royi386/Greeshmam-Lab.git
   cd Greeshmam-Lab
   Copy-Item .env.example .env
   ```

2. Set a unique `POSTGRES_PASSWORD` in `.env`.
3. Start Docker Desktop and make sure its Linux engine is running. Run `docker compose up -d`; Compose pulls the published portal images from GHCR. For a local source build, run `docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build`.
4. Open `http://localhost:4444`. Manage the project, inspect containers, and view logs in Docker Desktop's Containers view.

The `Test and publish Docker images` GitHub Actions workflow runs the backend tests and builds the frontend on each push to `main`, then publishes both images to `ghcr.io/royi386/greeshmam-lab`. It also runs validation for pull requests. The backend image is shared by the API and worker. The workflow publishes `backend-latest` and `frontend-latest` for `main`, plus commit-specific tags.

The published `greeshmam-lab` container package is public. Its images support anonymous GHCR pulls, so another PC does not need a GitHub login.

The API, PostgreSQL, Redis, and StemDeck have no published host ports. Only the frontend is exposed on port 4444. Uploaded files and copied stems are stored in the `audio_data` volume and automatically removed after 24 hours by the worker. Database, StemDeck job data, and the shared model cache use persistent volumes.

Compose uses StemDeck's floating `latest` image tag. It is configured CPU-only with WAV stem output to match the portal's preview and export routes. Its model cache persists in the `stemdeck_models` volume. Upstream can update `latest` at any time; pull that tag with `docker compose pull stemdeck` before restarting the services.

## Implemented API

- `GET /api/health/live` — process liveness.
- `GET /api/health/ready` — PostgreSQL and Redis readiness.
- `POST /api/jobs` — validates and stores an audio upload, then queues a job. Returns a one-time access token.
- `POST /api/jobs/youtube` — accepts an HTTPS YouTube watch, short, shorts, or embed URL, canonicalizes it to the fixed `youtube.com` host, and queues it with a one-time access token.
- `GET /api/jobs/{job_id}` — reads job status with the `X-Job-Token` header.
- `GET /api/jobs/{job_id}/events` — token-protected Server-Sent Events status stream consumed by the frontend.
- `GET /api/jobs/{job_id}/stems/{name}.wav` — token-protected individual stem download (`vocals`, `drums`, `bass`, `guitar`, `piano`, or `other`).
- `GET /api/jobs/{job_id}/source` — token-protected original audio preview used by the fine-tuning timeline.
- `POST /api/jobs/{job_id}/mix` — token-protected FFmpeg export of selected stems and gains as WAV, MP3, or FLAC.
- `POST /api/jobs/{job_id}/project` — token-protected `.greeshmam.zip` export of the source, six stems, mixer settings, section ranges, and remaining retention time.
- `POST /api/jobs/import` — validates and imports a project archive as a completed workflow with a new access token and a fresh 24-hour retention window.

Anonymous job access uses a random capability token; only its SHA-256 digest is stored. The API enforces a 400 MiB and 10-minute limit, extension and FFprobe content validation, a per-client rate limit, one active processing job, and two waiting slots. Jobs run in FIFO order through one worker and one StemDeck instance. Audio files are addressed on disk by a generated UUID, not by the supplied filename.

The portal keeps each accepted job and its access token in that browser's local storage until its server-side expiry. Reopening the portal in the same browser restores queued, processing, failed, and completed jobs. Completed workflows can be transferred between systems with **Export project** and **Import project**; the archive carries the original audio, six WAV stems, fine-tuning sections, and mixer controls. Each imported project starts a fresh 24-hour retention window. Project archives are limited to 2 GiB by default (`MAX_PROJECT_BYTES`). When using an external reverse proxy, configure its request body limit and timeout to allow project archives of the desired size.

## Current limitation

The workers integrate with StemDeck's HTTP API (`POST /api/jobs` for audio files, SSE job events, and six `/stems/{name}.wav` routes). YouTube audio is fetched and validated by the backend with yt-dlp, then uploaded to StemDeck as a local audio file; this works with StemDeck's online link import setting disabled. Since Compose follows the floating `latest` tag, check the adapter against upstream API changes when updating the image. StemDeck is AGPL-3.0-only; network deployments must meet its source-offer requirements. Only submit YouTube content you are authorized to process and comply with applicable platform terms.

The mixer offers individual stem preview, enable/solo/mute/volume controls, and aligned FFmpeg export. Fine tuning can restore original audio in up to 20 selected time ranges for uploaded and YouTube sources. YouTube URLs pass a strict host/ID allowlist, and yt-dlp stores a temporary source copy for export while StemDeck performs separation. To install the PWA on Android, open the portal through an HTTPS domain in Chrome and choose **Install app** from the portal or browser menu; plain HTTP access by LAN IP is not an installable secure origin. Behind Nginx Proxy Manager, set `TRUSTED_PROXY_HOPS=2` only when the proxy overwrites/extends `X-Forwarded-For` as expected; local development defaults to trusting no forwarded hops. This is a development stack, not a public-ready service.

## Tests

Run the backend tests in Docker:

```powershell
docker compose run --build --rm backend-tests
```

The GitHub Actions workflow runs those tests and builds the frontend image before publishing. The frontend is type-checked and bundled during its Docker build.
