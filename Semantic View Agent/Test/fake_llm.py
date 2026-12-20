from asyncio import sleep
from os import getenv

from fastapi import FastAPI


app = FastAPI()
DELAY_MS = int(getenv("FAKE_LLM_DELAY_MS", "0"))


@app.post("/v1/chat/completions")
async def chat_completion(payload: dict):
    await sleep(DELAY_MS / 1000)

    return {
        "id": "fake-completion",
        "object": "chat.completion",
        "created": 0,
        "model": payload.get("model", "fake"),
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": f"Fake LLM received {len(payload.get('messages', []))} messages.",
                },
                "finish_reason": "stop",
            }
        ],
    }
