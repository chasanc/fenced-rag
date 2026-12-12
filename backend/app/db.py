import os
from pathlib import Path

import psycopg
from psycopg_pool import AsyncConnectionPool

SCHEMA = Path(__file__).parent / "store" / "schema.sql"


def connect() -> psycopg.Connection:
    """Sync connection for CLIs (ingest). The API uses the async pool instead."""
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def make_pool() -> AsyncConnectionPool:
    # Connections are held only for queries, never while waiting on the LLM, so a small pool
    # serves many concurrent requests. Opened/closed in the API lifespan.
    return AsyncConnectionPool(
        os.environ["DATABASE_URL"],
        min_size=2,
        max_size=10,
        kwargs={"autocommit": True},
        open=False,
    )


def init_schema(conn: psycopg.Connection, model: str, dim: int) -> None:
    """Create tables; refuse to run if the stored embedder differs (vectors would be garbage)."""
    conn.execute(SCHEMA.read_text().replace("{dim}", str(dim)))
    row = conn.execute("SELECT value FROM meta WHERE key = 'embedder'").fetchone()
    want = f"{model}:{dim}"
    if row is None:
        conn.execute("INSERT INTO meta VALUES ('embedder', %s)", (want,))
    elif row[0] != want:
        raise RuntimeError(
            f"index was built with {row[0]}, now configured {want}; re-ingest with --rebuild"
        )
