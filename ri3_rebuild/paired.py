"""Chronological card-only learning, with official results used solely as labels."""
from collections import Counter
import json
import re
import sqlite3
from .core import canonical, digest
from .research import DOMAINS, features, normalize, number, scalar, fit, metrics

def rows_for(db, run_id, tab):
    row=db.execute("SELECT status FROM snapshots WHERE run_id=? AND tab=?",(run_id,tab)).fetchone()
    if row!=("STAGED_VERIFIED",): raise ValueError("missing snapshot")
    return {key:json.loads(raw) for key,raw in db.execute(
        "SELECT s.race_id,v.row_json FROM snapshot_rows s JOIN versions v ON s.tab=v.tab AND s.race_id=v.race_id AND s.sha=v.sha WHERE s.run_id=? AND s.tab=? ORDER BY s.race_id",(run_id,tab))}

def card(domain,row):
    key,day,track,_,size,_,_,raw,_=row; size=int(size)
    data=json.loads(raw)
    if domain=="JRA":
        c=data["card"]
        if c["race_id"]!=key or not str(data.get("usage","")).startswith("PRERACE"): raise ValueError("card provenance")
        race={}
        course=c.get("course_text","")
        match=re.search(r"([0-9,]+)メートル",course)
        if match: race["距離m"]=match[1].replace(",","")
        for value in ("芝","ダート","障害"):
            if value in course: race["芝ダート障害"]=value; break
        runners=[{"馬番":h["horse_number"],"馬名":h["horse_name"],"枠番":h.get("frame")} for h in c["runners"]]
    else:
        capture=data["capture"]["payload"]
        if data.get("race_id")!=key or capture.get("race_id")!=key: raise ValueError("card identity")
        # Owner-approved cards are admitted even without independent time proof;
        # explicitly post-result records are never admitted.
        if not (data.get("acceptance_approval") or data.get("research_eligible") is True): raise ValueError("card approval")
        if capture.get("result_fields_present") is not False or capture.get("paybacks") or capture.get("roster_complete") is not True:
            raise ValueError("result or incomplete card")
        race=capture["race"]; runners=capture["runners"]
        if any(scalar(h.get(k)) for h in runners for k in ("着順","タイム","着差","上がり3F")):
            raise ValueError("result fields in card")
    if len(runners)!=size: raise ValueError("card roster")
    out={}
    for h in runners:
        n=number(h.get("馬番")); name=scalar(h.get("馬名"))
        if not n or not name or n in out: raise ValueError("card runner")
        out[n]=(name,features(domain,track,size,h,race))
    return out

def pair(domain,pre,res):
    if pre[:4]!=res[:4]: raise ValueError("race mismatch")
    c=card(domain,pre); p=json.loads(res[-2])
    raw=p["runners"]
    names={}
    for r in raw:
        h=r.get("csv",r); n=number(h.get("馬番")); name=scalar(h.get("馬名"))
        if not n or not name or n in names: raise ValueError("result runner")
        names[n]=name
    if {n:v[0] for n,v in c.items()}!=names: raise ValueError("roster mismatch")
    labels,excluded=normalize(domain,res)
    # Never copy features from result normalization; use its verified labels only.
    return [{"race_id":r["race_id"],"date":pre[1],"domain":domain,"number":r["number"],
             "label":r["label"],"field":len(c),"features":c[r["number"]][1]} for r in labels],excluded

def collect(path,run_id):
    records=[]; coverage={}
    with sqlite3.connect(path) as db:
        for domain in DOMAINS:
            pre=rows_for(db,run_id,f"RI3_{domain}_PRERACE")
            res=rows_for(db,run_id,f"RI3_{domain}_RESULTS")
            counts=Counter(cards=len(pre),results=len(res),matched_keys=len(pre.keys()&res.keys()),
                           unmatched_cards=len(pre.keys()-res.keys()))
            fields=Counter()
            for k in sorted(pre.keys()&res.keys()):
                try: items,excluded=pair(domain,pre[k],res[k])
                except (ValueError,KeyError,TypeError): counts["unusable_pairs"]+=1; continue
                counts["unlabeled_runners"]+=excluded
                if not items: counts["unusable_pairs"]+=1; continue
                counts["eligible_races"]+=1; counts["eligible_runners"]+=len(items)
                records.extend(items)
                for r in items: fields.update(r["features"].keys())
            coverage[domain]={"counts":dict(counts),"fields":dict(fields)}
    return records,coverage

def trial_card(path,run_id):
    records,coverage=collect(path,run_id)
    dates=sorted({r["date"] for r in records})
    doc={"schema":"ri3.rebuild.card.v1","usage":"CARD_ONLY_HISTORICAL_BACKTEST_NOT_LIVE_APPROVAL",
         "coverage":coverage,"data_sha":digest(canonical(records)),"status":"INSUFFICIENT_PAIRED_DATES"}
    if len(dates)<4: return doc
    cut=dates[max(1,int(len(dates)*.7))]
    train=[r for r in records if r["date"]<cut]; hold=[r for r in records if r["date"]>=cut]
    if not train or not hold: return doc
    weights=fit(train)
    if not weights: return doc
    validation={d:metrics(part,weights) for d in DOMAINS if (part:=[r for r in hold if r["domain"]==d])}
    doc.update(status="CARD_ONLY_HOLDOUT_FITTED",train_end=max(r["date"] for r in train),holdout_start=cut,
               training_races=len({(r["domain"],r["race_id"]) for r in train}),training_rows=len(train),
               train_domains=sorted({r["domain"] for r in train}),fits=weights,validation=validation)
    return doc

def verify_card(path,run_id,doc):
    if doc["status"]!="CARD_ONLY_HOLDOUT_FITTED": return
    records,_=collect(path,run_id)
    hold=[r for r in records if r["date"]>=doc["holdout_start"]]
    for d,m in doc["validation"].items():
        if metrics([r for r in hold if r["domain"]==d],doc["fits"])!=m: raise RuntimeError("card model readback scoring")
