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
# multilingual-e5-large (16 Dec 2026): scores sit in 0.70-0.80 for everything (lowest answerable 0.793, highest
# off-corpus 0.786), so 0.60 never refuses on score and `make eval` fails refusal_recall (0.571). Left as is on purpose:
# a cutoff near 0.79 would refuse real Turkish questions; there the prompt's "Not in the documents." rule does the work.
DEFAULT_MIN_SCORE = 0.60
TOP_K = 10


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
# common ones. ts_rank_cd reads every matched tsvector, so it runs only for chunks whose score can still reach
# the top n (ties included), and text/title are fetched after the LIMIT. Cost is bounded on a huge corpus: N is the planner estimate (pg_class.reltuples over ALL
# collections, no scan) and each df is counted only up to _DF_CAP rows. A term reaching the cap is "common" and
# does not generate candidates (aggregating every chunk of a filler word is what times out), unless every term is
# common, in which case all are used so something is returned.
# shortcut: N ignores the collection filter (weights are only relative, so fine) and capped df gives all common
# terms the same ~0 weight; presence is binary (no term-frequency weighting).
_DF_CAP = 2000


def _fts_sql(cap: int) -> str:
    # cap is an int constant interpolated into the SQL, never user input
    return f"""
WITH terms AS (
    SELECT DISTINCT ('''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || '''')::tsquery AS tq
    FROM unnest(to_tsvector(%(fts)s::regconfig, %(text)s))
), total AS (
    SELECT greatest((SELECT reltuples FROM pg_class WHERE oid = 'chunks'::regclass), 1000)::float8 AS n
), weighted AS (
    SELECT t.tq, ln((total.n + 1.0) / (d.df + 1.0)) AS w, d.df >= {int(cap)} AS common
    FROM terms t, total,
         LATERAL (SELECT count(*) AS df
                  FROM (SELECT 1 FROM chunks
                        WHERE collection = ANY(%(coll)s) AND tsv @@ t.tq LIMIT {int(cap)}) s) d
), hits AS MATERIALIZED (
    SELECT ch.id, sum(weighted.w) AS score
    FROM chunks ch JOIN weighted ON ch.tsv @@ weighted.tq
    WHERE ch.collection = ANY(%(coll)s)
      AND (NOT weighted.common OR NOT EXISTS (SELECT 1 FROM weighted w2 WHERE NOT w2.common))
    GROUP BY ch.id
), cand AS (
    SELECT id, score FROM hits ORDER BY score DESC FETCH FIRST %(n)s ROWS WITH TIES
), top AS (
    SELECT ch.id, cand.score, sum(ts_rank_cd(ch.tsv, weighted.tq)) AS rank
    FROM cand JOIN chunks ch ON ch.id = cand.id JOIN weighted ON ch.tsv @@ weighted.tq
    WHERE (NOT weighted.common OR NOT EXISTS (SELECT 1 FROM weighted w2 WHERE NOT w2.common))
    GROUP BY ch.id, cand.score
    ORDER BY cand.score DESC, rank DESC, ch.id LIMIT %(n)s
)
SELECT ch.id, ch.doc_id, d.title, ch.page, ch.text, NULL::float8
FROM top c JOIN chunks ch ON ch.id = c.id JOIN documents d ON d.id = ch.doc_id
ORDER BY c.score DESC, c.rank DESC, c.id
"""


_FTS = _fts_sql(_DF_CAP)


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
    params = {
        "q": str(vector),
        "text": text,
        "fts": FTS_CONFIG,
        "coll": allowed,
        "n": 4 * k,
    }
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
    chunks = [Chunk(*rows[id_][:5], score, rows[id_][5]) for id_, score in fused]  # type: ignore[call-arg]  # mypy cannot size the row slice
    best = vec_rows[0][5] if vec_rows else None
    return Retrieval(
        chunks, best, refusal(best, threshold if threshold is not None else min_score())
    )
