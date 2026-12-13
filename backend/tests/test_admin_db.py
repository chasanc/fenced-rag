"""Needs a throwaway pgvector server: TEST_DATABASE_URL (see test_ingest_db.py). Skipped otherwise."""

import hashlib
import os
from pathlib import Path

import psycopg
import pytest

from app import api
from app.admin import ph
from app.generate import FakeLLM
from app.ingest.run import doc_id
from tests.test_chat_db import FakeEmbedder
from tests.test_documents_db import call, scratch  # noqa: F401 (scratch is a fixture)

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

ORIGIN = "http://localhost:3000"
PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def admin_env(monkeypatch):
    monkeypatch.setenv("PUBLIC_UI_ORIGIN", ORIGIN)
    monkeypatch.setenv("RETRIEVE_MIN_SCORE", "0.5")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", ph.hash(PASSWORD))
    monkeypatch.delenv("RATE_LIMIT_LOGIN", raising=False)


def sql(url, query, params=()):
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else None


async def login(c, password=None):
    r = await c.post(
        "/api/admin/login",
        json={"password": password or PASSWORD},
        headers={"Origin": os.environ["PUBLIC_UI_ORIGIN"]},
    )
    c.cookies.clear()  # tests send the cookie by hand via session(), so "anonymous" calls stay anonymous
    return r


def session(
    r,
):  # the browser would send this back; login() empties the client's own jar
    return {"cookie": r.headers["set-cookie"].split(";")[0], "Origin": ORIGIN}


def test_login_sets_a_safe_cookie_and_stores_only_the_token_hash(scratch, monkeypatch):
    async def go(c):
        monkeypatch.setenv("PUBLIC_UI_ORIGIN", "http://192.168.1.3:3000")
        plain = await login(c)
        monkeypatch.setenv("PUBLIC_UI_ORIGIN", "https://rag.example.com")
        secure = await login(c)
        return plain, secure

    plain, secure = call(scratch, go)
    cookie = plain.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
    assert (
        "Secure" not in cookie
    )  # Secure follows PUBLIC_UI_ORIGIN, not the Host the backend sees
    assert "Secure" in secure.headers["set-cookie"]
    token = cookie.split(";")[0].split("=", 1)[1]
    stored = {r[0] for r in sql(scratch, "SELECT token_hash FROM admin_sessions")}
    assert hashlib.sha256(token.encode()).hexdigest() in stored and token not in stored


def test_six_wrong_logins_give_429_on_the_sixth(scratch):
    async def go(c):
        return [await login(c, "wrong") for _ in range(6)]

    out = call(scratch, go)
    assert [r.status_code for r in out] == [401] * 5 + [429]
    assert int(out[5].headers["retry-after"]) >= 1
    assert sql(scratch, "SELECT count(*) FROM admin_sessions") == [(0,)]


def test_stats_and_config_after_login(scratch):
    async def go(c):
        s = session(await login(c))
        return await c.get("/api/admin/stats", headers=s), await c.get(
            "/api/admin/config", headers=s
        )

    stats, config = call(scratch, go)
    assert stats.status_code == config.status_code == 200
    assert stats.headers["cache-control"] == "no-store"
    cols = {x["name"]: x for x in stats.json()["collections"]}
    assert cols["public"]["documents"] == 2 and cols["exec"]["documents"] == 1
    assert config.json()["RATE_LIMIT_LOGIN"] == "5/900"


def test_purge_dry_run_counts_and_real_purge_deletes(scratch):
    sql(
        scratch,
        "INSERT INTO query_log (question, collections, retrieved, refused, client_hash, ts) VALUES"
        " ('old1', '{public}', '[]', false, 'h', now() - interval '40 days'),"
        " ('old2', '{public}', '[]', false, 'h', now() - interval '50 days'),"
        " ('new', '{public}', '[]', false, 'h', now()) RETURNING 1",
    )

    async def go(c):
        s = session(await login(c))
        out = []
        for dry in (True, False):
            out.append(
                (
                    await c.post(
                        "/api/admin/logs/purge",
                        json={"days": 30, "dry_run": dry},
                        headers=s,
                    )
                ).json()
            )
        bad = await c.post(
            "/api/admin/logs/purge", json={"days": 0, "dry_run": True}, headers=s
        )
        return out, bad.status_code

    (dry, real), bad = call(scratch, go)
    assert dry == {"count": 2, "dry_run": True} and real == {
        "count": 2,
        "dry_run": False,
    }
    assert bad == 422
    assert sql(scratch, "SELECT question FROM query_log") == [("new",)]


def test_dry_run_deletes_nothing(scratch):
    sql(
        scratch,
        "INSERT INTO query_log (question, collections, retrieved, refused, client_hash, ts)"
        " VALUES ('old', '{public}', '[]', false, 'h', now() - interval '40 days') RETURNING 1",
    )

    async def go(c):
        s = session(await login(c))
        return (
            await c.post(
                "/api/admin/logs/purge", json={"days": 30, "dry_run": True}, headers=s
            )
        ).json()

    assert call(scratch, go)["count"] == 1
    assert sql(scratch, "SELECT count(*) FROM query_log") == [(1,)]


def test_foreign_origin_is_403_even_with_a_session(scratch):
    async def go(c):
        s = session(await login(c))
        s["Origin"] = "https://evil.example"
        return await c.post(
            "/api/admin/logs/purge", json={"days": 30, "dry_run": False}, headers=s
        )

    assert call(scratch, go).status_code == 403


def test_logout_deletes_the_row_and_the_cookie_stops_working(scratch):
    async def go(c):
        s = session(await login(c))
        out = await c.post("/api/admin/logout", headers=s)
        return out, await c.get("/api/admin/stats", headers=s)

    out, after = call(scratch, go)
    assert out.status_code == 200 and after.status_code == 401
    assert sql(scratch, "SELECT count(*) FROM admin_sessions") == [(0,)]


def test_changed_password_hash_gives_401_and_deletes_the_row(scratch, monkeypatch):
    async def go(c):
        s = session(await login(c))
        assert (await c.get("/api/admin/stats", headers=s)).status_code == 200
        monkeypatch.setenv("ADMIN_PASSWORD_HASH", "$argon2id$some-other-hash")
        return await c.get("/api/admin/stats", headers=s)

    assert call(scratch, go).status_code == 401
    assert sql(scratch, "SELECT count(*) FROM admin_sessions") == [(0,)]


def test_expired_session_is_401(scratch):
    async def go(c):
        s = session(await login(c))
        sql(
            scratch,
            "UPDATE admin_sessions SET created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' RETURNING 1",
        )
        return await c.get("/api/admin/stats", headers=s)

    assert call(scratch, go).status_code == 401


def exec_question(url):
    return sql(url, "SELECT text FROM chunks WHERE collection = 'exec'")[0][0]


def test_anonymous_collections_are_ignored_and_admin_can_read_exec(
    scratch, monkeypatch
):
    monkeypatch.setenv("IP_HASH_KEY", "test-key")
    q = exec_question(scratch)

    async def go(c):
        api.app.state.embedder, api.app.state.llm = FakeEmbedder(), FakeLLM(delay_ms=0)
        body = {"question": q, "collections": ["exec"]}
        anon = (await c.post("/api/chat", json=body)).json()
        s = session(await login(c))
        admin = (await c.post("/api/chat", json=body, headers=s)).json()
        unknown = await c.post(
            "/api/chat", json={**body, "collections": ["nope"]}, headers=s
        )
        default = (await c.post("/api/chat", json={"question": q}, headers=s)).json()
        listed = (await c.get("/api/documents?collections=exec", headers=s)).json()
        anon_list = (await c.get("/api/documents?collections=exec")).json()
        file = f"/api/documents/{doc_id(Path('exec/pay.md'))}"
        opened = (
            (await c.get(file, headers=s)).status_code,
            (await c.get(file)).status_code,
        )
        return anon, admin, unknown, default, listed, anon_list, opened

    anon, admin, unknown, default, listed, anon_list, opened = call(scratch, go)
    assert opened == (200, 404)  # only an admin may open a file from the exec tier
    assert "ZEBRA-424242" not in str(anon)
    assert admin["refused"] is False and "ZEBRA-424242" in admin["answer"]
    assert unknown.status_code == 422
    assert "ZEBRA-424242" not in str(default)  # an admin who picks nothing gets the public tier
    assert [d["collection"] for d in listed] == ["exec"]
    assert {d["collection"] for d in anon_list} == {"public"}
    logged = sql(scratch, "SELECT collections FROM query_log ORDER BY id")
    assert logged[0][0] == ["public"] and logged[1][0] == ["exec"]
