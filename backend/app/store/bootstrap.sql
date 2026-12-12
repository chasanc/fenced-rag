-- One-time setup on a real Postgres server, run by YOU as a superuser (safe to re-run):
--   psql -h localhost -p 5432 -U <superuser> -d postgres -v ON_ERROR_STOP=1 \
--     -v owner_pw='<hex-owner-password>' -v app_pw='<hex-app-password>' \
--     -f backend/app/store/bootstrap.sql
-- Use the same two passwords in .env (POSTGRES_PASSWORD, APP_DB_PASSWORD), then run `make ingest`
-- (it creates the tables). Needs pgvector installed on the server (>= 0.8.0 for iterative scan).
\set ON_ERROR_STOP on

SELECT format('CREATE ROLE rag_owner LOGIN PASSWORD %L', :'owner_pw')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_owner') \gexec
SELECT format('CREATE ROLE rag_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'app_pw')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_app') \gexec
SELECT 'CREATE DATABASE rag OWNER rag_owner'
 WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'rag') \gexec

REVOKE ALL ON DATABASE rag FROM PUBLIC;
GRANT CONNECT ON DATABASE rag TO rag_owner, rag_app;

\connect rag
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO rag_app;
-- Table grants live in schema.sql, so they follow the tables.
