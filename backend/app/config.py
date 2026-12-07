from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./audio-portal.db"
    redis_url: str = "redis://localhost:6379/0"
    data_root: Path = Path("./data")
    max_upload_bytes: int = 400 * 1024 * 1024
    max_project_bytes: int = 2 * 1024 * 1024 * 1024
    max_duration_seconds: int = 10 * 60
    rate_limit_per_minute: int = 5
    trusted_proxy_hops: int = 0
    max_active_jobs: int = 1
    max_waiting_jobs: int = 2
    job_ttl_hours: int = 24
    stemdeck_urls: str = "http://localhost:8001"
    estimate_seconds_per_audio_second: float = 6.0

    model_config = SettingsConfigDict(env_file=None, case_sensitive=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()
