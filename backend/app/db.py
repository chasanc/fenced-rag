import os
from pathlib import Path

import psycopg

SCHEMA = Path(__file__).parent / "store" / "schema.sql"


def connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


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
