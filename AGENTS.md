 # AGENTS.md – Audio Portal Development Instructions

## 1. Project Objective

Develop a self-hosted, Docker-based public web portal that allows users to:

1. Upload audio files or submit YouTube URLs.
2. Separate audio into six individual stems using StemDeck (Demucs htdemucs_6s).
3. Preview each individual audio track.
4. Select or deselect tracks.
5. Adjust individual track volume.
6. Combine selected tracks into one audio file.
7. Download the final mixed audio.

The application must be mobile-friendly, responsive and easy to use.

## 2. Technology Stack

- Frontend: React + TypeScript + Vite
- Backend: Python FastAPI
- Audio separation: StemDeck
- YouTube extraction: yt-dlp
- Audio processing: FFmpeg
- Job queue: Redis
- Database: PostgreSQL
- Deployment: Docker Compose
- Reverse proxy: Nginx Proxy Manager
- Development: VS Code and Codex

## 3. Audio Separation

Use StemDeck with the Demucs six-stem model.

Expected tracks:
- Vocals
- Drums
- Bass
- Guitar
- Piano
- Other

Do not recreate the separation algorithm.

Integrate StemDeck through a dedicated backend adapter. Inspect the exact pinned StemDeck release, its API, request format, response format, file paths and progress reporting before implementing integration.

Do not assume its internal API is stable across releases.

## 4. YouTube Integration

Use yt-dlp directly from the backend.

Requirements:
- Accept valid YouTube URLs only.
- Extract audio.
- Convert to a format supported by StemDeck using FFmpeg.
- Validate URL and prevent SSRF and access to internal network addresses.
- Never execute user input directly in shell commands.
- Respect copyright and applicable platform terms.
- Process only content users are authorised to use.

YTDLnis is an Android application and must not be used as the server-side backend.

## 5. Audio Mixer

Create a clean six-track mixer.

Each track must provide:
- Enable/disable.
- Play/preview.
- Volume control from 0% to 150%.
- Individual mute.
- Solo functionality.

Mixer must support:
- Live preview using Web Audio API.
- Combining selected tracks.
- Export using FFmpeg.
- MP3, WAV and FLAC output.

Maintain original track alignment and duration during mixing.

## 6. User Requirements

- Public access.
- No registration or login.
- Maximum audio duration: 30 minutes.
- Initial maximum upload size: 500 MB.
- Basic mixer initially.
- Mobile and desktop compatibility.
- Internet access through HTTPS.

Because the service is public and anonymous, implement abuse prevention:
- IP-based rate limiting.
- Upload limits.
- Queue limits.
- Random job identifiers and download tokens.
- File validation.
- Automatic cleanup after 24 hours.
- Maximum one active separation job initially.
- Maximum two waiting jobs initially.
- Prevent users from accessing other users' files.

Do not expose StemDeck, Redis or PostgreSQL publicly.

## 7. Server Environment

Initial hosting:
- Existing OpenMediaVault server.
- Intel Core i5-6500.
- CPU-only processing initially.

Design the application so that audio separation can later move to a separate NVIDIA GPU worker without changing the frontend.

Do not assume that the existing CPU can handle multiple concurrent 30-minute separation jobs.

## 8. Docker Requirements

All services must be deployable using Docker Compose.

Required services:
- Frontend
- FastAPI backend
- Audio worker
- Redis
- PostgreSQL
- StemDeck

Use persistent volumes for:
- Database.
- Audio uploads.
- Extracted audio.
- Six separated tracks.
- Final exports.
- StemDeck model cache.

Use environment variables for configuration and secrets.

Never commit passwords, API keys or credentials.

Pin tested container versions for production.

## 9. Development Rules

1. Inspect the existing project before modifying files.
2. Preserve working functionality.
3. Work in small, independently testable stages.
4. Do not replace the entire application when a targeted change is sufficient.
5. Use clean, modular and documented code.
6. Add error handling and logging.
7. Validate all user inputs on the backend.
8. Never trust frontend validation alone.
9. Use asynchronous processing for long-running audio operations.
10. Provide progress updates to the frontend using Server-Sent Events or WebSockets.
11. Test each feature before proceeding.
12. Update README.md and Docker Compose configuration when necessary.

## 10. Development Stages

Stage 1: Development environment and frontend scaffold.

Stage 2: Audio upload, file validation and job management.

Stage 3: StemDeck six-track separation integration.

Stage 4: YouTube audio extraction using yt-dlp.

Stage 5: Six-track mixer and FFmpeg export.

Stage 6: Security, rate limiting, cleanup and production deployment.

## 11. Current Task

Start by inspecting the existing repository and Docker Compose configuration.

Verify that the frontend, backend, PostgreSQL and Redis services work.

Do not implement all features at once.

Complete Stage 2 first, test it, and report:
- Files created or modified.
- API endpoints implemented.
- Docker changes.
- Test results.
- Remaining issues.

Wait for approval before starting the next major stage.

## 12. Final Quality Objective

The finished product must be a reliable, simple, attractive and responsive audio separation and mixing portal.

Prioritise stability, security, processing efficiency and ease of use over unnecessary features.