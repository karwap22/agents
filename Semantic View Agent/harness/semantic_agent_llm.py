"""An OpenAI-compatible model that adds the semantic agent's knowledge to another model.

The harness calls <variant>/<model>. The first two turns load the schema and every visible definition with
official actions, at their normal cost. Later turns go to <model>, with the list of definitions written the
way the variant says. Each variant adds one thing, so runs show what that thing gains and loses:
  semantic-full   every definition
  semantic        a brief: the matching definitions and those they rely on
  semantic-gaps   the brief, plus the terms nothing defines, for the agent to ask about
The harness's own API key is passed on; this service holds none.
"""

import json
import re

import httpx
from fastapi import FastAPI, Header, Response

from harness.fake_harness_llm import BUDGET_NOTE, FOLLOW_UP_NOTE, turn, completion
from knowledge_brief import knowledge_brief
from knowledge_gaps import gap_note, undefined_terms


VARIANTS = ("semantic", "semantic-full", "semantic-gaps")
ASK_AND_SUBMIT_COST = 5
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


def _gaps(questions, entries, history):
    """Return the note on undefined terms, unless the agent already asked or can't afford to ask and submit."""
    budgets = re.findall(r"Remaining budget: (-?[\d.]+)/", history)
    if budgets and float(budgets[-1]) < ASK_AND_SUBMIT_COST:
        return ""
    schema = history.partition(f"<action>get_schema(){OBSERVATION}")[2].split("\n\n[SYSTEM NOTE", 1)[0]
    asked = " ".join(re.findall(r"<action>ask\((.*?)</action>", history, re.DOTALL))
    return gap_note([term for term in undefined_terms(questions, entries, schema) if term not in asked])


def _knowledge_text(variant, questions, entries, history):
    if variant == "semantic-full":
        return json.dumps([{key: value for key, value in entry.items() if key != "id"} for entry in entries], indent=2)
    text = knowledge_brief(questions, entries)
    note = _gaps(questions, entries, history) if variant == "semantic-gaps" else ""
    return f"{text}\n\n{note}" if note else text


def with_brief(prompt, variant="semantic"):
    """Rewrite every full list of definitions the way the variant says, and drop ids from single lookups."""
    if variant not in VARIANTS:
        raise ValueError(f"Unknown variant {variant}. Use one of: {', '.join(VARIANTS)}.")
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
        parts.append(_knowledge_text(variant, [question, *follow_ups], entries, history) + part[end:])
    history = marker.join(parts)
    # A gap in the ids shows which definitions the benchmark hides, so no id may reach the model.
    history = re.sub(r'(<action>get_knowledge_definition\(.*?\)</action>\n\nObservation: \{\n)  "id": \d+,\n', r"\1", history)
    return instructions + history


@app.post("/v1/chat/completions")
def chat_completions(payload: dict, authorization: str = Header(default="")):
    variant, _, model = payload["model"].partition("/")
    prompt = payload["messages"][0]["content"]
    action = next_first_action(prompt)
    if action:
        return completion(payload["model"], turn("Load what the question depends on first.", "Environment", action))
    base_url = FAKE_URL if model.startswith("fake-") else NVIDIA_URL
    reply = httpx.post(
        f"{base_url}/chat/completions", timeout=TIMEOUT_SECONDS, headers={"Authorization": authorization},
        json={**payload, "model": model, "messages": [{"role": "user", "content": with_brief(prompt, variant)}]})
    return Response(reply.content, status_code=reply.status_code, media_type="application/json")
