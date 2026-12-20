import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Path, Query, Request
from threading import BoundedSemaphore
from openai import APIError, APITimeoutError
from pydantic import BaseModel, Field

from main import run_agent_turn
from postgres import TableNotFoundError, describe_table, list_schemas, list_tables
from prompts import AGENT_PROMPT
from redis_store import QueueFullError, enqueue_job, get_job, load_session, save_session
from tracing import reset_request_id, set_request_id


app = FastAPI(title="Database Agent")

logger = logging.getLogger("database_agent")
logging.basicConfig(level=logging.INFO, format="%(message)s")

MAX_CONCURRENT_CHAT_REQUESTS = 10
chat_slots = BoundedSemaphore(MAX_CONCURRENT_CHAT_REQUESTS)


class ChatRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    session_id: UUID | None = None


class ChatResponse(BaseModel):
    answer: str
    session_id: UUID


class JobRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)


class JobResponse(BaseModel):
    job_id: UUID
    session_id: UUID
    status: str
    attempts: int = 0
    answer: str | None = None
    error: str | None = None


@app.middleware("http")
async def observe_request(request: Request, call_next):
    request_id = uuid4().hex
    token = set_request_id(request_id)
    started = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - started) * 1000)

        logger.exception(json.dumps({
            "event": "http_request_failed",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "duration_ms": duration_ms,
        }))
        raise
    finally:
        reset_request_id(token)
    duration_ms = round((time.perf_counter() - started) * 1000)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Process-Time-Ms"] = str(duration_ms)

    logger.info(json.dumps({
        "event": "http_request_completed",
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status": response.status_code,
        "duration_ms": duration_ms,
    }))

    return response

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metadata/schemas")
def schemas():
    return {"schemas": list_schemas()}


@app.get("/metadata/tables")
def tables(schema: str = Query(min_length=1, max_length=63)):
    return {"schema": schema, "tables": list_tables(schema)}


@app.get("/metadata/tables/{schema}/{table}")
def table_metadata(
    schema: str = Path(min_length=1, max_length=63),
    table: str = Path(min_length=1, max_length=63),
):
    try:
        return describe_table(schema, table)
    except TableNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.post("/jobs", response_model=JobResponse, status_code=202)
def create_job(
    request: JobRequest,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        max_length=128,
    ),
):
    job_id = uuid4()
    session_id = uuid4()
    try:
        return enqueue_job(
            str(job_id),
            str(session_id),
            request.prompt,
            idempotency_key,
        )
    except QueueFullError as error:
        raise HTTPException(
            status_code=503,
            detail=str(error),
            headers={"Retry-After": "1"},
        ) from error


@app.get("/jobs/{job_id}", response_model=JobResponse)
def job_status(job_id: UUID):
    job = get_job(str(job_id))
    if job is None:
        raise HTTPException(status_code=404, detail="Job was not found.")
    return job


@app.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest):
    if not chat_slots.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="Agent is busy. Try again shortly.",
            headers={"Retry-After": "1"},
        )

    try:
        session_id = request.session_id or uuid4()
        session_key = str(session_id)
        messages = load_session(session_key)
        if messages is None:
            messages = [{"role": "system", "content": AGENT_PROMPT}]

        answer, messages = run_agent_turn(messages, request.prompt)
        save_session(session_key, messages)
        return ChatResponse(answer=answer, session_id=session_id)
    except APITimeoutError as error:
        raise HTTPException(status_code=504, detail="LLM request timed out.") from error
    except APIError as error:
        raise HTTPException(status_code=502, detail="LLM request failed.") from error
    finally:
        chat_slots.release()
