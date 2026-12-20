import unittest
from hashlib import sha256
from uuid import uuid4

from redis.exceptions import RedisError

import redis_store
import worker


class QueueTest(unittest.TestCase):
    def test_idempotency_recovery_and_dead_letter(self):
        redis = redis_store.get_redis()
        try:
            redis.ping()
        except RedisError:
            self.skipTest("Redis is not running")

        suffix = uuid4().hex
        stream = f"test:{{{suffix}}}:stream"
        dead = f"test:{{{suffix}}}:dead"
        job_prefix = f"test:{{{suffix}}}:job:"
        idempotency_prefix = f"test:{{{suffix}}}:idempotency:"
        group = f"test-{suffix}"
        consumer = "test-worker"
        job_id = str(uuid4())
        duplicate_id = str(uuid4())
        session_id = str(uuid4())
        idempotency_key = f"test-{suffix}"

        originals = (
            redis_store.JOB_STREAM,
            redis_store.JOB_KEY_PREFIX,
            redis_store.IDEMPOTENCY_KEY_PREFIX,
            worker.JOB_STREAM,
            worker.JOB_KEY_PREFIX,
            worker.DEAD_LETTER_STREAM,
            worker.JOB_GROUP,
            worker.run_agent_turn,
        )
        redis_store.JOB_STREAM = worker.JOB_STREAM = stream
        redis_store.JOB_KEY_PREFIX = worker.JOB_KEY_PREFIX = job_prefix
        redis_store.IDEMPOTENCY_KEY_PREFIX = idempotency_prefix
        worker.DEAD_LETTER_STREAM = dead
        worker.JOB_GROUP = group

        def fail_agent(messages, prompt):
            raise RuntimeError("planned test failure")

        worker.run_agent_turn = fail_agent
        try:
            worker.ensure_consumer_group()
            first = redis_store.enqueue_job(job_id, session_id, "test", idempotency_key)
            duplicate = redis_store.enqueue_job(
                duplicate_id,
                str(uuid4()),
                "duplicate",
                idempotency_key,
            )
            self.assertEqual(first["job_id"], duplicate["job_id"])

            streams = redis.xreadgroup(group, "crashed-worker", {stream: ">"}, count=1)
            message_id, job = streams[0][1][0]
            claimed = redis.xautoclaim(stream, group, consumer, 0, count=1)[1]
            self.assertEqual(claimed[0][0], message_id)

            for attempt in range(1, 4):
                worker.process_job(consumer, message_id, job)
                state = redis_store.get_job(job_id)
                self.assertEqual(int(state["attempts"]), attempt)
                if attempt < 3:
                    redis.xautoclaim(stream, group, consumer, 0, count=1)

            self.assertEqual(redis_store.get_job(job_id)["status"], "failed")
            self.assertEqual(redis.xlen(dead), 1)
        finally:
            (
                redis_store.JOB_STREAM,
                redis_store.JOB_KEY_PREFIX,
                redis_store.IDEMPOTENCY_KEY_PREFIX,
                worker.JOB_STREAM,
                worker.JOB_KEY_PREFIX,
                worker.DEAD_LETTER_STREAM,
                worker.JOB_GROUP,
                worker.run_agent_turn,
            ) = originals
            redis.delete(
                stream,
                dead,
                f"{job_prefix}{job_id}",
                f"{idempotency_prefix}{sha256(idempotency_key.encode()).hexdigest()}",
            )


if __name__ == "__main__":
    unittest.main()
