"""Experimental distance-aware ranking; no result inputs or I/O."""
import re
from fractions import Fraction
from jra_research_baseline import rank_card

def rank_distance(card, weight=Fraction(0)):
    if not 0 <= weight <= 1:
        raise ValueError("weight outside [0,1]")
    course_text = card.get("course_text", "")
    course = None if "障害" in course_text or ("芝" in course_text and "ダート" in course_text) else re.search(r"([\d,]+)メートル\((芝|ダート)", course_text)
    base = {r["horse_number"]: r for r in rank_card(card)}
    for horse in card["runners"]:
        row = base[int(horse["horse_number"])]
        ranks = []
        if course:
            distance = int(course[1].replace(",", ""))
            for raw in horse.get("past_runs_text", {}).values():
                rank = re.search(r"([1-9][0-9]*)着\s", str(raw))
                track = re.search(r"([0-9]{3,4})(芝|ダート|ダ)\s", str(raw))
                if rank and track and ("ダート" if track[2] == "ダ" else track[2]) == course[2] and abs(int(track[1])-distance) <= 200:
                    ranks.append(int(rank[1]))
        aptitude = sum((Fraction(1,r) for r in ranks), Fraction(0))/len(ranks) if ranks else None
        row["distance_score"] = aptitude
        row["distance_samples"] = len(ranks)
        row["combined_score"] = (1-weight)*row["ranking_score"]+weight*aptitude if aptitude is not None else row["ranking_score"]
    return sorted(base.values(), key=lambda r: (-r["combined_score"], r["horse_number"]))

def card_distance_candidates(card, *, target_day, strength):
    """Retrospective adapter: recent exact-distance starts, not lifetime record."""
    from datetime import date
    from research_metrics import career_distance_candidates
    target = date.fromisoformat(target_day)
    course = re.search(r"([\d,]+)メートル", card.get("course_text", ""))
    distance = int(course[1].replace(",", "")) if course else None
    rows = {}
    for h in card["runners"]:
        key = int(h["horse_number"])
        if key in rows or key <= 0:
            raise ValueError("invalid or duplicate runner number")
        m = re.search(r"\((\d+)\.(\d+)\.(\d+)\.(\d+)\)", h.get("horse_cell_text", ""))
        counts = list(map(int, m.groups())) if m else []
        career = Fraction(sum(counts[:3]), sum(counts)) if sum(counts) else None
        ranks = []
        for raw in h.get("past_runs_text", {}).values():
            m = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日.*?([1-9]\d*)着.*?(\d{3,4})(?:芝|ダ|障)", str(raw))
            if not m:
                continue
            try:
                day = date(*map(int, m.groups()[:3]))
            except ValueError:
                continue
            if day < target and int(m[5]) == distance:
                ranks.append(int(m[4]))
        rows[key] = {"career": career,
                     "distance": Fraction(sum(r <= 3 for r in ranks), len(ranks)) if ranks else None,
                     "distance_count": len(ranks)}
    return career_distance_candidates(rows, strength=strength)


def self_test():
    card = {"course_text":"コース:1,400メートル(芝・左)", "runners":[
        {"horse_number":1,"horse_id":"a","past_runs_text":{"1":"1着 12頭 1400芝 良","2":"4着 12頭 1400ダート 良"}},
        {"horse_number":2,"horse_id":"b","past_runs_text":{}}
    ]}
    rows = rank_distance(card, Fraction(1, 4))
    assert rows[0]["distance_samples"] == 1
    assert rows[0]["distance_score"] == 1
    assert rows[0]["combined_score"] == Fraction(23,32)
    assert rows[1]["distance_score"] is None and rows[1]["imputed"]
    assert rank_distance(card)[0]["combined_score"] == Fraction(5,8)
    dirt = dict(card, course_text="コース:1,400メートル(ダート・左)", runners=[
        {"horse_number":1,"horse_id":"a","past_runs_text":{"1":"2着 12頭 1400ダ 良","2":"1着 12頭 1400芝 良","3":"4着 12頭 1600ダート 良"}}])
    assert rank_distance(dirt, Fraction(1,4))[0]["distance_score"] == Fraction(3,8)
    assert rank_distance(dirt, Fraction(1,4))[0]["distance_samples"] == 2
    obstacle = dict(card, course_text="障害 コース:2,970メートル(芝・ダート)")
    assert all(r["distance_score"] is None for r in rank_distance(obstacle, Fraction(1,4)))

    sample = {"course_text": "コース:1,400メートル(芝・左)", "runners": [
        {"horse_number": 1, "horse_cell_text": "A (1.0.0.3)", "past_runs_text": {
            "1": "2026年12月19日 1着 12頭 1400芝 良",
            "2": "2026年12月26日 9着 12頭 1400芝 良"}},
        {"horse_number": 2, "horse_cell_text": "B (0.0.0.0)"}]}
    candidates = card_distance_candidates(sample, target_day="2026-12-26", strength=1)
    assert candidates["equal"] == {1: Fraction(5,8), 2: None}
    assert candidates["adjusted_equal"] == {1: Fraction(7,16), 2: None}

if __name__ == "__main__":
    self_test()
    print("RI3_JRA_DISTANCE_SELF_TEST_OK")
