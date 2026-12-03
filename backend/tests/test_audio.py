import pytest

from app.audio import AudioValidationError, canonical_youtube_url, validate_extension


@pytest.mark.parametrize("filename", ["song.mp3", "voice.WAV", "mix.flac", "recording.m4a"])
def test_accepts_supported_audio_extensions(filename):
    assert validate_extension(filename) == "." + filename.rsplit(".", 1)[1].lower()


@pytest.mark.parametrize("filename", ["song.exe", "cover.png", "no-extension"])
def test_rejects_non_audio_extensions(filename):
    with pytest.raises(AudioValidationError):
        validate_extension(filename)


def test_canonicalizes_reference_youtube_watch_url_without_fetching():
    canonical, video_id = canonical_youtube_url("https://www.youtube.com/watch?v=mGTo22ei9Ko")
    assert video_id == "mGTo22ei9Ko"
    assert canonical == "https://www.youtube.com/watch?v=mGTo22ei9Ko"


@pytest.mark.parametrize("url", [
    "http://www.youtube.com/watch?v=mGTo22ei9Ko",
    "https://youtube.com.evil.example/watch?v=mGTo22ei9Ko",
    "https://127.0.0.1/watch?v=mGTo22ei9Ko",
    "https://www.youtube.com/watch?v=not-a-video-id",
    "https://www.youtube.com/watch?v=mGTo22ei9Ko&v=aaaaaaaaaaa",
])
def test_rejects_noncanonical_or_non_youtube_urls(url):
    with pytest.raises(AudioValidationError):
        canonical_youtube_url(url)