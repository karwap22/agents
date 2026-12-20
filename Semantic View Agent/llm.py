from os import getenv
from functools import lru_cache
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

MODEL = getenv("LLM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
LLM_TIMEOUT_SECONDS = float(getenv("LLM_TIMEOUT_SECONDS", "30"))
LLM_MAX_RETRIES = int(getenv("LLM_MAX_RETRIES", "1"))

@lru_cache(maxsize=1)
def get_client():
    api_key = getenv("LLM_API_KEY") or getenv("API")
    if not api_key:
        raise ValueError("Set API in .env to your NVIDIA API key.")
    return OpenAI(
        base_url=getenv("LLM_BASE_URL", DEFAULT_BASE_URL),
        api_key=api_key,
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
    )


def chat_completion(messages, temperature=0.2, max_tokens=2048, tools=None, tool_choice=None, extra_body=None):
    options = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools is not None:
        options["tools"] = tools
    if tool_choice is not None:
        options["tool_choice"] = tool_choice
    if extra_body is not None:
        options["extra_body"] = extra_body
    return get_client().chat.completions.create(**options)


def call_model(messages, temperature=0.2, max_tokens=2048, extra_body=None):
    completion = chat_completion(messages, temperature, max_tokens, extra_body=extra_body)
    return completion.choices[0].message.content or ""
