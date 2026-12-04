from redis import Redis

WAITING_KEY = "audio:waiting"
ACTIVE_KEY = "audio:active"
ENQUEUE_SCRIPT = """
local waiting = tonumber(redis.call('LLEN', KEYS[2]))
local max_waiting = tonumber(ARGV[2])
if waiting >= max_waiting then
  return 0
end
redis.call('LPUSH', KEYS[2], ARGV[1])
return 1
"""


def enqueue(redis: Redis, job_id: str, max_active: int, max_waiting: int) -> bool:
    return bool(redis.eval(ENQUEUE_SCRIPT, 2, ACTIVE_KEY, WAITING_KEY, job_id, max_active, max_waiting))
