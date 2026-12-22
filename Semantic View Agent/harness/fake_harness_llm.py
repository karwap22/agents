"""OpenAI-compatible fake models for dry runs of BIRD-Interact's agent harness.

fake-naive reads the schema, asks the user once, then submits a wrong query.
fake-oracle submits the reference SQL, which checks that the harness can award full reward.
fake-user plays the user simulator and declines every clarification.

The reference SQL is read from GT_DATA_PATH and never leaves this machine.
"""

import json
import os
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI


BUDGET_NOTE = "[SYSTEM NOTE: You have a total action budget of"
FOLLOW_UP_NOTE = "\n\nNow, here's a follow-up question:"
DECODER_MARKER = "[Fill-in-Your-Response]"

app = FastAPI()


@lru_cache(maxsize=1)
def load_tasks():
    path = os.getenv("GT_DATA_PATH")
    if not path:
        raise ValueError("Set GT_DATA_PATH to the BIRD-Interact file with reference SQL.")
    with Path(path).open() as source:
        return [json.loads(line) for line in source if line.strip()]


def _turn(thought, target, action):
    return f"<thought>{thought}</thought>\n<interaction_object>{target}</interaction_object>\n<action>{action}</action>"


def _submission(statements):
    if isinstance(statements, str):
        statements = [statements]
    sql ="\n".join(statement.strip().rstrip(";") + ";" for statement in statements if statement.strip())
    return _turn("Submitting the reference query.", "User", f'submit("""{sql}""")')


def agent_reply(model, prompt, tasks):
    head, _, history = prompt.partition(BUDGET_NOTE)
    if model == "fake-naive":
        turns = history.count("Observation:")
        if turns == 0:
            return _turn("Read the schema first.", "Environment", "get_schema()")
        if turns == 1:
            return _turn("Check one detail with the user.", "User", 'ask("Which table should I use?")')
        return _turn("Submit a placeholder query.", "User", 'submit("""SELECT 1""")')

    task = next((task for task in tasks if task["amb_user_query"] in head), None)
    if task is None:
        raise ValueError("No benchmark task matches the question in this prompt.")
    if FOLLOW_UP_NOTE in history:
        return _submission(task["follow_up"]["sol_sql"])
    return _submission(task["sol_sql"])


def user_reply(prompt):
    if DECODER_MARKER in prompt:
        return "<s>Sorry, this question is out of scope, so I can not answer your question.</s>"
    return "<s>unanswerable()</s>"


def completion(model, content):
    return {
        "id": "fake-completion",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


@app.post("/v1/chat/completions")
def chat_completions(payload: dict):
    model = payload["model"]
    prompt = "\n".join(message["content"] for message in payload["messages"])
    if model == "fake-user":
        return completion(model, user_reply(prompt))
    if model == "fake-naive":
        return completion(model, agent_reply(model, prompt, []))
    if model == "fake-oracle":
        return completion(model, agent_reply(model, prompt, load_tasks()))
    raise ValueError(f"Unknown fake model: {model}.")
