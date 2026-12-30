"""Operational forecast and result reconciliation, under the existing production lock."""
import json
import hashlib
import re
from unicodedata import normalize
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


LEGACY_SCHEMA="RI3-OPS-existing-prediction-v1"

def existing_prediction_id(q):
    try:
        d=json.loads(q[12])
        if isinstance(d,dict) and d.get("schema")==SCHEMA:return d["prediction_id"]
    except (ValueError,TypeError,IndexError,AttributeError):pass
    m=re.match(r"((?:RI3|JRA)-PRED-[A-Z0-9-]+)(?:／|$)",str(q[16]))
    return m[1] if m else None

def existing_analysis_time(value):
    s=str(value)
    if s.endswith(" JST"):
        s=s[:-4].replace(" ","T",1)+"+09:00"
        if len(s.split("+")[0])==16:s=s.replace("+09:00",":00+09:00")
    return stamp(s)

def make_existing_validation(preds,row,at):
    """Compare original explicit saved versions, including partial marked fields.
    No new forecast, no inference of unrecorded marks, no independent time proof claim.
    """
    p=checked_payload(row); key=row[0]; day=date.fromisoformat(row[1])
    if key.startswith("NAR|"):
        if p["race_id"]!=key:raise ValueError("race identity")
        names=roster(p["runners"],"horse_number","horse_name")
        raw={int(h["horse_number"]):h["csv"] for h in p["runners"]}
        hh=p["race"].get("発走時刻","")
        post=stamp(day.isoformat()+"T"+hh[:2]+":"+hh[2:]+":00+09:00") if re.fullmatch(r"\d{4}",hh) else None
    else:
        if p["race"]["レースID"]!=key:raise ValueError("race identity")
        names=roster(p["runners"],"馬番","馬名")
        raw={int(h["馬番"]):h for h in p["runners"]}
        hh=re.search(r"発走予定(\d{2}:\d{2}) JST",str(preds[0][16]))
        post=stamp(day.isoformat()+"T"+hh[1]+":00+09:00") if hh else None
    ids={existing_prediction_id(q) for q in preds}
    times={existing_analysis_time(q[7]) for q in preds}
    if len(ids)!=1 or None in ids or len(times)!=1 or len(names)!=int(row[4]):return []
    when=next(iter(times));pid=next(iter(ids))
    if not (when.date()<=day<=stamp(row[6]).date() and when<stamp(row[6])<=at):return []
    if post and not when<post:return []
    before={int(q[8]):normalize("NFKC",str(q[9])).strip() for q in preds}
    if len(before)!=len(preds) or any(names.get(n)!=label for n,label in before.items()):return []
    if any(q[0]!=key or q[1]!=row[1] for q in preds):return []
    ranks={n:str(h.get("着順","")) for n,h in raw.items()}
    if "1" not in ranks.values():return []
    full=len(before)==len(names)
    # Score only original recorded marks. Do not treat an absent row as unmarked.
    marked={int(q[8]) for q in preds if q[10]}
    axes={int(q[8]) for q in preds if q[10] in ("◎","○")}
    podium={n for n,v in ranks.items() if v in ("1","2","3")}
    result=[]
    for q in preds:
        n=int(q[8]);pos=ranks[n];mark=q[10] or "";h=raw[n]
        correct="印あり・3着以内" if mark and n in podium else ""
        wrong="無印で3着以内" if not mark and n in podium else "軸印で3着外" if mark in ("◎","○") and n not in podium and pos.isdigit() else ""
        improve="元の根拠・展開仮説を次回の評価と比較（因果未確定）" if wrong else ""
        note=canonical({"schema":LEGACY_SCHEMA,"prediction_id":pid,"original_analysis_time":str(q[7]),
            "original_prediction_sha256":hashlib.sha256(canonical(preds).encode()).hexdigest(),
            "result_sha256":row[8],"full_recorded_field":full,"recorded_marked_podium":len(marked&podium),
            "official_podium_count":len(podium),"both_axes_podium":len(axes)==2 and axes<=podium,
            "source_timing":"recorded analysis time; independent original proof not required by owner",
            "original_mark":mark})
        result.append([key,row[1],q[4],str(n),q[9],mark,pos,str(h.get("4角","")),str(h.get("上がり3F","")),
            "元予想を変更せず確定結果と照合",correct,wrong,note,improve,row[5],at.isoformat()])
    return result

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
    verified=set(); legacy_done=set()
    for q in validations[1:]:
        try:
            d=json.loads(q[12])
            if d.get("schema") in (SCHEMA,LEGACY_SCHEMA):verified.add(d["prediction_id"])
            elif q:legacy_done.add(q[0])
        except (ValueError,TypeError,IndexError,AttributeError):
            if q:legacy_done.add(q[0])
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
    verified_versions=[]
    for key,r in finals.items():
        groups=defaultdict(list)
        for q in existing[key]:
            try: pid=existing_prediction_id(q)
            except (ValueError,TypeError,IndexError):continue
            if pid:groups[pid].append(q)
        for pid,preds in groups.items():
            if pid in verified:continue
            try:
                try:d=json.loads(preds[0][12]); operational=d.get("schema")==SCHEMA
                except (ValueError,TypeError,AttributeError):operational=False
                if not operational and key in legacy_done:continue
                rows=make_validation(preds,r,at) if operational else make_existing_validation(preds,r,at)
                if rows:
                    checked.extend(rows);validation_ids.append(key);verified_versions.append(pid)
                else:counts["verification_pending"]+=1
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                counts["verification_pending"]+=1
    with adapter.writer_context():
        if new:adapter.append_operation(PRED,"A:S",new)
        if checked:adapter.append_operation(VAL,"A:P",checked)
    result={"stage":"operations_saved_and_reread","forecast_races":len(forecast_ids),"forecast_runners":len(new),
        "verification_races":len(set(validation_ids)),"verification_versions":len(verified_versions),"verification_runners":len(checked),
        "forecast_race_ids":forecast_ids,"verification_race_ids":sorted(set(validation_ids)),"verified_prediction_ids":verified_versions,"counts":dict(counts),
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
    assert existing_analysis_time("2026-01-01 12:06:47 JST").hour==12
    prior=[q[:] for q in rows]
    for q in prior:
        q[12]="old rationale";q[16]="RI3-PRED-SYNTHETIC-V1／prior"
    assert existing_prediction_id(prior[0])=="RI3-PRED-SYNTHETIC-V1"
    model["scores"][2]=model["scores"][1]
    assert make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"))[0][14]==""
