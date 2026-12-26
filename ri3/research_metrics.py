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
    print("RI3 shared comparison tests passed")


if __name__ == "__main__":
    self_test()
