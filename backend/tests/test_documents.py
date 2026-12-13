"""Document routes without a database: the pool and the rate-limit counter are stubbed."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import api, documents, limits

ID = "0123456789abcdef"


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _Pool:
    """Every query returns `rows`; `queries` records (sql, params)."""

    def __init__(self, rows):
        self.rows, self.queries = rows, []

    @asynccontextmanager
    async def connection(self):
        pool = self

        class Conn:
            async def execute(self, sql, params=None):
                pool.queries.append((sql, params))
                return _Cur(pool.rows)

        yield Conn()


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("IP_HASH_KEY", "test-key")
    monkeypatch.setenv("SOURCES_DIR", str(tmp_path))
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("PUBLIC_COLLECTIONS", raising=False)
    counter = SimpleNamespace(n=1, fail=False, keys=[])

    async def hit(pool, key, window):
        counter.keys.append(key)
        if counter.fail:
            raise psycopg.OperationalError("down")
        return counter.n, 7

    monkeypatch.setattr(limits, "hit", hit)

    def make(rows):
        api.app.state.pool = _Pool(rows)
        return TestClient(api.app), api.app.state.pool

    return make, counter, tmp_path


def test_unknown_and_malformed_ids_are_404_with_one_body(setup):
    make, _, _ = setup
    c, pool = make([])
    unknown = c.get(f"/api/documents/{ID}")
    assert unknown.status_code == 404
    for bad in ["etc", "0123456789ABCDEF", ID + "0", "%2e%2e"]:
        r = c.get(f"/api/documents/{bad}")
        assert r.status_code == 404 and r.json() == unknown.json(), bad
    # slashes never reach the handler: the router itself answers 404
    for bad in ["..%2Fetc%2Fpasswd", "../etc"]:
        assert c.get(f"/api/documents/{bad}").status_code == 404, bad
    assert [
        q for q in pool.queries if q[1] and q[1][0] != ID
    ] == []  # no query for a bad id
    assert c.get(f"/api/documents/{ID}/html").json() == unknown.json()


def test_query_is_fenced_to_public_collections(setup):
    make, _, _ = setup
    c, pool = make([])
    c.get(f"/api/documents/{ID}")
    sql, params = pool.queries[0]
    assert "collection = ANY" in sql and params == (ID, ["public"])


def test_path_escaping_sources_dir_is_refused(setup):
    make, _, tmp = setup
    root = tmp / "sources"
    root.mkdir()
    (tmp / "secret.txt").write_text("secret")
    (root / "link.txt").symlink_to(tmp / "secret.txt")
    (root / "ok.txt").write_text("fine")
    assert documents.resolve_source(root, "ok.txt").name == "ok.txt"
    for rel in ["../secret.txt", "link.txt", "/etc/passwd", "missing.txt"]:
        with pytest.raises(documents.HTTPException) as e:
            documents.resolve_source(root, rel)
        assert e.value.status_code == 404, rel


def test_route_refuses_a_stored_path_outside_sources(setup, monkeypatch):
    make, _, tmp = setup
    (tmp / "sources").mkdir()
    monkeypatch.setenv("SOURCES_DIR", str(tmp / "sources"))
    (tmp / "secret.txt").write_text("secret")
    c, _ = make([("../secret.txt",)])
    assert c.get(f"/api/documents/{ID}").status_code == 404


def test_pdf_is_inline_and_others_are_sandboxed_attachments(setup):
    make, _, tmp = setup
    (tmp / "a.pdf").write_bytes(b"%PDF-1.4 x")
    (tmp / "b.html").write_text("<script>alert(1)</script>")
    c, _ = make([("a.pdf",)])
    r = c.get(f"/api/documents/{ID}")
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("inline")
    assert "content-security-policy" not in r.headers
    c, _ = make([("b.html",)])
    r = c.get(f"/api/documents/{ID}")
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox"
    assert r.headers["content-disposition"].startswith("attachment")


def test_html_route_strips_scripts_handlers_iframes_and_images(setup):
    make, _, tmp = setup
    (tmp / "a.html").write_text(
        "<html><head><title>T</title><script>alert(1)</script></head><body>"
        '<h1 onclick="x()">Hi</h1><img src="http://evil/x.png" onerror="alert(2)">'
        '<iframe src="http://evil"></iframe><a href="javascript:alert(3)">l</a>'
        "<p>kept</p></body></html>"
    )
    c, _ = make([("a.html",)])
    r = c.get(f"/api/documents/{ID}/html")
    body = r.text
    for bad in [
        "<script",
        "alert",
        "onclick",
        "onerror",
        "<iframe",
        "<img",
        "javascript:",
        "evil",
    ]:
        assert bad not in body, bad
    assert "<h1>Hi</h1>" in body and "kept" in body
    assert r.headers["content-security-policy"] == "sandbox"


def test_markdown_script_is_stripped(setup):
    make, _, tmp = setup
    (tmp / "a.md").write_text(
        "# Title\n\n<script>alert(1)</script>\n\n<b onmouseover=x()>bold</b>"
    )
    c, _ = make([("a.md",)])
    body = c.get(f"/api/documents/{ID}/html").text
    assert (
        "<h1>Title</h1>" in body and "<script" not in body and "onmouseover" not in body
    )


def test_html_route_404_for_pdf(setup):
    make, _, tmp = setup
    (tmp / "a.pdf").write_bytes(b"%PDF-1.4 x")
    c, _ = make([("a.pdf",)])
    assert c.get(f"/api/documents/{ID}/html").status_code == 404


def test_list_has_no_path_and_optional_pages(setup):
    make, _, _ = setup
    c, _ = make(
        [
            (ID, "T", "public", "Public", "public/a.pdf", 2),
            ("f" * 16, "U", "public", "Public", "public/b.md", None),
        ]
    )
    body = c.get("/api/documents").json()
    assert body[0] == {
        "doc_id": ID,
        "title": "T",
        "collection": "public",
        "collection_display": "Public",
        "format": "pdf",
        "pages": 2,
    }
    assert "pages" not in body[1] and "public/b.md" not in str(body)


def test_rate_limit_gives_429_with_retry_after_and_doc_key(setup):
    make, counter, _ = setup
    c, _ = make([])
    counter.n = 121
    for url in ["/api/documents", f"/api/documents/{ID}", f"/api/documents/{ID}/html"]:
        r = c.get(url)
        assert r.status_code == 429 and r.headers["retry-after"] == "7", url
    assert all(k.startswith("doc:") and len(k) == 20 for k in counter.keys)


def test_rate_limit_store_error_fails_closed(setup):
    make, counter, _ = setup
    c, _ = make([])
    counter.fail = True
    assert c.get("/api/documents").status_code == 503


def test_rate_limit_default_and_override(setup, monkeypatch):
    make, counter, _ = setup
    c, _ = make([])
    counter.n = 120
    assert c.get("/api/documents").status_code == 200
    monkeypatch.setenv("RATE_LIMIT_DOCS", "5/60")
    counter.n = 6
    assert c.get("/api/documents").status_code == 429
