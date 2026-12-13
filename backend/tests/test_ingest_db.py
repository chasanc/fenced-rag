"""Needs a throwaway pgvector server: TEST_DATABASE_URL (any db on it, superuser). Skipped otherwise.
Creates and drops its own scratch database; never touches the named one."""

import hashlib
import os
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.db import init_schema
from app.ingest.run import run

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


class FakeEmbedder:
    name, dim = "fake", 8

    def embed(self, texts):
        return [
            [b / 255 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts
        ]


@pytest.fixture
def conn():
    # Fixed literal name (CREATE DATABASE cannot be parameterised); not safe for parallel runs.
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS rag_test_scratch WITH (FORCE)")
        admin.execute("CREATE DATABASE rag_test_scratch")
        try:
            with psycopg.connect(
                make_conninfo(URL, dbname="rag_test_scratch"), autocommit=True
            ) as c:
                yield c
        finally:
            admin.execute("DROP DATABASE IF EXISTS rag_test_scratch WITH (FORCE)")


def counts(conn):
    return [
        conn.execute("SELECT count(*) FROM documents").fetchone()[0],
        conn.execute("SELECT count(*) FROM chunks").fetchone()[0],
    ]


def test_incremental_ingest(conn, tmp_path: Path):
    (tmp_path / "hr").mkdir()
    (tmp_path / "top.md").write_text("alpha\n\nbeta")
    (tmp_path / "hr" / "leave.txt").write_text("leave policy")
    (tmp_path / "hr" / "dup.txt").write_text("same\n\n" + "x" * 1200 + "\n\nsame")
    init_schema(conn, "fake", 8)
    emb = FakeEmbedder()

    assert run(conn, emb, tmp_path).startswith(
        "added 3, updated 0, removed 0, skipped 0"
    )
    assert counts(conn)[0] == 3
    colls = {r[0] for r in conn.execute("SELECT collection FROM documents")}
    assert colls == {"default", "hr"}
    assert {r[0] for r in conn.execute("SELECT name FROM collections")} == {
        "default",
        "hr",
    }
    first = counts(conn)[1]
    # the file name is searchable (tsv) but not part of the stored chunk text
    hit = conn.execute(
        "SELECT text FROM chunks WHERE tsv @@ websearch_to_tsquery('english', 'top')"
    ).fetchall()
    assert hit and all("top" not in t.lower() for (t,) in hit)

    assert run(conn, emb, tmp_path).startswith(
        "added 0, updated 0, removed 0, skipped 3"
    )
    assert counts(conn)[1] == first

    (tmp_path / "hr" / "leave.txt").write_text("new leave policy\n\nmore")
    assert run(conn, emb, tmp_path).startswith(
        "added 0, updated 1, removed 0, skipped 2"
    )
    texts = [
        r[0]
        for r in conn.execute(
            "SELECT text FROM chunks WHERE doc_id = (SELECT id FROM documents WHERE path = 'hr/leave.txt')"
        )
    ]
    assert texts == ["new leave policy\n\nmore"]

    (tmp_path / "top.md").unlink()
    assert run(conn, emb, tmp_path).startswith(
        "added 0, updated 0, removed 1, skipped 2"
    )
    assert counts(conn)[0] == 2
    # chunks of the removed doc are gone and none point at a missing document/collection
    orphans = conn.execute(
        "SELECT count(*) FROM chunks c LEFT JOIN documents d ON d.id = c.doc_id AND d.collection = c.collection"
        " WHERE d.id IS NULL"
    ).fetchone()[0]
    assert orphans == 0
