.PHONY: gpu-setup ingest-watch init-db up up-local down test eval stress ingest cleanup admin-hash env web-dev web-build

REALDB = -f docker-compose.yml -f docker-compose.realdb.yml

# `make ingest CUDA=1` (or eval) embeds on the NVIDIA GPU: installs the GPU build of fastembed once, then runs
# without `uv run` re-syncing the CPU package back. Local only; needs driver 580+.
ifneq ($(CUDA),)
export EMBED_CUDA = 1
endif
UVRUN = uv run $(if $(CUDA),--no-sync) --env-file ../.env

gpu-setup:
	cd backend && (uv pip show fastembed-gpu >/dev/null 2>&1 || { uv pip uninstall fastembed && uv pip install fastembed-gpu "onnxruntime-gpu[cuda,cudnn]"; })

# Backend against your own Postgres (external network, see docker-compose.realdb.yml).
up:
	docker compose $(REALDB) up --build -d

# Whole local stack in order: throwaway pgvector container bootstrapped with the same file you run by hand on a
# real server (copied in, not bind-mounted: Docker Desktop may not share this folder), then ingest of sources/
# inside the backend image (owner role; re-indexes only changed files). The tables are created first and backend +
# web start before the ingest, so the API is up during a long run (503 on chat until the first files are in).
# Safe to re-run. COMPOSE can be overridden, e.g. to use another project name. INGEST=0 skips the ingest step
# (then run `make ingest`, or `make ingest-watch` for a schedule, on the host).
COMPOSE ?= docker compose
INGEST ?= 1
up-local:
	$(COMPOSE) --profile localdb up -d --wait db
	$(COMPOSE) cp backend/app/store/bootstrap.sql db:/tmp/bootstrap.sql
	$(COMPOSE) exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d postgres -v owner_pw="$$POSTGRES_PASSWORD" -v app_pw="$$APP_DB_PASSWORD" -f /tmp/bootstrap.sql'
	$(COMPOSE) --profile localdb build backend
	$(COMPOSE) --profile localdb run --rm backend uv run --no-sync python -m app.ingest.run --init-only
	$(COMPOSE) --profile localdb up --build -d
	$(if $(filter 0,$(INGEST)),,$(COMPOSE) --profile localdb run --rm backend uv run --no-sync python -m app.ingest.run)

down:
	docker compose --profile localdb down

test:
	cd backend && uv run pytest -q

# Fake-LLM evals against the already ingested index (run `make ingest` first). Exits 1 below the bar or on any
# leaked canary. Real model: cd backend && uv run --env-file ../.env python -m app.evals --model real --max-spend 0.50
eval: $(if $(CUDA),gpu-setup)
	cd backend && $(UVRUN) python -m app.evals

# k6 in Docker against backends you started yourself (see stress/ and the README). The scripts are baked into
# the image because Docker Desktop cannot bind-mount this folder. STRESS_URL needs RATE_LIMIT_CHAT set high and
# a fake LLM with FAKE_LLM_DELAY_MS=$(STRESS_DELAY_MS); STRESS_LIMIT_URL needs the default RATE_LIMIT_CHAT
# and its own IP_HASH_KEY (else the chat run has already used up this client's window).
STRESS_URL ?= http://host.docker.internal:8000
STRESS_LIMIT_URL ?= http://host.docker.internal:8001
STRESS_DELAY_MS ?= 800
K6 = docker run --rm --add-host=host.docker.internal:host-gateway fenced-rag-k6
stress:
	docker build -q -t fenced-rag-k6 stress
	$(K6) run -e BASE_URL=$(STRESS_URL) /scripts/health.js
	$(K6) run -e BASE_URL=$(STRESS_URL) -e DELAY_MS=$(STRESS_DELAY_MS) /scripts/chat.js
	$(K6) run -e LIMITED_URL=$(STRESS_LIMIT_URL) /scripts/limit.js

# UI on :3000, proxying /api to BACKEND_URL (default http://localhost:8000).
web-dev:
	cd web && npm run dev

web-build:
	cd web && npm run build

# Host-side run: reads the owner DATABASE_URL from .env.
ingest: $(if $(CUDA),gpu-setup)
	cd backend && $(UVRUN) python -m app.ingest.run

# Ingest on a schedule from one process (the model loads once): rerun every INTERVAL seconds, changed files only.
# A lock in the database keeps two ingests from overlapping; Ctrl+C stops it. `make ingest-watch CUDA=1` for the GPU.
INTERVAL ?= 3600
ingest-watch: $(if $(CUDA),gpu-setup)
	cd backend && $(UVRUN) python -m app.ingest.run --watch $(INTERVAL)

# Create the tables only (no files indexed), e.g. to start the API before the first ingest.
init-db: $(if $(CUDA),gpu-setup)
	cd backend && $(UVRUN) python -m app.ingest.run --init-only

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
