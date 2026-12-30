"""Outcome research from previously independently reread candidate evidence.
Never rerank, infer a missing score or authorize an official forecast.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import date
from unicodedata import normalize
from full_history_model import canonical, joint_podium, stamp
from jra_research_prospective import checked_payload
from research_metrics import evaluate_observed_top_k

HEADER=["実行ID","記録日時","工程","区分","詳細JSON"]

def confirmed_candidates(rows, snapshot_at):
    """Accept a journal event only with its adjacent successful reread marker."""
    if not rows or rows[0]!=HEADER:
        raise ValueError("journal header")
    events=[]
    i=1
    while i<len(rows):
        first=rows[i]
        if len(first)!=5:
            raise ValueError("journal row width")
        m=re.fullmatch(r"1/([1-9][0-9]*)",first[3])
        if not m:
            raise ValueError("journal start")
        n=int(m[1]); parts=rows[i:i+n]
        if len(parts)!=n or any(len(p)!=5 or p[:3]!=first[:3] or p[3]!=f"{j+1}/{n}" for j,p in enumerate(parts)):
            raise ValueError("incomplete journal event")
        if first[0].startswith("RI3-REBUILD-") and first[2] in (
                "rebuild_retrospective_model_v1","rebuild_card_model_v1","rebuild_replay_v1"):
            # Preserve adjacency without interpreting private rebuild envelopes.
            events.append((first[:3],{}))
        else:
            events.append((first[:3],json.loads("".join(p[4] for p in parts))))
        i+=n
    out={}
    for (a,body),(b,confirmation) in zip(events,events[1:]):
        if (a[2]!="model_evidence_journal" or a[0]!=b[0]
                or not b[2].startswith("research_saved_and_reread")
                or confirmation.get("model_evidence_independent_reread") is not True):
            continue
        evidence=body.get("model_evidence")
        if not isinstance(evidence,dict) or confirmation.get("model_evidence_journal_count")!=len(evidence):
            continue
        for key,v in evidence.items():
            try:
                src=v["source"]; score=v["evidence"]
                day=date.fromisoformat(src["target_day"])
                at=stamp(src["score_observed_at"]); observed=stamp(src["source_observed_at"])
                saved=stamp(a[1]); verified=stamp(b[1])
                if not (observed<=at<=saved<=verified<=stamp(snapshot_at) and verified.date()<day):
                    continue
                if v["prediction_authorized"] is not False or score.get("prediction_authorized") is not False:
                    continue
                if score["state"]!="MODEL_EVIDENCE_READY" or not score["research_ids"]:
                    continue
                # First confirmed candidate per race, never select on outcomes.
                item={"run_id":a[0],"journal_at":a[1],"verified_at":b[1],**v}
                if key not in out or verified<stamp(out[key]["verified_at"]):
                    out[key]=item
            except (ValueError,KeyError,TypeError):
                continue
    return out

def roster(items, number, name):
    out={}
    for item in items:
        n=int(item[number]); label=normalize("NFKC",item[name]).strip()
        if n<1 or n in out or not label:
            raise ValueError("runner identity")
        out[n]=label
    return out

def outcome_records(journal,data,*,observed_at,source_url):
    candidates=confirmed_candidates(journal,observed_at)
    states={}
    records=[]
    def index(name):
        out={}
        for row in data.get(name,[]):
            out.setdefault(row[0],[]).append(row)
        return out
    cards={d:index("RI3_"+d+"_PRERACE") for d in ("JRA","NAR")}
    results={d:index("RI3_"+d+"_RESULTS") for d in ("JRA","NAR")}
    for key,v in sorted(candidates.items()):
        src=v["source"]; evidence=v["evidence"]; domain=src["domain"]
        try:
            if domain not in cards:
                raise ValueError("domain")
            cr=cards[domain].get(key,[])
            rr=results[domain].get(key,[])
            if len(cr)!=1:
                states[key]="CARD_MISSING_OR_DUPLICATE";continue
            card=cr[0]
            if card[8]!=src["ledger_payload_sha256"] or stamp(card[6])!=stamp(src["source_observed_at"]):
                states[key]="CARD_CHANGED";continue
            original=checked_payload(card)
            if not rr:
                states[key]="WAITING_RESULT";continue
            if len(rr)!=1:
                states[key]="DUPLICATE_RESULT";continue
            row=rr[0]; final=checked_payload(row)
            day=date.fromisoformat(src["target_day"])
            if (card[1]!=day.isoformat() or row[1]!=day.isoformat()
                    or stamp(row[6]).date()<day or not stamp(v["verified_at"])<stamp(row[6])<=stamp(observed_at)):
                raise ValueError("result time")
            if domain=="JRA":
                c=original["card"]; r=final["race"]
                if c["race_id"]!=key or r["レースID"]!=key:
                    raise ValueError("race identity")
                before=roster(c["runners"],"horse_number","horse_name")
                after=roster(final["runners"],"馬番","馬名")
                raw={int(h["馬番"]):h.get("着順") for h in final["runners"]}
            else:
                c=original["capture"]["payload"]
                if original["race_id"]!=key or c["race_id"]!=key or final["race_id"]!=key:
                    raise ValueError("race identity")
                before=roster(c["runners"],"馬番","馬名")
                after=roster(final["runners"],"horse_number","horse_name")
                raw={int(h["horse_number"]):h["csv"].get("着順") for h in final["runners"]}
            if before!=after or len(before)!=int(card[4]) or len(after)!=int(row[4]):
                states[key]="ROSTER_MISMATCH";continue
            ranks={n:int(str(x)) if str(x).isascii() and str(x).isdigit() and int(x)>0 else None for n,x in raw.items()}
            scores=dict.fromkeys(before)
            for n,p in evidence["ranked"]:
                if type(n) is not int or n not in scores or scores[n] is not None or type(p) not in (int,float) or not 0<=p<=1:
                    raise ValueError("invalid frozen score")
                scores[n]=p
            if 1 not in ranks.values():
                states[key]="NO_CONFIRMED_WINNER";continue
            metrics={}
            for k in (1,3):
                m=evaluate_observed_top_k(scores,ranks,k=k)
                metrics[str(k)]={a:float(m[a]) if m[a] is not None else None for a in ("winner_probability","expected_podium_members")}
            joint=joint_podium(scores,ranks)
            known=[(p,ranks[n]) for n,p in scores.items() if p is not None and ranks[n] is not None]
            if not known:
                states[key]="NO_EVALUABLE_SCORES";continue
            detail={"schema":"ri3.saved-candidate-outcome.v1","kind":"candidate_outcome_research",
                "race_id":key,"domain":domain,"source_window":day.isoformat()+"/"+day.isoformat(),
                "journal_run_id":v["run_id"],"journal_verified_at":v["verified_at"],
                "source_sha256":card[8],"result_sha256":row[8],"research_ids":evidence["research_ids"],
                "declared":len(scores),"evaluated_runners":len(known),"top_k":metrics,
                "joint_top_two_podium":float(joint) if joint is not None else None,
                "brier":round(sum((p-int(rank<=3))**2 for p,rank in known)/len(known),6),
                "score_finish_pairs":[[n,scores[n],ranks[n]] for n in sorted(scores)],
                "prediction_authorized":False,"verification_authorized":False,"actual_prediction_reuse":False,
                "usage":"RETROSPECTIVE_CANDIDATE_OUTCOME_RESEARCH_NOT_OFFICIAL_PREDICTION"}
            body=canonical(detail); rid="RI3-RESEARCH-"+hashlib.sha256(("RI3-journal-outcome-v1|"+body).encode()).hexdigest()
            records.append([rid,observed_at,key,"保存済み評価モデル・結果照合研究",
                "事前に管理記録へ保存した候補評価値と後続確定結果を照合",body,
                "候補モデルの適合・不適合を保存。正式予想の検証ではない。",
                "条件別の反例と独立期間評価に利用。固定評価は未承認。",
                source_url,day.isoformat(),f"1R／{len(known)}頭","候補研究のみ・正式予想未承認",rid])
            states[key]="OUTCOME_RESEARCH_PREPARED"
        except (ValueError,KeyError,TypeError,IndexError,AttributeError):
            states[key]="INVALID_REFERENCE"
    return records,{"candidate_races":len(candidates),"states":dict(Counter(states.values())),
        "race_states":states,"formal_verification_authorized":False}

def self_test():
    independent=[["RI3-REBUILD-MODEL-synthetic","stamp","rebuild_retrospective_model_v1",f"{i}/2","{}"] for i in (1,2)]
    assert confirmed_candidates([HEADER]+independent,"2026-12-31T00:00:00+09:00")=={}
    day="2026-12-31"; key="NAR|"+day+"|01|01"
    at="2026-12-30T09:00:00+09:00"; saved="2026-12-30T09:01:00+09:00"; verified="2026-12-30T09:02:00+09:00"
    later=day+"T20:00:00+09:00"
    def ledger(payload,when):
        raw=canonical(payload)
        return [key,day,"01","01","3","https://example.invalid",when,raw,hashlib.sha256(raw.encode()).hexdigest()]
    c=ledger({"race_id":key,"capture":{"payload":{"race_id":key,"runners":[{"馬番":str(n),"馬名":str(n)} for n in (1,2,3)]}}},at)
    f=ledger({"race_id":key,"runners":[{"horse_number":n,"horse_name":str(n),"csv":{"着順":str(n)}} for n in (1,2,3)]},later)
    e={"source":{"domain":"NAR","target_day":day,"score_observed_at":at,"source_observed_at":at,"ledger_payload_sha256":c[8]},
       "prediction_authorized":False,"evidence":{"prediction_authorized":False,"state":"MODEL_EVIDENCE_READY","research_ids":["fixture"],"ranked":[[1,0.9],[2,0.5],[3,0.2]]}}
    journal=[HEADER,["id",saved,"model_evidence_journal","1/1",canonical({"model_evidence":{key:e}})],
       ["id",verified,"research_saved_and_reread","1/1",canonical({"model_evidence_independent_reread":True,"model_evidence_journal_count":1})]]
    data={"RI3_NAR_PRERACE":[c],"RI3_NAR_RESULTS":[f]}
    rows,status=outcome_records(journal,data,observed_at=later,source_url="fixture")
    assert len(rows)==1 and json.loads(rows[0][5])["top_k"]["1"]["winner_probability"]==1
    assert outcome_records(journal,{**data,"RI3_NAR_RESULTS":[]},observed_at=later,source_url="fixture")[1]["states"]=={"WAITING_RESULT":1}
    assert not outcome_records(journal[:-1],data,observed_at=later,source_url="fixture")[0]
    changed=f.copy();changed[8]="bad"
    assert not outcome_records(journal,{**data,"RI3_NAR_RESULTS":[changed]},observed_at=later,source_url="fixture")[0]
