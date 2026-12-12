-- Neon SQL editor, run once as the project's owner role on your database (safe to re-run).
-- No CREATE DATABASE / superuser steps: Neon already gave you a database and an owner role,
-- which is what DATABASE_URL (direct host) uses. Replace the placeholder with a long random password.
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_app') THEN
    CREATE ROLE rag_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '<hex-app-password>';
  END IF;
END $$;

CREATE EXTENSION IF NOT EXISTS vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO rag_app;
-- Table grants live in schema.sql (applied by `make ingest`). APP_DATABASE_URL uses rag_app on the -pooler host.
