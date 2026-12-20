import json
from functools import lru_cache
from hashlib import sha256
from os import getenv

from dotenv import load_dotenv
from redis import Redis


SESSION_TTL_SECONDS = 3600
JOB_TTL_SECONDS = 86400
MAX_QUEUE_SIZE = 10_000
JOB_STREAM = "agent:{jobs}:stream"
JOB_GROUP = "agent-workers"
JOB_KEY_PREFIX = "agent:{jobs}:job:"
IDEMPOTENCY_KEY_PREFIX = "agent:{jobs}:idempotency:"


class QueueFullError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def get_redis():
    load_dotenv()
    redis_url = getenv("REDIS_URL")
    if not redis_url:
        raise ValueError("Set REDIS_URL in .env.")
    return Redis.from_url(redis_url, decode_responses=True)


def load_session(session_id):
    data = get_redis().get(f"session:{session_id}")
    return json.loads(data) if data is not None else None


def save_session(session_id, messages):
    get_redis().setex(
        f"session:{session_id}",
        SESSION_TTL_SECONDS,
        json.dumps(messages),
    )


def enqueue_job(job_id, session_id, prompt, idempotency_key=None):
    digest = sha256((idempotency_key or job_id).encode()).hexdigest()
    result = get_redis().eval(
        """
        if ARGV[6] == '1' then
            local existing = redis.call('GET', KEYS[3])
            if existing then return {2, existing} end
        end
        if redis.call('XLEN', KEYS[1]) >= tonumber(ARGV[1]) then
            return {0, ''}
        end
        redis.call('HSET', KEYS[2],
            'job_id', ARGV[2],
            'session_id', ARGV[3],
            'status', 'queued',
            'attempts', '0')
        redis.call('EXPIRE', KEYS[2], tonumber(ARGV[5]))
        redis.call('XADD', KEYS[1], '*',
            'job_id', ARGV[2],
            'session_id', ARGV[3],
            'prompt', ARGV[4])
        if ARGV[6] == '1' then
            redis.call('SET', KEYS[3], ARGV[2], 'EX', tonumber(ARGV[5]))
        end
        return {1, ARGV[2]}
        """,
        3,
        JOB_STREAM,
        f"{JOB_KEY_PREFIX}{job_id}",
        f"{IDEMPOTENCY_KEY_PREFIX}{digest}",
        MAX_QUEUE_SIZE,
        job_id,
        session_id,
        prompt,
        JOB_TTL_SECONDS,
        "1" if idempotency_key else "0",
    )
    if int(result[0]) == 0:
        raise QueueFullError("Job queue is full.")
    return get_job(result[1])


def get_job(job_id):
    return get_redis().hgetall(f"{JOB_KEY_PREFIX}{job_id}") or None


def start_job(job_id):
    with get_redis().pipeline(transaction=True) as pipeline:
        pipeline.hincrby(f"{JOB_KEY_PREFIX}{job_id}", "attempts", 1)
        pipeline.hset(f"{JOB_KEY_PREFIX}{job_id}", "status", "running")
        pipeline.expire(f"{JOB_KEY_PREFIX}{job_id}", JOB_TTL_SECONDS)
        result = pipeline.execute()
    return int(result[0])
