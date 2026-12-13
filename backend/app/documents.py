"""GET /api/documents: list, original file and sanitized HTML. Ids, never paths; the collection fence is in the SQL."""

import asyncio
import html
import logging
import os
import re
from pathlib import Path

import markdown
import mammoth
import nh3
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from app.admin import valid_session
from app.limits import client_hash, client_ip, hit, parse_limit

log = logging.getLogger("fenced-rag")

ID_RE = re.compile(r"[0-9a-f]{16}")


def NOT_FOUND() -> HTTPException:  # same body for unknown, malformed and fenced
    return HTTPException(404, "document not found")


async def rate_limit(request: Request) -> None:
    """Shared `doc:` window for all three routes; fails closed (503) when the limit store errors."""
    limit, window = parse_limit(os.environ.get("RATE_LIMIT_DOCS", "120/60"))
    try:
        n, retry_after = await hit(
            request.app.state.pool, f"doc:{client_hash(client_ip(request))}", window
        )
    except psycopg.Error:
        log.exception("limit store failed")
        raise HTTPException(503, "service unavailable")
    if n > limit:
        raise HTTPException(
            429, "rate limit exceeded", headers={"Retry-After": str(retry_after)}
        )


router = APIRouter(prefix="/api/documents", dependencies=[Depends(rate_limit)])


async def allowed(request: Request) -> list[str]:
    from app.api import allowed_for  # late: api.py includes this router

    requested = [c for c in request.query_params.get("collections", "").split(",") if c]
    return await allowed_for(request, requested)


def resolve_source(root: Path, rel: str) -> Path:
    """The stored relative path under `root`, or 404 if its real path leaves `root` or is not a file."""
    root = root.resolve()
    full = (root / rel).resolve()
    if not full.is_relative_to(root) or not full.is_file():
        raise NOT_FOUND()
    return full


async def find(request: Request, doc_id: str) -> Path:
    if not ID_RE.fullmatch(doc_id):
        raise NOT_FOUND()
    # An admin may open a file from any tier (the id is an unguessable hash of the path).
    fence = None if await valid_session(request) else await allowed(request)
    try:
        async with request.app.state.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT path FROM documents WHERE id = %s AND collection = ANY(COALESCE(%s::text[], ARRAY[collection]))",
                (doc_id, fence),
            )
            row = await cur.fetchone()
    except psycopg.Error:
        log.exception("document lookup failed")
        raise HTTPException(503, "service unavailable")
    if not row:
        raise NOT_FOUND()
    return resolve_source(Path(os.environ.get("SOURCES_DIR", "../sources")), row[0])


@router.get("")
async def list_documents(request: Request) -> list[dict]:
    names = await allowed(request)
    try:
        async with request.app.state.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT d.id, d.title, d.collection, c.display_name, d.path,"
                " (SELECT max(k.page) FROM chunks k WHERE k.doc_id = d.id)"
                " FROM documents d JOIN collections c ON c.name = d.collection"
                " WHERE d.collection = ANY(%s) ORDER BY c.display_name, d.title",
                (names,),
            )
            rows = await cur.fetchall()
    except psycopg.Error:
        log.exception("document list failed")
        raise HTTPException(503, "service unavailable")
    return [
        {
            "doc_id": i,
            "title": t,
            "collection": col,
            "collection_display": disp,
            "format": Path(p).suffix.lower().lstrip("."),
            **({"pages": pages} if pages else {}),
        }
        for i, t, col, disp, p, pages in rows
    ]


@router.get("/{doc_id}")
async def get_document(request: Request, doc_id: str) -> FileResponse:
    path = await find(request, doc_id)
    pdf = path.suffix.lower() == ".pdf"
    headers = {"X-Content-Type-Options": "nosniff"}
    if not pdf:  # raw HTML/SVG-ish content must never run on our origin
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(
        path,
        filename=path.name,
        content_disposition_type="inline" if pdf else "attachment",
        headers=headers,
    )


def to_html(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".md":
        raw = markdown.markdown(path.read_text(errors="replace"), extensions=["tables"])
    elif ext == ".docx":
        with path.open("rb") as f:
            raw = mammoth.convert_to_html(f).value
    elif ext in (".html", ".htm"):
        raw = path.read_text(errors="replace")
    elif ext == ".txt":
        raw = f"<pre>{html.escape(path.read_text(errors='replace'))}</pre>"
    else:
        raise NOT_FOUND()
    # No img (external or data: resources), no script/style/title content; links get rel=noopener.
    return nh3.clean(
        raw,
        tags=nh3.ALLOWED_TAGS - {"img"},
        clean_content_tags={"script", "style", "title"},
    )


@router.get("/{doc_id}/html")
async def get_document_html(request: Request, doc_id: str) -> HTMLResponse:
    path = await find(request, doc_id)
    body = await asyncio.to_thread(to_html, path)
    return HTMLResponse(
        body,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )
