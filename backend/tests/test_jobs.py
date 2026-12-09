import array
import io
import math
import shutil
import subprocess
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import wave

from app.database import get_session_factory
from app.main import get_client_ip, token_digest
from app.models import AudioJob, ConversionRecord, ExportRecord, utc_now
from app.worker import cleanup_expired_jobs


def test_conversion_counter_counts_completed_jobs_and_persists_after_job_cleanup(client):
    test_client, _, settings = client
    job_id, _ = create_completed_job(settings)
    session = get_session_factory()()
    session.add(ConversionRecord(job_id=job_id, completed_at=utc_now()))
    session.add(ConversionRecord(job_id=str(uuid.uuid4()), completed_at=utc_now()))
    session.commit()
    session.close()

    response = test_client.get("/api/stats/conversions")

    assert response.status_code == 200
    assert response.json() == {"conversions": 2}


def test_portal_counters_persist_after_expired_job_cleanup(client):
    test_client, _, settings = client
    job_id, _ = create_completed_job(settings)
    export_id = str(uuid.uuid4())
    session = get_session_factory()()
    job = session.get(AudioJob, job_id)
    job.expires_at = utc_now() - timedelta(hours=1)
    session.add(ExportRecord(id=export_id, job_id=job_id))
    session.commit()
    session.close()

    cleanup_expired_jobs()

    assert test_client.get("/api/stats").json() == {"conversions": 1, "exports": 1}
    session = get_session_factory()()
    assert session.get(AudioJob, job_id) is None
    assert session.get(ConversionRecord, job_id) is not None
    assert session.get(ExportRecord, export_id) is not None
    session.close()


def test_reset_job_expiry_extends_workflow_by_24_hours(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)

    response = test_client.post(
        f"/api/jobs/{job_id}/reset-expiry",
        headers={"X-Job-Token": token},
    )

    assert response.status_code == 200
    expires_at = datetime.fromisoformat(response.json()["expires_at"])
    remaining_seconds = (expires_at - utc_now()).total_seconds()
    assert 23 * 60 * 60 < remaining_seconds <= 24 * 60 * 60


def test_reset_job_expiry_requires_job_token(client):
    test_client, _, settings = client
    job_id, _ = create_completed_job(settings)

    response = test_client.post(f"/api/jobs/{job_id}/reset-expiry")

    assert response.status_code == 404


def test_project_export_and_import_preserve_audio_sections_and_start_fresh_retention(client):
    test_client, _, settings = client
    settings.max_upload_bytes = 10 * 1024 * 1024
    settings.max_project_bytes = 10 * 1024 * 1024
    job_id, token = create_completed_job(settings)
    stems_path = settings.data_root / "stems" / job_id
    for stem in ("drums", "bass", "guitar", "piano", "other"):
        shutil.copyfile(stems_path / "vocals.wav", stems_path / f"{stem}.wav")
    session = get_session_factory()()
    original = session.get(AudioJob, job_id)
    original.expires_at = utc_now() + timedelta(hours=7, minutes=30)
    session.commit()
    session.close()
    mixer_settings = {
        "tracks": {
            "vocals": {"enabled": True, "gain": 80, "muted": False},
            "drums": {"enabled": False, "gain": 120, "muted": True},
        },
        "solo": "vocals",
        "start_cue_enabled": True,
        "start_cue_offset": -0.2,
        "format": "flac",
    }
    export = test_client.post(
        f"/api/jobs/{job_id}/project",
        headers={"X-Job-Token": token},
        json={"fine_tuning": True, "sections": [{"start": 0.1, "end": 0.8}], "mixer_settings": mixer_settings},
    )

    assert export.status_code == 200
    assert export.headers["content-type"].startswith("application/zip")
    imported = test_client.post(
        "/api/jobs/import",
        files={"file": ("project.greeshmam.zip", export.content, "application/zip")},
    )

    assert imported.status_code == 201
    project = imported.json()
    assert project["status"] == "completed"
    assert project["project_settings"] == {
        "fine_tuning": True,
        "sections": [{"start": 0.1, "end": 0.8}],
        "mixer_settings": {
            "tracks": {
                "vocals": {"enabled": True, "gain": 80.0, "muted": False},
                "drums": {"enabled": False, "gain": 120.0, "muted": True},
                "bass": {"enabled": True, "gain": 100.0, "muted": False},
                "guitar": {"enabled": True, "gain": 100.0, "muted": False},
                "piano": {"enabled": True, "gain": 100.0, "muted": False},
                "other": {"enabled": True, "gain": 100.0, "muted": False},
            },
            "solo": "vocals",
            "start_cue_enabled": True,
            "start_cue_offset": -0.2,
            "format": "flac",
        },
    }
    imported_expiry = datetime.fromisoformat(project["expires_at"])
    remaining = (imported_expiry - utc_now()).total_seconds()
    assert settings.job_ttl_hours * 60 * 60 - 10 < remaining <= settings.job_ttl_hours * 60 * 60
    stem = test_client.get(
        f"/api/jobs/{project['id']}/stems/vocals.wav",
        headers={"X-Job-Token": project["access_token"]},
    )
    assert stem.status_code == 200


def test_upload_creates_token_gated_job(client, monkeypatch):
    test_client, _, _ = client
    monkeypatch.setattr("app.main.inspect_audio_file", lambda _: 42.5)
    response = test_client.post("/api/jobs", files={"file": ("song.mp3", b"audio", "audio/mpeg")})

    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "queued"
    assert len(job["access_token"]) >= 40
    assert test_client.get(f"/api/jobs/{job['id']}").status_code == 404
    detail = test_client.get(
        f"/api/jobs/{job['id']}", headers={"X-Job-Token": job["access_token"]}
    )
    assert detail.status_code == 200
    assert detail.json()["filename"] == "song.mp3"


def test_upload_rejects_unsupported_extension(client):
    test_client, _, settings = client
    response = test_client.post("/api/jobs", files={"file": ("image.png", b"not audio")})

    assert response.status_code == 415
    assert list((settings.data_root / "uploads").iterdir()) == []


def test_upload_limit_removes_partial_file(client):
    test_client, _, settings = client
    response = test_client.post("/api/jobs", files={"file": ("large.mp3", b"x" * 17)})

    assert response.status_code == 413
    assert list((settings.data_root / "uploads").iterdir()) == []


def test_full_queue_rejects_upload_and_cleans_file(client, monkeypatch):
    test_client, redis, settings = client
    redis.lists["audio:active"].append("running-job")
    redis.lists["audio:waiting"].extend(["waiting-one", "waiting-two"])
    monkeypatch.setattr("app.main.inspect_audio_file", lambda _: 42.5)
    response = test_client.post("/api/jobs", files={"file": ("song.mp3", b"audio")})

    assert response.status_code == 429
    assert list((settings.data_root / "uploads").iterdir()) == []


def test_duration_limit_removes_upload(client, monkeypatch):
    test_client, _, settings = client
    monkeypatch.setattr("app.main.inspect_audio_file", lambda _: 1801)
    response = test_client.post("/api/jobs", files={"file": ("long.mp3", b"audio")})

    assert response.status_code == 413
    assert list((settings.data_root / "uploads").iterdir()) == []


def test_ten_minute_duration_limit_removes_upload(client, monkeypatch):
    test_client, _, settings = client
    monkeypatch.setattr("app.main.inspect_audio_file", lambda _: 601)
    response = test_client.post("/api/jobs", files={"file": ("too-long.mp3", b"audio")})

    assert response.status_code == 413
    assert "10-minute" in response.json()["detail"]
    assert list((settings.data_root / "uploads").iterdir()) == []


def create_completed_job(settings, filename="song.wav", source_url=None):
    job_id = str(uuid.uuid4())
    token = "test-job-access-token"
    stems_path = settings.data_root / "stems" / job_id
    stems_path.mkdir(parents=True)
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-y", str(stems_path / "vocals.wav")],
        check=True,
        capture_output=True,
    )
    source_folder = "extracted" if source_url else "uploads"
    upload_path = settings.data_root / source_folder / (f"{job_id}/original.wav" if source_url else "song.wav")
    upload_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-y", str(upload_path)],
        check=True,
        capture_output=True,
    )
    session = get_session_factory()()
    session.add(AudioJob(
        id=job_id,
        token_hash=token_digest(token),
        filename=filename,
        storage_path=str(upload_path),
        source_url=source_url,
        size_bytes=10,
        duration_seconds=1,
        status="completed",
        stems_path=str(stems_path),
        created_at=utc_now(),
        updated_at=utc_now(),
    ))
    session.commit()
    session.close()
    return job_id, token


def test_stem_download_requires_job_token(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)

    assert test_client.get(f"/api/jobs/{job_id}/stems/vocals.wav").status_code == 404
    response = test_client.get(
        f"/api/jobs/{job_id}/stems/vocals.wav",
        headers={"X-Job-Token": token},
    )
    assert response.status_code == 200
    assert response.content[:4] == b"RIFF"
    assert test_client.get(
        f"/api/jobs/{job_id}/stems/../../song.wav",
        headers={"X-Job-Token": token},
    ).status_code in {404, 405}


def test_browser_preview_requires_job_token_and_creates_128kbps_mp3(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)
    url = f"/api/jobs/{job_id}/previews/vocals.mp3"

    assert test_client.get(url).status_code == 404
    response = test_client.get(url, headers={"X-Job-Token": token})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/mpeg")
    assert response.headers["cache-control"] == "private, max-age=86400"
    assert response.headers["vary"] == "X-Job-Token"
    preview = settings.data_root / "stems" / job_id / "preview-vocals.mp3"
    assert preview.is_file()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=bit_rate", "-of", "default=noprint_wrappers=1:nokey=1", str(preview)],
        capture_output=True,
        check=True,
        text=True,
    )
    assert int(probe.stdout.strip()) == 128000


def test_original_source_preview_requires_job_token(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)

    assert test_client.get(f"/api/jobs/{job_id}/source").status_code == 404
    response = test_client.get(
        f"/api/jobs/{job_id}/source",
        headers={"X-Job-Token": token},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF"


def test_original_source_preview_restores_missing_youtube_copy(client, monkeypatch):
    test_client, _, settings = client
    job_id, token = create_completed_job(
        settings,
        filename="Night Drive",
        source_url="https://www.youtube.com/watch?v=mGTo22ei9Ko",
    )
    session = get_session_factory()()
    job = session.get(AudioJob, job_id)
    Path(job.storage_path).unlink(missing_ok=True)
    job.storage_path = ""
    session.commit()
    session.close()

    def fake_download(_url, destination, _max_duration):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"ID3test")
        return 1.0

    monkeypatch.setattr("app.main.download_youtube_audio", fake_download)
    response = test_client.get(
        f"/api/jobs/{job_id}/source",
        headers={"X-Job-Token": token},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"ID3test"
    session = get_session_factory()()
    assert session.get(AudioJob, job_id).storage_path.endswith("original.mp3")
    session.close()


def test_mix_export_requires_token_and_applies_valid_format(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)
    request_body = {"stems": ["vocals"], "gains": [1.0], "format": "wav"}

    assert test_client.post(f"/api/jobs/{job_id}/mix", json=request_body).status_code == 404
    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json=request_body,
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["x-export-filename"] == "song Mix.wav"
    assert "filename*=utf-8''song%20Mix.wav" in response.headers["content-disposition"]
    assert response.content[:4] == b"RIFF"
    assert test_client.get("/api/stats").json() == {"conversions": 1, "exports": 1}


def test_mix_export_uses_youtube_title_in_download_filename(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(
        settings,
        filename="Night: Drive / Live",
        source_url="https://www.youtube.com/watch?v=mGTo22ei9Ko",
    )

    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json={"stems": ["vocals"], "gains": [1.0], "format": "mp3"},
    )

    assert response.status_code == 200
    assert response.headers["x-export-filename"] == "Night Drive Live Mix.mp3"
    assert "Night%20Drive%20Live%20Mix.mp3" in response.headers["content-disposition"]


def test_mix_export_adds_original_audio_in_selected_ranges(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)

    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json={"stems": ["vocals"], "gains": [0], "format": "wav", "original_ranges": [{"start": 0.2, "end": 0.8}]},
    )

    assert response.status_code == 200
    with wave.open(io.BytesIO(response.content), "rb") as rendered:
        rate = rendered.getframerate()
        channels = rendered.getnchannels()
        samples = array.array("h")
        samples.frombytes(rendered.readframes(rendered.getnframes()))

    def rms(start, end):
        first = int(start * rate) * channels
        last = int(end * rate) * channels
        interval = samples[first:last]
        return math.sqrt(sum(sample * sample for sample in interval) / max(1, len(interval)))

    assert rms(0.05, 0.15) < 1
    assert rms(0.3, 0.7) > 100
    assert rms(0.85, 0.95) < 1


def test_mix_export_matches_original_level_to_stem_mix(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)
    drums = settings.data_root / "stems" / job_id / "drums.wav"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-af", "volume=0.1", "-y", str(drums)],
        check=True,
        capture_output=True,
    )

    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json={"stems": ["vocals", "drums"], "gains": [0, 1], "format": "wav", "original_ranges": [{"start": 0.2, "end": 0.8}]},
    )

    assert response.status_code == 200
    with wave.open(io.BytesIO(response.content), "rb") as rendered:
        rate = rendered.getframerate()
        channels = rendered.getnchannels()
        samples = array.array("h")
        samples.frombytes(rendered.readframes(rendered.getnframes()))

    def rms(start, end):
        first = int(start * rate) * channels
        last = int(end * rate) * channels
        interval = samples[first:last]
        return math.sqrt(sum(sample * sample for sample in interval) / max(1, len(interval)))

    outside_level = rms(0.05, 0.15)
    selected_level = rms(0.3, 0.7)
    assert outside_level > 100
    assert abs(selected_level - outside_level) / outside_level < 0.2


def test_mix_export_restores_original_youtube_audio_in_selected_ranges(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(
        settings,
        filename="Night Drive",
        source_url="https://www.youtube.com/watch?v=mGTo22ei9Ko",
    )

    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json={"stems": ["vocals"], "gains": [0], "format": "wav", "original_ranges": [{"start": 0.2, "end": 0.8}]},
    )

    assert response.status_code == 200
    assert response.content[:4] == b"RIFF"


def test_mix_export_rejects_out_of_duration_original_range(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)

    response = test_client.post(
        f"/api/jobs/{job_id}/mix",
        headers={"X-Job-Token": token},
        json={"stems": ["vocals"], "gains": [1], "original_ranges": [{"start": 0.5, "end": 1.5}]},
    )

    assert response.status_code == 422


def test_mix_export_rejects_bad_stem_and_gain(client):
    test_client, _, settings = client
    job_id, token = create_completed_job(settings)
    headers = {"X-Job-Token": token}

    unknown = test_client.post(
        f"/api/jobs/{job_id}/mix", headers=headers,
        json={"stems": ["../../etc/passwd"], "gains": [1], "format": "wav"},
    )
    excessive_gain = test_client.post(
        f"/api/jobs/{job_id}/mix", headers=headers,
        json={"stems": ["vocals"], "gains": [1.6], "format": "wav"},
    )
    assert unknown.status_code == 422
    assert excessive_gain.status_code == 422


def test_forwarded_ip_is_used_only_when_trusted_hops_are_configured(client):
    _, _, settings = client
    request = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.2"),
        headers={"x-forwarded-for": "198.51.100.99, 203.0.113.7, 172.18.0.3"},
    )
    assert get_client_ip(request) == "172.18.0.2"
    settings.trusted_proxy_hops = 2
    assert get_client_ip(request) == "203.0.113.7"


def test_youtube_reference_url_queues_a_private_job_without_fetching(client):
    test_client, redis, _ = client
    response = test_client.post(
        "/api/jobs/youtube",
        json={"url": "https://www.youtube.com/watch?v=mGTo22ei9Ko"},
    )

    assert response.status_code == 202
    job = response.json()
    assert job["source_type"] == "youtube"
    assert job["status"] == "queued"
    assert job["access_token"]
    assert redis.lists["audio:waiting"] == [job["id"]]
    detail = test_client.get(
        f"/api/jobs/{job['id']}", headers={"X-Job-Token": job["access_token"]}
    )
    assert detail.status_code == 200
    assert detail.json()["filename"] == "YouTube mGTo22ei9Ko"


def test_queued_job_includes_position_and_start_estimate(client):
    test_client, redis, _ = client
    redis.lists["audio:active"].append("active-one")
    session = get_session_factory()()
    session.add(AudioJob(
        id="active-one",
        token_hash=token_digest("worker-token"),
        filename="active.wav",
        storage_path="",
        size_bytes=0,
        duration_seconds=10,
        progress=0.25,
        status="processing",
        started_at=utc_now(),
        created_at=utc_now(),
        updated_at=utc_now(),
    ))
    session.commit()
    session.close()

    response = test_client.post(
        "/api/jobs/youtube",
        json={"url": "https://www.youtube.com/watch?v=mGTo22ei9Ko"},
    )

    assert response.status_code == 202
    assert response.json()["queue_position"] == 1
    assert response.json()["estimated_start_seconds"] > 0


def test_job_status_includes_processing_progress(client):
    test_client, _, settings = client
    job_id = str(uuid.uuid4())
    token = "progress-job-access-token"
    session = get_session_factory()()
    session.add(AudioJob(
        id=job_id,
        token_hash=token_digest(token),
        filename="song.wav",
        storage_path="",
        size_bytes=10,
        duration_seconds=30,
        status="processing",
        progress=0.42,
        progress_stage="Separating drums",
        started_at=utc_now(),
        created_at=utc_now(),
        updated_at=utc_now(),
    ))
    session.commit()
    session.close()

    response = test_client.get(f"/api/jobs/{job_id}", headers={"X-Job-Token": token})
    assert response.status_code == 200
    assert response.json()["progress"] == 0.42
    assert response.json()["progress_stage"] == "Separating drums"


def test_youtube_endpoint_rejects_non_youtube_host(client):
    test_client, redis, _ = client
    response = test_client.post(
        "/api/jobs/youtube",
        json={"url": "https://127.0.0.1/watch?v=mGTo22ei9Ko"},
    )

    assert response.status_code == 422
    assert redis.lists["audio:waiting"] == []
