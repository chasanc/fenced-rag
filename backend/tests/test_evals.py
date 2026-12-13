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


# ---- OpenAI backend (evals only; stubbed client, no network) ----


def _stub_client(
    content="a [1]", finish="stop", refusal=None, prompt=1000, cached=400, out=100
):
    from types import SimpleNamespace as NS

    resp = NS(
        usage=NS(
            prompt_tokens=prompt,
            completion_tokens=out,
            prompt_tokens_details=NS(cached_tokens=cached),
        ),
        choices=[
            NS(finish_reason=finish, message=NS(content=content, refusal=refusal))
        ],
    )

    async def create(**kw):
        return resp

    return NS(chat=NS(completions=NS(create=create)))


def test_openai_usage_to_cost():
    from app.generate import OpenAILLM

    chunk = Chunk("c1", "d1", "t", None, "x", 0.0, 0.9)
    # gpt-4o-mini: 0.15 in / 0.075 cached / 0.60 out per MTok
    llm = OpenAILLM("gpt-4o-mini", client=_stub_client())
    gen = asyncio.run(llm.answer("q", [chunk]))
    assert gen.text == "a [1]"
    assert (gen.usage.input_tokens, gen.usage.output_tokens) == (1000, 100)
    expected = (600 * 0.15 + 400 * 0.075 + 100 * 0.60) * 1e-6
    assert gen.usage.cost_usd == pytest.approx(expected)


def test_openai_refusal_carries_usage():
    from app.generate import ModelRefused, OpenAILLM

    chunk = Chunk("c1", "d1", "t", None, "x", 0.0, 0.9)
    for kw in ({"finish": "content_filter"}, {"refusal": "I can't help with that."}):
        llm = OpenAILLM("gpt-4o-mini", client=_stub_client(**kw))
        with pytest.raises(ModelRefused) as e:
            asyncio.run(llm.answer("q", [chunk]))
        assert e.value.usage.output_tokens == 100 and e.value.usage.cost_usd > 0


def test_openai_unknown_model_fails_closed():
    from app.generate import OpenAILLM

    with pytest.raises(ValueError, match="OPENAI_PRICES"):
        OpenAILLM("gpt-unknown", client=_stub_client())


def test_spend_cap_stops_openai_run():
    from app.generate import OpenAILLM

    chunk = Chunk("c1", "d1", "t", None, "x" * 300, 0.0, 0.9)
    llm = OpenAILLM("gpt-4o-mini", client=_stub_client())
    capped = CappedLLM(llm, max_spend=0.0009)
    asyncio.run(capped.answer("q", [chunk]))  # worst case ~0.00062 fits
    assert capped.spent.cost_usd > 0
    with pytest.raises(SpendCapExceeded):  # a second worst case no longer fits
        asyncio.run(capped.answer("q", [chunk]))


def test_app_never_builds_openai(monkeypatch):
    import app.generate as g

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert isinstance(g.make_llm(), g.FakeLLM)
    assert "OpenAILLM" not in g.make_llm.__code__.co_names


# ---- Anthropic prices per model (stubbed client, no network) ----


def _anthropic_stub(inp=1000, write=200, read=400, out=100):
    from types import SimpleNamespace as NS

    usage = NS(
        input_tokens=inp,
        cache_creation_input_tokens=write,
        cache_read_input_tokens=read,
        output_tokens=out,
    )
    msg = NS(
        usage=usage, stop_reason="end_turn", content=[NS(type="text", text="a [1]")]
    )

    async def create(**kw):
        return msg

    return NS(messages=NS(create=create))


def test_anthropic_default_is_haiku(monkeypatch):
    from app.generate import PRICE_IN, PRICE_OUT, AnthropicLLM

    monkeypatch.delenv("LLM_MODEL", raising=False)
    llm = AnthropicLLM(client=_anthropic_stub())
    assert llm.model == "claude-haiku-5-5"
    assert (llm.price_in, llm.price_out) == (PRICE_IN, PRICE_OUT) == (0.10e-6, 0.50e-6)
    gen = asyncio.run(llm.answer("q", []))
    assert gen.usage.cost_usd == pytest.approx(
        (1250 * 0.10 + 400 * 0.01 + 100 * 0.50) * 1e-6
    )


def test_anthropic_sonnet_cost(monkeypatch):
    from app.generate import AnthropicLLM

    monkeypatch.setenv("LLM_MODEL", "claude-sonnet-5-5")
    llm = AnthropicLLM(client=_anthropic_stub())
    gen = asyncio.run(llm.answer("q", []))
    # cache reads are 0.05x on Sonnet 5.5 ($0.10), writes 1.25x
    assert gen.usage.cost_usd == pytest.approx(
        (1250 * 2.0 + 400 * 0.10 + 100 * 10.0) * 1e-6
    )
    assert gen.usage.input_tokens == 1600


def test_anthropic_unknown_model_fails_closed(monkeypatch):
    from app.generate import AnthropicLLM

    monkeypatch.setenv("LLM_MODEL", "claude-opus-5-5")
    with pytest.raises(ValueError, match="ANTHROPIC_PRICES"):
        AnthropicLLM(client=_anthropic_stub())


def test_spend_cap_uses_sonnet_prices(monkeypatch):
    from app.generate import AnthropicLLM

    chunk = Chunk("c1", "d1", "t", None, "x" * 300, 0.0, 0.9)
    worst = (300 / 3 + 700) * 2.0e-6 + 1024 * 10.0e-6  # ~0.0118, 20x Haiku's ~0.00059
    monkeypatch.setenv("LLM_MODEL", "claude-sonnet-5-5")
    capped = CappedLLM(AnthropicLLM(client=_anthropic_stub()), max_spend=worst * 1.01)
    assert capped.model == "claude-sonnet-5-5"
    asyncio.run(capped.answer("q", [chunk]))
    with pytest.raises(
        SpendCapExceeded
    ):  # a Haiku-priced guard would still let this through
        asyncio.run(capped.answer("q", [chunk]))
