"""Read-only condition-specific historical frame study for RI3 official result rows.

All result rows remain research assets. Non-numeric finishes and missing fields
are counted separately rather than fabricated. Exact cohorts preserve unknown
conditions; banei is never pooled with ordinary racing. Expected podium counts
control for the number of eligible runners in each frame group within each race.
This exploratory association is NOT a validated forecast feature or fixed weight.
"""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from datetime import date, datetime
import json
from pathlib import Path
import re
import unicodedata


def number(value):
    s = unicodedata.normalize("NFKC", str(value or "")).strip()
    return int(s) if re.fullmatch(r"[1-9][0-9]*", s) else None


def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("timezone required")
    return t


def norm(value):
    return str(value).strip() if value is not None and str(value).strip() else "UNKNOWN"


def normalize(row, league):
    """Adapt existing JRA and NAR result payloads without changing saved values."""
    p = json.loads(row[7])
    race = p.get("race", {})
    is_jra = league == "JRA"
    runners = []
    for h in p["runners"]:
        f = h if is_jra else h.get("csv", h)
        runners.append([f.get("枠番", ""), f.get("着順", ""),
                        h.get("馬番", "") if is_jra else h.get("horse_number", f.get("馬番", ""))])
    return dict(id=row[0], league=league, date=row[1],
                track=race.get("競馬場") or row[2], declared=int(row[4]),
                surface=race.get("芝ダート障害" if is_jra else "芝ダート区分"),
                distance=race.get("距離m" if is_jra else "距離"),
                going=race.get("馬場状態" if is_jra else "馬場"),
                discipline="JRA" if is_jra else race.get("競走種類名称", ""),
                origin=(race.get("RI3_origin") or "original_schema" if is_jra
                        else p.get("provenance") or "official_or_unspecified"),
                observed=row[6], identityMatch=row[0] == (p.get("race_id") or race.get("レースID")),
                runners=runners)


def race_class(r):
    if r["league"] == "NAR" and ("帯広" in r["track"] or "ばんえい" in r["track"]):
        return "NAR_BANEI"
    if r["league"] == "NAR":
        return "NAR_ORDINARY"
    return {"障害":"JRA_OBSTACLE","芝":"JRA_FLAT","ダート":"JRA_FLAT"}.get(r.get("surface"),"JRA_UNKNOWN")


def blank():
    return {"races":0,"runner_rows":0,"numeric_finish":0,"nonnumeric_finish":0,
            "numeric_finish_unknown_frame":0,"paired_races":0,
            "inner_starts":0,"outer_starts":0,"inner_podium":0,"outer_podium":0,
            "inner_expected":Fraction(0),"outer_expected":Fraction(0),
            "inner_above_expected_races":0,"inner_below_expected_races":0,
            "inner_equal_expected_races":0}


def add(b, runners):
    b["races"] += 1
    b["runner_rows"] += len(runners)
    pairs = [(number(f),number(k)) for f,k,*_ in runners]
    valid = [(f,k) for f,k in pairs if k is not None]
    b["numeric_finish"] += len(valid)
    b["nonnumeric_finish"] += len(pairs)-len(valid)
    usable = [(f,k) for f,k in valid if f is not None and 1 <= f <= 8]
    b["numeric_finish_unknown_frame"] += len(valid)-len(usable)
    inner = [k for f,k in usable if f<=4]
    outer = [k for f,k in usable if f>=5]
    if not inner or not outer:
        return
    ni,no = len(inner),len(outer)
    pi,po = sum(k<=3 for k in inner),sum(k<=3 for k in outer)
    ei = Fraction((pi+po)*ni,ni+no)
    eo = Fraction((pi+po)*no,ni+no)
    b["paired_races"] += 1
    b["inner_starts"] += ni; b["outer_starts"] += no
    b["inner_podium"] += pi; b["outer_podium"] += po
    b["inner_expected"] += ei; b["outer_expected"] += eo
    direction = "above" if pi>ei else "below" if pi<ei else "equal"
    b["inner_"+direction+"_expected_races"] += 1


def finish(b):
    out=dict(b)
    for g in ("inner","outer"):
        n,p,e = b[g+"_starts"],b[g+"_podium"],b[g+"_expected"]
        out[g+"_expected"] = round(float(e),6)
        out[g+"_podium_rate"] = round(p/n,6) if n else None
        out[g+"_excess_podium"] = round(float(p-e),6) if n else None
    return out


def study(rows, *, target_day=None, as_of=None):
    if bool(target_day) != bool(as_of):
        raise ValueError("target_day and as_of must be supplied together")
    cutoff = stamp(as_of) if as_of else None
    target = date.fromisoformat(target_day) if target_day else None
    ids=Counter(r["id"] for r in rows)
    groups=defaultdict(blank); cohorts=defaultdict(blank)
    states=Counter(); origins=Counter()
    for r in rows:
        if ids[r["id"]]!=1:
            states["duplicate_rows"]+=1; continue
        if not r["identityMatch"] or len(r["runners"])!=r["declared"]:
            states["unclassified_rows"]+=1; continue
        if cutoff:
            try:
                if date.fromisoformat(r["date"])>=target or stamp(r["observed"])>cutoff:
                    states["outside_reference_cutoff"]+=1; continue
            except (ValueError,TypeError):
                states["reference_time_unknown"]+=1; continue
        group=race_class(r)
        # Track, surface, distance and going are preserved verbatim; unknown
        # conditions receive their own cohort and never get inferred.
        key="|".join([group,norm(r.get("track")),norm(r.get("surface")),
                      norm(r.get("distance")),norm(r.get("going"))])
        add(groups[group],r["runners"]); add(cohorts[key],r["runners"])
        origins[r["league"]+"|"+norm(r.get("origin"))]+=1
    return {"usage":"RETROSPECTIVE_FRAME_EXPLORATION_ONLY",
            "target_day":target_day,"as_of":as_of,
            "source_races":len(rows),"source_runner_rows":sum(len(r["runners"]) for r in rows),
            "states":dict(states),"origins":dict(origins),
            "groups":{k:finish(v) for k,v in sorted(groups.items())},
            "cohorts":{k:finish(v) for k,v in sorted(cohorts.items())},
            "fixed_weight_authorized":False,
            "note":"Only races with numeric finishers in both frame groups contribute to comparison. Tied numeric placings count as recorded; unknown and cancellation labels remain separate. Allocation-adjusted association, not causal or calibrated prediction."}


def self_test():
    def mock(key,league,track,runners,**kw):
        r=dict(id=key,league=league,track=track,declared=len(runners),
               date="2026-12-25",observed="2026-12-25T17:00:00+09:00",
               surface="ダート",distance="1400",going="良",origin="fixture",
               identityMatch=True,runners=runners)
        r.update(kw);return r
    j=mock("J","JRA","中山",[[1,1,1],[2,2,2],[5,3,3],[6,4,4],[8,"取消",5]])
    n=mock("N","NAR","名古屋",[[1,3,1],[2,4,2],[5,1,3],[6,2,4]])
    b=mock("B","NAR","帯広ば",[[1,1,1],[5,2,2]],going="2.3")
    out=study([j,n,b])
    a=out["groups"]["JRA_FLAT"]
    assert a["inner_podium"]==2 and a["inner_expected"]==1.5 and a["nonnumeric_finish"]==1
    assert out["groups"]["NAR_ORDINARY"]["inner_excess_podium"]==-0.5
    assert out["groups"]["NAR_BANEI"]["paired_races"]==1
    assert len(out["cohorts"])==3 and not out["fixed_weight_authorized"]
    assert study([j,j])["states"]=={"duplicate_rows":2}
    assert study([dict(j,identityMatch=False)])["states"]=={"unclassified_rows":1}
    assert study([j],target_day="2026-12-25",as_of="2026-12-26T18:00:00+09:00")["states"]=={"outside_reference_cutoff":1}
    missing=mock("M","NAR","水沢",[[1,1,1],[5,3,2]],surface=None,distance=None,going=None)
    assert "NAR_ORDINARY|水沢|UNKNOWN|UNKNOWN|UNKNOWN" in study([missing])["cohorts"]
    print("historical frame study: 8 checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--jra",type=Path);p.add_argument("--nar",type=Path)
    p.add_argument("--normalized",type=Path)
    p.add_argument("--target-day");p.add_argument("--as-of")
    a=p.parse_args()
    if not any((a.jra,a.nar,a.normalized)):
        self_test()
    else:
        if a.normalized and not (a.jra or a.nar):
            rows=json.loads(a.normalized.read_text())
        elif a.jra and a.nar and not a.normalized:
            rows=[normalize(r,l) for l,f in (("JRA",a.jra),("NAR",a.nar))
                  for r in json.loads(f.read_text()) if r and r[0]!="race_id"]
        else:
            p.error("use normalized rows OR both ledger files")
        print(json.dumps(study(rows,target_day=a.target_day,as_of=a.as_of),
                         ensure_ascii=False,sort_keys=True))
