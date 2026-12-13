-- Idempotent; run as the owner role by db.init_schema ({dim} and {fts} are substituted there).
-- IF NOT EXISTS never alters an existing table: any change here must bump db.SCHEMA_VERSION.
-- No-op (no privilege needed) once bootstrap.sql created the extension.
CREATE EXTENSION IF NOT EXISTS vector;

-- keys: schema_version, embedder ("model:dim"), fts_config
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Rows are created by the ingest CLI from the first folder under SOURCES_DIR ('default' for top-level files).
CREATE TABLE IF NOT EXISTS collections (
  name         TEXT PRIMARY KEY CHECK (name ~ '^[a-z0-9][a-z0-9_-]{0,62}$'),
  display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
  description  TEXT NOT NULL DEFAULT '',
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO collections (name, display_name) VALUES ('default', 'Default') ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS documents (
  id          TEXT PRIMARY KEY,                 -- sha256(relative posix path)[:16]; the only id clients see
  path        TEXT NOT NULL UNIQUE,             -- relative to SOURCES_DIR; never returned by any endpoint
  title       TEXT NOT NULL,
  mime        TEXT NOT NULL,
  -- RESTRICT: a collection with documents cannot be deleted. A document's collection comes from its path, so a move = new doc.
  collection  TEXT NOT NULL DEFAULT 'default' REFERENCES collections (name),
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64),   -- file content; unchanged = skip
  size_bytes  BIGINT NOT NULL,
  ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (id, collection)                       -- target of the chunks composite FK
);
CREATE INDEX IF NOT EXISTS documents_collection ON documents (collection);   -- also serves the FK

CREATE TABLE IF NOT EXISTS chunks (
  id          TEXT PRIMARY KEY,                 -- sha256(doc_id || 0x00 || text || 0x00 || dup)[:16]
  doc_id      TEXT NOT NULL,
  collection  TEXT NOT NULL,                    -- copy of documents.collection: filter without a join
  ord         INT  NOT NULL CHECK (ord >= 0),
  page        INT  CHECK (page >= 1),           -- NULL for formats without pages
  text        TEXT NOT NULL CHECK (length(text) > 0),
  embedding   vector({dim}) NOT NULL,
  tsv         tsvector NOT NULL,                -- to_tsvector('{fts}', title || text), set by ingest (title is not in text)
  UNIQUE (doc_id, ord),
  FOREIGN KEY (doc_id, collection) REFERENCES documents (id, collection) ON DELETE CASCADE
);
-- cosine; bge vectors are normalised so score = 1 - distance. Defaults m=16, ef_construction=64.
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_gin        ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_collection     ON chunks (collection);

-- Per-IP fixed window. UNLOGGED: no WAL, counters may vanish on crash/scale-to-zero (only resets counters).
-- Key prefixes: 'chat:', 'doc:', 'login:' + client HMAC (never the raw IP). Fail-closed on error is app code.
CREATE UNLOGGED TABLE IF NOT EXISTS rate_limits (
  key          TEXT        NOT NULL,
  window_start TIMESTAMPTZ NOT NULL,
  n            INT         NOT NULL DEFAULT 0,  -- keeps counting past the limit: n - limit = rejected requests
  PRIMARY KEY (key, window_start)
) WITH (fillfactor = 70, autovacuum_vacuum_scale_factor = 0.02);  -- n is unindexed -> HOT updates

-- Monthly spend counter. LOGGED: the cap protects money; losing it on a crash would reset the cap.
CREATE TABLE IF NOT EXISTS usage_monthly (
  month         DATE PRIMARY KEY CHECK (month = date_trunc('month', month)::date),
  input_tokens  BIGINT NOT NULL DEFAULT 0,
  output_tokens BIGINT NOT NULL DEFAULT 0,
  cost_usd      NUMERIC(12,6) NOT NULL DEFAULT 0,
  requests      BIGINT NOT NULL DEFAULT 0
);

-- One row per /chat call that reached the pipeline. No FKs: logged chunk ids must outlive re-ingest.
-- Rate-limited requests are not logged here; they are counted from rate_limits.n.
CREATE TABLE IF NOT EXISTS query_log (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
  question       TEXT NOT NULL CHECK (length(question) <= 500),
  collections    TEXT[] NOT NULL,
  retrieved      JSONB NOT NULL DEFAULT '[]',   -- [{"chunk_id","doc_id","score"}], rank order
  refused        BOOLEAN NOT NULL,
  refusal_reason TEXT CHECK (refusal_reason IN
                 ('low_score','no_hits','uncited','budget_exhausted','unavailable','model_refused','injection')),
  cited_ids      TEXT[] NOT NULL DEFAULT '{}',
  model          TEXT,                          -- NULL when no LLM call was made
  input_tokens   INT NOT NULL DEFAULT 0,
  output_tokens  INT NOT NULL DEFAULT 0,
  cost_usd       NUMERIC(10,6) NOT NULL DEFAULT 0,
  latency_ms     INT,
  client_hash    TEXT NOT NULL                  -- hex(HMAC-SHA256(IP_HASH_KEY, ip))[:16]
);
CREATE INDEX IF NOT EXISTS query_log_ts ON query_log (ts);

-- One admin, so no user column. pwd_fp: fingerprint of ADMIN_PASSWORD_HASH at login; a mismatch
-- invalidates the session, so changing the password logs everyone out.
CREATE TABLE IF NOT EXISTS admin_sessions (
  token_hash TEXT PRIMARY KEY CHECK (token_hash ~ '^[0-9a-f]{64}$'),  -- sha256 hex of the random cookie token
  pwd_fp     TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS admin_sessions_expires ON admin_sessions (expires_at);

-- API role privileges. No-op if rag_app does not exist (bootstrap not run).
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_app') THEN
    GRANT SELECT ON meta, collections, documents, chunks TO rag_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON rate_limits TO rag_app;
    GRANT SELECT, INSERT, UPDATE ON usage_monthly TO rag_app;
    GRANT SELECT, INSERT, DELETE ON query_log TO rag_app;
    GRANT SELECT, INSERT, DELETE ON admin_sessions TO rag_app;
  END IF;
END $$;
