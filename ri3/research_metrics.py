"""Shared exact paired comparison for RI3 research; no I/O or model weights."""
def compare_direction(candidate, baseline):
    return (candidate > baseline) - (candidate < baseline)


def selection_credit(selected, successful):
    """Exact fraction of selected runners in a known success set."""
    from fractions import Fraction
    selected = tuple(selected)
    if not selected or len(set(selected)) != len(selected):
        raise ValueError("selection must be nonempty and unique")
    return Fraction(sum(n in successful for n in selected), len(selected))


def complete_score_pool(scores, required):
    """Keep only observed scores for every required factor; never impute."""
    required = tuple(required)
    if not required or len(set(required)) != len(required):
        raise ValueError("required factors must be nonempty and unique")
    return {key: values for key, values in scores.items()
            if all(values.get(factor) is not None for factor in required)}


def evaluate_observed_scores(scores, outcomes):
    """Evaluate frozen scores, including tied leaders and explicit missingness.
    Outcomes must cover the same declared field; no score is inferred.
    Unknown finishes are excluded from podium credit, not treated as losses.
    """
    if set(scores) != set(outcomes):
        raise ValueError("field identity mismatch")
    known = {k: v for k, v in scores.items() if v is not None}
    leaders = [k for k, v in known.items() if v == max(known.values())] if known else []
    winners = {k for k, v in outcomes.items() if v == 1}
    podium = {k for k, v in outcomes.items() if v is not None and 1 <= v <= 3}
    return {
        "declared": len(scores), "scored": len(known),
        "unscored": len(scores) - len(known), "leaders": leaders,
        "winner_credit": selection_credit(leaders, winners) if leaders and winners else None,
        "podium_credit": selection_credit(leaders, podium)
            if leaders and all(outcomes[k] is not None for k in leaders) else None,
    }


def self_test():
    from fractions import Fraction
    assert compare_direction(1, 0) == 1
    assert compare_direction(0, 1) == -1
    assert compare_direction(Fraction(1, 3), Fraction(2, 6)) == 0
    assert compare_direction(Fraction(1, 3), Fraction(1, 2)) == -1
    assert selection_credit([1, 2], {1}) == Fraction(1, 2)
    assert selection_credit([1], {1, 2}) == 1
    assert selection_credit([3], {1, 2}) == 0
    assert complete_score_pool({1: {"a": 0}, 2: {"a": None}, 3: {}}, ["a"]) == {1: {"a": 0}}
    assert complete_score_pool({1: {"a": 1, "b": None}}, ["a", "b"]) == {}
    r = evaluate_observed_scores({1: 0, 2: 0, 3: None}, {1: 1, 2: 4, 3: 2})
    assert r["winner_credit"] == Fraction(1, 2) and r["podium_credit"] == Fraction(1, 2)
    assert r["unscored"] == 1 and r["leaders"] == [1, 2]
    assert evaluate_observed_scores({1: None}, {1: 1})["winner_credit"] is None
    assert evaluate_observed_scores({1: 1, 2: 0}, {1: None, 2: 1})["podium_credit"] is None
    print("RI3 shared comparison tests passed")


if __name__ == "__main__":
    self_test()
