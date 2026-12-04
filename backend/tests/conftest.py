import os

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import Base, get_engine
from app.main import app, get_redis


class FakeRedis:
    def __init__(self):
        self.counters = {}
        self.lists = {"audio:active": [], "audio:waiting": []}

    def incr(self, key):
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    def expire(self, *_):
        return True

    def lrange(self, key, start, end):
        values = self.lists[key]
        return values[start:] if end == -1 else values[start : end + 1]

    def eval(self, _script, _key_count, active_key, waiting_key, job_id, max_active, max_waiting):
        waiting = self.lists[waiting_key]
        if len(waiting) >= int(max_waiting):
            return 0
        waiting.insert(0, job_id)
        return 1


@pytest.fixture
def client(tmp_path):
    settings = get_settings()
    settings.data_root = tmp_path
    settings.max_upload_bytes = 16
    settings.max_duration_seconds = 600
    settings.rate_limit_per_minute = 5
    settings.max_active_jobs = 2
    settings.max_waiting_jobs = 2
    Base.metadata.drop_all(bind=get_engine())
    Base.metadata.create_all(bind=get_engine())
    fake_redis = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: fake_redis
    with TestClient(app) as test_client:
        yield test_client, fake_redis, settings
    app.dependency_overrides.clear()
