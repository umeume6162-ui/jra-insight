"""Operational forecast and result reconciliation, under the existing production lock."""
import json
import hashlib
from datetime import date, datetime
from collections import Counter, defaultdict
from full_history_model import score_saved_cards, standard_ticket_candidates, canonical, stamp
from full_history_journal import roster
from jra_research_prospective import checked_payload, PREDICTION_HEADER, VALIDATION_HEADER
from full_history_reader import RESEARCH_HEADER
from urllib.parse import quote

PRED="レース予想"
VAL="結果・敗因分析"
SCHEMA="RI3-OPS-v1"

def card_info(domain,row,at):
    p=checked_payload(row)
    day=date.fromisoformat(row[1])
    if domain=="NAR":
        c=p["capture"]["payload"]; race=c["race"]
        if p["race_id"]!=row[0] or c["race_id"]!=row[0] or c.get("result_fields_present") or not c.get("roster_complete"):
            raise ValueError("invalid card")
        post=stamp(day.isoformat()+"T"+race["発走時刻"][:2]+":"+race["発走時刻"][2:]+":00+09:00")
        if any(str(h.get("着順","")).strip() or str(h.get("タイム","")).strip() for h in c["runners"]):
            raise ValueError("outcome fields")
        names=roster(c["runners"],"馬番","馬名")
        meta=(race["競馬場"],race["レース名"],race["距離"],race.get("芝ダート区分","")+"・当日馬場未確認")
    else:
        c=p["card"]
        if c["race_id"]!=row[0]:raise ValueError("invalid card")
        post=stamp(c["scheduled_post"])
        names=roster(c["runners"],"horse_number","horse_name")
        meta=(c["track"],c["race_name"],c["course_text"],"当日馬場未確認")
    if len(names)!=int(row[4]) or post.date()!=day or post<=at or stamp(row[6])>at:
        raise ValueError("not available current card")
    return c,names,meta,post

def make_predictions(row,names,meta,scored,at,post):
    if scored.get("state")!="SCORED" or scored["declared_runners"]!=len(names) or set(scored["scores"])!=set(names):
        return []
    values=scored["scores"]
    ranked=sorted((n for n in names if values[n] is not None),key=lambda n:(-values[n],n))
    if len(ranked)<5:return []
    selected=ranked[:5]
    # Equal model scores do not justify a fixed ordering or a confident wager.
    full=len(ranked)==len(names)
    distinct=len({values[n] for n in selected})==5
    boundary=len(ranked)==5 or values[ranked[4]]!=values[ranked[5]]
    marks=dict(zip(selected,["◎","○","▲","△","☆"]))
    tickets=standard_ticket_candidates(selected) if full and distinct and boundary else None
    # Operational provisional forecast: no bet recommendation with limited model.
    decision="暫定モデル予想・見送り（総合評価・当日情報未充足）"
    ticket_text=canonical(tickets) if tickets else ""
    body={"schema":SCHEMA,"race_id":row[0],"card_sha256":row[8],"research_ids":scored["research_ids"],
          "frozen_at":at.isoformat(),"scheduled_post":post.isoformat(),"scores":values,"marks":marks}
    pid="RI3-PRED-"+hashlib.sha256(canonical(body).encode()).hexdigest()
    result=[]
    for n in sorted(names):
        evidence=canonical({"schema":SCHEMA,"prediction_id":pid,"card_sha256":row[8],
            "research_ids":scored["research_ids"],"score":values[n],"matched_features":scored["matched_features"][n],
            "scheduled_post":post.isoformat(),"rank_ties_use_number_for_display_only":True})
        result.append([row[0],row[1],meta[0],str(row[3]),meta[1],meta[2],meta[3],at.isoformat(),
            str(n),names[n],marks.get(n,""),"展開未評価",evidence,
            "モデルの利用可能項目に限定・当日状態未確認・同点序列は未確定",
            ticket_text if n==selected[0] else "", str(21) if tickets and n==selected[0] else "",
            decision,row[5],"発走前暫定予想・結果待ち"])
    return result

def make_validation(preds,row,at):
    p=checked_payload(row); key=row[0]; day=date.fromisoformat(row[1])
    if key.startswith("NAR|"):
        if p["race_id"]!=key:raise ValueError("race identity")
        names=roster(p["runners"],"horse_number","horse_name")
        raw={int(h["horse_number"]):h["csv"] for h in p["runners"]}
    else:
        if p["race"]["レースID"]!=key:raise ValueError("race identity")
        names=roster(p["runners"],"馬番","馬名")
        raw={int(h["馬番"]):h for h in p["runners"]}
    before={int(q[8]):q[9] for q in preds}
    if before!=names or len(before)!=len(preds) or len(names)!=int(row[4]):return []
    details=[json.loads(q[12]) for q in preds]
    ids={d["prediction_id"] for d in details}
    if len(ids)!=1 or any(d.get("schema")!=SCHEMA for d in details):return []
    if any(not stamp(q[7])<stamp(d["scheduled_post"])<=stamp(row[6])<=at for q,d in zip(preds,details)):return []
    rank={n:str(h.get("着順","")) for n,h in raw.items()}
    if "1" not in rank.values():return []
    pid=next(iter(ids))
    output=[]
    for q,d in zip(preds,details):
        n=int(q[8]); pos=rank[n]; mark=q[10]
        podium=pos in ("1","2","3")
        correct="印あり・3着以内" if mark and podium else ""
        wrong="無印で3着以内" if not mark and podium else "軸印で3着外" if mark in ("◎","○") and not podium and pos.isdigit() else ""
        improve="未評価の近走・展開・状態を次回比較。因果は未確定" if wrong else ""
        notes=canonical({"schema":SCHEMA,"prediction_id":pid,"research_ids":d["research_ids"],"score":d["score"],"result_sha256":row[8]})
        h=raw[n]
        output.append([key,row[1],q[4],str(n),q[9],mark,pos,str(h.get("4角","")),str(h.get("上がり3F","")),
            "展開は未評価",correct,wrong,notes,improve,row[5],at.isoformat()])
    return output

def run_operations(adapter, at):
    """Read private saved models and official ledgers. Save once, then separate readback."""
    at=stamp(at)
    def read(tab,width,header=None):
        rows=adapter.get("/values/"+quote("'"+tab+"'!A:"+width,safe=""),
                         {"valueRenderOption":"FORMATTED_VALUE"}).get("values",[])
        if not rows or (header is not None and rows[0]!=header):raise ValueError("operation header")
        return rows
    history=read("研究・改善履歴","M",RESEARCH_HEADER)
    predictions=read(PRED,"S",PREDICTION_HEADER)
    validations=read(VAL,"P",VALIDATION_HEADER)
    existing=defaultdict(list)
    for q in predictions[1:]:
        if q:existing[q[0]].append(q)
    verified=set()
    for q in validations[1:]:
        try:
            d=json.loads(q[12])
            if d.get("schema")==SCHEMA:verified.add(d["prediction_id"])
        except (ValueError,TypeError,IndexError,AttributeError):pass
    cards=[]; metadata={}; finals={}; counts=Counter()
    for domain in ("JRA","NAR"):
        rr=read("RI3_"+domain+"_RESULTS","I")
        result_ids=Counter(r[0] for r in rr[1:] if r)
        for r in rr[1:]:
            if r and r[0] in existing and result_ids[r[0]]==1:finals[r[0]]=r
        cr=read("RI3_"+domain+"_PRERACE","I")
        card_ids=Counter(r[0] for r in cr[1:] if r)
        for r in cr[1:]:
            if not r or r[0] in existing or r[0] in result_ids or card_ids[r[0]]!=1:continue
            if r[1]<at.date().isoformat():continue
            try:c,names,meta,post=card_info(domain,r,at)
            except (ValueError,KeyError,TypeError,IndexError):
                counts["unusable_cards"]+=1;continue
            cards.append((domain,r[0],date.fromisoformat(r[1]),c))
            metadata[r[0]]=(r,names,meta,post)
    scored=score_saved_cards(history[1:],cards,at)
    new=[]; checked=[]
    forecast_ids=[]
    validation_ids=[]
    for key,score in scored.items():
        r,names,meta,post=metadata[key]
        rows=make_predictions(r,names,meta,score,at,post)
        if rows:
            new.extend(rows);forecast_ids.append(key)
        else:counts["no_forecast"]+=1
    for key,r in finals.items():
        preds=existing[key]
        try:
            ds=[json.loads(q[12]) for q in preds]
            if any(d.get("schema")!=SCHEMA for d in ds):continue
            pid=ds[0]["prediction_id"]
            if pid in verified:continue
            rows=make_validation(preds,r,at)
            if rows:checked.extend(rows);validation_ids.append(key)
            else:counts["verification_pending"]+=1
        except (ValueError,KeyError,TypeError,IndexError,AttributeError):continue
    with adapter.writer_context():
        if new:adapter.append_operation(PRED,"A:S",new)
        if checked:adapter.append_operation(VAL,"A:P",checked)
    result={"stage":"operations_saved_and_reread","forecast_races":len(forecast_ids),"forecast_runners":len(new),
        "verification_races":len(validation_ids),"verification_runners":len(checked),
        "forecast_race_ids":forecast_ids,"verification_race_ids":validation_ids,"counts":dict(counts),
        "saved_model_reused":bool(new),"delivery":"PRIVATE_SHEET_SAVED_AUTOMATION_NOTIFICATION_SEPARATE"}
    adapter.record_progress(result,verify=True)
    return result

def self_test():
    at=stamp("2026-01-01T12:00:00+09:00")
    row=["NAR|2026-01-02|01|01","2026-01-02","01","1","5","https://example.invalid/","","","hash"]
    names={i:"horse"+str(i) for i in range(1,6)}
    model={"state":"SCORED","declared_runners":5,"scores":{i:1-i/10 for i in names},"research_ids":["synthetic"],"matched_features":dict.fromkeys(names,1)}
    rows=make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"))
    assert len(rows)==5 and rows[0][10]=="◎" and rows[0][15]=="21"
    assert len(json.loads(rows[0][14])["trifecta"])==18
    model["scores"][2]=model["scores"][1]
    assert make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"))[0][14]==""
