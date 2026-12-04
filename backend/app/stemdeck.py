import json
import logging
from pathlib import Path
import re
import shutil
import uuid

import httpx

from app.config import get_settings

logger = logging.getLogger("audio_portal.stemdeck")
STEMS = ("vocals", "drums", "bass", "guitar", "piano", "other")


class StemDeckError(RuntimeError):
    pass


class StemDeckAdapter:
    """HTTP adapter for StemDeck's current container API contract."""

    def __init__(self, base_url: str | None = None, timeout: float = 30):
        default_url = get_settings().stemdeck_urls.split(",", 1)[0].strip()
        self.base_url = (base_url or default_url).rstrip("/")
        self.timeout = timeout

    def separate(self, source: Path, destination: Path, progress=None) -> str:
        client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(connect=self.timeout, read=None, write=None, pool=self.timeout),
            # StemDeck rejects non-loopback HTTP requests unless the
            # originating browser scheme is HTTPS. This is an internal
            # service-to-service call, so mark the trusted Docker hop as the
            # TLS-terminated side of that origin check.
            headers={"X-Forwarded-Proto": "https"},
        )
        try:
            with source.open("rb") as audio:
                response = client.post(
                    "/api/jobs",
                    data={"stems": json.dumps(list(STEMS))},
                    files={"file": (source.name, audio, "application/octet-stream")},
                )
            return self._collect(client, response, destination, progress)
        except (httpx.HTTPError, OSError) as error:
            raise StemDeckError("StemDeck could not process this audio file.") from error
        finally:
            client.close()

    def separate_url(self, url: str, destination: Path, progress=None) -> str:
        client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(connect=self.timeout, read=None, write=None, pool=self.timeout),
            # See separate(): the worker calls StemDeck over the private
            # Compose network and has no browser secure-context requirement.
            headers={"X-Forwarded-Proto": "https"},
        )
        try:
            response = client.post("/api/jobs", json={"url": url, "stems": list(STEMS)})
            return self._collect(client, response, destination, progress)
        except (httpx.HTTPError, OSError) as error:
            raise StemDeckError("StemDeck could not process this YouTube video.") from error
        finally:
            client.close()

    def _collect(self, client, response, destination: Path, progress=None) -> str:
        response.raise_for_status()
        job_id = response.json().get("job_id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{12}", job_id):
            raise StemDeckError("StemDeck returned an invalid job identifier.")

        staging = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
        try:
            with client.stream("GET", f"/api/jobs/{job_id}/events", timeout=None) as events:
                events.raise_for_status()
                for line in events.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        state = json.loads(line[6:])
                    except json.JSONDecodeError as error:
                        raise StemDeckError("StemDeck sent malformed progress data.") from error
                    if progress:
                        progress(float(state.get("progress") or 0), str(state.get("stage") or "Separating"), state)
                    status = state.get("status")
                    if status == "done":
                        break
                    if status in {"error", "cancelled", "stopped"}:
                        logger.warning(
                            "StemDeck job %s ended with status %s: %s",
                            job_id,
                            status,
                            state.get("error_detail") or state.get("error") or "no detail",
                        )
                        raise StemDeckError("Audio separation failed. Please try another file.")
                else:
                    raise StemDeckError("StemDeck progress stream ended before completion.")

            staging.mkdir(parents=True, exist_ok=False)
            for name in STEMS:
                stem_response = client.get(f"/api/jobs/{job_id}/stems/{name}.wav")
                stem_response.raise_for_status()
                content_type = stem_response.headers.get("content-type", "").split(";", 1)[0].lower()
                if content_type not in {"audio/wav", "audio/x-wav"}:
                    raise StemDeckError(
                        f"StemDeck returned {content_type or 'an unknown format'} for the {name} stem; WAV is required."
                    )
                path = staging / f"{name}.wav"
                path.write_bytes(stem_response.content)
                if path.stat().st_size == 0:
                    raise StemDeckError(f"StemDeck returned an empty {name} stem.")
            if destination.exists():
                shutil.rmtree(destination)
            staging.replace(destination)
            return job_id
        finally:
            shutil.rmtree(staging, ignore_errors=True)
