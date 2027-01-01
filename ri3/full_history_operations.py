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
from full_history_reader import RESEARCH_HEADER, save_research_records, validated_block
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

def make_predictions(row,names,meta,scored,at,post,learning=None):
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
    learning=learning or {}
    applied=learning.get("id")
    if applied:
        decision+="／過去の軸評価結果を信頼度判断へ反映"
    ticket_text=canonical(tickets) if tickets else ""
    explanations=scored.get("evaluation_explanations",{})
    body={"schema":SCHEMA,"race_id":row[0],"card_sha256":row[8],"research_ids":scored["research_ids"],
          "frozen_at":at.isoformat(),"scheduled_post":post.isoformat(),"scores":values,"marks":marks,"learning_record_id":applied}
    if explanations:body["evaluation_explanations"]=explanations
    pid="RI3-PRED-"+hashlib.sha256(canonical(body).encode()).hexdigest()
    result=[]
    for n in sorted(names):
        evidence=canonical({"schema":SCHEMA,"prediction_id":pid,"card_sha256":row[8],
            "research_ids":scored["research_ids"],"score":values[n],"matched_features":scored["matched_features"][n],
            "evaluation_explanation":explanations.get(n),
            "scheduled_post":post.isoformat(),"rank_ties_use_number_for_display_only":True,
            "learning_record_id":applied,"learning_application":"AXIS_CONFIDENCE_REVIEW_ONLY_NO_SCORE_CHANGE" if applied else None})
        result.append([row[0],row[1],meta[0],str(row[3]),meta[1],meta[2],meta[3],at.isoformat(),
            str(n),names[n],marks.get(n,""),"展開未評価",evidence,
            "モデルの利用可能項目に限定・当日状態未確認・同点序列は未確定"+("／"+learning["summary"] if applied else ""),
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
        detail={"schema":SCHEMA,"prediction_id":pid,"research_ids":d["research_ids"],"score":d["score"],"result_sha256":row[8]}
        if d.get("evaluation_explanation"):
            detail["frozen_evaluation_explanation"]=d["evaluation_explanation"]
            if pos.isdigit() and d["score"] is not None:detail["podium_residual"]=round(int(podium)-d["score"],10)
            if wrong:improve="保存済み評価寄与と実着順を比較。未評価項目も確認し、因果は断定しない"
        notes=canonical(detail)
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


LEARNING_SCHEMA="ri3.operational-prediction-feedback.v1"

def feedback_evidence_rows(row,body):
    """Keep existing small feedback IDs unchanged. For large evidence, store an
    independently readable manifest plus deterministic fragments in the same A:M
    sheet. No race/version is discarded and no new writer is introduced."""
    evidence=canonical(body)
    def units(s):return len(s.encode("utf-16-le"))//2
    if units(evidence)<=32000:return [row]
    # At most 12000 Unicode code points in each fragment; JSON escaping and
    # UTF-16 still remain well below the sheet cell limit.
    fragments=[evidence[i:i+12000] for i in range(0,len(evidence),12000)]
    rid=row[0];digest=hashlib.sha256(evidence.encode()).hexdigest()
    pieces=[]
    for i,fragment in enumerate(fragments,1):
        part={"schema":LEARNING_SCHEMA,"kind":"operational_feedback_fragment","feedback_id":rid,
              "full_sha256":digest,"index":i,"count":len(fragments),"evidence_fragment":fragment}
        serialized=canonical(part)
        pid="RI3-RESEARCH-"+hashlib.sha256(("RI3-OPS-feedback-fragment-v1|"+serialized).encode()).hexdigest()
        piece=row[:];piece[0]=piece[12]=pid;piece[3]=f"運用学習・結果フィードバック明細 ({i}/{len(fragments)})"
        piece[5]=serialized;piece[6]="明細保全・単独評価に使用しない";piece[11]="親記録と全分割の照合に使用"
        if units(serialized)>45000:raise ValueError("feedback fragment exceeds cell capacity")
        pieces.append(piece)
    manifest={k:v for k,v in body.items() if k not in ("latest_per_race","all_verified_versions")}
    manifest["partitioned_evidence"]={"full_sha256":digest,"fragment_count":len(pieces),
         "fragment_ids_sha256":hashlib.sha256(canonical([p[0] for p in pieces]).encode()).hexdigest(),
         "latest_races":len(body["latest_per_race"]),"verified_versions":len(body["all_verified_versions"])}
    parent=row[:];parent[5]=canonical(manifest)
    if units(parent[5])>45000:raise ValueError("feedback manifest exceeds cell capacity")
    return [parent]+pieces

def feedback_rows(predictions, validations, at, source_url):
    """Operational outcome feedback, one latest original version per distinct race.
    Earlier versions remain recorded but never inflate the sample.
    """
    pred=defaultdict(list); ver=defaultdict(list)
    for q in predictions:
        try:
            pid=existing_prediction_id(q)
            if pid:pred[pid].append(q)
        except (ValueError,TypeError,IndexError):continue
    for q in validations:
        try:
            d=json.loads(q[12])
            if d.get("schema") in (SCHEMA,LEGACY_SCHEMA):ver[d["prediction_id"]].append((q,d))
        except (ValueError,TypeError,IndexError,AttributeError,KeyError):continue
    latest={}
    versions=[]
    for pid,items in ver.items():
        try:
            ps=pred[pid]
            if not ps or len(ps)!=len(items):continue
            key=ps[0][0]; day=date.fromisoformat(ps[0][1])
            if day>=at.date():continue
            pt={existing_analysis_time(q[7]) for q in ps}
            if len(pt)!=1:continue
            when=next(iter(pt))
            by_num={int(q[8]):q for q in ps}
            if len(by_num)!=len(ps):continue
            seen=set(); outcomes={}; hashes=set()
            for q,d in items:
                n=int(q[3]); old=by_num[n]
                if n in seen or q[0]!=key or q[1]!=old[1] or normalize("NFKC",q[4]).strip()!=normalize("NFKC",old[9]).strip() or (q[5] or "")!=(old[10] or ""):
                    raise ValueError("feedback identity mismatch")
                if not when<stamp(q[15])<=at:raise ValueError("feedback time mismatch")
                seen.add(n); outcomes[n]=str(q[6]); hashes.add(d["result_sha256"])
            if len(hashes)!=1 or set(by_num)!=seen:continue
            axes={name:[n for n,q in by_num.items() if q[10]==name] for name in ("◎","○")}
            if any(len(v)!=1 for v in axes.values()):continue
            a,b=axes["◎"][0],axes["○"][0]
            if not outcomes[a].isdigit() or not outcomes[b].isdigit():continue
            rank_a,rank_b=int(outcomes[a]),int(outcomes[b])
            record={"race_id":key,"race_date":day.isoformat(),"domain":"NAR" if key.startswith("NAR|") else "JRA",
                    "prediction_id":pid,"original_analysis_at":when.isoformat(),"result_sha256":next(iter(hashes)),
                    "verified_runner_rows":len(items),"axis_ranks":[rank_a,rank_b],
                    "both_axes_podium":rank_a<=3 and rank_b<=3,
                    "marked_podium":sum(outcomes[n] in ("1","2","3") for n,q in by_num.items() if q[10]),
                    "method":"recorded marks only; no reranking or causal diagnosis"}
            # Only use the actual frozen factor evidence reproduced in validation.
            # Count associations by the sign of the fitted contribution, not causal effects.
            factor_outcomes=defaultdict(lambda:{"runners":0,"podium":0})
            for q,d in items:
                n=int(q[3]); old=by_num[n]
                if not outcomes[n].isdigit() or not d.get("frozen_evaluation_explanation"):continue
                try:
                    frozen=json.loads(old[12]).get("evaluation_explanation")
                    if frozen!=d["frozen_evaluation_explanation"] or frozen.get("schema")!="ri3.model-factor-evidence.v1":continue
                    for family,value in frozen["factor_logit"].items():
                        if type(value) not in (int,float) or not __import__("math").isfinite(value) or not value:continue
                        group=f"{family}|{'positive' if value>0 else 'negative'}"
                        stat=factor_outcomes[group];stat["runners"]+=1;stat["podium"]+=int(int(outcomes[n])<=3)
                except (ValueError,KeyError,TypeError,AttributeError):continue
            if factor_outcomes:record["factor_outcomes"]=dict(factor_outcomes)
            versions.append(record)
            if key not in latest or (record["original_analysis_at"],pid)>(latest[key]["original_analysis_at"],latest[key]["prediction_id"]):
                latest[key]=record
        except (ValueError,KeyError,TypeError,IndexError,AttributeError):continue
    races=sorted(latest.values(),key=lambda d:(d["race_date"],d["race_id"]))
    if not races:return [],{}
    domains={}
    for domain in ("JRA","NAR","ALL"):
        subset=[d for d in races if domain=="ALL" or d["domain"]==domain]
        domains[domain]={"races":len(subset),"both_axes_podium":sum(d["both_axes_podium"] for d in subset),
            "axis_misses":sum(sum(r>3 for r in d["axis_ranks"]) for d in subset)}
    period=races[0]["race_date"]+"/"+races[-1]["race_date"]
    body={"schema":LEARNING_SCHEMA,"kind":"operational_feedback","source_window":period,
          "latest_per_race":[{k:v for k,v in d.items() if k!="factor_outcomes"} for d in races],
          "all_verified_versions":[{k:v for k,v in d.items() if k!="factor_outcomes"} for d in sorted(versions,key=lambda d:d["prediction_id"])],
          "domain_counts":domains,"application":"AXIS_CONFIDENCE_REVIEW_ONLY_NO_SCORE_CHANGE",
          "limits":"Existing forecasts use different methods; small sample, not causal evidence, no learned coefficient or return estimate."}
    factor_totals=defaultdict(lambda:{"runners":0,"podium":0})
    for race in races:
        for family,stat in race.get("factor_outcomes",{}).items():
            for metric in ("runners","podium"):factor_totals[family][metric]+=stat[metric]
    if factor_totals:
        body["factor_association_counts"]=dict(factor_totals)
        body["factor_association_limits"]="Descriptive frozen contribution sign vs later podium, latest race version only; not causal or a coefficient update."
    evidence=canonical(body)
    rid="RI3-RESEARCH-"+hashlib.sha256(("RI3-OPS-feedback-v1|"+evidence).encode()).hexdigest()
    n=domains["ALL"]["races"];hits=domains["ALL"]["both_axes_podium"]
    summary=f"保存済み結果検証の軸2頭同時3着内{hits}/{n}R（異なる予想方式・少数例）"
    row=[rid,at.isoformat(),"","運用学習・保存済み予想の結果フィードバック",
         "同一競走の最新保存版のみを母数とする",evidence,summary,
         "軸信頼度を再確認。根拠なしの固定加点・順位変更は行わない",source_url,period,
         f"{n}R／{len(versions)}版","次回予想の信頼度判断に使用",rid]
    rows=feedback_evidence_rows(row,body)
    return rows,{"id":rid,"summary":summary,"races":n,"versions":len(versions),"end":races[-1]["race_date"],"domain_counts":domains,"required_receipt_ids":[q[0] for q in rows]}

def requires_forecast_revision(existing, proposed):
    """Append only a changed, complete operational version of a future card."""
    if not existing:return True
    if not proposed:return False
    try:
        # Legacy/manual forecasts remain untouched; only operational versions
        # are eligible for this automated revision.
        groups=defaultdict(list)
        for q in existing:
            d=json.loads(q[12])
            if d.get("schema")!=SCHEMA:return False
            groups[d["prediction_id"]].append(q)
        latest=max(groups.values(),key=lambda g:stamp(g[0][7]))
        if len(latest)!=len(proposed):return False
        def signature(rows):
            result={}
            for q in rows:
                d=json.loads(q[12])
                n=int(q[8])
                if n in result:raise ValueError("duplicate runner")
                result[n]=(q[9],q[10],d["card_sha256"],tuple(d["research_ids"]),d["score"],d.get("evaluation_explanation"),d.get("learning_record_id"))
            return result
        old=signature(latest); new=signature(proposed)
        if set(old)!=set(new) or any(old[n][0]!=new[n][0] for n in old):return False
        if any(old[n][-1] and not new[n][-1] for n in old):return False
        if any(old[n][-2] and not new[n][-2] for n in old):return False
        return old!=new
    except (ValueError,KeyError,TypeError,IndexError,AttributeError):return False

def pending_prediction_groups(existing, verified, legacy_done):
    """Use the same reconciliation eligibility as the writer, before payload reads."""
    pending={}
    for key,rows in existing.items():
        groups=defaultdict(list)
        for q in rows:
            try: pid=existing_prediction_id(q)
            except (ValueError,TypeError,IndexError,KeyError,AttributeError):continue
            if pid:groups[pid].append(q)
        eligible={}
        for pid,preds in groups.items():
            if pid in verified:continue
            try:d=json.loads(preds[0][12]); operational=d.get("schema")==SCHEMA
            except (ValueError,TypeError,AttributeError):operational=False
            if not operational and key in legacy_done:continue
            eligible[pid]=(preds,operational)
        if eligible:pending[key]=eligible
    return pending

def read_result_selection(adapter, tab, needed):
    """Read every official race key; transfer result payloads only for pending forecasts.
    Physical coordinates are transient and always checked against the full key index.
    The full-history research reader remains unchanged.
    """
    params={"valueRenderOption":"FORMATTED_VALUE"}
    def get(area):
        return adapter.get("/values/"+quote(area,safe=""),params)
    index=get(f"'{tab}'!A:A")
    rows=index.get("values",[])
    returned=index.get("range","")
    if not re.fullmatch(r"(?:'"+re.escape(tab)+r"'|"+re.escape(tab)+r")!A(?:1)?:A(?:[1-9][0-9]*)?",returned):
        raise ValueError("operation result index range")
    if (index.get("majorDimension","ROWS")!="ROWS" or not rows or rows[0]!=["race_id"]
        or any(not isinstance(r,list) or len(r)>1 or (r and not isinstance(r[0],str)) for r in rows)):
        raise ValueError("operation result index schema")
    positions=[(i,r[0]) for i,r in enumerate(rows[1:],2) if r and r[0]]
    counts=Counter(key for _,key in positions)
    selected=[(i,key) for i,key in positions if key in needed and counts[key]==1]
    # Combine nearby positions without pulling intervening large payload ranges.
    groups=[]
    for i,key in selected:
        if not groups or i-groups[-1][-1][0]>8 or i-groups[-1][0][0]>=200:
            groups.append([])
        groups[-1].append((i,key))
    finals={}
    read_count=0
    for group in groups:
        lo,hi=group[0][0],group[-1][0]
        area=f"'{tab}'!A{lo}:I{hi}"
        block=validated_block(area,get(area),row_limit=hi-lo+1,width=9)
        read_count+=len(block)
        for i,key in group:
            offset=i-lo
            if offset>=len(block) or not block[offset] or block[offset][0]!=key:
                raise ValueError("operation result index changed")
            finals[key]=block[offset]
    return counts,finals,{"indexed_rows":len(positions),"selected_payloads":len(finals),"transferred_payload_rows":read_count}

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
    pending=pending_prediction_groups(existing,verified,legacy_done)
    cards=[]; metadata={}; finals={}; counts=Counter(); result_read={}
    for domain in ("JRA","NAR"):
        result_ids,selected,stats=read_result_selection(adapter,"RI3_"+domain+"_RESULTS",pending)
        finals.update(selected);result_read[domain]=stats
        cr=read("RI3_"+domain+"_PRERACE","I")
        card_ids=Counter(r[0] for r in cr[1:] if r)
        for r in cr[1:]:
            if not r or r[0] in result_ids or card_ids[r[0]]!=1:continue
            if r[1]<at.date().isoformat():continue
            try:c,names,meta,post=card_info(domain,r,at)
            except (ValueError,KeyError,TypeError,IndexError):
                counts["unusable_cards"]+=1;continue
            cards.append((domain,r[0],date.fromisoformat(r[1]),c))
            metadata[r[0]]=(r,names,meta,post)
    scored=score_saved_cards(history[1:],cards,at)
    new=[]; checked=[]
    forecast_ids=[]; revision_ids=[]
    validation_ids=[]
    verified_versions=[]
    for key,r in finals.items():
        for pid,(preds,operational) in pending[key].items():
            try:
                rows=make_validation(preds,r,at) if operational else make_existing_validation(preds,r,at)
                if rows:
                    checked.extend(rows);validation_ids.append(key);verified_versions.append(pid)
                else:counts["verification_pending"]+=1
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                counts["verification_pending"]+=1
    learning_receipts={}; learning={}; applied_ids=[]
    with adapter.writer_context():
        if checked:adapter.append_operation(VAL,"A:P",checked)
        # Newly reconciled rows have already been independently reread.
        learning_rows,learning=feedback_rows(predictions[1:],validations[1:]+checked,at,
            "https://docs.google.com/spreadsheets/d/"+__import__("os").environ["JRA_SHEET_ID"]+"/edit")
        if learning_rows:
            first=[True]
            def read_learning():
                if first.pop() if first else False:return history
                return read("研究・改善履歴","M",RESEARCH_HEADER)
            learning_receipts=save_research_records(learning_rows,read_learning,adapter.append_raw,append_rows=adapter.append_raw_rows)
        for key,score in scored.items():
            r,names,meta,post=metadata[key]
            applicable=learning if learning and learning["end"]<r[1] and all(i in learning_receipts for i in learning["required_receipt_ids"]) else None
            rows=make_predictions(r,names,meta,score,at,post,applicable)
            if rows and requires_forecast_revision(existing.get(key,[]),rows):
                new.extend(rows);forecast_ids.append(key)
                if key in existing:revision_ids.append(key)
                if applicable:applied_ids.append(key)
            elif not rows:counts["no_forecast"]+=1
            else:counts["unchanged_or_ineligible_version"]+=1
        if new:adapter.append_operation(PRED,"A:S",new)
    result={"stage":"operations_saved_and_reread","forecast_races":len(forecast_ids),"forecast_runners":len(new),
        "verification_races":len(set(validation_ids)),"verification_versions":len(verified_versions),"verification_runners":len(checked),
        "forecast_race_ids":forecast_ids,"forecast_revision_race_ids":revision_ids,"verification_race_ids":sorted(set(validation_ids)),"verified_prediction_ids":verified_versions,"counts":dict(counts),"result_read":result_read,
        "saved_model_reused":bool(new),"learning_receipts":learning_receipts,"learning_feedback":learning,
        "learning_applied_race_ids":applied_ids,"learning_applied_races":len(applied_ids),"delivery":"PRIVATE_SHEET_SAVED_AUTOMATION_NOTIFICATION_SEPARATE"}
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
    applied=make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"),{"id":"synthetic-learning","summary":"test feedback"})
    assert json.loads(applied[0][12])["learning_record_id"]=="synthetic-learning" and "過去の軸評価結果" in applied[0][16]
    assert requires_forecast_revision([],rows)
    assert requires_forecast_revision(rows,applied)
    assert not requires_forecast_revision(rows,rows)
    assert not requires_forecast_revision(applied,rows)
    assert not requires_forecast_revision(prior,applied)
    assert not requires_forecast_revision(rows[:-1],applied)
    later=[q[:] for q in applied]
    for q in later:q[7]="2026-01-01T13:00:00+09:00"
    assert not requires_forecast_revision(rows+later,applied)
    model["evaluation_explanations"]={n:{"schema":"ri3.model-factor-evidence.v1","factor_logit":{"frame":0.1},"bias_logit":0.0,"score":model["scores"][n]} for n in names}
    explained=make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"),{"id":"synthetic-learning","summary":"test feedback"})
    assert requires_forecast_revision(applied,explained) and not requires_forecast_revision(explained,explained)
    assert not requires_forecast_revision(explained,applied)
    payload=canonical({"race_id":row[0],"runners":[{"horse_number":str(n),"horse_name":name,"csv":{"着順":str(n)}} for n,name in names.items()]})
    final=row[:];final[6]="2026-01-02T12:10:00+09:00";final[7]=payload;final[8]=hashlib.sha256(payload.encode()).hexdigest()
    validation=make_validation(explained,final,stamp("2026-01-02T13:00:00+09:00"))
    # Confirm verified predictions never request payloads, and duplicate result
    # keys and missing physical cells retain prior reconciliation exclusion.
    pid=existing_prediction_id(explained[0])
    assert pending_prediction_groups({row[0]:explained},{pid},set())=={}
    assert list(pending_prediction_groups({row[0]:explained},set(),set())[row[0]])==[pid]
    from urllib.parse import unquote
    class SelectionAdapter:
        def __init__(self):
            self.rows=[["race_id"]]+[[str(i)]+[""]*8 for i in range(2,604)]
            self.rows[4]=[]
            self.rows[8]=self.rows[7][:]
            self.calls=[]
            self.stale=False
        def get(self,path,params):
            area=unquote(path[len("/values/"):]);self.calls.append(area)
            if area.endswith("!A:A"):
                return {"range":area,"majorDimension":"ROWS","values":[r[:1] for r in self.rows]}
            lo,hi=map(int,re.search(r"!A([0-9]+):I([0-9]+)",area).groups())
            rows=[r[:] for r in self.rows[lo-1:hi]]
            if self.stale:rows[0][0]="changed"
            return {"range":area,"majorDimension":"ROWS","values":rows}
    a=SelectionAdapter()
    idx,selected,counts=read_result_selection(a,"RI3_NAR_RESULTS",{"2","8","9","10","603"})
    assert idx["8"]==2 and set(selected)=={"2","10","603"}
    assert counts=={"indexed_rows":601,"selected_payloads":3,"transferred_payload_rows":10}
    assert len(a.calls)==3 and a.calls[0].endswith("!A:A")
    assert not read_result_selection(a,"RI3_NAR_RESULTS",set())[1]
    a.stale=True
    try: read_result_selection(a,"RI3_NAR_RESULTS",{"2"})
    except ValueError: pass
    else: raise AssertionError("changed result index accepted")
    assert len(validation)==5 and json.loads(validation[0][12])["frozen_evaluation_explanation"]["factor_logit"]=={"frame":0.1}
    assert json.loads(validation[0][12])["podium_residual"]==0.1
    feedback,_=feedback_rows(explained,validation,stamp("2026-01-03T12:00:00+09:00"),"")
    assert json.loads(feedback[0][5])["factor_association_counts"]["frame|positive"]=={"runners":5,"podium":3}
    large=json.loads(feedback[0][5]);large["all_verified_versions"]=[{"prediction_id":str(i),"data":"予想根拠"*100} for i in range(200)]
    fragment_rows=feedback_evidence_rows(feedback[0],large)
    manifest=json.loads(fragment_rows[0][5])["partitioned_evidence"]
    assert len(fragment_rows)>2 and manifest["fragment_count"]==len(fragment_rows)-1
    assert all(len(q[5].encode("utf-16-le"))//2<=45000 for q in fragment_rows)
    joined="".join(json.loads(q[5])["evidence_fragment"] for q in fragment_rows[1:])
    assert joined==canonical(large) and hashlib.sha256(joined.encode()).hexdigest()==manifest["full_sha256"]
    assert fragment_rows==feedback_evidence_rows(feedback[0],large)
    model["scores"][2]=model["scores"][1]
    assert make_predictions(row,names,("track","race","1000","unknown"),model,at,stamp("2026-01-02T12:00:00+09:00"))[0][14]==""
