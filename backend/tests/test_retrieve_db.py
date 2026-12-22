"""Needs a throwaway pgvector server: TEST_DATABASE_URL (see test_ingest_db.py). Skipped otherwise."""

import asyncio
import hashlib
import os
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from app.db import FTS_CONFIG, init_schema
from app.ingest.run import run
from app.retrieve import _FTS, _fts_sql, search

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


class FakeEmbedder:
    name, dim = "fake", 8

    def embed(self, texts):
        return [
            [b / 255 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts
        ]


@pytest.fixture
def scratch_url(tmp_path: Path):
    # Fixed literal name (CREATE DATABASE cannot be parameterised); not safe for parallel runs.
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS rag_test_retrieve WITH (FORCE)")
        admin.execute("CREATE DATABASE rag_test_retrieve")
        url = make_conninfo(URL, dbname="rag_test_retrieve")
        try:
            (tmp_path / "a").mkdir()
            (tmp_path / "b").mkdir()
            (tmp_path / "c").mkdir()
            (tmp_path / "d").mkdir()
            for i in range(8):  # many chunks with only the common term "apples" ...
                (tmp_path / "d" / f"common{i}.txt").write_text(
                    "apples apples apples apples are common here"
                )
            (tmp_path / "d" / "rare.txt").write_text(
                "one marmoset ate apples"
            )  # ... one with a rare one too
            (tmp_path / "c" / "three.txt").write_text("quokka and wombat live here")
            (tmp_path / "a" / "one.txt").write_text("apples grow on trees in orchards")
            (tmp_path / "a" / "two.txt").write_text("the zyxwv protocol is rare")
            (tmp_path / "b" / "secret.txt").write_text("apples are secret in b zyxwv")
            with psycopg.connect(url, autocommit=True) as conn:
                init_schema(conn, "fake", 8)
                run(conn, FakeEmbedder(), tmp_path)
            yield url
        finally:
            admin.execute("DROP DATABASE IF EXISTS rag_test_retrieve WITH (FORCE)")


def query(url, text, allowed, embed_text=None):
    async def go():
        async with AsyncConnectionPool(
            url, min_size=1, max_size=2, kwargs={"autocommit": True}
        ) as pool:
            vec = FakeEmbedder().embed([embed_text or text])[0]
            return await search(pool, vec, text, allowed, k=5, threshold=0.5)

    return asyncio.run(go())


def test_collection_filter_holds_in_both_legs(scratch_url):
    # "zyxwv" is in both collections: an unfiltered keyword leg would return b's doc
    res = query(scratch_url, "zyxwv", ["a"])
    assert {c.title for c in res.chunks} == {"one", "two"}
    both = query(scratch_url, "zyxwv", ["a", "b"])
    assert "secret" in {c.title for c in both.chunks}
    only_b = query(scratch_url, "apples", ["b"])
    assert {c.title for c in only_b.chunks} == {"secret"}


def test_keyword_leg_finds_rare_token(scratch_url):
    # the fake vector for "zyxwv" is unrelated to any chunk, so only the keyword leg can rank "two" first
    res = query(scratch_url, "zyxwv", ["a"])
    assert res.chunks[0].title == "two"


def test_keyword_leg_matches_any_term(scratch_url):
    # "means" / "mystery" are filler: an AND query would match nothing. Only the keyword leg can find "three".
    res = query(scratch_url, "quokka wombat means mystery", ["c"])
    assert res.chunks[0].title == "three"
    assert (
        res.chunks[0].similarity is not None
    )  # single-chunk collection: the vector leg also returns it


def test_keyword_leg_ranks_rare_term_above_common_term(scratch_url):
    # "wombat" is rare, "apples" is in many chunks: one chunk with both must beat chunks with only "apples"
    # (ts_rank_cd alone would rank them by proximity/frequency, not rarity)
    # Runs _FTS alone: the fused result also depends on the (hash-based, meaningless) fake vectors.
    with psycopg.connect(scratch_url) as conn:
        rows = conn.execute(
            _FTS,
            {"fts": FTS_CONFIG, "text": "marmoset apples", "coll": ["d"], "n": 20},
        ).fetchall()
    assert rows[0][2] == "rare"
    assert len(rows) == 9  # every chunk containing either term still matches


def test_keyword_leg_cuts_equal_scores_by_rank_then_id(scratch_url):
    # same single term = same score; "z" mentions it more (higher rank), "a".."e" tie on rank (inserted backwards)
    with psycopg.connect(scratch_url) as conn:
        for i, id_ in enumerate("edzcba"):
            text = "okapi okapi okapi" if id_ == "z" else "okapi"
            conn.execute(
                "INSERT INTO chunks SELECT %s, doc_id, collection, %s, page, %s, embedding, to_tsvector(%s::regconfig, %s)"
                " FROM chunks WHERE collection = 'c' AND ord = 0 LIMIT 1",
                (id_, i + 1, text, FTS_CONFIG, text),
            )
        rows = conn.execute(
            _FTS, {"fts": FTS_CONFIG, "text": "okapi", "coll": ["c"], "n": 3}
        ).fetchall()
    assert [r[0] for r in rows] == ["z", "a", "b"]


def test_keyword_leg_skips_common_terms_unless_all_common(scratch_url):
    sql = _fts_sql(
        3
    )  # "apples" (9 chunks in d) reaches the cap, "marmoset" (1) does not
    with psycopg.connect(scratch_url) as conn:
        run_fts = lambda text: conn.execute(
            sql, {"fts": FTS_CONFIG, "text": text, "coll": ["d"], "n": 20}
        ).fetchall()
        assert [r[2] for r in run_fts("marmoset apples")] == ["rare"]
        assert (
            len(run_fts("apples")) == 9
        )  # all terms common -> fall back to using them


@pytest.mark.parametrize(
    "text",
    [
        '"unterminated',
        "-",
        "&|!",
        "'",
        "\\",
        "the a of",
        "",
        '-quokka "wombat',
        "a <-> b ( )",
    ],
)
def test_odd_keyword_input_does_not_raise(scratch_url, text):
    query(scratch_url, text, ["a", "c"])


def test_vector_leg_exact_text_has_similarity_one(scratch_url):
    # chunks are embedded as "<title>\n\n<text>"
    res = query(
        scratch_url,
        "apples grow on trees in orchards",
        ["a"],
        embed_text="one\n\napples grow on trees in orchards",
    )
    assert res.chunks[0].title == "one"
    assert res.chunks[0].text == "apples grow on trees in orchards"
    assert res.best_similarity == pytest.approx(1.0)
    assert res.refusal is None


def test_empty_allowed_returns_nothing_without_querying():
    res = asyncio.run(search(None, [0.0] * 8, "apples", [], 5))
    assert res.chunks == [] and res.refusal == "no_hits"
