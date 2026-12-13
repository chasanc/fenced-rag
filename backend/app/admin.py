"""Admin sign-in (one admin, password only), server-side sessions, stats, config view and log purge."""

import asyncio
import hashlib
import logging
import os
import secrets

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.limits import (
    DEFAULT_TOKEN_CAP,
    client_hash,
    client_ip,
    hit,
    parse_limit,
    token_cap,
)
from app.retrieve import DEFAULT_MIN_SCORE

log = logging.getLogger("fenced-rag")

COOKIE = "admin_session"
STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}
ph = PasswordHasher()
DUMMY_HASH = ph.hash(
    "dummy"
)  # verified against when there is no real hash, so timing does not tell


def password_hash() -> str:
    return os.environ.get("ADMIN_PASSWORD_HASH", "")


def fingerprint(h: str) -> str:
    return hashlib.sha256(h.encode()).hexdigest()[:16]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def unavailable() -> HTTPException:
    return HTTPException(503, "service unavailable")


async def valid_session(request: Request) -> bool:
    """True for a live session made with the current password hash. A stale one (hash changed) is deleted."""
    token, h = request.cookies.get(COOKIE), password_hash()
    if not token or not h:
        return False
    th = token_hash(token)
    try:
        async with request.app.state.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT pwd_fp FROM admin_sessions WHERE token_hash = %s AND expires_at > now()",
                (th,),
            )
            row = await cur.fetchone()
            if row and row[0] != fingerprint(h):
                await conn.execute(
                    "DELETE FROM admin_sessions WHERE token_hash = %s", (th,)
                )
                return False
    except psycopg.Error:
        log.exception("admin session lookup failed")
        raise unavailable()
    return row is not None


def ui_origin() -> str:
    return os.environ.get("PUBLIC_UI_ORIGIN", "http://localhost:3000").rstrip("/")


def check_origin(request: Request) -> None:
    """State-changing requests must come from the UI origin (no CORS headers are ever sent)."""
    if request.method not in STATE_CHANGING:
        return
    if request.headers.get("origin") != ui_origin():
        raise HTTPException(403, "bad origin")


async def require_admin(request: Request) -> None:
    check_origin(request)
    if not await valid_session(request):
        raise HTTPException(401, "not signed in")


async def no_store(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/admin/"):
        response.headers["Cache-Control"] = "no-store"
    return response


router = APIRouter(prefix="/api/admin")
admin = APIRouter(dependencies=[Depends(require_admin)])


class Login(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.post("/login", dependencies=[Depends(check_origin)])
async def login(request: Request, body: Login, response: Response) -> dict:
    limit, window = parse_limit(os.environ.get("RATE_LIMIT_LOGIN", "5/900"))
    try:  # fail closed: without the counter store an attacker could guess without limit
        n, retry_after = await hit(
            request.app.state.pool, f"login:{client_hash(client_ip(request))}", window
        )
    except psycopg.Error:
        log.exception("limit store failed")
        raise unavailable()
    if n > limit:
        raise HTTPException(
            429, "rate limit exceeded", headers={"Retry-After": str(retry_after)}
        )
    h = password_hash()
    try:
        await asyncio.to_thread(ph.verify, h or DUMMY_HASH, body.password)
        ok = bool(h)
    except (VerificationError, InvalidHashError):
        ok = False
    if not ok:
        raise HTTPException(401, "wrong password")
    hours = int(os.environ.get("ADMIN_SESSION_HOURS", 12))
    token = secrets.token_urlsafe(32)
    try:
        async with request.app.state.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO admin_sessions (token_hash, expires_at, pwd_fp)"
                " VALUES (%s, now() + make_interval(hours => %s), %s)",
                (token_hash(token), hours, fingerprint(h)),
            )
    except psycopg.Error:
        log.exception("could not create admin session")
        raise unavailable()
    response.set_cookie(
        COOKIE,
        token,
        max_age=hours * 3600,
        httponly=True,
        samesite="strict",
        path="/",
        secure=ui_origin().startswith("https://"),  # the backend only sees the proxy's Host
    )
    return {"ok": True}


@admin.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    try:
        async with request.app.state.pool.connection() as conn:
            await conn.execute(
                "DELETE FROM admin_sessions WHERE token_hash = %s",
                (token_hash(request.cookies[COOKIE]),),
            )
    except psycopg.Error:
        log.exception("could not delete admin session")
        raise unavailable()
    response.delete_cookie(COOKIE, path="/", secure=ui_origin().startswith("https://"))
    return {"ok": True}


@admin.get("/stats")
async def stats(request: Request) -> dict:
    try:
        async with request.app.state.pool.connection() as conn:

            async def q(sql: str):
                return await (await conn.execute(sql)).fetchall()

            queries, refused, oldest = (
                await q(
                    "SELECT count(*) FILTER (WHERE ts > now() - interval '30 days'),"
                    " count(*) FILTER (WHERE refused AND ts > now() - interval '30 days'), min(ts) FROM query_log"
                )
            )[0]
            total = (await q("SELECT count(*) FROM query_log"))[0][0]
            reasons = await q(
                "SELECT refusal_reason, count(*) FROM query_log WHERE refused AND ts > now() - interval '30 days'"
                " GROUP BY 1 ORDER BY 2 DESC"
            )
            month = await q(
                "SELECT input_tokens, output_tokens, cost_usd, requests FROM usage_monthly"
                " WHERE month = date_trunc('month', now() AT TIME ZONE 'UTC')::date"
            )
            cols = await q(
                "SELECT c.name, c.display_name,"
                " (SELECT count(*) FROM documents d WHERE d.collection = c.name),"
                " (SELECT count(*) FROM chunks k WHERE k.collection = c.name)"
                " FROM collections c ORDER BY c.name"
            )
    except psycopg.Error:
        log.exception("admin stats failed")
        raise unavailable()
    tin, tout, cost, reqs = month[0] if month else (0, 0, 0, 0)
    return {
        "queries_30d": queries,
        "refused_30d": refused,
        "refusals_by_reason": {r or "unknown": n for r, n in reasons},
        "query_log_rows": total,
        "query_log_oldest": oldest.isoformat() if oldest else None,
        "month": {
            "input_tokens": tin,
            "output_tokens": tout,
            "cost_usd": float(cost),
            "requests": reqs,
            "token_cap": token_cap(),
        },
        "collections": [
            {"name": n, "display_name": d, "documents": docs, "chunks": chunks}
            for n, d, docs, chunks in cols
        ],
    }


# Allow-list: only these settings are ever shown, never keys, hashes, URLs or passwords.
CONFIG_DEFAULTS = {
    "LLM_MODEL": "claude-haiku-5-5",
    "EMBED_MODEL": "BAAI/bge-small-en-v1.5",
    "RETRIEVE_MIN_SCORE": str(DEFAULT_MIN_SCORE),
    "PUBLIC_COLLECTIONS": "public",
    "RATE_LIMIT_CHAT": "12/600",
    "RATE_LIMIT_DOCS": "120/60",
    "RATE_LIMIT_LOGIN": "5/900",
    "MONTHLY_TOKEN_CAP": str(DEFAULT_TOKEN_CAP),
    "QUERY_LOG_RETENTION_DAYS": "90",
    "ADMIN_SESSION_HOURS": "12",
}


@admin.get("/config")
async def config() -> dict:
    from app.api import TOP_K  # late: api.py includes this router

    return {
        **{k: os.environ.get(k) or d for k, d in CONFIG_DEFAULTS.items()},
        "TOP_K": TOP_K,
    }


class Purge(BaseModel):
    days: int = Field(ge=1, le=3650)
    dry_run: bool


@admin.post("/logs/purge")
async def purge(request: Request, body: Purge) -> dict:
    where = "ts < now() - make_interval(days => %s)"
    sql = (
        f"SELECT count(*) FROM query_log WHERE {where}"
        if body.dry_run
        else f"DELETE FROM query_log WHERE {where}"
    )
    try:
        async with request.app.state.pool.connection() as conn:
            cur = await conn.execute(sql, (body.days,))
            n = (await cur.fetchone())[0] if body.dry_run else cur.rowcount
    except psycopg.Error:
        log.exception("log purge failed")
        raise unavailable()
    return {"count": n, "dry_run": body.dry_run}  # rows deleted, or that would be


router.include_router(admin)


if __name__ == "__main__":  # make admin-hash
    import getpass

    print(f"ADMIN_PASSWORD_HASH='{ph.hash(getpass.getpass('Admin password: '))}'")
