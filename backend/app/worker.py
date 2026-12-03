import logging
import shutil
import time
from pathlib import Path

from redis import Redis
from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory, initialize_database
from app.models import AudioJob, utc_now
from app.queue import ACTIVE_KEY, WAITING_KEY
from app.stemdeck import StemDeckAdapter, StemDeckError

logger = logging.getLogger("audio_portal.worker")


def cleanup_expired_jobs() -> None:
    settings = get_settings()
    cutoff = utc_now().timestamp() - settings.job_ttl_hours * 3600
    session = get_session_factory()()
    try:
        jobs = session.scalars(select(AudioJob)).all()
        for job in jobs:
            created = job.created_at.timestamp()
            if created < cutoff:
                if job.storage_path:
                    Path(job.storage_path).unlink(missing_ok=True)
                if job.stems_path:
                    shutil.rmtree(job.stems_path, ignore_errors=True)
                shutil.rmtree(settings.data_root / "exports" / job.id, ignore_errors=True)
                session.delete(job)
        session.commit()
    finally:
        session.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    for folder in ("uploads", "extracted", "stems", "exports"):
        (settings.data_root / folder).mkdir(parents=True, exist_ok=True)
    initialize_database()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    session = get_session_factory()()
    try:
        for stale_id in redis.lrange(ACTIVE_KEY, 0, -1):
            stale_job = session.get(AudioJob, stale_id)
            if stale_job is not None and stale_job.status == "processing":
                stale_job.status = "queued"
                stale_job.updated_at = utc_now()
                session.commit()
                redis.rpush(WAITING_KEY, stale_id)
            redis.lrem(ACTIVE_KEY, 0, stale_id)
    finally:
        session.close()
    last_cleanup = 0.0
    logger.info("Worker started; StemDeck endpoint is %s", settings.stemdeck_url)

    while True:
        now = time.monotonic()
        if now - last_cleanup >= 3600:
            cleanup_expired_jobs()
            last_cleanup = now
        job_id = redis.brpoplpush(WAITING_KEY, ACTIVE_KEY, timeout=5)
        if not job_id:
            continue
        session = get_session_factory()()
        try:
            job = session.get(AudioJob, job_id)
            if job is not None and job.status == "queued":
                job.status = "processing"
                job.updated_at = utc_now()
                session.commit()
                session.refresh(job)
                try:
                    output_path = settings.data_root / "stems" / job_id

                    def report(progress: float, stage: str, state: dict | None = None) -> None:
                        job.progress = max(0.0, min(1.0, progress))
                        if state:
                            duration = state.get("duration")
                            title = state.get("title")
                            if isinstance(duration, (int, float)) and duration > 0:
                                job.duration_seconds = float(duration)
                            if isinstance(title, str) and title.strip():
                                job.filename = title.strip()[:255]
                        job.updated_at = utc_now()
                        session.commit()

                    adapter = StemDeckAdapter()
                    if job.source_url:
                        job.stemdeck_job_id = adapter.separate_url(job.source_url, output_path, report)
                    else:
                        job.stemdeck_job_id = adapter.separate(Path(job.storage_path), output_path, report)
                    job.stems_path = str(output_path)
                    job.status = "completed"
                    job.progress = 1.0
                    job.error_message = None
                except (StemDeckError, OSError) as error:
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
                        job.updated_at = utc_now()
                        session.commit()
        except Exception:
            session.rollback()
            logger.exception("Worker could not update job %s", job_id)
        finally:
            session.close()
            redis.lrem(ACTIVE_KEY, 1, job_id)


if __name__ == "__main__":
    main()