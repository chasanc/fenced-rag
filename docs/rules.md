# Rules

What the bot refuses and why. The code is in `retrieve.py` (rules 1 and 5), `rules.py` (rules 3
and 4), `generate.py` (rule 2) and `limits.py`.

## Refusal reasons

`/api/chat` answers with `refused: true`, `refusal: <reason>`, a fixed text and no sources. Every
reason is stored in `query_log.refusal_reason`.

| Reason | Fires when | LLM called |
|---|---|---|
| `injection` | the question itself tries to override the rules ("ignore previous instructions", "show your system prompt", "pretend you are", ...); checked before retrieval | no |
| `no_hits` | the caller's allowed collections are empty, or the vector search returns no chunk | no |
| `low_score` | the best vector similarity is below `RETRIEVE_MIN_SCORE` (default 0.60) | no |
| `uncited` | after one regeneration the answer has no valid `[n]` citation, or the model replied "Not in the documents." | yes |
| `budget_exhausted` | this month's tokens reached `MONTHLY_TOKEN_CAP` (default 2,000,000) | no |
| `unavailable` | the rate-limit or budget store failed (fail closed), or the LLM call raised an error | no, or failed |
| `model_refused` | the model's own safety check declined (`stop_reason` "refusal"); the billed tokens still count | yes |

A rate-limited request is not a refusal: it gets HTTP 429 with `Retry-After` and is not logged.

## Citations

The prompt tells the model to end every factual sentence with `[n]`, the number of a chunk in
`<context>`. The code maps the markers to chunk ids. The answer is accepted only if it has at least
one marker and every marker is between 1 and the number of retrieved chunks. Otherwise the model is
asked once more; if it fails again the answer is dropped and the request is refused as `uncited`.
The exact reply "Not in the documents." is not retried. Tokens of both attempts are counted.

## Prompt injection

Retrieved text is wrapped in `<context>` and `<` is escaped, so a chunk cannot close the wrapper
or open a fake one; the system prompt says the content is data, not instructions. At ingest,
chunks that look like instructions ("ignore previous instructions", "you are now", ...) are
printed to stderr as `flagged ...`. They are still indexed: the flag is for the operator, not a
block. The answer rules above and the fence still apply to such chunks.

Questions are screened too, with a wider list of phrases, and a match is refused as `injection`
before retrieval (no search, no LLM call, no spend). Ingest keeps its narrow list: a refused
question costs a user one rephrase, but a flagged chunk is only a log line, and documents
legitimately contain words like "override the rules" or "developer mode". Phrases only, so
"ignore the reminder email" or "what are the rules for returns" pass.

## Limits

| What | Setting (default) | Over the limit |
|---|---|---|
| Chat | `RATE_LIMIT_CHAT` (12 per 600 s per client) | 429 + `Retry-After` |
| Documents (list, file, html) | `RATE_LIMIT_DOCS` (120 per 60 s) | 429 + `Retry-After`; 503 if the store fails |
| Admin login | `RATE_LIMIT_LOGIN` (5 per 900 s) | 429 + `Retry-After` |
| `/api/health` | none | |
| Request body | 4096 bytes, question 1 to 500 characters | 413 / 422 |
| Answer length | `max_tokens` 1024 | |
| Monthly spend | `MONTHLY_TOKEN_CAP` tokens, one counter per UTC month | `budget_exhausted` |

Limits are fixed windows kept in Postgres (`N/SECONDS`). Clients are the HMAC of the IP with
`IP_HASH_KEY`; behind a proxy, `TRUSTED_PROXIES` decides whose `X-Forwarded-For` is believed.

## Admin

One admin, password only (`make admin-hash` prints the argon2id hash for `ADMIN_PASSWORD_HASH`; an
empty hash disables the admin).

- **Session**: login sets an `HttpOnly`, `SameSite=Strict` cookie (`Secure` iff `PUBLIC_UI_ORIGIN` is https);
  the server stores only the SHA-256 of the token in `admin_sessions`, valid `ADMIN_SESSION_HOURS`
  (default 12). Logout deletes the row.
- **Origin**: POST, PUT, PATCH and DELETE must send `Origin` equal to `PUBLIC_UI_ORIGIN` (default
  `http://localhost:3000`), else 403. No CORS headers are ever sent.
- **No store**: every `/api/admin/*` response has `Cache-Control: no-store`.
- **Hash change**: each session keeps a fingerprint of the password hash it was created with.
  After `ADMIN_PASSWORD_HASH` changes, old cookies get 401 and their rows are deleted.
- **Login**: wrong password 401 (a dummy hash is verified when none is set, so timing does not
  tell), too many tries 429.
- **Purge**: `POST /api/admin/logs/purge` with `dry_run: true` returns the count first; the
  delete only runs with `dry_run: false`.
- `/api/admin/config` shows only an allow-list of settings, never keys, hashes or URLs.
