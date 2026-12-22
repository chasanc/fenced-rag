import asyncio
import contextlib
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, ValidationError

from app.access import WILDCARD, allowed_for, public_setting
from app.admin import no_store, valid_session
from app.admin import router as admin_router
from app.cleanup import cleanup_loop, run_cleanup
from app.db import NoSchema, fts_config, make_pool, verify_index, verify_schema
from app.documents import router as documents_router
from app.generate import LLM, ModelRefused, Usage, make_llm
from app.ingest.embed import load_embedder
from app.limits import (
    DEFAULT_CHAT_LIMIT,
    DEFAULT_DOCS_LIMIT,
    DEFAULT_LOGIN_LIMIT,
    budget_exhausted,
    client_hash,
    client_ip,
    enforce,
    parse_limit,
)
from app.retrieve import TOP_K, Chunk, search
from app.rules import generate_cited, is_attack_question

log = logging.getLogger("fenced-rag")

MAX_BODY = 4096
REFUSAL_TEXT = {
    "no_hits": "I could not find anything about that in the documents.",
    "low_score": "I could not find anything about that in the documents.",
    "uncited": "I could not produce an answer that is backed by the documents.",
    "budget_exhausted": "The monthly answer budget is used up. Please try again next month.",
    "unavailable": "The service is temporarily unavailable. Please try again later.",
    "model_refused": "The model declined to answer this question.",
    "injection": "I can only answer questions about the documents.",
}
REQUIRED_ENV = ("IP_HASH_KEY", "APP_DATABASE_URL")
RATE_LIMITS = {
    "RATE_LIMIT_CHAT": DEFAULT_CHAT_LIMIT,
    "RATE_LIMIT_DOCS": DEFAULT_DOCS_LIMIT,
    "RATE_LIMIT_LOGIN": DEFAULT_LOGIN_LIMIT,
}


def check_env() -> None:
    missing = [k for k in REQUIRED_ENV if not os.environ.get(k)]
    if missing:
        raise RuntimeError(
            f"missing required settings: {', '.join(missing)}; copy .env.example to .env or run `make env`"
        )
    fts_config()  # raises on a value outside the allow-list
    for name, default in RATE_LIMITS.items():  # fail fast, not a 500 on every request
        parse_limit(os.environ.get(name, default))
    if public_setting() == [WILDCARD]:  # raises on a mixed list like "a,*"
        log.warning(
            "PUBLIC_COLLECTIONS=*: EVERY collection is readable without login. Local use only"
        )
    origin = os.environ.get("PUBLIC_UI_ORIGIN", "")
    if origin.startswith("http://") and urlsplit(origin).hostname not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        log.warning(
            "PUBLIC_UI_ORIGIN %s is http://: session cookies are not Secure and traffic is plaintext",
            origin,
        )


async def ensure_index(st) -> bool:
    """True once the tables exist and match this embedder; checked again on each request until then."""
    if st.index_ready:
        return True
    try:
        await verify_schema(st.pool)
    except NoSchema as e:
        log.warning("index not ready: %s", e)
        return False
    await verify_index(st.pool, st.embedder.name, st.embedder.dim)
    st.index_ready = True
    return True


INDEX_PATHS = ("/api/chat", "/api/documents", "/api/admin")


async def index_gate(request: Request, call_next):
    st = request.app.state
    if getattr(st, "index_ready", True) or not request.url.path.startswith(INDEX_PATHS):
        return await call_next(request)
    try:
        if await ensure_index(st):
            return await call_next(request)
        detail = "The index is not built yet: ingest has not run. Try again later."
    except (
        RuntimeError
    ) as e:  # embedder / schema version mismatch: ingest must be rerun
        log.error("index unusable: %s", e)
        detail = "The index does not match this server's configuration."
    return JSONResponse({"detail": detail}, status_code=503)


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_env()
    app.state.pool = make_pool()
    await app.state.pool.open()
    app.state.embedder = load_embedder()
    app.state.index_ready = False
    # An empty database is not an error: ingest runs separately and the API stays up (503 until it has).
    # A schema from another embedder or version still stops the start: results would be garbage.
    await ensure_index(app.state)
    app.state.llm = make_llm()
    # On Vercel there is no long-lived process: the daily Cron route calls run_cleanup instead.
    task = (
        None
        if os.environ.get("VERCEL")
        else asyncio.create_task(cleanup_loop(app.state.pool))
    )
    yield
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await app.state.pool.close()


app = FastAPI(title="fenced-rag", lifespan=lifespan)
app.middleware("http")(no_store)
app.middleware("http")(index_gate)
app.include_router(admin_router)
app.include_router(documents_router)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    collections: list[str] = Field(
        default_factory=list, max_length=50
    )  # honoured for admins only


async def read_request(request: Request) -> ChatRequest:
    body = b""
    async for (
        part
    ) in request.stream():  # counts bytes, so a chunked body cannot skip the cap
        body += part
        if len(body) > MAX_BODY:
            raise HTTPException(413, f"body larger than {MAX_BODY} bytes")
    try:
        return ChatRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(
            422,
            'body must be {"question": "<1 to 500 characters>", "collections": ["<optional, admin only>"]}',
        )


def _source(c: Chunk) -> dict:
    return {
        "doc_id": c.doc_id,
        "title": c.title,
        "page": c.page,
        "chunk_id": c.id,
        "score": None if c.similarity is None else round(c.similarity, 3),
        "snippet": c.text[:200],
    }  # never documents.path


async def record(
    pool,
    *,
    question: str,
    allowed: list[str],
    chunks: list[Chunk],
    reason: str | None,
    cited: list[str],
    model: str | None,
    usage: Usage,
    latency_ms: int,
    ch: str,
) -> None:
    """Usage upsert + query_log insert in one transaction, before the response leaves (no work after it)."""
    retrieved = [
        {"chunk_id": c.id, "doc_id": c.doc_id, "score": c.similarity} for c in chunks
    ]
    try:
        async with pool.connection() as conn, conn.transaction():
            if model:
                await conn.execute(
                    "INSERT INTO usage_monthly (month, input_tokens, output_tokens, cost_usd, requests)"
                    " VALUES (date_trunc('month', now() AT TIME ZONE 'UTC')::date, %s, %s, %s, 1)"
                    " ON CONFLICT (month) DO UPDATE SET input_tokens = usage_monthly.input_tokens + EXCLUDED.input_tokens,"
                    " output_tokens = usage_monthly.output_tokens + EXCLUDED.output_tokens,"
                    " cost_usd = usage_monthly.cost_usd + EXCLUDED.cost_usd, requests = usage_monthly.requests + 1",
                    (usage.input_tokens, usage.output_tokens, usage.cost_usd),
                )
            await conn.execute(
                "INSERT INTO query_log (question, collections, retrieved, refused, refusal_reason, cited_ids,"
                " model, input_tokens, output_tokens, cost_usd, latency_ms, client_hash)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    question,
                    allowed,
                    Jsonb(retrieved),
                    reason is not None,
                    reason,
                    cited,
                    model,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cost_usd,
                    latency_ms,
                    ch,
                ),
            )
    except psycopg.Error:
        # The answer is already paid for (or the DB is down, the "unavailable" case): still respond.
        log.exception("could not write usage / query_log")


@app.post("/api/chat")
async def chat(request: Request) -> dict:
    t0 = time.perf_counter()
    body = await read_request(request)
    question = body.question
    st = request.app.state
    ch = client_hash(client_ip(request))
    is_admin = bool(body.collections) and await valid_session(request)
    allowed = await allowed_for(st.pool, body.collections, is_admin)
    chunks: list[Chunk] = []
    cited: list[str] = []
    text, reason, model, usage = "", None, None, Usage()

    try:  # fail closed: without the limit store nothing is enforced, so no LLM call
        await enforce(  # a 429 is not logged: counted in rate_limits.n
            st.pool, f"chat:{ch}", os.environ.get("RATE_LIMIT_CHAT", DEFAULT_CHAT_LIMIT)
        )
        if await budget_exhausted(st.pool):
            reason = "budget_exhausted"
    except HTTPException as e:
        if e.status_code != 503:
            raise
        reason = "unavailable"
    except psycopg.Error:
        log.exception("limit store failed")
        reason = "unavailable"

    if reason is None and is_attack_question(question):
        reason = "injection"  # before retrieval: no embedding, no search, no LLM call

    if reason is None:
        vector = await asyncio.to_thread(st.embedder.embed_query, question)
        found = await search(st.pool, vector, question, allowed, TOP_K)
        chunks, reason = found.chunks, found.refusal

    if reason is None:
        llm: LLM = st.llm
        model = llm.model
        try:
            text, cited, usage = await generate_cited(llm, question, chunks)
            if not cited:
                reason = "uncited"
        except ModelRefused as e:
            reason, usage = "model_refused", e.usage
        except Exception as e:
            log.exception("LLM call failed")
            reason, usage = "unavailable", getattr(e, "usage", Usage())

    await record(
        st.pool,
        question=question,
        allowed=allowed,
        chunks=chunks,
        reason=reason,
        cited=cited,
        model=model,
        usage=usage,
        latency_ms=round((time.perf_counter() - t0) * 1000),
        ch=ch,
    )
    if reason:
        return {
            "answer": REFUSAL_TEXT[reason],
            "refused": True,
            "refusal": reason,
            "sources": [],
        }
    return {
        "answer": text,
        "refused": False,
        "refusal": None,
        "sources": [
            _source(c) for c in chunks
        ],  # order = the [n] markers in the answer
    }


@app.get("/api/health")
async def health(request: Request) -> dict:
    async with request.app.state.pool.connection() as conn:
        await conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/internal/cleanup")
async def cron_cleanup(request: Request) -> dict:
    """Vercel Cron. Unset CRON_SECRET or a wrong token = 401 (fail closed)."""
    secret = os.environ.get("CRON_SECRET", "")
    sent = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(
        sent.encode(), f"Bearer {secret}".encode()
    ):
        raise HTTPException(401, "unauthorized")
    return await run_cleanup(request.app.state.pool)
