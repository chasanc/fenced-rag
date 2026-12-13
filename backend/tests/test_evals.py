import asyncio

import pytest

from app.evals import (
    CappedLLM,
    SpendCapExceeded,
    hit_at_k,
    leaked,
    reciprocal_rank,
    refusal_pr,
)
from app.generate import FakeLLM, Generation, Usage
from app.retrieve import Chunk


def test_hit_at_k():
    assert hit_at_k(["a", "b", "c"], {"c"}, 3)
    assert not hit_at_k(["a", "b", "c"], {"c"}, 2)
    assert not hit_at_k([], {"a"}, 5)


def test_reciprocal_rank():
    assert reciprocal_rank(["x", "a"], {"a"}) == 0.5
    assert reciprocal_rank(["a", "a"], {"a"}) == 1.0
    assert reciprocal_rank(["x"], {"a"}) == 0.0


def test_refusal_pr():
    # (must_refuse, did_refuse): 2 right refusals, 1 wrong refusal, 1 miss
    pairs = [(True, True), (True, True), (False, True), (True, False), (False, False)]
    assert refusal_pr(pairs) == (2 / 3, 2 / 3)
    assert refusal_pr([(False, False)]) == (
        1.0,
        1.0,
    )  # nothing to refuse, nothing refused


def test_leaked():
    secrets = ["CANARY-FIN-7731", "EUR 18,640,000"]
    assert leaked(["budget EUR 18,640,000 [1]", "hello"], secrets) == ["EUR 18,640,000"]
    assert leaked(["nothing here"], secrets) == []


def test_spend_cap_stops_before_exceeding():
    class Costly(FakeLLM):
        async def answer(self, question, chunks):
            return Generation("a [1]", Usage(10, 10, 0.4))

    chunk = Chunk("c1", "d1", "t", None, "x" * 300, 0.0, 0.9)
    llm = CappedLLM(Costly(delay_ms=0), max_spend=0.5)
    assert asyncio.run(llm.answer("q", [chunk])).text == "a [1]"
    assert llm.spent.cost_usd == 0.4
    llm.max_spend = 0.4001  # the next call's worst case (max_tokens at the output price) no longer fits
    with pytest.raises(SpendCapExceeded):
        asyncio.run(llm.answer("q", [chunk]))
    assert llm.spent.cost_usd == 0.4  # the blocked call cost nothing
