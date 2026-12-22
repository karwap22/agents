"""An OpenAI-compatible model that adds the semantic agent's knowledge brief to another model.

The harness calls semantic/<model>. The first two turns load the schema and every visible definition with
official actions, at their normal cost. Later turns go to <model>, with the full list of definitions
replaced by a short brief. The harness's own API key is passed on; this service holds none.
"""

import json
import re

import httpx
from fastapi import FastAPI, Header, Response

from harness.fake_harness_llm import BUDGET_NOTE, FOLLOW_UP_NOTE, turn, completion
from knowledge_brief import knowledge_brief


PREFIX = "semantic/"
FAKE_URL = "http://127.0.0.1:9100/v1"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
TIMEOUT_SECONDS = 600
TASK_START = "# -----TASK START-----"
LOAD_KNOWLEDGE = "get_all_knowledge_definitions()"
FIRST_ACTIONS = ("get_schema()", LOAD_KNOWLEDGE)
OBSERVATION = "</action>\n\nObservation: "

app = FastAPI()


def _split(prompt):
    """Return (instructions and toy example, question, history of this task)."""
    start = prompt.index(TASK_START)
    budget = prompt.index(BUDGET_NOTE, start)
    question = prompt[start:budget].split("User's Question: ", 1)[1].strip(" \n:")
    return prompt[:start], question, prompt[start:]


def next_first_action(prompt):
    """Return the first loading action this task hasn't taken yet, if any."""
    history = _split(prompt)[2]
    return next((action for action in FIRST_ACTIONS if f"<action>{action}{OBSERVATION}" not in history), None)


def with_brief(prompt):
    """Replace every full list of definitions with the brief, and drop ids from single lookups."""
    instructions, question, history = _split(prompt)
    follow_ups = [part.split("\n\n[SYSTEM NOTE", 1)[0] for part in history.split(FOLLOW_UP_NOTE)[1:]]
    marker = f"<action>{LOAD_KNOWLEDGE}{OBSERVATION}"
    first, *others = history.split(marker)
    parts = [first]
    for part in others:
        try:
            entries, end = json.JSONDecoder().raw_decode(part)
        except json.JSONDecodeError as error:
            raise ValueError(f"Could not read the harness's knowledge definitions: {part[:200]!r}") from error
        parts.append(knowledge_brief([question, *follow_ups], entries) + part[end:])
    history = marker.join(parts)
    # A gap in the ids shows which definitions the benchmark hides, so no id may reach the model.
    history = re.sub(r'(<action>get_knowledge_definition\(.*?\)</action>\n\nObservation: \{\n)  "id": \d+,\n', r"\1", history)
    return instructions + history


@app.post("/v1/chat/completions")
def chat_completions(payload: dict, authorization: str = Header(default="")):
    model = payload["model"].removeprefix(PREFIX)
    prompt = payload["messages"][0]["content"]
    action = next_first_action(prompt)
    if action:
        return completion(payload["model"], turn("Load what the question depends on first.", "Environment", action))
    base_url = FAKE_URL if model.startswith("fake-") else NVIDIA_URL
    reply = httpx.post(
        f"{base_url}/chat/completions", timeout=TIMEOUT_SECONDS, headers={"Authorization": authorization},
        json={**payload, "model": model, "messages": [{"role": "user", "content": with_brief(prompt)}]})
    return Response(reply.content, status_code=reply.status_code, media_type="application/json")
