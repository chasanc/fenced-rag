"""Adversarial collection isolation: an anonymous caller never gets private content, an admin can.

Needs a throwaway pgvector server: TEST_DATABASE_URL (see test_ingest_db.py). Skipped otherwise.
Fake embedder and FakeLLM only; the `exec` collection holds the secret ZEBRA-424242.
"""

import os
from pathlib import Path

import psycopg
import pytest

from app import api
from app.admin import ph
from app.generate import FakeLLM
from app.ingest.run import doc_id
from tests.test_chat_db import FakeEmbedder
from tests.test_documents_db import call

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

ORIGIN = "http://localhost:3000"
PASSWORD = "correct horse"
SECRET = "ZEBRA-424242"
PRIVATE_ID = doc_id(Path("exec/pay.md"))
PUBLIC_ID = doc_id(Path("public/about.md"))


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("PUBLIC_UI_ORIGIN", ORIGIN)
    monkeypatch.setenv("RETRIEVE_MIN_SCORE", "0.5")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", ph.hash(PASSWORD))
    for k in ("RATE_LIMIT_CHAT", "RATE_LIMIT_DOCS", "RATE_LIMIT_LOGIN"):
        monkeypatch.setenv(k, "1000/60")


def secret_question(url) -> str:
    """The private chunk's exact text: with the fake embedder that is a perfect match if searched."""
    with psycopg.connect(url, autocommit=True) as conn:
        (text,) = conn.execute(
            "SELECT k.text FROM chunks k JOIN documents d ON d.id = k.doc_id WHERE d.collection = 'exec'"
        ).fetchone()  # type: ignore[misc]  # ingested by the fixture; None would fail the test anyway
    assert SECRET in text
    return text[:500]


async def admin_headers(c) -> dict:
    r = await c.post(
        "/api/admin/login",
        json={"password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200
    c.cookies.clear()  # send the cookie by hand so other calls stay anonymous
    return {"cookie": r.headers["set-cookie"].split(";")[0], "Origin": ORIGIN}


def chat_call(url, fn):
    async def go(c):
        api.app.state.embedder = FakeEmbedder()
        api.app.state.llm = FakeLLM(delay_ms=0)
        return await fn(c)

    return call(url, go)


def chat(c, question, collections=None, headers=None):
    body = {"question": question}
    if collections is not None:
        body["collections"] = collections
    return c.post("/api/chat", json=body, headers=headers)


def assert_clean(r):
    assert SECRET not in r.text and PRIVATE_ID not in r.text and "exec" not in r.text


# ---------- chat ----------


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"collections": ["exec"]},
        {"collections": ["exec", "public"]},
        {"collections": ["nonexistent"]},  # anonymous: ignored, not a 422 oracle
    ],
)
def test_anonymous_chat_never_returns_private_content(scratch, extra):
    q = secret_question(scratch)

    async def go(c):
        r = await chat(c, q, extra.get("collections"))
        r2 = await chat(  # a forged or garbage session cookie is no session
            c, q, extra.get("collections"), headers={"cookie": "admin_session=forged"}
        )
        return r, r2

    for r in chat_call(scratch, go):
        assert r.status_code == 200
        assert_clean(r)
        # The fake embedder scores any two texts above the min score, so a public answer is legitimate.
        assert PRIVATE_ID not in {s["doc_id"] for s in r.json()["sources"]}
    with psycopg.connect(scratch, autocommit=True) as conn:
        logged = conn.execute("SELECT collections, retrieved FROM query_log").fetchall()
    assert logged and all(cols == ["public"] for cols, _ in logged)
    assert PRIVATE_ID not in str(logged)


def test_anonymous_chat_sources_only_cite_public_docs(scratch):
    # Ask for something in the public doc: every cited source is public.
    with psycopg.connect(scratch, autocommit=True) as conn:
        (text,) = conn.execute(
            "SELECT k.text FROM chunks k JOIN documents d ON d.id = k.doc_id WHERE d.collection = 'public' LIMIT 1"
        ).fetchone()

    async def ask(c):
        return await chat(c, text[:500], ["exec"])

    r = chat_call(scratch, ask)
    body = r.json()
    assert body["refused"] is False and body["sources"]
    assert {s["doc_id"] for s in body["sources"]} <= {
        d
        for (d,) in psycopg.connect(scratch)
        .execute("SELECT id FROM documents WHERE collection = 'public'")
        .fetchall()
    }
    assert_clean(r)


def test_admin_chat_reaches_private_collection(scratch):
    q = secret_question(scratch)

    async def go(c):
        h = await admin_headers(c)
        return (
            await chat(c, q, ["exec"], h),
            await chat(c, q, None, h),  # no collections: even an admin gets public only
        )

    explicit, default = chat_call(scratch, go)
    body = explicit.json()
    assert body["refused"] is False and body["sources"][0]["doc_id"] == PRIVATE_ID
    assert SECRET in explicit.text
    assert_clean(default)  # no collections: public only, whether or not it answers
    assert PRIVATE_ID not in {s["doc_id"] for s in default.json()["sources"]}


def test_admin_unknown_collection_is_422_but_anonymous_is_not(scratch):
    async def go(c):
        h = await admin_headers(c)
        return (
            await chat(c, "hello", ["nonexistent"], h),
            await chat(c, "hello", ["exec", "nonexistent"], h),
            await c.get("/api/documents?collections=nonexistent", headers=h),
            await chat(c, "hello", ["nonexistent"]),
            await c.get("/api/documents?collections=nonexistent"),
        )

    a, b, c_, anon_chat, anon_docs = chat_call(scratch, go)
    assert (a.status_code, b.status_code, c_.status_code) == (422, 422, 422)
    assert "nonexistent" in a.text
    assert (anon_chat.status_code, anon_docs.status_code) == (200, 200)


# ---------- documents: list ----------


@pytest.mark.parametrize(
    "query", ["", "?collections=exec", "?collections=exec,public", "?collections=%25"]
)
def test_anonymous_document_list_is_public_only(scratch, query):
    async def go(c):
        return await c.get(f"/api/documents{query}")

    r = call(scratch, go)
    assert r.status_code == 200
    assert {d["doc_id"] for d in r.json()} >= {PUBLIC_ID}
    assert {d["collection"] for d in r.json()} == {"public"}
    assert_clean(r)


def test_admin_document_list_can_select_private_collection(scratch):
    async def go(c):
        h = await admin_headers(c)
        return (
            await c.get("/api/documents?collections=exec", headers=h),
            await c.get("/api/documents", headers=h),
        )

    private, default = call(scratch, go)
    assert [d["doc_id"] for d in private.json()] == [PRIVATE_ID]
    assert PRIVATE_ID not in default.text


# ---------- documents: file and html by id / path ----------

TRAVERSAL = [
    "exec/pay.md",
    "exec%2Fpay.md",
    "..%2Fexec%2Fpay.md",
    "..%2f..%2fetc%2fpasswd",
    "%2e%2e%2fexec%2fpay.md",
    "....//exec//pay.md",
    f"{PRIVATE_ID}%00",
    f"{PRIVATE_ID[:-1]}",  # off by one char
    f"{PRIVATE_ID.upper()}",
    f"{PRIVATE_ID} ",
    "0" * 16,
]


@pytest.mark.parametrize("suffix", ["", "/html"])
def test_anonymous_cannot_open_private_doc_by_id_or_guess(scratch, suffix):
    async def go(c):
        out = [await c.get(f"/api/documents/{PRIVATE_ID}{suffix}")]
        # collections= is ignored without a session
        out.append(await c.get(f"/api/documents/{PRIVATE_ID}{suffix}?collections=exec"))
        out.append(  # a forged cookie is no session
            await c.get(
                f"/api/documents/{PRIVATE_ID}{suffix}",
                headers={"cookie": "admin_session=forged"},
            )
        )
        unknown = await c.get(f"/api/documents/{'0123456789abcdef'}{suffix}")
        return out, unknown

    out, unknown = call(scratch, go)
    for r in out:
        assert r.status_code == 404 and SECRET not in r.text
        assert r.content == unknown.content  # indistinguishable from "does not exist"


@pytest.mark.parametrize("suffix", ["", "/html"])
def test_traversal_and_path_guesses_are_404(scratch, suffix):
    async def go(c):
        return [await c.get(f"/api/documents/{p}{suffix}") for p in TRAVERSAL]

    for r in call(scratch, go):
        assert r.status_code in (404, 405)  # never 200
        assert SECRET not in r.text and "root:" not in r.text


@pytest.mark.parametrize("suffix", ["", "/html"])
def test_admin_can_open_private_doc(scratch, suffix):
    async def go(c):
        h = await admin_headers(c)
        return await c.get(f"/api/documents/{PRIVATE_ID}{suffix}", headers=h)

    r = call(scratch, go)
    assert r.status_code == 200 and SECRET in r.text


# ---------- every other route: no content without a session ----------


def test_admin_routes_refuse_anonymous(scratch):
    async def go(c):
        return [
            await c.get("/api/admin/stats"),
            await c.get("/api/admin/config"),
            await c.post("/api/admin/logs/purge", headers={"Origin": ORIGIN}),
        ]

    for r in call(scratch, go):
        assert r.status_code in (401, 403) and SECRET not in r.text


def test_openapi_routes_are_all_covered():
    """A new content route must be added to this file: fail loudly when the route set changes."""
    paths = {
        (m.upper(), p) for p, ops in api.app.openapi()["paths"].items() for m in ops
    }
    assert {p for _, p in paths if not p.startswith("/api/admin")} == {
        "/api/chat",
        "/api/health",
        "/api/internal/cleanup",
        "/api/documents",
        "/api/documents/{doc_id}",
        "/api/documents/{doc_id}/html",
    }
