import subprocess
from pathlib import Path

import pytest

from app import youtube_audio
from app.youtube_audio import YoutubeAudioError, download_youtube_audio


class FakeYoutubeDL:
    duration = 1
    downloaded_count = 0

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def extract_info(self, _url, download=False):
        assert download is False
        return {"duration": self.duration}

    def process_ie_result(self, _info, download=False):
        assert download is True
        output = Path(self.options["outtmpl"].replace("%(ext)s", "mp3"))
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "libmp3lame", "-q:a", "2", "-y", str(output)],
            check=True,
            capture_output=True,
        )
        type(self).downloaded_count += 1


def test_download_youtube_audio_saves_validated_source(monkeypatch, tmp_path):
    monkeypatch.setattr(youtube_audio.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    target = tmp_path / "extracted" / "job" / "original.mp3"

    duration = download_youtube_audio("https://www.youtube.com/watch?v=mGTo22ei9Ko", target, 600)

    assert duration == pytest.approx(1, abs=0.1)
    assert target.is_file()


def test_download_youtube_audio_rejects_overlong_video_before_downloading(monkeypatch, tmp_path):
    monkeypatch.setattr(FakeYoutubeDL, "downloaded_count", 0)
    monkeypatch.setattr(FakeYoutubeDL, "duration", 601)
    monkeypatch.setattr(youtube_audio.yt_dlp, "YoutubeDL", FakeYoutubeDL)

    with pytest.raises(YoutubeAudioError, match="duration limit"):
        download_youtube_audio(
            "https://www.youtube.com/watch?v=mGTo22ei9Ko",
            tmp_path / "extracted" / "job" / "original.mp3",
            600,
        )

    assert FakeYoutubeDL.downloaded_count == 0
