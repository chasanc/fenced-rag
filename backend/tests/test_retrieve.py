from app.retrieve import refusal, rrf


def test_rrf_rewards_agreement_between_legs():
    fused = rrf(["a", "b", "c"], ["c", "a", "d"], k=60)
    assert [id_ for id_, _ in fused] == ["a", "c", "b", "d"]
    assert dict(fused)["a"] == 1 / 61 + 1 / 62


def test_rrf_single_ranking_keeps_order_and_empty_is_empty():
    assert [i for i, _ in rrf(["x", "y"], [])] == ["x", "y"]
    assert rrf([], []) == []


def test_refusal_threshold():
    assert refusal(None, 0.5) == "no_hits"
    assert refusal(0.49, 0.5) == "low_score"
    assert refusal(0.5, 0.5) is None  # at the floor is allowed
