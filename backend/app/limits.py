"""Per-client rate limit, monthly token cap and the client hash. All state lives in Postgres."""

import hashlib
import hmac
import logging
import os

import psycopg
from fastapi import HTTPException, Request
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger("fenced-rag")

DEFAULT_CHAT_LIMIT = "12/600"
DEFAULT_DOCS_LIMIT = "120/60"
DEFAULT_LOGIN_LIMIT = "5/900"
DEFAULT_TOKEN_CAP = 2_000_000


def parse_limit(spec: str) -> tuple[int, int]:
    """'12/600' -> (12 requests, 600 seconds)."""
    n, _, secs = spec.partition("/")
    limit, window = int(n), int(secs)
    if limit < 1 or window < 1:
        raise ValueError(f"bad rate limit {spec!r}, expected N/SECONDS")
    return limit, window


def client_ip(request: Request) -> str:
    # Behind uvicorn --proxy-headers, request.client.host is already the real client when the hop is
    # in TRUSTED_PROXIES. On Vercel the edge overwrites X-Forwarded-For, so its first entry is the client.
    if os.environ.get("VERCEL"):
        first = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def client_hash(ip: str) -> str:
    """HMAC-SHA256(IP_HASH_KEY, ip), truncated: the raw IP is never stored."""
    key = os.environ["IP_HASH_KEY"].encode()
    return hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()[:16]


async def hit(pool: AsyncConnectionPool, key: str, window: int) -> tuple[int, int]:
    """Count one request in the current fixed window. Returns (n including this one, seconds until it resets)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO rate_limits (key, window_start, n)"
            " VALUES (%(k)s, to_timestamp(floor(extract(epoch FROM now()) / %(w)s) * %(w)s), 1)"
            " ON CONFLICT (key, window_start) DO UPDATE SET n = rate_limits.n + 1"
            " RETURNING n, ceil(extract(epoch FROM window_start) + %(w)s - extract(epoch FROM now()))::int",
            {"k": key, "w": window},
        )
        n, retry = await cur.fetchone()  # type: ignore[misc]  # upsert with RETURNING always returns a row
    return n, max(retry, 1)


def unavailable() -> HTTPException:
    return HTTPException(503, "service unavailable")


async def enforce(pool: AsyncConnectionPool, key: str, spec: str) -> None:
    """Count one request against `spec` ('N/SECONDS'). Fails closed: 503 when the store errors, 429 + Retry-After over the limit."""
    limit, window = parse_limit(spec)
    try:
        n, retry_after = await hit(pool, key, window)
    except psycopg.Error as e:
        log.exception("limit store failed")
        raise unavailable() from e
    if n > limit:
        raise HTTPException(
            429, "rate limit exceeded", headers={"Retry-After": str(retry_after)}
        )


def token_cap() -> int:
    return int(os.environ.get("MONTHLY_TOKEN_CAP", DEFAULT_TOKEN_CAP))


async def budget_exhausted(pool: AsyncConnectionPool) -> bool:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT COALESCE(sum(input_tokens + output_tokens), 0) FROM usage_monthly"
            " WHERE month = date_trunc('month', now() AT TIME ZONE 'UTC')::date"
        )
        (used,) = await cur.fetchone()  # type: ignore[misc]  # an aggregate always returns a row
    return used >= token_cap()
