"""NAR longitudinal identity-candidate research, never an official horse-ID join.

Exact normalized name, birth date, sire, dam and damsire are required together.
Candidates are transient, not new official IDs, not prospective inputs. Earlier
race date and recorded availability variants support retrospective research
using prior results; same-race outcome is used only for evaluation.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
from fractions import Fraction
import json
from pathlib import Path
import re
import unicodedata


def norm(v):
    return unicodedata.normalize("NFKC",str(v or "")).strip()


def birth(v):
    s=norm(v)
    if re.fullmatch(r"[0-9]{8}",s):
        try:
            return date.fromisoformat(s[:4]+"-"+s[4:6]+"-"+s[6:]).isoformat()
        except ValueError:
            pass
    return None


def number(v):
    s=norm(v)
    return int(s) if re.fullmatch(r"[1-9][0-9]*",s) else None


def stamp(v):
    t=datetime.fromisoformat(v)
    if t.utcoffset() is None:
        raise ValueError("timezone required")
    return t


def candidate(h):
    values=(norm(h.get("name")),birth(h.get("birth")),norm(h.get("sire")),
            norm(h.get("dam")),norm(h.get("damsire")))
    if any(v in (None,"","-","--","不明","未登録") for v in values):
        return None
    return values


def normalize(row, receipt=False):
    p=json.loads(row[7]); c=p["capture"]["payload"] if receipt else p
    race=c.get("race",{})
    runners=[]
    for x in c["runners"]:
        h=x if receipt else x.get("csv",x)
        runners.append({"number":str(x.get("horse_number",h.get("馬番",""))),
            "name":h.get("馬名") or x.get("horse_name",""),
            "birth":h.get("生年月日",""),"sire":h.get("父馬名",""),
            "dam":h.get("母馬名",""),"damsire":h.get("母父馬名",""),
            "finish":h.get("着順",""),"distanceRecord":h.get("うち当距離成績",""),
            "careerRecord":h.get("全成績","")})
    return {"id":row[0],"date":row[1],"track":race.get("競馬場") or row[2],
            "observed":row[6],"declared":int(row[4]),
            "identityMatch":row[0]==(p.get("race_id") or c.get("race_id")),
            "provenance":p.get("provenance") or "official_or_unspecified",
            "limited":receipt and p.get("research_eligible") is not True,
            "runners":runners}


def discipline(r):
    return "BANEI" if "帯広" in r.get("track","") or "ばんえい" in r.get("track","") else "ORDINARY"


def usable(rows, states, prefix):
    ids=Counter(r["id"] for r in rows)
    for r in rows:
        if ids[r["id"]]!=1:
            states[prefix+"_duplicate_rows"]+=1;continue
        if not r["identityMatch"] or len(r["runners"])!=r["declared"]:
            states[prefix+"_unclassified_rows"]+=1;continue
        yield r


def build_index(results, states):
    entries=defaultdict(list); conflicts=set(); complete=0;names=defaultdict(set)
    usable_results=list(usable(results,states,"result"))
    for r in usable_results:
        local=Counter()
        for h in r["runners"]:
            key=candidate(h)
            if key is None:
                states["result_runner_incomplete_candidate"]+=1;continue
            complete+=1
            names[key[0]].add(key)
            bucket=(discipline(r),key)
            local[bucket]+=1
            entries[bucket].append((r["id"],r["date"],r["observed"],number(h["finish"])))
        conflicts.update(k for k,n in local.items() if n>1)
    return usable_results,entries,conflicts,complete,sum(len(v)>1 for v in names.values())


def outcome_map(receipt, result):
    """Same-race comparison by horse number and normalized name; never cross-ID."""
    if result is None or receipt["id"]!=result["id"] or receipt["date"]!=result["date"]:
        return None
    a={norm(h["number"]):h for h in receipt["runners"]}
    b={norm(h["number"]):h for h in result["runners"]}
    if len(a)!=len(receipt["runners"]) or len(b)!=len(result["runners"]) or set(a)!=set(b):
        return None
    if any(norm(a[k]["name"])!=norm(b[k]["name"]) for k in a):
        return None
    if any(candidate(a[k]) and candidate(b[k]) and candidate(a[k])!=candidate(b[k]) for k in a):
        return None
    return {k:number(h["finish"]) for k,h in b.items()}


def blank():
    return {"receipt_races":0,"receipt_runner_rows":0,"complete_candidate_rows":0,
            "same_race_outcome_joined":0,"prior_candidate_rows":0,"prior_candidate_runs":0,
            "prior_numeric_candidate_rows":0,"compared_races":0,"winner_in_candidate_pool":0,
            "top_choice_winner_credit":Fraction(0),"random_candidate_pool_credit":Fraction(0),
            "races_with_no_unique_winner":0}


def study(results,receipts,recorded_before_receipt=False):
    states=Counter()
    official,index,conflicts,complete,multi_names=build_index(results,states)
    result_map={r["id"]:r for r in official}
    groups=defaultdict(blank)
    for r in usable(receipts,states,"receipt"):
        g=groups[discipline(r)]
        g["receipt_races"]+=1;g["receipt_runner_rows"]+=len(r["runners"])
        outcome=outcome_map(r,result_map.get(r["id"]))
        if outcome is not None:
            g["same_race_outcome_joined"]+=1
        scores={}
        for h in r["runners"]:
            key=candidate(h)
            if key is None:
                states["receipt_runner_incomplete_candidate"]+=1;continue
            g["complete_candidate_rows"]+=1
            bucket=(discipline(r),key)
            if bucket in conflicts:
                states["receipt_runner_candidate_conflict"]+=1;continue
            past=[]
            for old_id,day,observed,finish in index.get(bucket,[]):
                if day>=r["date"] or old_id==r["id"]:
                    continue
                if recorded_before_receipt:
                    try:
                        if stamp(observed)>stamp(r["observed"]):
                            continue
                    except (ValueError,TypeError):
                        continue
                past.append(finish)
            if not past:
                continue
            g["prior_candidate_rows"]+=1;g["prior_candidate_runs"]+=len(past)
            numeric=[n for n in past if n is not None]
            if not numeric:
                continue
            g["prior_numeric_candidate_rows"]+=1
            scores[norm(h["number"])]=Fraction(sum(n<=3 for n in numeric),len(numeric))
        if outcome is None or len(scores)<2:
            continue
        winners=[k for k,v in outcome.items() if v==1]
        if len(winners)!=1:
            g["races_with_no_unique_winner"]+=1;continue
        g["compared_races"]+=1
        winner=winners[0]
        if winner not in scores:
            continue
        g["winner_in_candidate_pool"]+=1
        top=[k for k,v in scores.items() if v==max(scores.values())]
        g["random_candidate_pool_credit"]+=Fraction(1,len(scores))
        if winner in top:
            g["top_choice_winner_credit"]+=Fraction(1,len(top))
    for g in groups.values():
        for k in ("top_choice_winner_credit","random_candidate_pool_credit"):
            g[k]=round(float(g[k]),6)
    return {"usage":"RETROSPECTIVE_IDENTITY_CANDIDATE_STUDY_ONLY",
            "recorded_before_receipt":recorded_before_receipt,
            "source_result_races":len(results),"source_result_runner_rows":sum(len(r["runners"]) for r in results),
            "source_receipt_races":len(receipts),"source_receipt_runner_rows":sum(len(r["runners"]) for r in receipts),
            "result_complete_candidate_rows":complete,
            "distinct_candidate_keys":len(index),"same_race_conflict_keys":len(conflicts),
            "names_with_multiple_distinct_keys":multi_names,"states":dict(states),"groups":dict(groups),
            "official_identity_join_authorized":False,"prospective_feature_authorized":False,
            "note":"Composite matches are research candidates, not official IDs. Limited receipts and retrospective outcomes never become actual pre-race forecasts. Winner credit is tie-adjusted over races with at least two candidates, not wagering return."}


def self_test():
    def horse(n,name,finish,born="20200101",sire="父",dam="母",damsire="母父"):
        return dict(number=str(n),name=name,finish=finish,birth=born,sire=sire,dam=dam,damsire=damsire)
    def race(key,day,at,runners,track="名古屋"):
        return dict(id=key,date=day,observed=at,track=track,declared=len(runners),identityMatch=True,runners=runners)
    old=race("old","2026-12-01","2026-12-01T18:00:00+09:00",[horse(1,"A","1"),horse(2,"B","4")])
    later=race("late","2026-12-02","2026-12-22T18:00:00+09:00",[horse(1,"A","4"),horse(2,"B","1")])
    final=race("target","2026-12-21","2026-12-22T18:00:00+09:00",[horse(1,"A","1"),horse(2,"B","2")])
    card=race("target","2026-12-21","2026-12-20T18:00:00+09:00",[horse(1,"A",""),horse(2,"B","")])
    x=study([old,later,final],[card],True)
    g=x["groups"]["ORDINARY"]
    assert g["prior_candidate_rows"]==2 and g["prior_candidate_runs"]==2
    assert g["top_choice_winner_credit"]==1 and g["random_candidate_pool_credit"]==.5
    assert study([old,later,final],[card],False)["groups"]["ORDINARY"]["top_choice_winner_credit"]==.5
    assert not x["official_identity_join_authorized"] and not x["prospective_feature_authorized"]
    assert candidate(horse(1,"A","1",sire="")) is None
    assert candidate(horse(1,"A","1",born="20200231")) is None
    assert candidate(horse(1,"A","1",born="20210101"))!=candidate(horse(1,"A","1"))
    bad=race("target","2026-12-21","2026-12-22T18:00:00+09:00",[horse(1,"A","1",dam="別"),horse(2,"B","2")])
    assert study([old,bad],[card])["groups"]["ORDINARY"]["same_race_outcome_joined"]==0
    print("NAR historical identity candidate: 8 checks passed")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",type=Path);p.add_argument("--receipts",type=Path)
    p.add_argument("--normalized",type=Path)
    a=p.parse_args()
    if not any((a.results,a.receipts,a.normalized)):
        self_test()
    else:
        if a.normalized and not (a.results or a.receipts):
            data=json.loads(a.normalized.read_text());results,receipts=data["results"],data["receipts"]
        elif a.results and a.receipts and not a.normalized:
            results=[normalize(r) for r in json.loads(a.results.read_text()) if r and r[0]!="race_id"]
            receipts=[normalize(r,True) for r in json.loads(a.receipts.read_text()) if r and r[0]!="race_id"]
        else:
            p.error("use normalized input OR both ledger files")
        print(json.dumps({"date_only":study(results,receipts),
                         "recorded_availability":study(results,receipts,True)},ensure_ascii=False,sort_keys=True))
