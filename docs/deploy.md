# Deploying the demo to Vercel + Neon

Local Docker stays the reference deployment. This page is the public demo: one Vercel project with two
services plus a Neon Postgres database. **Nothing here has been deployed yet**; every step marked
"unverified" is settled only by the first real deploy.

## What the config does

`vercel.json` uses Vercel Services (the current `services` model; docs say `experimentalServices` is
rejected for projects created after 2026-07-06, and the old `api/` functions layout cannot host a
FastAPI app in a subfolder next to a Next.js app in one project):

| Service | Root | Notes |
|---|---|---|
| `web` | `web/` | Next.js. The `/api` rewrite in `next.config.ts` is never reached on Vercel. |
| `api` | `backend/` | FastAPI, entrypoint `app.api:app`. Gets the original path, so every route lives under `/api`. |

Top-level rewrites send `/api/(.*)` to `api` and everything else to `web`. `BACKEND_URL` is not used on Vercel.
Same origin, so no CORS and the admin cookie is host-only.

`backend/vercel_build.py` runs as the api build step. It copies `../sources/` into `backend/sources/` (the
service root is `backend/`, so the repo-level folder is outside the bundle) and downloads the embedding model
into `backend/fastembed_cache/`. Both are gitignored and are included with `includeFiles`.

## Prerequisites

- A Vercel account (Hobby is enough) and the `vercel` CLI (tested version here: 59.9.1).
- A Neon project with the `vector` extension available.
- An Anthropic API key (or leave it unset: the service then answers with the "unavailable" refusal).
- Locally: `uv`, and this repo with `make` working.

## GitHub setup (once, by the owner)

1. Create the empty repo `chasanc/fenced-rag` on GitHub and push `main`. The `CI` workflow
   (`.github/workflows/ci.yml`) runs on every push and pull request to `main`: backend tests against a
   pgvector container, ingest of `sources/` plus the fake-model eval (fails on a leak or refusal regression),
   and the web type check, lint and build. It needs no secrets.
2. Secrets (Settings, Secrets and variables, Actions): only `NEON_DATABASE_URL`, and only if you want the
   optional ingest workflow (below). Do not add the Vercel variables here.
3. Optional settings: a branch protection rule on `main` that requires the `CI` checks (commits go straight
   to `main` today, so this only matters once you use pull requests); Dependabot version updates for `pip`,
   `npm` and `github-actions` (the workflow actions are pinned to commit SHAs, so they never move on their own).
4. Vercel environment variables go in the Vercel dashboard (section 2), not in GitHub.

## 1. Bootstrap Neon

The schema version is 3, and a fresh Neon database has nothing to migrate: bootstrap the roles once, then
ingest.

1. In the Neon SQL editor, as the project owner role, run `backend/app/store/bootstrap-neon.sql` after
   replacing `<hex-app-password>` with a long random password. It creates the `rag_app` login role, the
   `vector` extension and the schema grants. It is safe to re-run.
2. Locally put the **direct** (non-pooler) owner URL in `.env` as `DATABASE_URL`.
3. Run `make ingest`. It applies `schema.sql` (tables and `rag_app` grants) and indexes `sources/`.
   Embeddings are the same local model, so nothing is re-embedded on the server. To let GitHub do this
   instead, use the ingest workflow below.
4. The deployed API uses the **pooled** (`-pooler`) URL with the `rag_app` role as `APP_DATABASE_URL`.

### Optional: ingest from GitHub Actions

`.github/workflows/ingest.yml` runs the same ingest against Neon on `workflow_dispatch` and on pushes to
`main` that touch `sources/**`, `backend/app/ingest/**` or `backend/app/store/**`. Add the repository secret
`NEON_DATABASE_URL` (the **direct** owner URL; the workflow passes it as `DATABASE_URL`). Without the secret
the job ends green with a notice, so forks and the first push are not affected. Only changed files are
re-indexed. Bootstrap (step 1 above) still has to be done by hand once. If the schema version changes, the
backend refuses to start on an old database: recreate it and re-run the workflow.

## 2. Environment variables (names only)

Set these in the Vercel project (Settings, Environment Variables), for Production (and Preview if wanted):

| Name | Purpose |
|---|---|
| `APP_DATABASE_URL` | Neon pooled URL, `rag_app` role. Required. |
| `IP_HASH_KEY` | HMAC key for client hashes. Required. |
| `ANTHROPIC_API_KEY` | LLM access. |
| `ADMIN_PASSWORD_HASH` | argon2id hash from `make admin-hash`. Keep the quoting exactly as printed. |
| `CRON_SECRET` | Random string, letters and digits only. Vercel sends it as `Authorization: Bearer ...` to the cron route. |
| `PUBLIC_UI_ORIGIN` | The deployment's public origin (admin POST Origin check). Must be the `https://` origin: the admin session cookie is `Secure` only then. Needs the final domain, so set it after the first deploy and redeploy. |
| `PUBLIC_COLLECTIONS` | Tiers anonymous callers may read (default `public`). `*` alone = every collection, local use only. |
| `SOURCES_DIR` | `sources` (the copy bundled by the build step). |
| `FASTEMBED_CACHE_DIR` | `fastembed_cache` (relative to the function working directory, unverified). |
| `DB_POOL_MIN` / `DB_POOL_MAX` | `0` / `3`. Vercel shares 1,024 file descriptors across concurrent executions. |
| `MONTHLY_TOKEN_CAP` | Monthly spend cap in tokens. |
| `RATE_LIMIT_CHAT`, `RATE_LIMIT_DOCS`, `RATE_LIMIT_LOGIN` | Optional, format `count/seconds`. |
| `RETRIEVE_MIN_SCORE`, `LLM_MODEL`, `QUERY_LOG_RETENTION_DAYS`, `ADMIN_SESSION_HOURS` | Optional tuning. |

Vercel sets `VERCEL` itself; the backend then skips the hourly cleanup loop and trusts the first
`X-Forwarded-For` entry for the client IP.

## 3. Deploy

Main path, in the Vercel dashboard (needs your account): Add New, Project, import `chasanc/fenced-rag` through
the GitHub integration. Keep the Root Directory at the repo root and set the Framework Preset to `Services`
(or let it pick that up from `vercel.json`). Add the variables from section 2 before the first build. After
that every push to `main` deploys to production and every pull request gets a preview URL. Set
`PUBLIC_UI_ORIGIN` once the production domain is known, then redeploy.

Alternative without the integration, from your machine:

```
vercel link
vercel env add APP_DATABASE_URL production      # repeat for each variable above
vercel deploy              # preview
vercel deploy --prod
```

To see what is in the bundle, set `VERCEL_ANALYZE_BUILD_OUTPUT=1` and redeploy. Previews share the Neon
database with production unless you give Preview its own `APP_DATABASE_URL` (a Neon branch works well).

Local check of both services without an account: `vercel dev --local --listen 3200`. It needs no login or
link and runs Next.js and uvicorn (with the backend `.venv`). It does not run the build step, so run
`cd backend && uv run python vercel_build.py` first, otherwise `/api/documents/<id>` returns 404 (no
`backend/sources/`) and the model downloads on the first query. Pass env vars through the process
environment (for example `uv run --no-project --env-file <file> vercel dev --local`), not `vercel env pull`.

## 4. Deploy checks

Replace `$URL` with the deployment origin. Check 4 (SSE streaming) was dropped: `/api/chat` is plain JSON.
If Deployment Protection is on, preview URLs need a bypass token; use the production domain.

- [ ] **1. Cron.** The route fails closed and Vercel can call it.
  ```
  curl -i $URL/api/internal/cleanup
  curl -i -H "Authorization: Bearer wrong" $URL/api/internal/cleanup
  ```
  Both must return 401. Then confirm in the dashboard (Settings, Cron Jobs, View Logs) that the daily run
  returned 2xx. Hobby fires once a day, anywhere inside the scheduled hour; crons run on production only.
- [ ] **2. Client IP.** Temporarily log `x-forwarded-for` in `limits.client_ip` (or read the runtime log) and
  compare:
  ```
  curl -s -H "X-Forwarded-For: 1.2.3.4" $URL/api/health
  ```
  The logged first entry must be your real IP, not `1.2.3.4`. Vercel documents that it overwrites
  `X-Forwarded-For`; that it arrives unchanged behind the services rewrite is the part to confirm.
- [ ] **3. Bundle.** Build log (with `VERCEL_ANALYZE_BUILD_OUTPUT=1`) lists the model in `fastembed_cache/` and
  `sources/`; total below 500 MB. Then measure the cold start:
  ```
  curl -s -o /dev/null -w '%{time_total}\n' -H 'Content-Type: application/json' \
    -d '{"question":"What does Acme sell?"}' $URL/api/chat
  ```
  Run it once after a long idle (cold) and once right after (warm).
- [ ] **5. Admin cookie.** Log in and call an authenticated route with the cookie jar:
  ```
  curl -s -c jar.txt -H "Origin: $URL" -H 'Content-Type: application/json' \
    -d '{"password":"..."}' $URL/api/admin/login
  curl -s -b jar.txt $URL/api/admin/stats
  ```
  The second call must return 200 (without the jar: 401).
- [x] **6. `vercel dev --local`** starts both services (verified 2026-12-13, CLI 59.9.1): `/api/health`,
  `/api/documents`, `/api/chat`, the web root and the cron route (401 without, 200 with the bearer token) all
  answer on one port.
- [ ] Documents: `curl -i $URL/api/documents/<id>` serves a bundled file, and a `../` id is rejected.

## Known limits

- **Bundle size.** Python limit is 500 MB uncompressed (250 MB for other runtimes). Estimate for the api
  service: installed runtime dependencies about 320 MB (onnxruntime 74, numpy 33 plus numpy.libs 23, hf_xet
  12, lxml 12, tokenizers 12, uvloop 16, the rest small) plus the quantized bge-small model about 65 MB plus
  sources 0.2 MB: roughly 385 MB. Since then `uvicorn[standard]` became plain `uvicorn` (about 20 MB less) and
  `fonttools` was added (about 10 MB), so roughly 375 MB. This is still an estimate, not a measured build.
  That fits 500 MB with about 125 MB spare, but it would not fit 250 MB. Vercel does not tree-shake Python.
  If it is over: move pytest/reportlab to the dev group only (already so), or enable Large Functions (Beta,
  up to 5 GB). Cohere/remote embeddings would remove about 100 MB (onnxruntime plus model) but need a
  re-ingest in a different vector space.
- **Vercel is English only.** Deploy with the default `BAAI/bge-small-en-v1.5`, `FTS_CONFIG=english` and the
  default chunk size. The multilingual models (0.22 to 2.24 GB) do not fit the 500 MB limit, so Turkish or
  other non-English use is local only, with a bigger model in your own `.env` (see the README section
  "Turkish / non-English corpora"). One index uses one model: a local database and a Neon database may use
  different models, but each needs its own ingest, and changing a model means recreating that database and
  re-ingesting.
- **Hugging Face cache layout.** The model is cached as `models--*/snapshots/*` symlinks into `blobs/`. If the
  bundler copies symlinks as files, the model counts twice (+65 MB) or the snapshot may not resolve. Unverified.
- **Cold start.** First request on a new instance imports onnxruntime and loads the model before answering;
  expect several seconds. Warm instances reuse it. Set a longer client timeout for the first call.
- **Duration/memory.** Hobby: 300 s max duration (config sets 60 s), 2 GB, 1 vCPU.
- **Cron.** Hobby allows one run per day and fires within the scheduled hour (`17 4 * * *` here). Hourly
  schedules fail the deploy on Hobby; on Pro change the schedule to `17 * * * *`. Vercel does not retry and
  may deliver twice; the deletes are idempotent.
- **Neon Free.** Scales to zero after 5 minutes idle, so the first query after idle is slower and the UNLOGGED
  `rate_limits` rows are lost (counters reset).
- **Services is Beta**, with no GA SLA. Fallback is two Vercel projects (web and api, each with its own root directory).
- **Hobby terms** are non-commercial; check them before using this for anything commercial.

## Docs relied on

- https://vercel.com/docs/services and https://vercel.com/docs/services/config-reference
- https://vercel.com/docs/services/routing
- https://vercel.com/docs/functions/runtimes/python
- https://vercel.com/docs/frameworks/backend/fastapi
- https://vercel.com/docs/functions/limitations
- https://vercel.com/docs/cron-jobs/manage-cron-jobs and https://vercel.com/docs/cron-jobs/usage-and-pricing
- https://vercel.com/docs/headers/request-headers
- Schema: https://openapi.vercel.sh/vercel.json
