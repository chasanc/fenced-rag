"""Hybrid retrieval: pgvector cosine + tsvector, fused with Reciprocal Rank Fusion."""

import os
from dataclasses import dataclass

from psycopg_pool import AsyncConnectionPool

from app.db import FTS_CONFIG

RRF_K = 60
EF_SEARCH = 80
# Refuse when the best vector hit is less similar than this. Tuned for bge-small with `make eval` on the sample
# corpus (13 Dec 2026): lowest answerable question scores 0.612, highest off-corpus one 0.612 (a 0.0004 gap), so
# no threshold separates them cleanly; 0.60 never refuses an answerable question and refuses 19 of 20 off-corpus ones.
# Override with RETRIEVE_MIN_SCORE; cosine scales differ per model, so re-tune it (`make eval`) after changing EMBED_MODEL.
DEFAULT_MIN_SCORE = 0.60
TOP_K = 5


@dataclass
class Chunk:
    id: str
    doc_id: str
    title: str
    page: int | None
    text: str
    score: float  # RRF score, only meaningful for ordering
    similarity: float | None  # cosine similarity; None if only the keyword leg found it


@dataclass
class Retrieval:
    chunks: list[Chunk]
    best_similarity: (
        float | None
    )  # best vector hit, the number the threshold is applied to
    refusal: (
        str | None
    )  # None, "no_hits" or "low_score": step 4 refuses without an LLM call


def min_score() -> float:
    return float(os.environ.get("RETRIEVE_MIN_SCORE", DEFAULT_MIN_SCORE))


def rrf(*rankings: list[str], k: int = RRF_K) -> list[tuple[str, float]]:
    """Each ranking is ids best-first. Returns (id, fused score), best first; ties keep first-seen order."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, id_ in enumerate(ranking, start=1):
            scores[id_] = scores.get(id_, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: -kv[1])


def refusal(best_similarity: float | None, threshold: float) -> str | None:
    if best_similarity is None:
        return "no_hits"
    return "low_score" if best_similarity < threshold else None


# The inner query limits on chunks alone so the HNSW / GIN index drives it; titles are joined after.
_VEC = """
SELECT c.id, c.doc_id, d.title, c.page, c.text, c.sim
FROM (SELECT id, doc_id, page, text, 1 - (embedding <=> %(q)s::vector) AS sim
      FROM chunks WHERE collection = ANY(%(coll)s)
      ORDER BY embedding <=> %(q)s::vector LIMIT %(n)s) c
JOIN documents d ON d.id = c.doc_id
ORDER BY c.sim DESC
"""
# The keyword leg matches chunks containing ANY question term (filler words like "ne demek" must not veto a
# match). Terms are the stemmed, stop-word-free lexemes of the question (to_tsvector), each quoted as a tsquery
# literal ('' and \\ doubled), so user syntax ("quotes", -negation, &|!) is never parsed as tsquery operators.
# No lexemes -> no rows, no error. ts_rank_cd has no IDF, so chunks are ranked by the summed IDF weight
# ln((N+1)/(df+1)) of the terms they contain (ts_rank_cd only breaks ties): a rare term beats any number of
# common ones. N and df are counted over the allowed collections only, each df via the GIN index on tsv.
# shortcut: N is an exact count(*) of the allowed chunks and df one index scan per term (questions have few
# terms); on a very large corpus replace N by an estimate or cache it. A term in nearly every chunk gets weight ~0
# but is not dropped; presence is binary (no term-frequency weighting).
_FTS = """
WITH terms AS (
    SELECT DISTINCT ('''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || '''')::tsquery AS tq
    FROM unnest(to_tsvector(%(fts)s::regconfig, %(text)s))
), total AS (
    SELECT count(*) AS n FROM chunks WHERE collection = ANY(%(coll)s)
), weighted AS (
    SELECT t.tq,
           ln((total.n + 1.0) / ((SELECT count(*) FROM chunks
                                  WHERE collection = ANY(%(coll)s) AND tsv @@ t.tq) + 1.0)) AS w
    FROM terms t, total
)
SELECT c.id, c.doc_id, d.title, c.page, c.text, NULL::float8
FROM (SELECT ch.id, ch.doc_id, ch.page, ch.text,
             sum(weighted.w) AS score, sum(ts_rank_cd(ch.tsv, weighted.tq)) AS rank
      FROM chunks ch JOIN weighted ON ch.tsv @@ weighted.tq
      WHERE ch.collection = ANY(%(coll)s)
      GROUP BY ch.id, ch.doc_id, ch.page, ch.text
      ORDER BY score DESC, rank DESC LIMIT %(n)s) c
JOIN documents d ON d.id = c.doc_id
ORDER BY c.score DESC, c.rank DESC
"""


async def search(
    pool: AsyncConnectionPool,
    vector: list[float],
    text: str,
    allowed: list[str],
    k: int = 5,
    threshold: float | None = None,
) -> Retrieval:
    if not allowed:
        return Retrieval([], None, "no_hits")
    params = {"q": str(vector), "text": text, "fts": FTS_CONFIG, "coll": allowed, "n": 4 * k}
    async with pool.connection() as conn, conn.transaction():
        # Transaction-local (set_config(..., true) = SET LOCAL): the pool is shared and Neon pools per transaction.
        # relaxed_order may return rows slightly out of order; _VEC re-sorts them in its outer query (the
        # LIMIT subquery is not flattened), so the top hit is the closest among the returned rows.
        await conn.execute(
            "SELECT set_config('hnsw.ef_search', %s, true)", (str(EF_SEARCH),)
        )
        await conn.execute(
            "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"
        )
        vec_rows = await (await conn.execute(_VEC, params)).fetchall()
        fts_rows = await (await conn.execute(_FTS, params)).fetchall()
    rows = {r[0]: r for r in fts_rows} | {
        r[0]: r for r in vec_rows
    }  # vector rows carry the similarity
    fused = rrf([r[0] for r in vec_rows], [r[0] for r in fts_rows])[:k]
    chunks = [Chunk(*rows[id_][:5], score, rows[id_][5]) for id_, score in fused]
    best = vec_rows[0][5] if vec_rows else None
    return Retrieval(
        chunks, best, refusal(best, threshold if threshold is not None else min_score())
    )
