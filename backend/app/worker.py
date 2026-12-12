import logging
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from redis import Redis
from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory, initialize_database
from app.models import AudioJob, ConversionRecord, utc_now
from app.preview_audio import PreviewAudioError, create_preview_audio
from app.queue import ACTIVE_KEY, WAITING_KEY
from app.stemdeck import StemDeckAdapter, StemDeckError
from app.youtube_audio import YoutubeAudioError, download_youtube_audio

logger = logging.getLogger("audio_portal.worker")


def cleanup_expired_jobs() -> None:
    settings = get_settings()
    now = utc_now()
    session = get_session_factory()()
    try:
        jobs = session.scalars(select(AudioJob)).all()
        for job in jobs:
            expires_at = job.expires_at
            if expires_at.tzinfo is None:
                from datetime import timezone
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                if job.status == "completed" and session.get(ConversionRecord, job.id) is None:
                    session.add(ConversionRecord(
                        job_id=job.id,
                        completed_at=job.completed_at or job.updated_at or job.created_at,
                    ))
                if job.storage_path:
                    Path(job.storage_path).unlink(missing_ok=True)
                if job.stems_path:
                    shutil.rmtree(job.stems_path, ignore_errors=True)
                shutil.rmtree(settings.data_root / "extracted" / job.id, ignore_errors=True)
                shutil.rmtree(settings.data_root / "exports" / job.id, ignore_errors=True)
                session.delete(job)
        session.commit()
    finally:
        session.close()


def recover_interrupted_jobs(redis: Redis) -> None:
    session = get_session_factory()()
    try:
        for stale_id in redis.lrange(ACTIVE_KEY, 0, -1):
            stale_job = session.get(AudioJob, stale_id)
            if stale_job is not None and stale_job.status == "processing":
                stale_job.status = "queued"
                stale_job.progress = 0.0
                stale_job.progress_stage = None
                stale_job.started_at = None
                stale_job.updated_at = utc_now()
                session.commit()
                redis.rpush(WAITING_KEY, stale_id)
            redis.lrem(ACTIVE_KEY, 0, stale_id)
    finally:
        session.close()


def process_job(job_id: str, stemdeck_url: str, settings) -> None:
    session = get_session_factory()()
    job = None
    try:
        job = session.get(AudioJob, job_id)
        if job is None or job.status != "queued":
            return
        job.status = "processing"
        job.progress = 0.0
        job.progress_stage = "Starting separation"
        job.started_at = utc_now()
        job.completed_at = None
        job.updated_at = utc_now()
        session.commit()
        session.refresh(job)

        try:
            output_path = settings.data_root / "stems" / job_id

            def report(progress: float, stage: str, state: dict | None = None) -> None:
                job.progress = max(0.0, min(1.0, progress))
                job.progress_stage = stage[:128]
                if state:
                    duration = state.get("duration")
                    title = state.get("title")
                    if isinstance(duration, (int, float)) and duration > 0:
                        job.duration_seconds = float(duration)
                    if job.source_url and isinstance(title, str) and title.strip():
                        job.filename = title.strip()[:255]
                job.updated_at = utc_now()
                session.commit()

            adapter = StemDeckAdapter(base_url=stemdeck_url)
            if job.source_url:
                source_path = settings.data_root / "extracted" / job_id / "original.mp3"
                duration = download_youtube_audio(job.source_url, source_path, settings.max_duration_seconds)
                job.storage_path = str(source_path)
                job.duration_seconds = duration
                session.commit()
                # StemDeck keeps online link imports disabled by default. We
                # already have a validated local copy from yt-dlp, so submit
                # that file and keep network access out of the separation hop.
                job.stemdeck_job_id = adapter.separate(source_path, output_path, report)
            else:
                adapter.separate(Path(job.storage_path), output_path, report)
            preview_sources = [(name, output_path / f"{name}.wav") for name in ("vocals", "drums", "bass", "guitar", "piano", "other")]
            preview_sources.insert(0, ("original", Path(job.storage_path)))
            try:
                for index, (name, source) in enumerate(preview_sources, start=1):
                    job.progress = 0.99
                    job.progress_stage = f"Preparing browser preview {index}/7"
                    job.updated_at = utc_now()
                    session.commit()
                    create_preview_audio(source, output_path / f"preview-{name}.mp3")
            except PreviewAudioError as error:
                logger.warning("Could not prepare all browser previews for job %s: %s", job_id, error)
            job.stems_path = str(output_path)
            job.status = "completed"
            job.progress = 1.0
            job.progress_stage = "Complete"
            job.error_message = None
        except (StemDeckError, YoutubeAudioError, OSError) as error:
            job.status = "failed"
            job.error_message = str(error)
            logger.warning("StemDeck failed job %s: %s", job_id, error)
        except Exception:
            session.rollback()
            job = session.get(AudioJob, job_id)
            if job is not None:
                job.status = "failed"
                job.error_message = "Audio processing failed unexpectedly."
                logger.exception("Unexpected worker failure for job %s", job_id)
        finally:
            if job is not None:
                if job.status in {"completed", "failed"}:
                    job.completed_at = utc_now()
                if job.status == "completed" and session.get(ConversionRecord, job.id) is None:
                    session.add(ConversionRecord(job_id=job.id, completed_at=job.completed_at))
                job.updated_at = utc_now()
                session.commit()
    except Exception:
        session.rollback()
        logger.exception("Worker could not update job %s", job_id)
    finally:
        session.close()


def consume_jobs(worker_index: int, stemdeck_url: str) -> None:
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    last_cleanup = 0.0
    logger.info("Worker lane %s started; StemDeck endpoint is %s", worker_index + 1, stemdeck_url)

    while True:
        now = time.monotonic()
        if worker_index == 0 and now - last_cleanup >= 3600:
            cleanup_expired_jobs()
            last_cleanup = now
        job_id = redis.brpoplpush(WAITING_KEY, ACTIVE_KEY, timeout=5)
        if not job_id:
            continue
        try:
            process_job(job_id, stemdeck_url, settings)
        finally:
            redis.lrem(ACTIVE_KEY, 1, job_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    for folder in ("uploads", "extracted", "stems", "exports"):
        (settings.data_root / folder).mkdir(parents=True, exist_ok=True)
    initialize_database()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    recover_interrupted_jobs(redis)

    endpoints = [url.strip() for url in settings.stemdeck_urls.split(",") if url.strip()]
    if not endpoints:
        raise RuntimeError("STEMDECK_URLS must contain at least one endpoint.")
    worker_count = min(max(1, settings.max_active_jobs), len(endpoints))
    logger.info("Worker starting %s processing lanes", worker_count)
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="audio-worker") as pool:
        futures = [pool.submit(consume_jobs, index, endpoints[index]) for index in range(worker_count)]
        for future in futures:
            future.result()


if __name__ == "__main__":
    main()
