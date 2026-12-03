import json
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


SUPPORTED_EXTENSIONS = {".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"}
SUPPORTED_FORMATS = {"flac", "mp3", "ogg", "opus", "wav", "mov", "mp4"}
YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class AudioValidationError(ValueError):
    pass


def validate_extension(filename: str) -> str:
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise AudioValidationError("Unsupported audio extension.")
    return extension


def canonical_youtube_url(value: str) -> tuple[str, str]:
    if not value or len(value) > 2048:
        raise AudioValidationError("Enter a valid YouTube video URL.")
    try:
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as error:
        raise AudioValidationError("Enter a valid YouTube video URL.") from error

    allowed_hosts = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
    if parsed.scheme != "https" or host not in allowed_hosts or port not in (None, 443):
        raise AudioValidationError("Only HTTPS YouTube video URLs are accepted.")
    if parsed.username or parsed.password or parsed.fragment:
        raise AudioValidationError("Enter a valid YouTube video URL.")

    video_id = ""
    if host == "youtu.be":
        video_id = parsed.path.removeprefix("/")
    elif parsed.path == "/watch":
        ids = parse_qs(parsed.query, keep_blank_values=True).get("v", [])
        video_id = ids[0] if len(ids) == 1 else ""
    else:
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] in {"shorts", "embed"}:
            video_id = parts[1]

    if not YOUTUBE_ID.fullmatch(video_id):
        raise AudioValidationError("The URL must point to a single YouTube video.")
    return f"https://www.youtube.com/watch?v={video_id}", video_id


def inspect_audio_file(path: Path) -> float:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "format=duration,format_name", "-of", "json", str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        metadata = json.loads(result.stdout)["format"]
        formats = set(metadata["format_name"].split(","))
        duration = float(metadata["duration"])
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, json.JSONDecodeError) as error:
        raise AudioValidationError("The uploaded file is not a readable audio file.") from error

    if not formats.intersection(SUPPORTED_FORMATS):
        raise AudioValidationError("The uploaded audio format is not supported.")
    if duration <= 0:
        raise AudioValidationError("The audio file has no playable duration.")
    return duration