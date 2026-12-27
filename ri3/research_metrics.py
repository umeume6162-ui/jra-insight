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


def inspect_factor_overlap(factors, required):
    """Read-only diagnostic of observed normalized factors on identical runners.

    Equality is a warning of potential duplicate evidence, not proof of causal
    redundancy. Do not change weights, scores or eligibility; missing is not zero.
    """
    from fractions import Fraction
    from itertools import combinations
    required = tuple(required)
    pool = complete_score_pool(factors, required)
    normalized = {}
    for key, row in factors.items():
        normalized[key] = {}
        for factor in required:
            value = row.get(factor)
            if value is not None:
                value = Fraction(value)
                if not 0 <= value <= 1:
                    raise ValueError("normalized factors must be within [0, 1]")
            normalized[key][factor] = value
    pairs = {}
    for a, b in combinations(required, 2):
        both = equal = 0
        for row in normalized.values():
            x, y = row[a], row[b]
            if x is not None and y is not None:
                both += 1
                equal += int(x == y)
        pairs[(a, b)] = {"observed": both, "equal": equal,
                         "different": both - equal,
                         "all_equal": both > 0 and both == equal}
    return {"declared": len(factors), "complete": len(pool), "pairs": pairs}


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


def evaluate_observed_top_k(scores, outcomes, *, k):
    """Exact top-k capture with fractional boundary ties; no arbitrary tie break.

    Only observed scores can be selected. Fewer than k scored runners means
    insufficient coverage, not a loss. Any potentially selected unknown finish
    makes outcome metrics unknown. The winner metric measures probability of
    capturing at least one winner under uniform selection at the boundary.
    No weights, source or deployment decisions are made here.
    """
    from fractions import Fraction
    from math import comb
    if type(k) is not int or k <= 0 or set(scores) != set(outcomes):
        raise ValueError("invalid k or field identity mismatch")
    if any(v is not None and (type(v) is not int or v <= 0) for v in outcomes.values()):
        raise ValueError("invalid finish")
    known = {key: Fraction(value) for key, value in scores.items() if value is not None}
    out = {"declared": len(scores), "scored": len(known), "k": k,
           "eligible": len(known) >= k, "boundary_tied": False,
           "winner_probability": None, "expected_podium_members": None}
    if not out["eligible"]:
        return out
    threshold = sorted(known.values(), reverse=True)[k - 1]
    above = {key for key, value in known.items() if value > threshold}
    boundary = {key for key, value in known.items() if value == threshold}
    slots = k - len(above)
    out["boundary_tied"] = slots < len(boundary)
    if any(outcomes[key] is None for key in above | boundary):
        return out
    winners = {key for key, rank in outcomes.items() if rank == 1}
    podium = {key for key, rank in outcomes.items() if rank is not None and rank <= 3}
    if winners:
        misses = len(boundary - winners)
        out["winner_probability"] = (Fraction(1) if above & winners else
            1 - Fraction(comb(misses, slots), comb(len(boundary), slots)))
    out["expected_podium_members"] = (len(above & podium)
        + Fraction(slots * len(boundary & podium), len(boundary)))
    return out


def compose_observed_scores(factors, weights):
    """Experimental weighted composition of normalized observed factors.
    Weights are explicit research inputs, never defaults or approved weights.
    All runners must have the same required factors to receive a score.
    """
    from fractions import Fraction
    if not weights:
        raise ValueError("explicit weights required")
    w = {k: Fraction(v) for k, v in weights.items()}
    if any(v <= 0 for v in w.values()):
        raise ValueError("weights must be positive")
    pool = complete_score_pool(factors, w)
    result = dict.fromkeys(factors)
    for key, row in pool.items():
        values = {k: Fraction(row[k]) for k in w}
        if any(not 0 <= v <= 1 for v in values.values()):
            raise ValueError("normalized factors must be within [0, 1]")
        result[key] = sum(values[k] * w[k] for k in w) / sum(w.values())
    return result


def shrink_observed_rate(career, distance, count, *, strength):
    """Experimental reliability adjustment; no missing-value imputation."""
    from fractions import Fraction
    k = Fraction(strength)
    if k < 0:
        raise ValueError("strength must be nonnegative")
    if count is not None and (type(count) is not int or count < 0):
        raise ValueError("count must be a nonnegative integer")
    if career is None or distance is None or not count:
        return None
    c, d = Fraction(career), Fraction(distance)
    if not (0 <= c <= 1 and 0 <= d <= 1):
        raise ValueError("rates must be within [0, 1]")
    return (count * d + k * c) / (count + k)


def career_distance_candidates(rows, *, strength):
    """Common experimental comparison on identical observed runner pools.

    Inputs are normalized career/distance rates and distance_count.
    Source adapters must enforce identity, observation windows and timing.
    No outcome data is accepted or used to compute scores.
    """
    from fractions import Fraction
    if Fraction(strength) < 0:
        raise ValueError("strength must be nonnegative")
    factors = {}
    for key, row in rows.items():
        c, d = row.get("career"), row.get("distance")
        adjusted = shrink_observed_rate(c, d, row.get("distance_count"),
                                        strength=strength)
        factors[key] = {"career": c, "distance": d, "adjusted": adjusted}
    pool = complete_score_pool(factors, ("career", "distance", "adjusted"))
    methods = {m: dict.fromkeys(rows) for m in
               ("career", "distance", "equal", "adjusted_equal")}
    for key, row in pool.items():
        c, d, a = (Fraction(row[k]) for k in ("career", "distance", "adjusted"))
        methods["career"][key] = c
        methods["distance"][key] = d
        methods["equal"][key] = (c + d) / 2
        methods["adjusted_equal"][key] = (c + a) / 2
    return methods


def pedigree_expected_delta(observations, *, strength):
    """Research-only expected podium residual; no default strength.

    Observations are (actual podium flag, race baseline) pairs.
    Caller must enforce historical identity and observation cutoffs.
    """
    from fractions import Fraction
    k = Fraction(strength)
    if k < 0:
        raise ValueError("strength must be nonnegative")
    rows = tuple(observations)
    if not rows:
        return None
    residual = Fraction(0)
    for actual, expected in rows:
        expected = Fraction(expected)
        if actual not in (0, 1) or not 0 <= expected <= 1:
            raise ValueError("invalid podium observation")
        residual += actual - expected
    return residual / (len(rows) + k)


def career_pedigree_candidates(rows, *, weights):
    """Compare observed career, pedigree and explicit composite on one pool.

    Pedigree residuals must be built from eligible historical observations.
    No missing factors are imputed; no production weights are approved.
    """
    from fractions import Fraction
    if set(weights) != {"career", "pedigree"}:
        raise ValueError("explicit career and pedigree weights required")
    factors = {}
    for key, row in rows.items():
        c, a, b = (row.get(k) for k in ("career", "sire_delta", "damsire_delta"))
        if any(v is not None and not -1 <= Fraction(v) <= 1 for v in (a, b)):
            raise ValueError("invalid pedigree residual")
        if c is not None and not 0 <= Fraction(c) <= 1:
            raise ValueError("invalid career rate")
        d = None if a is None or b is None else (Fraction(a) + Fraction(b)) / 2
        factors[key] = {"career": c, "pedigree": None if d is None else (d + 1) / 2}
    composite = compose_observed_scores(factors, weights)
    pool = complete_score_pool(factors, ("career", "pedigree"))
    return {"career": {k: pool[k]["career"] if k in pool else None for k in rows},
            "pedigree": {k: pool[k]["pedigree"] if k in pool else None for k in rows},
            "composite": composite}


def career_distance_pedigree_candidates(rows, *, strength, weights):
    """Experimental three-factor comparison on one complete observed pool."""
    from fractions import Fraction
    if set(weights) != {"career", "distance", "pedigree"}:
        raise ValueError("explicit three-factor weights required")
    if Fraction(strength) < 0:
        raise ValueError("strength must be nonnegative")
    factors = {}
    for key, row in rows.items():
        c = row.get("career")
        d = shrink_observed_rate(c, row.get("distance"),
                                 row.get("distance_count"), strength=strength)
        a, b = row.get("sire_delta"), row.get("damsire_delta")
        if any(v is not None and not -1 <= Fraction(v) <= 1 for v in (a, b)):
            raise ValueError("invalid pedigree residual")
        if c is not None and not 0 <= Fraction(c) <= 1:
            raise ValueError("invalid career rate")
        p = None if a is None or b is None else (Fraction(a) + Fraction(b) + 2) / 4
        factors[key] = {"career": c, "distance": d, "pedigree": p}
    composite = compose_observed_scores(factors, weights)
    pool = complete_score_pool(factors, weights)
    methods = {factor: {key: pool[key][factor] if key in pool else None
                        for key in rows} for factor in weights}
    methods["composite"] = composite
    return methods


def evaluate_factor_batch(races, *, weights):
    """Research batch: explicit common factors, identical comparison pools.

    Each race supplies normalized observed factors and separate outcomes.
    The caller must verify source identity and temporal eligibility.
    Returns exact aggregate credits, coverage and paired counterexamples.
    """
    from fractions import Fraction
    if not weights or any(Fraction(v) <= 0 for v in weights.values()):
        raise ValueError("positive explicit weights required")
    if "composite" in weights:
        raise ValueError("reserved factor name")
    methods = tuple(weights) + ("composite",)
    totals = {m: {"winner": Fraction(0), "podium": Fraction(0),
                  "winner_races": 0, "podium_races": 0} for m in methods}
    report = {"races": 0, "compared": 0, "declared": 0, "scored": 0,
              "methods": totals, "counterexamples": []}
    seen = set()
    for race in races:
        key = race["race_id"]
        if not key or key in seen:
            raise ValueError("duplicate or empty race identity")
        seen.add(key)
        factors, outcomes = race["factors"], race["outcomes"]
        if set(factors) != set(outcomes):
            raise ValueError("field identity mismatch")
        composite = compose_observed_scores(factors, weights)
        pool = complete_score_pool(factors, weights)
        report["races"] += 1
        report["declared"] += len(factors)
        report["scored"] += len(pool)
        if len(pool) < 2:
            continue
        report["compared"] += 1
        scores = {m: {k: Fraction(pool[k][m]) if k in pool else None
                      for k in factors} for m in weights}
        scores["composite"] = composite
        evaluated = {m: evaluate_observed_scores(v, outcomes) for m, v in scores.items()}
        for metric in ("winner", "podium"):
            field = metric + "_credit"
            # Paired denominator: all methods must have known credit.
            if any(v[field] is None for v in evaluated.values()):
                continue
            for m, v in evaluated.items():
                totals[m][metric] += v[field]
                totals[m][metric + "_races"] += 1
            for m in weights:
                if evaluated["composite"][field] < evaluated[m][field]:
                    report["counterexamples"].append({"race_id": key, "metric": metric,
                        "baseline": m, "baseline_leaders": evaluated[m]["leaders"],
                        "composite_leaders": evaluated["composite"]["leaders"]})
    return report


def evaluate_top_k_model_comparison(races, *, required, models, baseline, k):
    """Compare explicit candidate models on one identical complete runner pool.

    Every race supplies independently verified normalized factors and results.
    All required factors must be observed even for models using a subset.
    An explicitly empty weight mapping represents a uniform comparison only.
    Missing ranks anywhere in the field or no numeric winner exclude the entire
    race; all methods have the same denominator. No model is approved here.
    """
    from fractions import Fraction
    required = tuple(required)
    if (not required or len(set(required)) != len(required)
            or any(not isinstance(f, str) or not f for f in required)):
        raise ValueError("required factors must be nonempty and unique")
    if (type(k) is not int or k <= 0 or not isinstance(models, dict)
            or not models or not isinstance(baseline, str) or baseline not in models):
        raise ValueError("positive k and explicit baseline required")
    weights = {}
    for name, weight in models.items():
        if not isinstance(name, str) or not name or not isinstance(weight, dict):
            raise ValueError("invalid model definition")
        if not set(weight).issubset(required):
            raise ValueError("model uses factor outside common pool")
        weights[name] = {f: Fraction(w) for f, w in weight.items()}
        if any(w <= 0 for w in weights[name].values()):
            raise ValueError("positive model weights required")
    totals = {m: {"winner_probability": Fraction(0),
                  "expected_podium_members": Fraction(0), "boundary_tied": 0,
                  "winner_vs_baseline": dict(higher=0, lower=0, equal=0),
                  "podium_vs_baseline": dict(higher=0, lower=0, equal=0)}
              for m in weights}
    report = {"races": 0, "declared": 0, "scored": 0, "compared": 0,
              "unknown_outcome": 0, "insufficient_pool": 0,
              "k": k, "baseline": baseline, "models": totals,
              "counterexamples": [], "fixed_weight_authorized": False}
    seen = set()
    directions = {-1: "lower", 0: "equal", 1: "higher"}
    fields = (("winner_probability", "winner_vs_baseline"),
              ("expected_podium_members", "podium_vs_baseline"))
    for race in races:
        key = race["race_id"]
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("duplicate or empty race identity")
        seen.add(key)
        factors, outcomes = race["factors"], race["outcomes"]
        if not factors or set(factors) != set(outcomes):
            raise ValueError("field identity mismatch")
        if any(v is not None and (type(v) is not int or v <= 0)
               for v in outcomes.values()):
            raise ValueError("invalid finish")
        # Validate observed values, including incomplete rows, before exclusions.
        for row in factors.values():
            for f in required:
                v = row.get(f)
                if v is not None and not 0 <= Fraction(v) <= 1:
                    raise ValueError("normalized factors must be within [0, 1]")
        pool = complete_score_pool(factors, required)
        report["races"] += 1
        report["declared"] += len(factors)
        report["scored"] += len(pool)
        if any(v is None for v in outcomes.values()) or 1 not in outcomes.values():
            report["unknown_outcome"] += 1
            continue
        if len(pool) < k:
            report["insufficient_pool"] += 1
            continue
        evaluated = {}
        for name, w in weights.items():
            if w:
                observed = compose_observed_scores(pool, w)
            else:
                observed = dict.fromkeys(pool, Fraction(1))
            scores = {n: observed.get(n) for n in factors}
            evaluated[name] = evaluate_observed_top_k(scores, outcomes, k=k)
        report["compared"] += 1
        reference = evaluated[baseline]
        for name, values in evaluated.items():
            target = totals[name]
            target["boundary_tied"] += int(values["boundary_tied"])
            for metric, paired in fields:
                value = values[metric]
                target[metric] += value
                direction = compare_direction(value, reference[metric])
                target[paired][directions[direction]] += 1
                if direction < 0:
                    report["counterexamples"].append({"race_id": key,
                        "method": name, "metric": metric,
                        "baseline": baseline, "candidate": value,
                        "reference": reference[metric]})
    return report


def _accept_timed_records(records, *, retrospective):
    """Gate normalized research inputs before invoking the shared evaluator.

    Each record contains separate feature and result observations.
    Limited receipts are allowed only in explicitly retrospective runs.
    Upstream source hashes and identities must already be verified.
    """
    from datetime import datetime
    def stamp(value):
        t = datetime.fromisoformat(value)
        if t.utcoffset() is None:
            raise ValueError("timezone required")
        return t
    accepted, rejected, seen = [], [], set()
    for record in records:
        key = record["race_id"]
        if not key or key in seen:
            raise ValueError("duplicate or empty race identity")
        seen.add(key)
        try:
            post = stamp(record["scheduled_post_at"])
            result = stamp(record["result_observed_at"])
            if result <= post:
                raise ValueError("result not observed after post")
            if record["usage"] == "LIMITED_RECEIPT":
                if not retrospective:
                    raise ValueError("limited receipt is retrospective only")
            elif record["usage"] == "PRERACE":
                observed = stamp(record["feature_observed_at"])
                cutoff = stamp(record["prediction_cutoff"])
                if not observed <= cutoff < post:
                    raise ValueError("feature timing outside cutoff")
            else:
                raise ValueError("unknown usage")
            if record.get("identity_verified") is not True:
                raise ValueError("unverified identity")
        except (KeyError, TypeError, ValueError) as exc:
            rejected.append({"race_id": key, "reason": str(exc)})
            continue
        accepted.append(record)
    return accepted, rejected


def evaluate_timed_batch(records, *, weights, retrospective=False):
    accepted, rejected = _accept_timed_records(records, retrospective=retrospective)
    return {"usage": "RETROSPECTIVE" if retrospective else "TIMED_REPLAY",
            "rejected": rejected,
            "evaluation": evaluate_factor_batch(accepted, weights=weights)}


def evaluate_timed_top_k_comparison(records, *, required, models, baseline, k,
                                   retrospective=False):
    """Use the existing timing and identity gate before the common comparison."""
    accepted, rejected = _accept_timed_records(records, retrospective=retrospective)
    return {"usage": "RETROSPECTIVE" if retrospective else "TIMED_REPLAY",
            "rejected": rejected, "evaluation": evaluate_top_k_model_comparison(
                accepted, required=required, models=models, baseline=baseline, k=k)}


def join_observed_field(features, results):
    """Join normalized source rows by number and name, preserving missing scores.

    This checks race-local identity only; upstream provenance remains required.
    """
    import unicodedata
    def index(rows):
        out = {}
        for row in rows:
            number = int(row["number"])
            name = "".join(unicodedata.normalize("NFKC", row["name"]).split())
            if number <= 0 or not name or number in out:
                raise ValueError("invalid or duplicate runner identity")
            out[number] = (name, row)
        return out
    a, b = index(features), index(results)
    if not a or set(a) != set(b):
        raise ValueError("field number mismatch")
    if any(a[k][0] != b[k][0] for k in a):
        raise ValueError("field name mismatch")
    for k in a:
        x, y = a[k][1].get("horse_id"), b[k][1].get("horse_id")
        if x and y and x != y:
            raise ValueError("horse ID mismatch")
    outcomes = {}
    for k, (_, row) in b.items():
        rank = row.get("finish")
        outcomes[k] = int(rank) if str(rank).isdigit() and int(rank) > 0 else None
    return {"factors": {k: a[k][1]["factors"] for k in a},
            "outcomes": outcomes, "identity_verified": True}


def evaluate_weight_change_groups(races, *, threshold=10):
    """Retrospective, race-paired bodyweight change diagnostic, not a causal model.

    Runners contain raw observed (finish, change_kg, bodyweight_kg) triples.
    Missing or nonnumeric observations are excluded, never scored as failures.
    Compare absolute changes and both directions separately against the same
    race's smaller-change group. No fixed model adjustment is authorized.
    """
    import re
    from fractions import Fraction
    if type(threshold) is not int or threshold <= 0:
        raise ValueError("positive integer threshold required")

    def integer(value, *, signed=False):
        if type(value) not in (str, int):
            return None
        raw = str(value).strip()
        if not re.fullmatch(r"[+-]?[0-9]+" if signed else r"[0-9]+", raw):
            return None
        return int(raw)

    labels = ("small", "gain", "loss", "large")
    def counts():
        return {k: {"runners": 0, "podium": 0} for k in labels}
    comparisons = {k: {"higher": 0, "lower": 0, "equal": 0,
                       "not_comparable": 0, "delta_sum": Fraction(0)}
                   for k in ("gain", "loss", "large")}
    total = counts()
    seen = set()
    declared = eligible = missing = 0
    for race in races:
        key = race["race_id"]
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("duplicate or missing race identity")
        seen.add(key)
        local = counts()
        for raw_rank, raw_change, raw_weight in race["runners"]:
            declared += 1
            rank = integer(raw_rank)
            change = integer(raw_change, signed=True)
            weight = integer(raw_weight)
            if rank is None or rank <= 0 or change is None or weight is None or weight <= 0:
                missing += 1
                continue
            eligible += 1
            category = "gain" if change >= threshold else "loss" if change <= -threshold else "small"
            for group in ((category, "large") if category != "small" else (category,)):
                for target in (local, total):
                    target[group]["runners"] += 1
                    target[group]["podium"] += int(rank <= 3)
        baseline = local["small"]
        for group, report in comparisons.items():
            other = local[group]
            if not baseline["runners"] or not other["runners"]:
                report["not_comparable"] += 1
                continue
            delta = Fraction(other["podium"], other["runners"]) - Fraction(baseline["podium"], baseline["runners"])
            report["higher" if delta > 0 else "lower" if delta < 0 else "equal"] += 1
            report["delta_sum"] += delta
    return {"usage": "RETROSPECTIVE_WEIGHT_CHANGE_ONLY", "threshold": threshold,
            "races": len(seen), "declared": declared, "eligible": eligible,
            "missing": missing, "groups": total, "paired": comparisons,
            "fixed_adjustment_authorized": False}


def observed_label_rates(records, *, scope, target_day, cutoff, strength=20, min_starts=5):
    """Scoped, time-bounded label history, not a verified person-ID join.

    Each row is (scope, race_date, observed_at, label, numeric_finish).
    Caller supplies source-scoped labels, never merges names across providers.
    A role with no eligible prior observations remains missing.
    """
    from collections import Counter
    from datetime import date, datetime
    from fractions import Fraction
    if type(strength) is not int or strength < 0 or type(min_starts) is not int or min_starts < 1:
        raise ValueError("invalid shrinkage settings")
    day = date.fromisoformat(target_day)
    until = datetime.fromisoformat(cutoff)
    if until.utcoffset() is None:
        raise ValueError("timezone required")
    starts, podium = Counter(), Counter()
    for domain, race_date, observed_at, label, finish in records:
        if domain != scope or not label or type(finish) is not int or finish <= 0:
            continue
        observed = datetime.fromisoformat(observed_at)
        if observed.utcoffset() is None:
            raise ValueError("timezone required")
        if date.fromisoformat(race_date) >= day or observed > until:
            continue
        starts[label] += 1
        podium[label] += finish <= 3
    total = sum(starts.values())
    baseline = Fraction(sum(podium.values()),total) if total else None
    rates = {key: (Fraction(podium[key]) + strength*baseline)/(n+strength)
             for key,n in starts.items() if n >= min_starts}
    return {"rates":rates,"starts":dict(starts),"prior_total":total,"baseline":baseline,
            "official_identity_join_authorized":False,"fixed_weight_authorized":False}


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
    factors = {1: {"form": 1, "course": 0}, 2: {"form": 0, "course": 1}, 3: {"form": None, "course": 1}}
    scores = compose_observed_scores(factors, {"form": 2, "course": 1})
    assert scores == {1: Fraction(2, 3), 2: Fraction(1, 3), 3: None}
    assert evaluate_observed_scores(scores, {1: 1, 2: 2, 3: 3})["winner_credit"] == 1
    for bad in ({}, {"form": 0}, {"form": -1}):
        try:
            compose_observed_scores(factors, bad)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid weights accepted")
    assert shrink_observed_rate(Fraction(1, 3), 1, 1, strength=1) == Fraction(2, 3)
    assert shrink_observed_rate(0, 1, 3, strength=0) == 1
    assert shrink_observed_rate(0, 1, 0, strength=1) is None
    assert shrink_observed_rate(0, None, 1, strength=1) is None
    for args in ((0, 1, -1, 1), (0, 1, 1, -1), (0, 2, 1, 1)):
        try:
            shrink_observed_rate(*args[:3], strength=args[3])
        except ValueError:
            pass
        else:
            raise AssertionError("invalid reliability input accepted")
    candidates = career_distance_candidates({
        1: {"career": Fraction(1, 3), "distance": 1, "distance_count": 1},
        2: {"career": 0, "distance": 0, "distance_count": 3},
        3: {"career": 1, "distance": None, "distance_count": 0},
    }, strength=1)
    assert candidates["equal"] == {1: Fraction(2, 3), 2: 0, 3: None}
    assert candidates["adjusted_equal"] == {1: Fraction(1, 2), 2: 0, 3: None}
    assert all(v[3] is None for v in candidates.values())
    assert evaluate_observed_scores(candidates["adjusted_equal"],
                                    {1: 1, 2: 2, 3: 3})["winner_credit"] == 1
    assert pedigree_expected_delta([(1, Fraction(1, 4)), (0, Fraction(1, 4))], strength=1) == Fraction(1, 6)
    assert pedigree_expected_delta([], strength=1) is None
    p = career_pedigree_candidates({
        1: {"career": Fraction(1, 2), "sire_delta": Fraction(1, 4), "damsire_delta": 0},
        2: {"career": 1, "sire_delta": None, "damsire_delta": 0},
    }, weights={"career": 1, "pedigree": 1})
    assert p["composite"] == {1: Fraction(17, 32), 2: None}
    assert p["career"][2] is None and p["pedigree"][2] is None
    triple = career_distance_pedigree_candidates({
        1: {"career": Fraction(1, 2), "distance": 1, "distance_count": 1,
            "sire_delta": 0, "damsire_delta": 0},
        2: {"career": 1, "distance": None, "distance_count": 0,
            "sire_delta": 0, "damsire_delta": 0},
    }, strength=1, weights={"career": 1, "distance": 1, "pedigree": 1})
    assert triple["composite"] == {1: Fraction(7, 12), 2: None}
    assert all(v[2] is None for v in triple.values())
    batch = evaluate_factor_batch([{"race_id": "r1",
        "factors": {1: {"a": 1, "b": 0}, 2: {"a": 0, "b": 1},
                    3: {"a": None, "b": 1}},
        "outcomes": {1: 1, 2: 4, 3: 2}}],
        weights={"a": 1, "b": 2})
    assert batch["scored"] == 2 and batch["declared"] == 3
    assert batch["methods"]["a"]["winner"] == 1
    assert batch["methods"]["composite"]["winner"] == 0
    assert len(batch["counterexamples"]) == 2
    timed = {"race_id": "t", "usage": "PRERACE", "identity_verified": True,
             "scheduled_post_at": "2026-12-26T12:00:00+09:00",
             "feature_observed_at": "2026-12-26T10:00:00+09:00",
             "prediction_cutoff": "2026-12-26T11:00:00+09:00",
             "result_observed_at": "2026-12-26T13:00:00+09:00",
             "factors": {1: {"a": 1}, 2: {"a": 0}}, "outcomes": {1: 1, 2: 2}}
    assert evaluate_timed_batch([timed], weights={"a": 1})["evaluation"]["compared"] == 1
    late = dict(timed, feature_observed_at=timed["result_observed_at"])
    assert len(evaluate_timed_batch([late], weights={"a": 1})["rejected"]) == 1
    limited = dict(timed, usage="LIMITED_RECEIPT")
    assert len(evaluate_timed_batch([limited], weights={"a": 1})["rejected"]) == 1
    assert evaluate_timed_batch([limited], weights={"a": 1}, retrospective=True)["evaluation"]["compared"] == 1
    joined = join_observed_field(
        [{"number": "1", "name": "Ａ 馬", "factors": {"career": 0}}],
        [{"number": 1, "name": "A馬", "finish": "取消"}])
    assert joined["factors"] == {1: {"career": 0}}
    assert joined["outcomes"] == {1: None}
    try:
        join_observed_field([{"number": 1, "name": "A", "factors": {}}],
                            [{"number": 1, "name": "B", "finish": 1}])
    except ValueError:
        pass
    else:
        raise AssertionError("mismatched names accepted")
    overlap = inspect_factor_overlap({1: {"a": Fraction(1, 2), "b": "0.5", "c": None},
                                      2: {"a": 0, "b": 0, "c": 1},
                                      3: {"a": None, "b": 1, "c": None}}, ("a", "b", "c"))
    assert overlap["declared"] == 3 and overlap["complete"] == 1
    assert overlap["pairs"][("a", "b")] == {"observed": 2, "equal": 2, "different": 0, "all_equal": True}
    assert overlap["pairs"][("b", "c")]["all_equal"] is False
    assert inspect_factor_overlap({1: {"a": None, "b": 0}}, ("a", "b"))["pairs"][("a", "b")]["all_equal"] is False
    try:
        inspect_factor_overlap({1: {"a": 2, "b": 0}}, ("a", "b"))
    except ValueError:
        pass
    else:
        raise AssertionError("invalid normalized factor accepted")
    top = evaluate_observed_top_k({1: 1, 2: 0, 3: 0, 4: 0}, {1: 4, 2: 1, 3: 2, 4: 3}, k=3)
    assert top["winner_probability"] == Fraction(2, 3)
    assert top["expected_podium_members"] == 2 and top["boundary_tied"]
    tied_winners = evaluate_observed_top_k({1: 1, 2: 1, 3: 1, 4: 1}, {1: 1, 2: 1, 3: 3, 4: 4}, k=2)
    assert tied_winners["winner_probability"] == Fraction(5,6)
    assert tied_winners["expected_podium_members"] == Fraction(3,2)
    assert not evaluate_observed_top_k({1: 1, 2: None}, {1: 1, 2: 2}, k=2)["eligible"]
    assert evaluate_observed_top_k({1: 1, 2: 0}, {1: None, 2: 1}, k=1)["winner_probability"] is None
    assert evaluate_observed_top_k({1: 1, 2: 0}, {1: 2, 2: 3}, k=1)["winner_probability"] is None
    assert evaluate_observed_top_k({1: 1, 2: 0}, {1: 1, 2: 2}, k=1)["winner_probability"] == 1
    weight = evaluate_weight_change_groups([
        {"race_id": "a", "runners": [("1", "+10", "480"), ("4", "-10", "460"),
                                    ("2", "0", "470"), ("取消", "+12", "480"),
                                    ("3", "", "470"), ("3", "8", "計不")]},
        {"race_id": "b", "runners": [("5", "0", "475"), ("1", "-12", "490")]},
    ])
    assert weight["declared"] == 8 and weight["eligible"] == 5 and weight["missing"] == 3
    assert weight["groups"]["large"] == {"runners": 3, "podium": 2}
    assert weight["paired"]["gain"]["equal"] == 1 and weight["paired"]["gain"]["not_comparable"] == 1
    assert weight["paired"]["loss"]["lower"] == 1 and weight["paired"]["loss"]["higher"] == 1
    assert weight["paired"]["large"]["delta_sum"] == Fraction(1, 2)
    assert not weight["fixed_adjustment_authorized"]
    try:
        evaluate_weight_change_groups([{"race_id": "r", "runners": []}] * 2)
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate weight study race accepted")
    label_data = [("A","2026-12-20","2026-12-20T18:00:00+09:00","x",1),
                  ("A","2026-12-20","2026-12-20T18:10:00+09:00","y",4),
                  ("A","2026-12-21","2026-12-23T18:00:00+09:00","x",4),
                  ("B","2026-12-20","2026-12-20T18:00:00+09:00","x",4)]
    l = observed_label_rates(label_data,scope="A",target_day="2026-12-22",
                             cutoff="2026-12-21T20:00:00+09:00",strength=2,min_starts=1)
    assert l["rates"] == {"x":Fraction(2,3),"y":Fraction(1,3)} and l["prior_total"] == 2
    assert not l["official_identity_join_authorized"]
    assert not observed_label_rates(label_data,scope="A",target_day="2026-12-22",
                                    cutoff="2026-12-21T20:00:00+09:00",min_starts=2)["rates"]
    # Explicit model subsets share the same observed pool, even when a
    # method would otherwise score a horse excluded by another factor.
    models = {"a": {"a": 1}, "b": {"b": 1}, "both": {"a": 1, "b": 1},
              "uniform": {}}
    comparison = {"race_id": "compare", "factors": {
        1: {"a": 1, "b": 0}, 2: {"a": 0, "b": 1},
        3: {"a": 1, "b": None}, 4: {"a": 0, "b": 0}},
        "outcomes": {1: 1, 2: 4, 3: 2, 4: 3}}
    extra = dict(comparison, race_id="unknown", outcomes={1: 1, 2: 4, 3: None, 4: 3})
    small = dict(comparison, race_id="small", factors={
        1: {"a": 1, "b": 0}, 2: {"a": None, "b": 1},
        3: {"a": 1, "b": None}, 4: {"a": None, "b": 0}})
    args = dict(required=("a", "b"), models=models, baseline="a", k=2)
    top_batch = evaluate_top_k_model_comparison([comparison, extra, small], **args)
    assert top_batch["races"] == 3 and top_batch["compared"] == 1
    assert top_batch["unknown_outcome"] == 1 and top_batch["insufficient_pool"] == 1
    assert top_batch["declared"] == 12 and top_batch["scored"] == 7
    assert top_batch["models"]["a"]["winner_probability"] == 1
    assert top_batch["models"]["a"]["expected_podium_members"] == Fraction(3, 2)
    assert top_batch["models"]["b"]["winner_probability"] == Fraction(1, 2)
    assert top_batch["models"]["b"]["winner_vs_baseline"]["lower"] == 1
    assert top_batch["models"]["uniform"]["winner_probability"] == Fraction(2, 3)
    assert top_batch["models"]["uniform"]["boundary_tied"] == 1
    assert any(r["method"] == "b" and r["metric"] == "winner_probability"
               for r in top_batch["counterexamples"])
    assert not top_batch["fixed_weight_authorized"]
    for invalid, config in [
        ([comparison, comparison], args),
        ([dict(comparison, outcomes={1: 1})], args),
        ([dict(comparison, outcomes={1: 1, 2: 0, 3: 2, 4: 3})], args),
        ([dict(comparison, factors={**comparison["factors"], 3: {"a": 2, "b": None}})], args),
        ([comparison], dict(args, models={"a": {"c": 1}})),
        ([comparison], dict(args, models={"a": {"a": 0}})),
        ([comparison], dict(args, required=("a", "a"))),
        ([comparison], dict(args, k=0))]:
        try:
            evaluate_top_k_model_comparison(invalid, **config)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid comparison accepted")
    timed_top = dict(timed, **comparison)
    assert evaluate_timed_top_k_comparison([timed_top], **args)["evaluation"]["compared"] == 1
    assert len(evaluate_timed_top_k_comparison(
        [dict(timed_top, usage="LIMITED_RECEIPT")], **args)["rejected"]) == 1
    assert evaluate_timed_top_k_comparison(
        [dict(timed_top, usage="LIMITED_RECEIPT")], retrospective=True,
        **args)["evaluation"]["compared"] == 1
    assert len(evaluate_timed_top_k_comparison(
        [dict(timed_top, feature_observed_at=timed_top["result_observed_at"])],
        **args)["rejected"]) == 1
    assert len(evaluate_timed_top_k_comparison(
        [dict(timed_top, identity_verified=False)], **args)["rejected"]) == 1
    print("RI3 shared comparison tests passed")


if __name__ == "__main__":
    self_test()

