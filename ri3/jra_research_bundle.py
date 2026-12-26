"""Read-only evaluation of saved RI3 research bundles, never reranking.

Registration timestamps are from existing research records, not independent
proof of when the sheet was written. This uses a strict ordinary-finish policy;
the separate prospective three-model protocol includes numeric tied places.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from jra_research_prospective import checked_payload, index_rows
from jra_research_replay import outcome, stamp

SCHEMA="RI3-FROZEN-RESEARCH-v1"
BASE_KEYS={"reciprocal_rank","distance_25pct","field_size_25pct"}
INTEGRATED_KEYS=BASE_KEYS|{"shrink2","pairwise6","personnel","last3f25","passage25","combined"}
BATCH_KEYS=BASE_KEYS|{"shrink_2"}


def evaluate_bundle(bundle, card_row, result_row, registered_at, expected_keys):
    if bundle["schema"]!=SCHEMA:
        raise ValueError("invalid bundle schema")
    key=bundle["raceId"]
    observed,post,registered=map(stamp,(bundle["observedAt"],bundle["postAt"],registered_at))
    if not observed<=registered<post:
        raise ValueError("invalid registration time")
    size=bundle["fieldSize"]
    if type(size) is not int or not 3<=size<=24:
        raise ValueError("invalid roster size")
    models=bundle["models"]
    if len(models)!=len(expected_keys) or {m["key"] for m in models}!=expected_keys:
        raise ValueError("missing or duplicate model")
    for model in models:
        fixed=stamp(model["frozenAt"])
        if not observed<=fixed<=registered<post or not model["studyId"]:
            raise ValueError("invalid frozen model time or source")
        order=model["order"]
        if len(order)!=size or any(type(n) is not int for n in order) or set(order)!=set(range(1,size+1)):
            raise ValueError("invalid frozen permutation")
    if card_row is None:
        return {"state":"MISSING_CARD"}
    p=checked_payload(card_row);c,t=p["card"],p["timing"]
    if (card_row[0]!=key or card_row[8]!=bundle["payloadSha256"] or
            stamp(card_row[6])!=observed or c["race_id"]!=key or t["race_id"]!=key or
            stamp(t["observed_completed_at"])!=observed or stamp(t["scheduled_post_at"])!=post or
            t["time_gate"]!="PASS_SCHEDULED_POST_ONLY" or not p["usage"].startswith("PRERACE_") or
            len(c["runners"])!=size or {int(h["horse_number"]) for h in c["runners"]}!=set(range(1,size+1))):
        raise ValueError("card mismatch")
    if result_row is None:
        return {"state":"MISSING_RESULT"}
    final=checked_payload(result_row)
    if (result_row[0]!=key or stamp(result_row[6])<=post or
            final["race"]["レースID"]!=key or final["race"]["開催日"]!=key[:10]):
        raise ValueError("result mismatch")
    ranks=outcome(c,final)
    if ranks is None:
        return {"state":"IDENTITY_MISMATCH"}
    if None in ranks.values() or sorted(ranks.values())!=list(range(1,size+1)):
        return {"state":"NONSTANDARD_FINISH"}
    metrics={}
    for m in models:
        top=m["order"][:3]
        metrics[m["key"]]={"top1_winner_hits":int(ranks[top[0]]==1),
                           "top3_winner_hits":int(any(ranks[n]==1 for n in top)),
                           "top3_podium_members":sum(ranks[n]<=3 for n in top)}
    return {"state":"EVALUATED","models":metrics}


def source_row(index, key):
    row=index[key]
    if len(row)<19 or row[12]!=key:
        raise ValueError("invalid research source identity")
    return row,json.loads(row[17])


def verify_integrated_sources(bundle,index):
    """Verify duplicate display orders against the original research records."""
    for m in bundle["models"]:
        row,src=source_row(index,m["studyId"])
        k=m["key"]
        if k in BASE_KEYS:
            if src["schema"]!="RI3_JRA_PROSPECTIVE_RESEARCH_V1" or src["outcome_accessed"] is not False:
                raise ValueError("invalid original research")
            matches=[x for x in src["races"] if x["race_id"]==bundle["raceId"]]
            if len(matches)!=1:
                raise ValueError("original race missing")
            rec=matches[0]
            values=(rec["payload_sha256"],rec["observed"],rec["post"],src["frozen_at"],rec["rankings"][k])
        else:
            if src["race_id"]!=bundle["raceId"]:
                raise ValueError("source race mismatch")
            order=src["shrink"] if k=="shrink2" else src["candidate"] if k in ("pairwise6","personnel") else src["orders"][k]
            values=(src["source_sha"],src["observed"],src.get("scheduled_post") or src["post"],src["frozen_at"],order)
        sha,observed,post,fixed,order=values
        if (sha!=bundle["payloadSha256"] or stamp(observed)!=stamp(bundle["observedAt"]) or
                stamp(post)!=stamp(bundle["postAt"]) or stamp(fixed)!=stamp(m["frozenAt"]) or
                order!=m["order"] or not stamp(fixed)<=stamp(row[1])<stamp(bundle["postAt"])):
            raise ValueError("integrated source changed")


def evaluate_research_rows(research,record_id,cards,results):
    index={}
    for row in research:
        if not row or row[0]=="記録ID":
            continue
        if row[0] in index:
            raise ValueError("duplicate research ID")
        index[row[0]]=row
    row,record=source_row(index,record_id)
    card_index,result_index=index_rows(cards),index_rows(results)
    if record["schema"]==SCHEMA and row[14]=="発走前固定済み研究の統合・結果待ち":
        verify_integrated_sources(record,index)
        items=[(record,row[1])]
        keys=INTEGRATED_KEYS
    elif record["schema"]=="RI3-AUTO4-BATCH-v1" and row[14]=="発走前固定・結果待ち":
        items=[];keys=BATCH_KEYS
        dates=Counter();heads=0
        for item in record["records"]:
            b=item["frozenResearch"];created=item["createdAt"]
            if (item["id"]!="RI3-FROZEN-AUTO4-"+b["raceId"] or stamp(created)>stamp(row[1])
                    or any(stamp(m["frozenAt"])!=stamp(created) for m in b["models"])):
                raise ValueError("invalid batch registration")
            items.append((b,created));dates[b["raceId"][:10]]+=1;heads+=b["fieldSize"]
        if len(items)!=record["counts"]["created"] or dict(dates)!=record["byDate"] or heads!=record["heads"]:
            raise ValueError("batch totals mismatch")
    else:
        raise ValueError("unsupported research registration")
    out={};states=Counter();by_date={}
    metrics={k:dict.fromkeys(("top1_winner_hits","top3_winner_hits","top3_podium_members"),0) for k in sorted(keys)}
    for b,registered in items:
        key=b["raceId"]
        if key in out:
            raise ValueError("duplicate bundle race")
        v=evaluate_bundle(b,card_index.get(key),result_index.get(key),registered,keys)
        out[key]=v;states[v["state"]]+=1
        by_date.setdefault(key[:10],Counter())[v["state"]]+=1
        if v["state"]=="EVALUATED":
            for k,m in v["models"].items():
                for metric,value in m.items(): metrics[k][metric]+=value
    return {"record_id":record_id,"usage":"FROZEN_RESEARCH_BUNDLE_EVALUATION_ONLY",
            "finish_policy":"STRICT_COMPLETE_NUMERIC_PERMUTATION","registered_time_independently_proven":False,
            "target_races":len(items),"target_runners":sum(b["fieldSize"] for b,_ in items),
            "states":dict(states),"by_date":{k:dict(v) for k,v in by_date.items()},
            "metrics":metrics,"race_states":{k:v["state"] for k,v in out.items()}}


def self_test():
    import hashlib
    from copy import deepcopy
    key="2026-12-26-TEST-01"
    observed="2026-12-25T12:00:00+09:00";post="2026-12-26T12:00:00+09:00";frozen="2026-12-26T10:00:00+09:00"
    def row(p,t):
        raw=json.dumps(p)
        return [key,key[:10],"TEST","1","4","",t,raw,hashlib.sha256(raw.encode()).hexdigest()]
    card=row({"usage":"PRERACE_TEST","card":{"race_id":key,"runners":[{"horse_number":n,"horse_name":str(n)} for n in range(1,5)]},"timing":{"race_id":key,"observed_completed_at":observed,"scheduled_post_at":post,"time_gate":"PASS_SCHEDULED_POST_ONLY"}},observed)
    final={"race":{"レースID":key,"開催日":key[:10]},"runners":[{"馬番":n,"馬名":str(n),"着順":str(n)} for n in range(1,5)]}
    b={"schema":SCHEMA,"raceId":key,"payloadSha256":card[8],"observedAt":observed,"postAt":post,"fieldSize":4,"models":[{"key":"a","studyId":"SOURCE","frozenAt":frozen,"order":[2,1,4,3]}]}
    assert evaluate_bundle(b,card,None,frozen,{"a"})["state"]=="MISSING_RESULT"
    assert evaluate_bundle(b,None,None,frozen,{"a"})["state"]=="MISSING_CARD"
    after="2026-12-26T13:00:00+09:00"
    v=evaluate_bundle(b,card,row(final,after),frozen,{"a"})
    assert v["models"]["a"]=={"top1_winner_hits":0,"top3_winner_hits":1,"top3_podium_members":2}
    tied=deepcopy(final);tied["runners"][1]["着順"]="1"
    assert evaluate_bundle(b,card,row(tied,after),frozen,{"a"})["state"]=="NONSTANDARD_FINISH"
    changed=deepcopy(final);changed["runners"][1]["馬名"]="different"
    assert evaluate_bundle(b,card,row(changed,after),frozen,{"a"})["state"]=="IDENTITY_MISMATCH"
    for bad in ("late","duplicate","hash","wrong_result","missing_model"):
        bb=deepcopy(b);c=card;r=None;reg=frozen
        if bad=="late": reg=post
        if bad=="duplicate": bb["models"][0]["order"]=[1,1,3,4]
        if bad=="hash": bb["payloadSha256"]="bad"
        if bad=="wrong_result": r=row(final,observed)
        if bad=="missing_model": bb["models"]=[]
        try: evaluate_bundle(bb,c,r,reg,{"a"})
        except ValueError: continue
        raise AssertionError("invalid bundle accepted: "+bad)
    batch=deepcopy(b);batch["models"]=[dict(b["models"][0],key=k) for k in sorted(BATCH_KEYS)]
    rec={"schema":"RI3-AUTO4-BATCH-v1","counts":{"created":1},"byDate":{key[:10]:1},"heads":4,
         "records":[{"id":"RI3-FROZEN-AUTO4-"+key,"createdAt":frozen,"frozenResearch":batch}]}
    research=[""]*19
    research[0]=research[12]="BATCH";research[1]=frozen;research[14]="発走前固定・結果待ち"
    research[17]=json.dumps(rec)
    assert evaluate_research_rows([research],"BATCH",[card],[])["states"]=={"MISSING_RESULT":1}
    wrong=deepcopy(rec);wrong["heads"]=5
    altered=research.copy();altered[17]=json.dumps(wrong)
    for records in ([altered],[research,research]):
        try: evaluate_research_rows(records,"BATCH",[card],[])
        except ValueError: continue
        raise AssertionError("invalid batch accepted")
    print("RI3_JRA_FROZEN_BUNDLE_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("research","cards","results"):p.add_argument("--"+k,type=Path)
    p.add_argument("--record-id")
    a=p.parse_args()
    if not any((a.research,a.cards,a.results,a.record_id)):self_test()
    elif not all((a.research,a.cards,a.results,a.record_id)):p.error("all four arguments required")
    else:
        print(json.dumps(evaluate_research_rows(json.loads(a.research.read_text()),a.record_id,
              json.loads(a.cards.read_text()),json.loads(a.results.read_text())),ensure_ascii=False))
