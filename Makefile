.PHONY: up up-local down test eval ingest cleanup admin-hash env web-dev web-build

REALDB = -f docker-compose.yml -f docker-compose.realdb.yml

# Backend against your own Postgres (external network, see docker-compose.realdb.yml).
up:
	docker compose $(REALDB) up --build -d

# Backend + throwaway pgvector container, bootstrapped with the same file you run by hand on a real server
# (copied in, not bind-mounted: Docker Desktop may not share this folder). Idempotent.
up-local:
	docker compose --profile localdb up -d --wait db
	docker compose cp backend/app/store/bootstrap.sql db:/tmp/bootstrap.sql
	docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d postgres -v owner_pw="$$POSTGRES_PASSWORD" -v app_pw="$$APP_DB_PASSWORD" -f /tmp/bootstrap.sql'
	docker compose --profile localdb up --build -d

down:
	docker compose --profile localdb down

test:
	cd backend && uv run pytest -q

# Fake-LLM evals against the already ingested index (run `make ingest` first). Exits 1 below the bar or on any
# leaked canary. Real model: cd backend && uv run --env-file ../.env python -m app.evals --model real --max-spend 0.50
eval:
	cd backend && uv run --env-file ../.env python -m app.evals

# UI on :3000, proxying /api to BACKEND_URL (default http://localhost:8000).
web-dev:
	cd web && npm run dev

web-build:
	cd web && npm run build

# Host-side run: reads the owner DATABASE_URL from .env.
ingest:
	cd backend && uv run --env-file ../.env python -m app.ingest.run

# One housekeeping run (old rate-limit windows, expired sessions, query_log retention) as the API role.
cleanup:
	cd backend && uv run --env-file ../.env python -m app.cleanup

# Prompts for the admin password and prints the .env line (single-quoted: the hash contains $).
admin-hash:
	@cd backend && uv run python -m app.admin

# Fresh .env from .env.example with generated secrets. ANTHROPIC_API_KEY and ADMIN_PASSWORD_HASH stay blank.
env:
	@test ! -e .env || { echo ".env exists, refusing to overwrite" >&2; exit 1; }
	@pg=$$(openssl rand -hex 32); app=$$(openssl rand -hex 32); \
	sed -e "s|change-me-postgres|$$pg|g" -e "s|change-me-app|$$app|g" \
	  -e "s|^IP_HASH_KEY=.*|IP_HASH_KEY=$$(openssl rand -hex 32)|" \
	  -e "s|^CRON_SECRET=.*|CRON_SECRET=$$(openssl rand -hex 32)|" \
	  .env.example > .env
	@echo "wrote .env; add ANTHROPIC_API_KEY and ADMIN_PASSWORD_HASH yourself"
