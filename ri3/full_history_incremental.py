"""Retrospective date-disjoint replay using complete saved factor research.
No fixed score, forecast verification, or claim of pre-race feature availability.
"""
import hashlib
import json
import re
from collections import defaultdict
from datetime import date
from full_history_metrics import factor_profiles, FACTOR_DEFINITIONS

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def key(group):
    return tuple(group.get(k) for k in ("domain","track","surface","distance","going","factor","label"))

def period_bounds(value):
    m=re.fullmatch(r"(\d{4}-\d{2}-\d{2})/(\d{4}-\d{2}-\d{2}) \(source window\)",str(value))
    if not m: return None
    try:
        a,b=map(date.fromisoformat,m.groups())
        return (a,b) if a<=b else None
    except ValueError: return None

def baseline_for(context,factor,current_end):
    """Require complete, content-addressed and unheld baseline partitions."""
    cohorts=defaultdict(list)
    for ref in context.get("references",[]):
        evidence=ref.get("evidence")
        try: d=json.loads(evidence)
        except (ValueError,TypeError): continue
        if not isinstance(d,dict) or d.get("schema")!="ri3.private.factor-exploration.v1" or d.get("factor")!=factor:
            continue
        if d.get("factor_definition")!=FACTOR_DEFINITIONS.get(factor):
            continue
        if d.get("prediction_authorized") is not False or d.get("fixed_weight_authorized") is not False:
            continue
        bounds=period_bounds(d.get("source_window"))
        if not bounds or bounds[1]>=current_end: continue
        if ref.get("record_id")!="RI3-RESEARCH-"+hashlib.sha256(("RI3-factor-v1|"+canonical(d)).encode()).hexdigest():
            continue
        if not re.fullmatch(r"[0-9a-f]{64}",str(d.get("source_snapshot_sha256"))): continue
        cohorts[(bounds,d["source_snapshot_sha256"])].append((ref["record_id"],d,ref.get("recorded_at","")))
    valid=[]
    for (bounds,digest),parts in cohorts.items():
        try:
            first=parts[0][1]; number=first["partition_count"]
            if not isinstance(number,int) or number!=len(parts): continue
            ordered=sorted(parts,key=lambda pair:pair[1]["partition"])
            groups={}; cursor=0; total=0
            for i,(rid,d,recorded_at) in enumerate(ordered,1):
                if (d["partition"]!=i or d["partition_count"]!=number
                        or d["all_condition_groups"]!=first["all_condition_groups"]
                        or d["all_factor_observations"]!=first["all_factor_observations"]
                        or d["group_start"]!=cursor+1 or not d["conditions"]):
                    raise ValueError("incomplete prior cohort")
                for g in d["conditions"]:
                    k=key(g)
                    if k in groups or any(not isinstance(x,str) for x in k) or g.get("factor")!=factor:
                        raise ValueError("invalid prior group")
                    obs=g["observed"]
                    if not (0<=obs["wins"]<=obs["top2"]<=obs["top3"]<=obs["n"] and obs["n"]>0):
                        raise ValueError("invalid prior counts")
                    groups[k]=(rid,obs)
                    total+=obs["n"]
                cursor+=len(d["conditions"])
                if d["group_end"]!=cursor: raise ValueError("prior group range")
            if cursor!=first["all_condition_groups"] or total!=first["all_factor_observations"]: continue
            valid.append((bounds[1],digest,groups,number,first["source_window"],max(p[2] for p in ordered)))
        except (ValueError,KeyError,TypeError): continue
    if not valid: return None
    latest=max((x[0],x[5]) for x in valid)
    matches=[x for x in valid if (x[0],x[5])==latest]
    return matches[0][:5] if len(matches)==1 else None

def make_holdouts(context,records,factors,*,period,source_digest,observed_at,source_url):
    bounds=period_bounds(period)
    if bounds is None: raise ValueError("invalid current source window")
    output=[]; statuses={}
    for factor in factors:
        baseline=baseline_for(context,factor,bounds[1])
        if not baseline:
            statuses[factor]="NO_COMPLETE_EARLIER_BASELINE"
            continue
        cutoff,digest,prior,number,prior_period=baseline
        later={}
        for k,r in records.items():
            try: d=date.fromisoformat(r["date"])
            except (ValueError,TypeError,KeyError): continue
            if d>cutoff: later[k]=r
        if not later:
            statuses[factor]="NO_LATER_RESULT_RECORDS"
            continue
        # Only later outcomes are counted; earlier recorded races can provide
        # strictly earlier identity-linked history without losing boundary pairs.
        profile=factor_profiles(later,private_details=True,history_records=records)
        groups=[g for g in profile["private_condition_groups"] if g["factor"]==factor]
        if not groups:
            statuses[factor]="NO_LATER_ELIGIBLE_FACTOR"
            continue
        entries=[]
        matched_n=0
        for group in groups:
            k=key(group)
            comparable="unknown" not in k[:5] and k in prior
            rid,old=prior[k] if comparable else (None,None)
            new=group["observed"]
            if comparable: matched_n+=new["n"]
            entries.append({"current":group,"prior_record_id":rid,"prior_observed":old,
                "top3_rate_delta":round(new["top3"]/new["n"]-old["top3"]/old["n"],6) if comparable else None})
        n=profile["coverage"][factor]["observations"]
        if sum(e["current"]["observed"]["n"] for e in entries)!=n: raise ValueError("holdout coverage")
        parts=[]; part=[]; size=0
        for e in entries:
            units=len(canonical(e).encode("utf-16-le"))//2+1
            if units>25000: raise ValueError("holdout entry too large")
            if size+units>25000 and part: parts.append(part); part=[]; size=0
            part.append(e); size+=units
        if part: parts.append(part)
        for i,part in enumerate(parts,1):
            detail={"schema":"ri3.private.factor-later-period.v1","factor":factor,
                "baseline_source_sha256":digest,"baseline_source_window":prior_period,
                "baseline_partition_count":number,"current_source_sha256":source_digest,
                "current_source_window":period,"later_than":cutoff.isoformat(),
                "later_races":len({r["race_id"] for r in later.values()}),
                "later_runner_records":len(later),"eligible_observations":n,"matched_observations":matched_n,
                "unmatched_observations":n-matched_n,"missing_factor_or_outcome":profile["missing"].get(factor,0),
                "partition":i,"partition_count":len(parts),"groups":part,
                "prediction_authorized":False,"fixed_weight_authorized":False,
                "method":"Retrospective disjoint race dates; exact same explicit condition/label only. Source availability at prediction time not proven. Descriptive observed rates, not a causal or predictive validation."}
            evidence=canonical(detail)
            rid="RI3-RESEARCH-"+hashlib.sha256(("RI3-later-period-v1|"+evidence).encode()).hexdigest()
            count=sum(e["current"]["observed"]["n"] for e in part)
            row=[rid,observed_at,"",f"後続期間事後研究・{factor} ({i}/{len(parts)})",
                 "保存済み条件別研究を後続の非重複開催日で再検証",evidence,
                 "事後比較・固定評価未採用・事前時点証明なし",
                 "反例・欠損・少数標本を保留し追加の独立検証",
                 source_url,f"{cutoff.isoformat()}より後／{period}",f"{count}走（当区分）／{n}走（全対象）",
                 "参照研究IDと条件別母数を確認",rid]
            if any(len(str(v).encode("utf-16-le"))//2>45000 for v in row): raise ValueError("holdout cell too large")
            output.append(row)
        statuses[factor]={"state":"LATER_PERIOD_PREPARED","partitions":len(parts),"matched_n":matched_n,"eligible_n":n}
    return output,statuses

def self_test():
    from full_history_reader import factor_research_records
    base={"domain":"JRA","race_id":"r","date":"2026-01-01","raw":{"枠番":"1"},"finish":1,
          "race_metadata":{"競馬場":"東京","芝ダート障害":"芝","距離m":"1600","馬場状態":"良"}}
    p=factor_profiles({1:base},private_details=True)
    prev="2026-01-01/2026-01-01 (source window)"
    rows=factor_research_records({"research":{"factor_profiles":p},"source_rows":{},"result_races":1,"prediction_authorized":False},
        "frame",observed_at="2026-01-02T00:00:00+09:00",period=prev,source_digest="a"*64,source_url="https://example.invalid")
    refs={"references":[{"record_id":x[0],"evidence":x[5],"recorded_at":x[1]} for x in rows]}
    current={1:base,2:{**base,"race_id":"r2","date":"2026-01-02","finish":4},3:{**base,"race_id":"r2","date":"2026-01-02","raw":{"枠番":"2"},"finish":1}}
    kw=dict(period="2026-01-01/2026-01-02 (source window)",source_digest="b"*64,observed_at="2026-01-03T00:00:00+09:00",source_url="https://example.invalid")
    generated,states=make_holdouts(refs,current,["frame"],**kw)
    d=json.loads(generated[0][5])
    assert d["eligible_observations"]==2 and d["matched_observations"]==1 and d["later_races"]==1
    assert d["groups"][0]["prior_record_id"]==rows[0][0] and d["groups"][0]["top3_rate_delta"]==-1
    assert len(generated[0])==13 and generated[0][0]==generated[0][12]
    assert not d["prediction_authorized"]
    assert make_holdouts(refs,current,["frame"],**{**kw,"period":prev})[0]==[]
    assert make_holdouts({"references":[]},current,["frame"],**kw)[0]==[]
    # A later date must be able to refer to the earlier saved cohort as
    # historical context, but only the later race enters its denominator.
    identity={**base,"official_id":"123","name":"馬","number":1}
    hist={1:identity,2:{**identity,"date":"2026-01-02","race_id":"r2"}}
    past=factor_profiles(hist,private_details=True)
    baseline=factor_research_records({"research":{"factor_profiles":past},"source_rows":{},"result_races":2,"prediction_authorized":False},
        "prior_recorded_finish",observed_at="2026-01-03T00:00:00+09:00",period=kw["period"],source_digest="c"*64,source_url="https://example.invalid")
    prior_refs={"references":[{"record_id":x[0],"evidence":x[5],"recorded_at":x[1]} for x in baseline]}
    after={**hist,3:{**identity,"date":"2026-01-03","race_id":"r3","finish":4}}
    out,states=make_holdouts(prior_refs,after,["prior_recorded_finish"],**{**kw,"period":"2026-01-01/2026-01-03 (source window)","source_digest":"d"*64})
    assert states["prior_recorded_finish"]["eligible_n"]==states["prior_recorded_finish"]["matched_n"]==1
    assert json.loads(out[0][5])["groups"][0]["top3_rate_delta"]==-1
    print("later-period synthetic tests passed")

if __name__=="__main__": self_test()
