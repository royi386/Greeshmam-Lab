import subprocess
from pathlib import Path


class PreviewAudioError(RuntimeError):
    pass


def create_preview_audio(source: Path, destination: Path) -> None:
    """Create a browser-friendly, stereo 128 kbps MP3 preview."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.stem}.working.mp3")
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "44100",
        "-c:a", "libmp3lame", "-b:a", "128k", str(temporary),
    ]
    try:
        result = subprocess.run(command, capture_output=True, check=False, timeout=600)
        if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
            detail = result.stderr.decode("utf-8", "replace")[-500:]
            raise PreviewAudioError(detail or "FFmpeg did not produce a preview.")
        temporary.replace(destination)
    except (OSError, subprocess.SubprocessError) as error:
        temporary.unlink(missing_ok=True)
        raise PreviewAudioError("Could not create browser preview audio.") from error
    except PreviewAudioError:
        temporary.unlink(missing_ok=True)
        raise
