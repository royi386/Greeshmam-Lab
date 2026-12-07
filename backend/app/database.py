from collections.abc import Generator
from datetime import timedelta
from functools import lru_cache

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine():
    url = get_settings().database_url
    options = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine_options = {}
    if url.startswith("sqlite") and url.endswith("://"):
        engine_options["poolclass"] = StaticPool
    return create_engine(url, connect_args=options, pool_pre_ping=True, **engine_options)


@lru_cache
def get_session_factory():
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def initialize_database() -> None:
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=get_engine())
    columns = {column["name"] for column in inspect(get_engine()).get_columns("audio_jobs")}
    with get_engine().begin() as connection:
        if "stemdeck_job_id" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN stemdeck_job_id VARCHAR(12)"))
        if "stems_path" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN stems_path TEXT"))
        if "source_url" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN source_url TEXT"))
        if "progress" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN progress FLOAT NOT NULL DEFAULT 0"))
        if "progress_stage" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN progress_stage VARCHAR(128)"))
        if "started_at" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN started_at TIMESTAMP WITH TIME ZONE"))
        if "completed_at" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN completed_at TIMESTAMP WITH TIME ZONE"))
        if "expires_at" not in columns:
            connection.execute(text("ALTER TABLE audio_jobs ADD COLUMN expires_at TIMESTAMP WITH TIME ZONE"))
            rows = connection.execute(select(models.AudioJob.id, models.AudioJob.created_at)).all()
            from app.models import utc_now
            ttl = timedelta(hours=get_settings().job_ttl_hours)
            for job_id, created_at in rows:
                if created_at is not None:
                    if created_at.tzinfo is None:
                        from datetime import timezone
                        created_at = created_at.replace(tzinfo=timezone.utc)
                    connection.execute(
                        text("UPDATE audio_jobs SET expires_at = :expires_at WHERE id = :job_id"),
                        {"expires_at": created_at + ttl, "job_id": job_id},
                    )
                else:
                    connection.execute(
                        text("UPDATE audio_jobs SET expires_at = :expires_at WHERE id = :job_id"),
                        {"expires_at": utc_now() + ttl, "job_id": job_id},
                    )
