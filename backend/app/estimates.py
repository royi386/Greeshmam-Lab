from datetime import datetime, timezone
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AudioJob
from app.queue import ACTIVE_KEY, WAITING_KEY


def _seconds_between(start: datetime, end: datetime) -> float:
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0.0, (end - start).total_seconds())


def processing_rate(db: Session, fallback: float) -> float:
    recent = db.scalars(
        select(AudioJob)
        .where(
            AudioJob.status == "completed",
            AudioJob.duration_seconds > 0,
            AudioJob.started_at.is_not(None),
            AudioJob.completed_at.is_not(None),
        )
        .order_by(AudioJob.completed_at.desc())
        .limit(25)
    ).all()
    rates = [
        _seconds_between(job.started_at, job.completed_at) / job.duration_seconds
        for job in recent
        if job.started_at and job.completed_at
    ]
    return min(60.0, max(0.5, median(rates) if rates else fallback))


def estimated_processing_seconds(job: AudioJob | None, rate: float, settings: Settings) -> float:
    duration = job.duration_seconds if job and job.duration_seconds > 0 else settings.max_duration_seconds / 2
    return max(30.0, duration * rate)


def active_remaining_seconds(job: AudioJob | None, rate: float, settings: Settings, now: datetime) -> float:
    if job is None:
        return 0.0
    predicted_total = estimated_processing_seconds(job, rate, settings)
    if job.started_at:
        elapsed = _seconds_between(job.started_at, now)
        if job.progress >= 0.05:
            predicted_total = max(predicted_total, elapsed / min(job.progress, 1.0))
        return max(0.0, predicted_total - elapsed)
    return predicted_total


def queue_timing(job: AudioJob, db: Session, redis, settings: Settings) -> dict:
    if job.status != "queued":
        return {"queue_position": None, "estimated_start_seconds": None}

    waiting = list(reversed(redis.lrange(WAITING_KEY, 0, -1)))
    try:
        index = waiting.index(job.id)
    except ValueError:
        return {"queue_position": None, "estimated_start_seconds": None}

    rate = processing_rate(db, settings.estimate_seconds_per_audio_second)
    now = datetime.now(timezone.utc)
    lanes = [0.0] * max(1, settings.max_active_jobs)
    for active_id in redis.lrange(ACTIVE_KEY, 0, -1):
        active_job = db.get(AudioJob, active_id)
        lane = min(range(len(lanes)), key=lanes.__getitem__)
        lanes[lane] += active_remaining_seconds(active_job, rate, settings, now)

    for earlier_id in waiting[:index]:
        earlier_job = db.get(AudioJob, earlier_id)
        lane = min(range(len(lanes)), key=lanes.__getitem__)
        lanes[lane] += estimated_processing_seconds(earlier_job, rate, settings)

    return {
        "queue_position": index + 1,
        "estimated_start_seconds": int(round(min(lanes))),
    }
