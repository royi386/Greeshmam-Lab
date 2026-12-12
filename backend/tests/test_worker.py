from pathlib import Path
import uuid

from app.database import get_session_factory
from app.models import AudioJob
from app.worker import process_job


def test_youtube_job_separates_downloaded_audio_file(client, monkeypatch):
    _, _, settings = client
    job_id = str(uuid.uuid4())
    session = get_session_factory()()
    session.add(AudioJob(
        id=job_id,
        token_hash="a" * 64,
        filename="YouTube source",
        storage_path="",
        source_url="https://www.youtube.com/watch?v=mGTo22ei9Ko",
        size_bytes=0,
        duration_seconds=0,
        status="queued",
    ))
    session.commit()
    session.close()

    downloaded_path = settings.data_root / "extracted" / job_id / "original.mp3"
    separated_paths = []

    def fake_download(_url, destination, _max_duration):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"validated audio")
        return 12.0

    class FakeAdapter:
        def __init__(self, base_url=None):
            assert base_url == "http://stemdeck"

        def separate(self, source, destination, _progress):
            separated_paths.append((Path(source), destination))
            return "0123456789ab"

    monkeypatch.setattr("app.worker.download_youtube_audio", fake_download)
    monkeypatch.setattr("app.worker.StemDeckAdapter", FakeAdapter)
    monkeypatch.setattr("app.worker.create_preview_audio", lambda *_: None)

    process_job(job_id, "http://stemdeck", settings)

    assert separated_paths == [(downloaded_path, settings.data_root / "stems" / job_id)]
    session = get_session_factory()()
    job = session.get(AudioJob, job_id)
    assert job.status == "completed"
    assert job.stemdeck_job_id == "0123456789ab"
    session.close()
