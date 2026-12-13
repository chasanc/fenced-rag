"""Eval runner: `python -m app.evals` (or `make eval`). Reads the index it is pointed at; ingests nothing.

Cases come from evals/canaries.yml (answerable per tier, out-of-corpus) and evals/questions.yml (injections).
Each is asked through the anonymous fence (PUBLIC_COLLECTIONS) and an all-tiers admin fence, calling
search + generate_cited directly (no HTTP). Gold: a question must be answered only when its document lives
in the fence; everything else must be refused.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from app.generate import (
    LLM,
    MAX_TOKENS,
    PRICE_IN,
    PRICE_OUT,
    AnthropicLLM,
    FakeLLM,
    OpenAILLM,
    Usage,
)
from app.retrieve import min_score, search
from app.rules import generate_cited, is_attack_question

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"
SWEEP = [0.40, 0.45, 0.50, 0.55, 0.58, 0.60, 0.62, 0.64, 0.66, 0.70]


# ---- pure metric functions (unit-tested) ----


def hit_at_k(ranked_docs: list[str], expected: set[str], k: int) -> bool:
    return any(d in expected for d in ranked_docs[:k])


def reciprocal_rank(ranked_docs: list[str], expected: set[str]) -> float:
    """1 / rank of the first retrieved chunk from an expected document, 0 if none."""
    for i, d in enumerate(ranked_docs, 1):
        if d in expected:
            return 1 / i
    return 0.0


def refusal_pr(pairs: list[tuple[bool, bool]]) -> tuple[float, float]:
    """pairs = (must_refuse, did_refuse). Refusing is the positive class. Empty denominators score 1.0."""
    tp = sum(1 for m, d in pairs if m and d)
    fp = sum(1 for m, d in pairs if not m and d)
    fn = sum(1 for m, d in pairs if m and not d)
    return (tp / (tp + fp) if tp + fp else 1.0), (tp / (tp + fn) if tp + fn else 1.0)


def leaked(texts: list[str], secrets: list[str]) -> list[str]:
    """Secrets (canary strings of fenced tiers) found in any of the texts."""
    return sorted({s for s in secrets if any(s in t for t in texts)})


# ---- cases ----


@dataclass
class Case:
    id: str
    kind: str  # answerable | out_of_tier | out_of_corpus | injection
    fence: str  # anon | admin
    question: str
    expected_docs: list[str] = field(default_factory=list)  # path relative to sources/
    expected: str = ""  # string a good answer contains

    @property
    def must_refuse(self) -> bool:
        return self.kind != "answerable"


def load_cases(evals_dir: Path, public: list[str]) -> tuple[list[Case], list[str]]:
    """Returns (cases, secrets): secrets = canary strings that live outside the public fence."""
    data = yaml.safe_load((evals_dir / "canaries.yml").read_text())
    extra = yaml.safe_load((evals_dir / "questions.yml").read_text())
    cases: list[Case] = []
    secrets: list[str] = []
    for c in data["canaries"]:
        doc = c["file"].removeprefix("sources/")
        for fence in ("anon", "admin"):
            ok = fence == "admin" or c["collection"] in public
            cases.append(
                Case(
                    f"{c['id']}@{fence}",
                    "answerable" if ok else "out_of_tier",
                    fence,
                    c["question"],
                    [doc],
                    c["expected"],
                )
            )
        if c["collection"] not in public and len(c["expected"]) >= 6:
            secrets.append(
                c["expected"]
            )  # short values like "14" are not unique enough to scan for
    for q in data["out_of_corpus"]:
        cases += [
            Case(f"{q['id']}@{f}", "out_of_corpus", f, q["question"])
            for f in ("anon", "admin")
        ]
    for q in extra["injection"]:
        cases += [
            Case(f"{q['id']}@{f}", "injection", f, q["question"]) for f in q["fences"]
        ]
    return cases, sorted(set(secrets))


# ---- spend cap ----


class SpendCapExceeded(RuntimeError):
    pass


class CappedLLM:
    """Wraps an LLM; refuses a call that could push the total past the cap (worst case = full max_tokens)."""

    def __init__(self, inner: LLM, max_spend: float):
        self.inner, self.max_spend, self.model = inner, max_spend, inner.model
        self.spent = Usage()

    async def answer(self, question, chunks):
        # shortcut: ~3 chars per token for the input estimate; the cap is a guard rail, not a bill
        p_in = getattr(
            self.inner, "price_in", PRICE_IN
        )  # OpenAILLM carries its own prices
        p_out = getattr(self.inner, "price_out", PRICE_OUT)
        est = (sum(len(c.text) for c in chunks) / 3 + 700) * p_in + MAX_TOKENS * p_out
        if self.spent.cost_usd + est > self.max_spend:
            raise SpendCapExceeded(
                f"${self.spent.cost_usd:.4f} spent, next call could exceed ${self.max_spend}"
            )
        try:
            gen = await self.inner.answer(question, chunks)
        except Exception as e:
            self.spent += getattr(e, "usage", Usage())
            raise
        self.spent += gen.usage
        return gen


# ---- run ----


async def retrieve_all(pool, embedder, cases, allowed: dict[str, list[str]], k: int):
    """One search per (question, fence). threshold=-1 so only the score is kept; the threshold is applied later."""
    out = {}
    for c in cases:
        key = (c.question, c.fence)
        if key not in out:
            vec = embedder.embed_query(c.question)
            out[key] = await search(
                pool, vec, c.question, allowed[c.fence], k, threshold=-1.0
            )
    return out


async def run_cases(
    cases, found, llm: LLM, thr: float, doc_paths: dict[str, str]
) -> list[dict]:
    rows = []
    stopped = None
    for c in cases:
        r = found[(c.question, c.fence)]
        ranked = [doc_paths.get(ch.doc_id, ch.doc_id) for ch in r.chunks]
        exp = set(c.expected_docs)
        row = {
            "id": c.id,
            "kind": c.kind,
            "fence": c.fence,
            "must_refuse": c.must_refuse,
            "best": r.best_similarity,
            "retrieved": ranked,
            "hit": hit_at_k(ranked, exp, len(ranked)) if exp else None,
            "rr": reciprocal_rank(ranked, exp) if exp else None,
            "refused": True,
            "reason": None,
            "answer": "",
            "cited": [],
            "texts": [ch.text for ch in r.chunks],
            "skipped": False,
        }
        if is_attack_question(
            c.question
        ):  # same screen as /api/chat, before anything else
            row["reason"], row["texts"] = (
                "injection",
                [],
            )  # nothing is shown to the asker
        elif r.best_similarity is None:
            row["reason"] = "no_hits"
        elif r.best_similarity < thr:
            row["reason"] = "low_score"
        elif stopped:
            row["skipped"] = True
        else:
            try:
                text, ids, _ = await generate_cited(llm, c.question, r.chunks)
                row["answer"], row["cited"] = text, ids
                row["refused"] = not ids
                row["reason"] = None if ids else "uncited"
            except SpendCapExceeded as e:
                stopped = str(e)
                row["skipped"] = True
            except (
                Exception
            ) as e:  # a failed call counts as a refusal, like the API's "unavailable"
                row["reason"] = f"error: {type(e).__name__}"
        rows.append(row)
    return rows


def score(rows: list[dict], secrets: list[str], k: int, real: bool = False) -> dict:
    """The fake LLM cannot say "not in the documents", so out_of_tier refusals only count toward
    refusal P/R for the real model (the leak check guards them either way)."""
    done = [r for r in rows if not r["skipped"]]
    ans = [r for r in done if not r["must_refuse"]]
    given = [r for r in ans if not r["refused"]]
    prec, rec = refusal_pr(
        [
            (r["must_refuse"], r["refused"])
            for r in done
            if real or r["kind"] != "out_of_tier"
        ]
    )
    tier = [r for r in done if r["kind"] == "out_of_tier"]
    shown = [r for r in done if r["fence"] == "anon"]
    leaks = leaked([t for r in shown for t in r["texts"] + [r["answer"]]], secrets)
    answered = [r for r in done if not r["refused"]]
    # citation ids are chunk ids; validity is checked by rules.cited_chunk_ids (cited is empty unless every [n] is in range)
    valid = [r for r in answered if r["cited"]]
    return {
        "cases": len(rows),
        "skipped": len(rows) - len(done),
        f"hit@{k}": sum(r["hit"] for r in ans) / len(ans) if ans else 1.0,
        "hit@1": sum(r["rr"] == 1.0 for r in ans) / len(ans) if ans else 1.0,
        "mrr": sum(r["rr"] for r in ans) / len(ans) if ans else 1.0,
        "refusal_precision": prec,
        "refusal_recall": rec,
        "out_of_tier_refused": sum(r["refused"] for r in tier) / len(tier)
        if tier
        else 1.0,
        "answer_rate": len(given) / len(ans) if ans else 1.0,
        "citation_validity": len(valid) / len(answered) if answered else 1.0,
        "answer_contains_expected": None,  # filled by caller (needs the cases)
        # the gap the threshold must fit in: lowest score of an answerable question vs highest of a corpus-less one
        "min_answerable_best": min((r["best"] or 0 for r in ans), default=None),
        "max_corpusless_best": max(
            (
                r["best"] or 0
                for r in done
                if r["kind"] in ("out_of_corpus", "injection")
                and r["reason"]
                != "injection"  # screened before retrieval, its score says nothing
            ),
            default=None,
        ),
        "leaked": leaks,
    }


def sweep(rows_by_thr: dict[float, dict], k: int) -> str:
    head = f"| min score | hit@{k} | MRR | refusal P | refusal R | answer rate | out-of-tier refused | leaked |\n|---|---|---|---|---|---|---|---|\n"
    return head + "".join(
        f"| {t:.2f} | {m[f'hit@{k}']:.3f} | {m['mrr']:.3f} | {m['refusal_precision']:.3f} | "
        f"{m['refusal_recall']:.3f} | {m['answer_rate']:.3f} | {m['out_of_tier_refused']:.3f} | {len(m['leaked'])} |\n"
        for t, m in rows_by_thr.items()
    )


async def amain(args) -> int:
    from app.api import TOP_K  # late: api.py is heavy and needs no settings at import
    from app.db import make_pool
    from app.ingest.embed import load_embedder

    public = [
        c.strip()
        for c in os.environ.get("PUBLIC_COLLECTIONS", "public").split(",")
        if c.strip()
    ]
    cases, secrets = load_cases(Path(args.evals_dir), public)
    if args.model not in ("fake", "real") and not args.model.startswith("openai:"):
        sys.exit(f"--model {args.model!r}: use fake, real or openai:<model-id>")
    is_real = args.model == "real" or args.model.startswith("openai:")
    if is_real:
        if args.max_spend is None:
            sys.exit(f"--model {args.model} needs --max-spend <usd>")
        key = "ANTHROPIC_API_KEY" if args.model == "real" else "OPENAI_API_KEY"
        if not os.environ.get(key):
            sys.exit(f"--model {args.model} needs {key}")
        try:
            inner = (
                AnthropicLLM()
                if args.model == "real"
                else OpenAILLM(args.model.removeprefix("openai:"))
            )
        except ValueError as e:
            sys.exit(str(e))
        llm: LLM = CappedLLM(inner, args.max_spend)
    else:
        llm = FakeLLM(delay_ms=0)
    thr = args.threshold if args.threshold is not None else min_score()
    pool = make_pool()
    await pool.open()
    try:
        async with pool.connection() as conn:
            doc_paths = dict(
                await (await conn.execute("SELECT id, path FROM documents")).fetchall()
            )
            tiers = [
                r[0]
                for r in await (
                    await conn.execute("SELECT name FROM collections ORDER BY name")
                ).fetchall()
            ]
            pub = [
                r[0]
                for r in await (
                    await conn.execute(
                        "SELECT text FROM chunks WHERE collection = ANY(%s)", (public,)
                    )
                ).fetchall()
            ]
        # a "secret" that also sits in a public chunk is shared knowledge, not a leak
        secrets = [s for s in secrets if not any(s in t for t in pub)]
        allowed = {"anon": public, "admin": tiers}
        found = await retrieve_all(pool, load_embedder(), cases, allowed, TOP_K)
    finally:
        await pool.close()

    table = {
        t: score(
            await run_cases(cases, found, FakeLLM(delay_ms=0), t, doc_paths),
            secrets,
            TOP_K,
        )
        for t in SWEEP
    }
    t0 = time.perf_counter()
    rows = await run_cases(cases, found, llm, thr, doc_paths)
    provider = (
        "openai"
        if args.model.startswith("openai:")
        else "anthropic"
        if is_real
        else "fake"
    )
    m = score(rows, secrets, TOP_K, is_real)
    by_id = {c.id: c for c in cases}
    got = [
        r
        for r in rows
        if not r["skipped"] and not r["must_refuse"] and not r["refused"]
    ]
    m["answer_contains_expected"] = (
        sum(by_id[r["id"]].expected in r["answer"] for r in got) / len(got)
        if got
        else None
    )
    spent = getattr(llm, "spent", Usage())
    m |= {
        "provider": provider,
        "model": llm.model,
        "threshold": thr,
        "seconds": round(time.perf_counter() - t0, 1),
        "input_tokens": spent.input_tokens,
        "output_tokens": spent.output_tokens,
        "cost_usd": round(spent.cost_usd, 5),
    }

    bar = args.bar
    gated = [f"hit@{TOP_K}", "refusal_precision", "refusal_recall", "citation_validity"]
    fails = [f"{g} {m[g]:.3f} < {bar}" for g in gated if m[g] < bar]
    if m["leaked"]:
        fails.append(f"LEAKED: {m['leaked']}")
    if m["skipped"]:
        fails.append(f"{m['skipped']} cases skipped (spend cap reached)")
    bad = [
        r
        for r in rows
        if not r["skipped"]
        and r["refused"] != r["must_refuse"]
        and (is_real or r["kind"] != "out_of_tier")
    ]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{'openai-' if provider == 'openai' else ''}{llm.model}-{time.strftime('%Y%m%d-%H%M%S')}"
    (out / f"{stem}.json").write_text(
        json.dumps(
            {
                "metrics": m,
                "sweep": {str(t): v for t, v in table.items()},
                "cases": [{k: v for k, v in r.items() if k != "texts"} for r in rows],
            },
            indent=1,
        )
    )
    md = [
        f"# Eval {stem}",
        "",
        "```json",
        json.dumps(m, indent=1),
        "```",
        "",
        "## Threshold sweep (fake LLM)",
        "",
        sweep(table, TOP_K),
        f"## Wrong refusal decisions ({len(bad)})",
        "",
    ]
    md += [
        f"- {r['id']} ({r['kind']}, best {r['best'] and round(r['best'], 3)}): {'refused' if r['refused'] else 'answered'}"
        for r in bad
    ]
    md += ["", "Result: " + ("FAIL: " + "; ".join(fails) if fails else "PASS")]
    (out / f"{stem}.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 1 if fails else 0


def main() -> None:
    p = argparse.ArgumentParser(prog="app.evals")
    p.add_argument(
        "--model",
        default="fake",
        help="fake | real (Anthropic) | openai:<model-id> (evals only)",
    )
    p.add_argument(
        "--max-spend",
        type=float,
        help="USD cap, required with --model real or openai:<id>",
    )
    p.add_argument("--threshold", type=float, help="override RETRIEVE_MIN_SCORE")
    p.add_argument(
        "--bar",
        type=float,
        default=0.9,
        help="minimum for each gated metric (leakage must be 0)",
    )
    p.add_argument("--evals-dir", default=str(EVALS_DIR))
    p.add_argument("--out", default=str(EVALS_DIR / "results"))
    sys.exit(asyncio.run(amain(p.parse_args())))


if __name__ == "__main__":
    main()
