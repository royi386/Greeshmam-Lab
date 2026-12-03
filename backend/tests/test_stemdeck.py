import json

from app.stemdeck import STEMS, StemDeckAdapter


class Response:
    def __init__(self, payload=None, content=b"RIFFwav"):
        self.payload = payload or {}
        self.content = content
        self.headers = {"content-type": "audio/wav"}

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class EventResponse(Response):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def iter_lines(self):
        yield "data: " + json.dumps({"status": "separating", "progress": 0.4, "stage": "Separating"})
        yield "data: " + json.dumps({"status": "done", "progress": 1, "stage": "Done"})


class FakeClient:
    stem_content_type = "audio/wav"

    def __init__(self, **kwargs):
        assert kwargs["headers"]["X-Forwarded-Proto"] == "https"
        self.upload = None

    def post(self, path, *, data=None, files=None, json=None):
        assert path == "/api/jobs"
        if json is not None:
            assert json["url"] == "https://www.youtube.com/watch?v=mGTo22ei9Ko"
            assert json["stems"] == list(STEMS)
        else:
            assert __import__("json").loads(data["stems"]) == list(STEMS)
            self.upload = files["file"]
        return Response({"job_id": "0123456789ab"})

    def stream(self, method, path, **_):
        assert (method, path) == ("GET", "/api/jobs/0123456789ab/events")
        return EventResponse()

    def get(self, path):
        assert path.startswith("/api/jobs/0123456789ab/stems/")
        response = Response(content=b"RIFF-audio")
        response.headers["content-type"] = self.stem_content_type
        return response

    def close(self):
        return None


def test_adapter_submits_streams_progress_and_stages_six_stems(tmp_path, monkeypatch):
    monkeypatch.setattr("app.stemdeck.httpx.Client", FakeClient)
    source = tmp_path / "upload.wav"
    source.write_bytes(b"source")
    destination = tmp_path / "stems" / "job-id"
    seen_progress = []

    native_job_id = StemDeckAdapter("http://stemdeck").separate(
        source, destination, lambda fraction, stage, *_: seen_progress.append((fraction, stage))
    )

    assert native_job_id == "0123456789ab"
    assert seen_progress[-1] == (1, "Done")
    assert {path.name for path in destination.iterdir()} == {f"{stem}.wav" for stem in STEMS}
    assert not list(tmp_path.glob(".job-id.*.tmp"))


def test_adapter_submits_canonical_youtube_url_as_json(tmp_path, monkeypatch):
    monkeypatch.setattr("app.stemdeck.httpx.Client", FakeClient)
    destination = tmp_path / "stems" / "youtube-job"
    job_id = StemDeckAdapter("http://stemdeck").separate_url(
        "https://www.youtube.com/watch?v=mGTo22ei9Ko", destination
    )

    assert job_id == "0123456789ab"
    assert {path.name for path in destination.iterdir()} == {f"{stem}.wav" for stem in STEMS}


def test_adapter_rejects_non_wav_stems(tmp_path, monkeypatch):
    monkeypatch.setattr("app.stemdeck.httpx.Client", FakeClient)
    monkeypatch.setattr(FakeClient, "stem_content_type", "audio/mpeg")
    destination = tmp_path / "stems" / "wrong-format"

    try:
        StemDeckAdapter("http://stemdeck").separate_url(
            "https://www.youtube.com/watch?v=mGTo22ei9Ko", destination
        )
    except Exception as error:
        assert "WAV is required" in str(error)
    else:
        raise AssertionError("The adapter accepted MP3 data under a WAV filename.")

    assert not destination.exists()
