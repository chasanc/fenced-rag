# Extending

## Add a tier (collection)

A collection is the first folder under `sources/`. Create `sources/legal/`, put files in it and run
`make ingest`: the collection row is created for you. Anonymous callers still see only
`PUBLIC_COLLECTIONS` (comma separated, default `public`); add the name there to make the tier public.
A signed-in admin can pick any collection in the chat. Files directly in `sources/` go to `default`.
A collection name must match `[a-z0-9][a-z0-9_-]*`; the folder name is lowercased and other characters
are replaced to fit. Ingest aborts before writing any document if two folders end up with the same name, or if
a folder such as `_public` or `Public!` would become a public collection. It reads `PUBLIC_COLLECTIONS` from
its own environment, so give it the same value as the API.

To test the fence, put a made-up fact only in the new tier and add it to `evals/canaries.yml`
with `must_refuse_for_tiers`; `make eval` then fails on a leak.

## Add a file format

In `backend/app/ingest/parsers.py`:

1. Add the extension to `MIME`.
2. Add a branch in `parse()` that returns a list of `(page, text)`; `page` is `None` for formats
   without pages.

Chunking and embedding need no change. To show the file in the UI, `documents.py` serves the
original; formats other than PDF are downloaded, and `to_html()` there converts md, docx, html and
txt for the in-page view, so add the extension there too.

## Swap the embedder

To run the embedder on an NVIDIA GPU (local only, useful for a large `make ingest`), run `make ingest CUDA=1`
(also `make eval CUDA=1`). It installs the GPU build in place of the CPU one the first time (`make gpu-setup`:
`fastembed-gpu` + `onnxruntime-gpu[cuda,cudnn]`, driver 580+), sets `EMBED_CUDA=1` and runs with `uv run --no-sync`.
Without `CUDA=1`, `uv run` syncs the CPU package back, so run `make ingest CUDA=1` every time you want the GPU.
onnxruntime falls back to the CPU without an error, so check that the "embedder providers" line printed at startup
lists `CUDAExecutionProvider`. Unset, the embedder is forced onto the CPU. Untested on real hardware.

1. Set `EMBED_MODEL` to another fastembed model (the dimension is read from it), or change
   `load_embedder()` in `ingest/embed.py` to return any object with `name`, `dim`,
   `embed(texts)` and `embed_query(text)`. Models that need a prefix for queries belong in
   `embed_query`. fastembed adds no prefixes itself; `PREFIXES` in `ingest/embed.py` does it for e5
   models. For another language also set `FTS_CONFIG` (`english`, `turkish` or `simple`; the
   allow-list is `FTS_CONFIGS` in `db.py`) and see "Turkish / non-English corpora" in the README, which has the table of usable models (all but the default are untested).
   Keep the Vercel deployment on the default `bge-small-en-v1.5`: the multilingual models are 0.22 to
   2.24 GB and do not fit its 500 MB limit, so non-English use is local only. Models with a short input limit need smaller
   chunks: `CHUNK_SIZE` / `CHUNK_OVERLAP` (characters, default 1000 / 150; 350 / 60 suggested for the
   128-token MiniLM on Turkish, untested on real data). Ingest stores them in `meta`, so a change
   requires recreating the database like an embedder change.
2. The `chunks.embedding` column has a fixed size and `meta` stores `model:dim`, so `make ingest`
   refuses a different embedder. Drop and recreate the `rag` database (see `bootstrap.sql`), then
   run `make ingest`. One index uses one model; a local and a Neon database may differ, each ingested separately.
3. Re-tune the cutoff, because similarity scores differ per model (next section).

The API compares the stored embedder and `FTS_CONFIG` with its own at startup and refuses to start on
a mismatch; run the ingest with the same values.

## Swap the LLM

`generate.py` defines the `LLM` protocol: a `model` string and
`async answer(question, chunks) -> Generation(text, Usage)`. Write a class with those, return it from
`make_llm()`, and raise `ModelRefused(usage)` if the provider declines. Keep the citation rule: the
text must end sentences with `[n]` (reuse `SYSTEM_PROMPT` and `render_context`). Report real token
counts in `Usage`, because the monthly cap is built on them.

`OpenAILLM` in `generate.py` is a worked example of a second backend: it is built only by the eval
runner (`--model openai:<id>`), never by `make_llm()`, and `openai` sits in the `evals` dependency group.

To stay on Anthropic, set `LLM_MODEL` to a model listed in `ANTHROPIC_PRICES` in `generate.py`
(Haiku 5.5 and Sonnet 5.5); an unlisted model fails at startup, because the token cap and the eval
spend cap need a verified price. Add a row after checking the pricing page. Without `ANTHROPIC_API_KEY`, `FakeLLM` answers (its delay is
`FAKE_LLM_DELAY_MS`, default 1500).

## Answer wording: `ANSWER_SOURCE_PHRASE`

Left to itself the model opens answers with phrases like "Metne göre" ("according to the text"). Set
`ANSWER_SOURCE_PHRASE=Ahmed Hulusi'nin yazılarına göre` in `.env` and restart the backend to make it use that
wording instead. It adds one rule to the answer prompt, is translated when the question is in another
language, and only the wording changes: the "only facts in the chunks" and citation rules stay as they are.
The value is read once at start-up and collapsed to one line.

## Re-tune `RETRIEVE_MIN_SCORE`

Run `make ingest`, then `make eval`. The report in `evals/results/` has a sweep table (refusal
precision and recall, answer rate, out-of-tier refusals and leaks per cutoff) and lists the wrong
refusal decisions. Pick the cutoff where you accept the trade-off between refusing answerable
questions (low recall of answers) and answering off-corpus ones, with zero leaks. Set it in `.env`
as `RETRIEVE_MIN_SCORE`, or change `DEFAULT_MIN_SCORE` in `retrieve.py`; `python -m app.evals
--threshold 0.62` tries one value. Add your own questions to `evals/canaries.yml` and
`evals/questions.yml` first, or the numbers describe the sample corpus, not yours.

With `intfloat/multilingual-e5-large` no cutoff works well: every score falls between about 0.70 and
0.80 and the answerable and off-corpus ranges are 0.007 apart on the sample corpus. The default 0.60
then never refuses on score, so `make eval` reports a refusal recall of 0.571 and exits 1. That is expected
with this model: the answer prompt's "Not in the documents." rule is the only guard against off-topic questions.
