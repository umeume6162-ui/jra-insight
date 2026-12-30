"""Research-only evaluation of two-axis podium coverage.
Inputs are chronological out-of-sample scores and separate settled labels.
No probability independence assumption, fixed weights or production writes.
"""
from itertools import combinations
from math import isfinite, comb

def evaluate(races):
    """Each race: scores {runner: score}, podium iterable of runner keys.
    Scores must be frozen before outcomes are supplied by the caller.
    Compare top-two score selection with uniform pair baseline.
    """
    n = hits = 0
    baseline = 0.0
    seen = set()
    for race_id, scores, podium in races:
        if race_id in seen:
            raise ValueError("duplicate race")
        seen.add(race_id)
        podium = set(podium)
        if len(scores) < 3 or len(podium) != 3 or not podium <= scores.keys():
            continue
        if not all(isfinite(v) for v in scores.values()):
            continue
        ordered = sorted(scores, key=lambda k: (-scores[k], str(k)))
        pair = ordered[:2]
        n += 1
        hits += int(set(pair) <= podium)
        baseline += comb(3, 2) / comb(len(scores), 2)
    return {"races": n, "joint_hits": hits,
            "joint_rate": hits / n if n else None,
            "uniform_expected_hits": baseline,
            "uniform_rate": baseline / n if n else None}

def self_test():
    scores = {"a": 4, "b": 3, "c": 2, "d": 1}
    result = evaluate([("r1", scores, ["a", "b", "c"]),
                       ("r2", scores, ["a", "c", "d"])])
    assert result["races"] == 2
    assert result["joint_hits"] == 1
    assert result["uniform_expected_hits"] == 1.0
    assert evaluate([])["joint_rate"] is None
    try:
        evaluate([("r", scores, ["a", "b", "c"])] * 2)
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate race accepted")

if __name__ == "__main__":
    self_test()
