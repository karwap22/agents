from os import getpid
from socket import gethostname

from redis.exceptions import ResponseError, TimeoutError as RedisTimeoutError

from main import run_agent_turn
from prompts import AGENT_PROMPT
from redis_store import (
    JOB_GROUP,
    JOB_KEY_PREFIX,
    JOB_STREAM,
    JOB_TTL_SECONDS,
    get_redis,
    load_session,
    save_session,
    start_job,
)


MAX_JOB_ATTEMPTS = 3
RETRY_DELAY_MS = 5000
DEAD_LETTER_STREAM = "agent:{jobs}:dead"
MAX_DEAD_LETTERS = 10_000


def ensure_consumer_group():
    try:
        get_redis().xgroup_create(JOB_STREAM, JOB_GROUP, id="0", mkstream=True)
    except ResponseError as error:
        if "BUSYGROUP" not in str(error):
            raise


def process_job(consumer, message_id, job):
    job_id = job["job_id"]
    session_id = job["session_id"]
    attempts = start_job(job_id)

    try:
        messages = load_session(session_id)
        if messages is None:
            messages = [{"role": "system", "content": AGENT_PROMPT}]
        answer, messages = run_agent_turn(messages, job["prompt"])
        save_session(session_id, messages)
    except Exception as error:
        error_message = str(error)[:1000]
        with get_redis().pipeline(transaction=True) as pipeline:
            if attempts < MAX_JOB_ATTEMPTS:
                pipeline.hset(
                    f"{JOB_KEY_PREFIX}{job_id}",
                    mapping={"status": "retrying", "error": error_message},
                )
                pipeline.expire(f"{JOB_KEY_PREFIX}{job_id}", JOB_TTL_SECONDS)
                pipeline.xclaim(
                    JOB_STREAM,
                    JOB_GROUP,
                    consumer,
                    0,
                    [message_id],
                    idle=0,
                    retrycount=attempts,
                )
            else:
                pipeline.hset(
                    f"{JOB_KEY_PREFIX}{job_id}",
                    mapping={"status": "failed", "error": error_message},
                )
                pipeline.expire(f"{JOB_KEY_PREFIX}{job_id}", JOB_TTL_SECONDS)
                pipeline.xadd(
                    DEAD_LETTER_STREAM,
                    {**job, "error": error_message, "attempts": attempts},
                    maxlen=MAX_DEAD_LETTERS,
                    approximate=True,
                )
                pipeline.xack(JOB_STREAM, JOB_GROUP, message_id)
                pipeline.xdel(JOB_STREAM, message_id)
            pipeline.execute()
    else:
        with get_redis().pipeline(transaction=True) as pipeline:
            pipeline.hset(
                f"{JOB_KEY_PREFIX}{job_id}",
                mapping={"status": "completed", "answer": answer},
            )
            pipeline.hdel(f"{JOB_KEY_PREFIX}{job_id}", "error")
            pipeline.expire(f"{JOB_KEY_PREFIX}{job_id}", JOB_TTL_SECONDS)
            pipeline.xack(JOB_STREAM, JOB_GROUP, message_id)
            pipeline.xdel(JOB_STREAM, message_id)
            pipeline.execute()


def main():
    ensure_consumer_group()
    consumer = f"{gethostname()}-{getpid()}"
    print(f"Agent worker started: {consumer}")

    while True:
        try:
            claimed = get_redis().xautoclaim(
                JOB_STREAM,
                JOB_GROUP,
                consumer,
                RETRY_DELAY_MS,
                count=1,
            )[1]
            streams = (
                [(JOB_STREAM, claimed)]
                if claimed
                else get_redis().xreadgroup(
                    JOB_GROUP,
                    consumer,
                    {JOB_STREAM: ">"},
                    count=1,
                    block=5000,
                )
            )
        except RedisTimeoutError:
            continue
        for _, jobs in streams:
            for message_id, job in jobs:
                process_job(consumer, message_id, job)


if __name__ == "__main__":
    main()
