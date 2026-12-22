import os
from pathlib import Path

import psycopg
from psycopg_pool import AsyncConnectionPool

SCHEMA = Path(__file__).parent / "store" / "schema.sql"
# Bump on any change to schema.sql: IF NOT EXISTS never alters an existing table.
# 2: chunks.tsv is a plain column; embedding + tsv are built from "title\n\ntext"
# 3: refusal_reason allows 'injection'
SCHEMA_VERSION = 3

# Interpolated into SQL (regconfig literal), so only this allow-list may ever reach it.
FTS_CONFIGS = ("english", "turkish", "simple")


def fts_config() -> str:
    value = os.environ.get("FTS_CONFIG") or "english"
    if value not in FTS_CONFIGS:
        raise RuntimeError(
            f"FTS_CONFIG={value!r} is not one of {', '.join(FTS_CONFIGS)}"
        )
    return value


FTS_CONFIG = fts_config()


def connect() -> psycopg.Connection:
    """Sync owner connection for CLIs (ingest), direct (non-pooled) URL."""
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def make_pool() -> AsyncConnectionPool:
    # Connections are held only for queries, never while waiting on the LLM, so a small pool
    # serves many concurrent requests. Opened/closed in the API lifespan.
    return AsyncConnectionPool(
        os.environ["APP_DATABASE_URL"],
        min_size=int(os.environ.get("DB_POOL_MIN", "2")),
        max_size=int(os.environ.get("DB_POOL_MAX", "10")),
        # prepare_threshold=None: server-side prepared statements break behind PgBouncer (Neon pooler).
        kwargs={"autocommit": True, "prepare_threshold": None},
        open=False,
    )


class NoSchema(RuntimeError):
    """The owner role has not created the tables yet (no ingest has run). Not a misconfiguration."""


def _mismatch(key: str, found: str, want: str) -> RuntimeError:
    return RuntimeError(
        f"{key}: database has {found}, code expects {want}; drop and recreate "
        "the rag database (see bootstrap.sql), then run `make ingest`"
    )


def init_schema(
    conn: psycopg.Connection, model: str, dim: int, chunking: str | None = None
) -> None:
    """Create tables (owner role); refuse to run on a different schema version or embedder."""
    if conn.execute("SELECT to_regclass('meta')").fetchone()[0]:  # type: ignore[index]  # SELECT without FROM always returns a row
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row and row[0] != str(SCHEMA_VERSION):  # before any DDL
            raise _mismatch("schema_version", row[0], str(SCHEMA_VERSION))
    sql = SCHEMA.read_text().replace("{dim}", str(dim)).replace("{fts}", FTS_CONFIG)
    conn.execute(sql)
    wanted = {
        "schema_version": str(SCHEMA_VERSION),
        "embedder": f"{model}:{dim}",
        "fts_config": FTS_CONFIG,
    }
    if chunking:  # "size:overlap"; unchanged files are skipped on re-ingest, so a change must fail
        wanted["chunking"] = chunking
    for key, want in wanted.items():
        conn.execute(
            "INSERT INTO meta VALUES (%s, %s) ON CONFLICT DO NOTHING", (key, want)
        )
        found = conn.execute(
            "SELECT value FROM meta WHERE key = %s", (key,)
        ).fetchone()[0]  # type: ignore[index]  # the row was inserted just above
        if found != want:
            raise _mismatch(key, found, want)


async def verify_index(pool: AsyncConnectionPool, model: str, dim: int) -> None:
    """Startup check: the index was built with this embedder and FTS config, else results are garbage."""
    wanted = {"embedder": f"{model}:{dim}", "fts_config": FTS_CONFIG}
    async with pool.connection() as conn:
        for key, want in wanted.items():
            cur = await conn.execute("SELECT value FROM meta WHERE key = %s", (key,))
            row = await cur.fetchone()
            if row and row[0] != want:
                raise _mismatch(key, row[0], want)


async def verify_schema(pool: AsyncConnectionPool) -> None:
    """Read-only startup check for the API (rag_app); never runs DDL."""
    async with pool.connection() as conn:
        try:
            cur = await conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            )
            row = await cur.fetchone()
        except psycopg.errors.UndefinedTable:
            row = None
    if not row:
        raise NoSchema(
            "no schema yet: run `make ingest` (it creates the tables as the owner "
            "role); the API starts without it and serves 503 until then"
        )
    if row[0] != str(SCHEMA_VERSION):
        raise _mismatch("schema_version", row[0], str(SCHEMA_VERSION))
