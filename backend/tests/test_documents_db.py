"""Needs a throwaway pgvector server: TEST_DATABASE_URL (see test_ingest_db.py). Skipped otherwise."""

import asyncio
import os
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool
from reportlab.pdfgen import canvas

from app import api
from app.db import init_schema
from app.ingest.run import doc_id, run
from tests.test_chat_db import FakeEmbedder

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IP_HASH_KEY", "test-key")
    monkeypatch.setenv("SOURCES_DIR", str(tmp_path))
    monkeypatch.delenv("PUBLIC_COLLECTIONS", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS rag_test_docs WITH (FORCE)")
        admin.execute("CREATE DATABASE rag_test_docs")
        url = make_conninfo(URL, dbname="rag_test_docs")
        try:
            (tmp_path / "public").mkdir()
            (tmp_path / "exec").mkdir()
            (tmp_path / "public" / "about.md").write_text("# About\n\nAcme text.")
            (tmp_path / "exec" / "pay.md").write_text("# Pay\n\nZEBRA-424242")
            c = canvas.Canvas(str(tmp_path / "public" / "cat.pdf"))
            c.drawString(72, 700, "page one")
            c.showPage()
            c.drawString(72, 700, "page two")
            c.save()
            with psycopg.connect(url, autocommit=True) as conn:
                init_schema(conn, "fake", 8)
                run(conn, FakeEmbedder(), tmp_path)
            yield url
        finally:
            admin.execute("DROP DATABASE IF EXISTS rag_test_docs WITH (FORCE)")


def call(url, fn):
    async def go():
        async with AsyncConnectionPool(
            url, min_size=1, max_size=2, kwargs={"autocommit": True}
        ) as pool:
            api.app.state.pool = pool
            transport = httpx.ASGITransport(app=api.app, client=("203.0.113.9", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                return await fn(c)

    return asyncio.run(go())


def test_list_shows_only_public_docs_and_no_path(scratch):
    async def go(c):
        return (await c.get("/api/documents")).json()

    docs = call(scratch, go)
    assert sorted(d["title"] for d in docs) == ["about", "cat"]
    assert {d["collection_display"] for d in docs} == {"public"}
    assert next(d for d in docs if d["format"] == "pdf")["pages"] == 2
    assert (
        "path" not in str(docs)
        and "exec" not in str(docs)
        and "public/" not in str(docs)
    )


def test_wildcard_makes_every_existing_collection_public(scratch, monkeypatch):
    monkeypatch.setenv("PUBLIC_COLLECTIONS", "*")
    pay = doc_id(Path("exec/pay.md"))

    async def go(c):
        return (await c.get("/api/documents")).json(), await c.get(
            f"/api/documents/{pay}"
        )

    docs, fetched = call(scratch, go)
    assert sorted(d["title"] for d in docs) == ["about", "cat", "pay"]
    assert fetched.status_code == 200


def test_default_still_fences_exec(scratch):
    pay = doc_id(Path("exec/pay.md"))

    async def go(c):
        return await c.get(f"/api/documents/{pay}")

    assert call(scratch, go).status_code == 404


def test_fenced_doc_is_404_with_the_same_body_as_unknown(scratch):
    fenced, unknown = doc_id(Path("exec/pay.md")), "0123456789abcdef"

    async def go(c):
        out = []
        for i in (fenced, unknown):
            for suffix in ("", "/html"):
                r = await c.get(f"/api/documents/{i}{suffix}")
                out.append((r.status_code, r.content))
        return out

    out = call(scratch, go)
    assert {s for s, _ in out} == {404} and len({b for _, b in out}) == 1


def test_public_files_are_served(scratch):
    async def go(c):
        pdf = await c.get(f"/api/documents/{doc_id(Path('public/cat.pdf'))}")
        md = await c.get(f"/api/documents/{doc_id(Path('public/about.md'))}/html")
        return pdf, md

    pdf, md = call(scratch, go)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-type"] == "application/pdf"
    assert "<h1>About</h1>" in md.text


def test_stored_path_escaping_sources_is_refused(scratch, tmp_path):
    (tmp_path.parent / "outside.md").write_text("outside")
    with psycopg.connect(scratch, autocommit=True) as conn:
        conn.execute(
            "UPDATE documents SET path = '../outside.md' WHERE id = %s",
            (doc_id(Path("public/about.md")),),
        )

    async def go(c):
        return await c.get(f"/api/documents/{doc_id(Path('public/about.md'))}")

    assert call(scratch, go).status_code == 404


def test_rate_limit_over_real_counter(scratch, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_DOCS", "2/60")

    async def go(c):
        return [(await c.get("/api/documents")).status_code for _ in range(3)]

    assert call(scratch, go) == [200, 200, 429]
