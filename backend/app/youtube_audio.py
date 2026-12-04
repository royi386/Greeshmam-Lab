from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

from app.audio import AudioValidationError, canonical_youtube_url, inspect_audio_file


class YoutubeAudioError(RuntimeError):
    pass


def download_youtube_audio(url: str, destination: Path, max_duration_seconds: int) -> float:
    """Download a validated YouTube video's source audio for fine-tuned exports."""
    try:
        canonical, _ = canonical_youtube_url(url)
        if canonical != url:
            raise YoutubeAudioError("Only a canonical YouTube video URL can be downloaded.")

        destination.parent.mkdir(parents=True, exist_ok=True)
        options = {
            "format": "bestaudio/best",
            "outtmpl": str(destination.with_suffix(".%(ext)s")),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "2"}],
            "overwrites": True,
        }
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=False)
            duration = info.get("duration") if info else None
            if not isinstance(duration, (int, float)) or duration <= 0:
                raise YoutubeAudioError("YouTube did not provide a valid audio duration.")
            if duration > max_duration_seconds:
                raise YoutubeAudioError("YouTube audio exceeds the configured duration limit.")
            downloader.process_ie_result(info, download=True)

        actual_duration = inspect_audio_file(destination)
        if actual_duration > max_duration_seconds:
            destination.unlink(missing_ok=True)
            raise YoutubeAudioError("YouTube audio exceeds the configured duration limit.")
        return actual_duration
    except YoutubeAudioError:
        raise
    except (AudioValidationError, DownloadError, OSError) as error:
        destination.unlink(missing_ok=True)
        raise YoutubeAudioError("Could not retrieve the original YouTube audio.") from error
