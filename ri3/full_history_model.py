"""Private, time-disjoint learned podium-model replay. No live forecast approval."""
from collections import Counter
from datetime import date
from math import exp, log
from fractions import Fraction
import hashlib
import json
from full_history_incremental import baseline_for
from full_history_metrics import card_pedigree_labels, direct_form_labels
from jra_research_replay import (stamp, JST, date_filtered_card, outcome,
    career_podium_rate, recent_podium_rate)
from jra_research_baseline import observed_form_rows
from research_metrics import evaluate_observed_top_k

NAME="learned_card_model"
FEATURE_RESEARCH=("card_recent_finish_gap","sire_card_finish","damsire_card_finish")
VERSION="ri3.timed-card-logistic-podium.v1"

def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def sigmoid(x):
    return 1/(1+exp(-max(-40,min(40,x))))

# Candidate features use only published card/race attributes. Prefix distinguishes
# the experimental extension from the incumbent, so both are evaluated on the same field.
def contextual_features(features, track, distance=None, surface=None):
    from full_history_foundation import norm
    x={}
    track=norm(track); surface=norm(surface)
    try:
        distance=int(str(distance).replace(",",""))
        if distance<=0:distance=None
    except (ValueError,TypeError):distance=None
    # Exact distance, no unsupported extrapolation or fixed scoring weight.
    contexts=[("venue",track),("distance",str(distance) if distance else ""),
              ("surface",surface)]
    for f,v in features.items():
        if "=" not in f or f.startswith("ext:"):continue
        if f.split("=",1)[0] not in ("age","sex","frame","carried_weight","sire","damsire","jockey","trainer"):continue
        for label,context in contexts:
            if context:x["ext:"+label+"="+context+"|"+f]=v
    return x

def jra_card_extension(h,card,base):
    from unicodedata import normalize
    import re
    text=normalize("NFKC",str(h.get("jockey_cell_text","")))
    x={}
    m=re.search(r"([牡牝セ騸])(\d{1,2})\s*/",text)
    if m:
        x["age="+m[2]]=1.0;x["sex="+m[1]]=1.0
    kg=re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*kg\s*(.*)$",text)
    if kg:
        from decimal import Decimal
        v=Decimal(kg[1])
        if v>0:x["carried_weight="+format(v.normalize(),"f")]=1.0
        from full_history_foundation import norm
        jockey=norm(kg[2].lstrip("▲△☆★◇●◎ "))
        if jockey and re.fullmatch(r"[ぁ-んァ-ヶ一-龯々・A-Za-z.]+",jockey):x["jockey="+jockey]=1.0
    route=normalize("NFKC",str(card.get("course_text","")))
    dist=re.search(r"([\d,]+)\s*メートル",route)
    surface=re.search(r"(芝|ダート|障害)",route)
    return {**{"ext:"+k:v for k,v in x.items()},
            **contextual_features({**base,**x},card.get("track"),dist[1] if dist else None,surface[1] if surface else None)}

def compare_extension(train,test):
    """Train incumbent and expanded models on identical races, compare later labels
    on the same incumbent-scored runners. Adopt only joint podium improvement
    without a worse Brier loss; no tuning on the holdout or fixed manual weights."""
    def incumbent(p):
        return {**p,"features":{n:{k:v for k,v in x.items() if not k.startswith("ext:")} for n,x in p["features"].items()}}
    a=fit([incumbent(p) for p in train]); b=fit(train)
    if not a or not b:return False,{"state":"NO_COMPARABLE_MODEL"}
    joint_a=Fraction(0);joint_b=Fraction(0);loss_a=0.;loss_b=0.;nr=0;n=0
    for p in test:
        old=scores(a,incumbent(p)["features"]);new=scores(b,p["features"])
        common={i for i in old if old[i] is not None and new[i] is not None and p["outcomes"][i] is not None}
        pa={i:old[i] for i in common};pb={i:new[i] for i in common}
        ja=joint_podium(pa,p["outcomes"]);jb=joint_podium(pb,p["outcomes"])
        if ja is not None and jb is not None:joint_a+=ja;joint_b+=jb;nr+=1
        for i in common:
            y=int(p["outcomes"][i]<=3);loss_a+=(old[i]-y)**2;loss_b+=(new[i]-y)**2;n+=1
    accepted=bool(nr and n and joint_b>joint_a and loss_b<=loss_a)
    return accepted,{"state":"EXTENSION_ACCEPTED" if accepted else "INCUMBENT_RETAINED",
        "same_pool_races":nr,"same_pool_runners":n,"incumbent_joint":float(joint_a),"extended_joint":float(joint_b),
        "incumbent_brier":round(loss_a/n,8) if n else None,"extended_brier":round(loss_b/n,8) if n else None,
        "method":"Chronological later-day same-runner comparison; require higher two-axis podium and non-worse Brier."}

def selected_pairs(pairs,extended):
    if extended:return pairs
    return [{**p,"features":{n:{k:v for k,v in x.items() if not k.startswith("ext:")} for n,x in p["features"].items()}} for p in pairs]

def feature_rows(card, observed, target_day):
    """Only card features. Missing is absent, not an imputed measured value."""
    clean,_,_=date_filtered_card(card,observed,target_day)
    baseline={x["horse_number"]:x["form_score"] for x in observed_form_rows(clean)}
    out={}
    for h in clean["runners"]:
        n=int(h["horse_number"])
        if n in out: raise ValueError("duplicate field")
        x={}
        for label,v in (("career_rate",career_podium_rate(h)),
                         ("recent_rate",recent_podium_rate(h,observed)),
                         ("recent_reciprocal",baseline[n])):
            if v is not None: x[label]=float(v)
        record={"domain":"JRA","date":target_day.isoformat(),
            "jra_card_same_race_retrospective":{"raw":h}}
        direct=direct_form_labels(record)
        for label,v in direct.items():
            if label in ("card_recent_finish","card_recent_gap"):
                x[label+"="+v]=1.0
        pedigree=card_pedigree_labels(record)
        for label in ("sire","damsire"):
            if pedigree.get(label): x[label+"="+pedigree[label]]=1.0
        frame=h.get("frame")
        if type(frame) is int and 1<=frame<=8:
            x["frame="+str(frame)]=1.0
        x.update(jra_card_extension(h,card,x))
        out[n]=x
    return out,baseline

def paired_cards(data,headers):
    """Use existing official validators; isolate duplicate/invalid rows."""
    from jra_prerace_ledger import audit as audit_card
    from jra_intake import audit as audit_result
    card_rows=data["RI3_JRA_PRERACE"]
    result_rows=data["RI3_JRA_RESULTS"]
    cf=Counter(r[0] for r in card_rows if r)
    rf=Counter(r[0] for r in result_rows if r)
    results={r[0]:r for r in result_rows if r and rf[r[0]]==1}
    pairs=[]; reject=Counter()
    for before in card_rows:
        try:
            key=before[0]
            if cf[key]!=1 or rf[key]>1: raise ValueError("DUPLICATE")
            if key not in results: raise ValueError("NO_RESULT")
            after=results[key]
            audit_card([headers["RI3_JRA_PRERACE"],before])
            audit_result([headers["RI3_JRA_RESULTS"],after])
            p=json.loads(before[7]); f=json.loads(after[7])
            card=p["card"]; t=p["timing"]
            observed=stamp(before[6]); checked=stamp(t["checked_at"])
            post=stamp(t["scheduled_post_at"]); result_at=stamp(after[6])
            day=date.fromisoformat(before[1])
            if not (p["usage"] in ("PRERACE_PRIOR_DAY_ONLY","PRERACE_SAME_DAY_SCHEDULED_POST")
                    and t["time_gate"]=="PASS_SCHEDULED_POST_ONLY"
                    and stamp(t["observed_started_at"])<=observed==stamp(t["observed_completed_at"])<=checked<post<result_at
                    and post.astimezone(JST).date()==day):
                raise ValueError("TIME_OR_USAGE")
            features,base=feature_rows(card,observed,day)
            ranks=outcome(card,f)
            if ranks is None or set(features)!=set(ranks): raise ValueError("FIELD_MISMATCH")
            if 1 not in ranks.values(): raise ValueError("NO_WINNER")
            pairs.append({"key":key,"day":day,"checked":checked,"result_at":result_at,
                "features":features,"baseline":base,"outcomes":ranks,
                "card_hash":before[8],"result_hash":after[8]})
        except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:
            code=str(exc)
            reject[code if code in ("DUPLICATE","NO_RESULT","TIME_OR_USAGE","FIELD_MISMATCH","NO_WINNER") else "INVALID_SOURCE"]+=1
    return sorted(pairs,key=lambda p:(p["day"],p["key"])),dict(reject)

def fit(pairs):
    """Batch logistic gradient learning; all ranked runners with observed features."""
    rows=[(x,int(p["outcomes"][n]<=3)) for p in pairs for n,x in p["features"].items()
          if x and p["outcomes"][n] is not None]
    if not rows or len({y for _,y in rows})!=2:return None
    keys=sorted({k for x,_ in rows for k in x})
    weights=dict.fromkeys(keys,0.0)
    positive=sum(y for _,y in rows); n=len(rows)
    bias=log(positive/(n-positive))
    # Fixed optimizer settings, not fixed factor weights. No test-label tuning.
    for _ in range(100):
        g=dict.fromkeys(keys,0.0); gb=0.0
        for x,y in rows:
            error=sigmoid(bias+sum(weights[k]*v for k,v in x.items()))-y
            gb+=error
            for k,v in x.items():g[k]+=error*v
        bias-=0.8*gb/n
        for k in keys:weights[k]-=0.8*(g[k]/n+0.003*weights[k])
    return {"bias":round(bias,10),"weights":{k:round(v,10) for k,v in weights.items()},
            "training_races":len(pairs),"training_runners":n,"training_podium":positive}

def scores(model,features):
    """Return a score only if at least one learned, observed feature is present."""
    w=model["weights"]
    return {n:round(sigmoid(model["bias"]+sum(w[k]*v for k,v in x.items() if k in w)),10)
            if any(k in w for k in x) else None for n,x in features.items()}

def joint_podium(scores, outcomes):
    """Expected joint podium hit under uniform selection among cutoff ties."""
    pool = {n:v for n,v in scores.items() if v is not None}
    if len(pool)<2 or any(outcomes.get(n) is None for n in pool):
        return None
    cutoff=sorted(pool.values(),reverse=True)[1]
    fixed=[n for n,v in pool.items() if v>cutoff]
    tied=[n for n,v in pool.items() if v==cutoff]
    need=2-len(fixed)
    from math import comb
    good=sum(outcomes[n]<=3 for n in tied)
    if any(outcomes[n]>3 for n in fixed) or good<need:
        return Fraction(0)
    return Fraction(comb(good,need),comb(len(tied),need))

def evaluate(model,pairs):
    stat={"races":len(pairs),"declared":0,"model_scored":0,"baseline_scored":0,
          "common_scored":0,"model_full_field_races":0,"model_brier_n":0,"model_brier":None}
    joint={"races":0,"learned":Fraction(0),"baseline":Fraction(0)}
    brier=0.0
    comparison={str(k):{"races":0,"learned_winner":Fraction(0),"baseline_winner":Fraction(0),
        "learned_podium":Fraction(0),"baseline_podium":Fraction(0),"better":0,"tied":0,"worse":0}
        for k in (1,3)}
    all_model={str(k):{"races":0,"winner":Fraction(0),"podium":Fraction(0)} for k in (1,3)}
    for p in pairs:
        pred=scores(model,p["features"]); base=p["baseline"]
        common={n for n in pred if pred[n] is not None and base[n] is not None}
        ja=joint_podium({n:pred[n] for n in common},p["outcomes"])
        jb=joint_podium({n:base[n] for n in common},p["outcomes"])
        if ja is not None and jb is not None:
            joint["races"]+=1
            joint["learned"]+=ja
            joint["baseline"]+=jb
        stat["declared"]+=len(pred)
        stat["model_scored"]+=sum(v is not None for v in pred.values())
        stat["baseline_scored"]+=sum(v is not None for v in base.values())
        stat["common_scored"]+=len(common)
        stat["model_full_field_races"]+=int(all(v is not None for v in pred.values()))
        for n,v in pred.items():
            if v is not None and p["outcomes"][n] is not None:
                brier+=(v-int(p["outcomes"][n]<=3))**2
                stat["model_brier_n"]+=1
        for k in (1,3):
            full=evaluate_observed_top_k(pred,p["outcomes"],k=k)
            if full["winner_probability"] is not None and full["expected_podium_members"] is not None:
                v=all_model[str(k)];v["races"]+=1
                v["winner"]+=full["winner_probability"];v["podium"]+=full["expected_podium_members"]
            a=evaluate_observed_top_k({n:pred[n] if n in common else None for n in pred},p["outcomes"],k=k)
            b=evaluate_observed_top_k({n:base[n] if n in common else None for n in pred},p["outcomes"],k=k)
            if a["winner_probability"] is None or b["winner_probability"] is None or a["expected_podium_members"] is None or b["expected_podium_members"] is None:continue
            v=comparison[str(k)];v["races"]+=1
            for tag,val in (("learned",a),("baseline",b)):
                v[tag+"_winner"]+=val["winner_probability"]
                v[tag+"_podium"]+=val["expected_podium_members"]
            delta=a["expected_podium_members"]-b["expected_podium_members"]
            v["better" if delta>0 else "worse" if delta<0 else "tied"]+=1
    if stat["model_brier_n"]:stat["model_brier"]=round(brier/stat["model_brier_n"],6)
    def clean(d):return {k:{n:round(float(v),7) if isinstance(v,Fraction) else v for n,v in x.items()} for k,x in d.items()}
    return {**stat,"joint_podium_common_pool":clean({"2":joint})["2"],"paired_common_pool":clean(comparison),"all_model_pool":clean(all_model)}

def reference_sets(context):
    """Use complete content-addressed research as feature-definition references only.
    Full-window observed rates cannot serve as historical training parameters.
    """
    output={}
    for f in FEATURE_RESEARCH:
        b=baseline_for(context,f,date.max)
        if b:
            _,digest,groups,count,period=b
            output[f]={"source_window":period,"source_sha256":digest,
                "record_ids":sorted({rid for rid,_ in groups.values()}),"partitions":count,
                "use":"FEATURE_DEFINITION_ONLY_NO_FULL_WINDOW_OUTCOME_RATES"}
    return output

def record(detail,title,observed_at,source_url,period,sample):
    evidence=canonical(detail)
    rid="RI3-RESEARCH-"+hashlib.sha256(("RI3-learned-card-v1|"+evidence).encode()).hexdigest()
    row=[rid,observed_at,"",title,"保存済み研究を特徴定義に使い、以前の確定結果から重みを学習",
         evidence,"時系列事後学習・検証候補、実予想承認なし","独立期間の再検証と発走前の適用確認",
         source_url,period,sample,"実予想・固定評価への採用は別途受入",rid]
    if any(len(str(x).encode("utf-16-le"))//2>45000 for x in row):raise ValueError("model record too large")
    return row

def model_records(data,headers,context,*,observed_at,source_url):
    pairs,reject=paired_cards(data,headers)
    refs=reference_sets(context)
    days=sorted({p["day"] for p in pairs})
    status={"paired_races":len(pairs),"exclusions":reject,"research_reference_families":len(refs),
        "nar_qualified_model_races":0,"nar_reason":"No certified timed card adapter; owner receipt is retrospective only."}
    if len(days)<2 or not refs:return [],{**status,"state":"INSUFFICIENT_TIMED_DATA_OR_RESEARCH"}
    # Chronological date split fixed before fitting, with observed-time exclusion.
    cutoff=days[len(days)//2]
    test=[p for p in pairs if p["day"]>=cutoff]
    earliest=min(p["checked"] for p in test)
    earlier=[p for p in pairs if p["day"]<cutoff]
    train=[p for p in earlier if p["result_at"]<earliest]
    extended,comparison=compare_extension(train,test)
    trained=fit(selected_pairs(train,extended))
    if not trained:return [],{**status,"state":"NO_ELIGIBLE_TRAINING_LABELS"}
    metrics=evaluate(trained,selected_pairs(test,extended))
    source_hash=hashlib.sha256(canonical([[p["key"],p["card_hash"],p["result_hash"]] for p in pairs]).encode()).hexdigest()
    period=days[0].isoformat()+"/"+days[-1].isoformat()
    common={"schema":VERSION,"source_sha256":source_hash,"source_window":period,"references":refs,
        "training_window":[train[0]["day"].isoformat(),train[-1]["day"].isoformat()],
        "test_window":[test[0]["day"].isoformat(),test[-1]["day"].isoformat()],
        "training_label_cutoff":earliest.isoformat(),"prior_races_not_observed_at_cutoff":len(earlier)-len(train),
        "coverage":status,"contextual_extension_comparison":comparison,"model_type":"L2 logistic podium probability, 100 batch steps; no test tuning",
        "prediction_authorized":False,"fixed_weight_authorized":False,"actual_prediction_reuse":False,
        "method":"Saved research defines experimental features only; full-window rates never enter fitted model. Temporal split is retrospective feature-hypothesis evaluation, not an actual historical forecast. Unknown features absent; fair baseline uses same observed pool. NAR limited receipts excluded."}
    training_summary={k:v for k,v in trained.items() if k!="weights"}
    validation=record({**common,"kind":"chronological_validation","train":training_summary,
        "test":metrics,"feature_count":len(trained["weights"])},"AI評価モデル・時系列学習検証",observed_at,source_url,period,
        f"学習{len(train)}R／検証{len(test)}R")
    # Refit a separate candidate on all timed eligible outcomes available now.
    # Its future validation must not reuse the just-fitted dates.
    available=[p for p in pairs if p["result_at"]<stamp(observed_at)]
    candidate=fit(selected_pairs(available,extended))
    rows=[validation]
    if candidate:
        coefficients=list(candidate["weights"].items())
        parts=[]; part=[]; size=0
        for item in coefficients:
            n=len(canonical(item).encode("utf-16-le"))//2+1
            if part and size+n>18000:parts.append(part);part=[];size=0
            part.append(item);size+=n
        if part:parts.append(part)
        for i,part in enumerate(parts,1):
            detail={**common,"kind":"refitted_candidate","validation_record":validation[0],
                "candidate_training_races":candidate["training_races"],"candidate_training_runners":candidate["training_runners"],
                "candidate_training_podium":candidate["training_podium"],"last_training_result_observed_at":max(p["result_at"] for p in available).isoformat(),
                "bias":candidate["bias"],"partition":i,"partition_count":len(parts),
                "total_coefficients":len(coefficients),"coefficients":part,
                "usage":"PRIVATE_CANDIDATE_REQUIRES_NEW_INDEPENDENT_VALIDATION"}
            rows.append(record(detail,f"AI評価モデル・学習済み候補 ({i}/{len(parts)})",observed_at,source_url,period,
                f"{candidate['training_races']}R／{candidate['training_runners']}走"))
    return rows,{**status,"state":"TRAINED_AND_REPLAYED","training_races":len(train),
        "training_runners":trained["training_runners"],"test_races":len(test),
        "test_declared":metrics["declared"],"reference_count":sum(len(v["record_ids"]) for v in refs.values()),
        "candidate_races":candidate["training_races"] if candidate else 0,
        "candidate_runners":candidate["training_runners"] if candidate else 0,
        "test_metrics":metrics}


# These are published race attributes, not the target race's outcome or
# cumulative result snapshot. The same extractor accepts a future card.
NAR_FIELDS={"age":"齢","sex":"性","frame":"枠番","carried_weight":"負担重量",
    "sire":"父馬名","damsire":"母父馬名","jockey":"騎手名","trainer":"調教師"}

def nar_features(card, result=None, race=None):
    from full_history_foundation import norm
    from decimal import Decimal, InvalidOperation
    result=result or {}
    x={}
    for factor,field in NAR_FIELDS.items():
        values=set()
        for src in (card,result):
            v=norm(src.get(field))
            if not v or v in ("-","―","不明","未掲載","未登録","0"):continue
            if factor in ("age","frame","carried_weight"):
                try:
                    d=Decimal(v)
                    if not d.is_finite() or d<=0:continue
                    v=format(d.normalize(),"f")
                except InvalidOperation:continue
            values.add(v)
        # Conflicts postpone only this attribute, never other fields or runners.
        if len(values)==1:x[factor+"="+next(iter(values))]=1.0
    race=race or {}
    x.update(contextual_features(x,race.get("競馬場"),race.get("距離"),race.get("芝ダート区分")))
    return x

def nar_model_records(records,context,*,observed_at,source_url):
    from collections import defaultdict
    races=defaultdict(list)
    for r in records.values():
        if r["domain"]=="NAR":races[r["race_id"]].append(r)
    pairs=[]; reject=Counter(); received=0; source_runners=0
    for key,rs in sorted(races.items()):
        try:day=date.fromisoformat(rs[0]["date"])
        except (ValueError,KeyError,TypeError):reject["INVALID_DATE"]+=1;continue
        features={}; ranks={}; hashes=set()
        for r in rs:
            raw=r["raw"].get("csv",{})
            receipt=r.get("received_retrospective") or {}
            card=receipt.get("raw",{})
            n=r["number"]
            if card:received+=1;hashes.add(receipt.get("source_hash",""))
            if raw:source_runners+=1
            features[n]=nar_features(card,raw,r.get("race_metadata"))
            ranks[n]=r.get("finish")
            hashes.add(r.get("source_hash") or "")
        if len(features)!=len(rs) or 1 not in ranks.values():
            reject["NO_COMPLETE_WINNER_OR_FIELD"]+=1;continue
        pairs.append({"key":key,"day":day,"features":features,"outcomes":ranks,
            "baseline":{n:Fraction(0) if x else None for n,x in features.items()},"hashes":sorted(hashes)})
    pairs.sort(key=lambda p:(p["day"],p["key"]))
    days=sorted({p["day"] for p in pairs})
    refs={}
    for f in ("sire_distance_band","damsire_distance_band","sex_carried_weight"):
        b=baseline_for(context,f,date.max)
        if b:
            _,digest,groups,count,period=b
            refs[f]={"source_window":period,"source_sha256":digest,
                "record_ids":sorted({rid for rid,_ in groups.values()}),"partitions":count,
                "use":"FEATURE_DEFINITION_ONLY_NO_FULL_WINDOW_OUTCOME_RATES"}
    status={"source_races":len(races),"paired_races":len(pairs),"result_csv_runners":source_runners,
        "same_race_receipt_runners":received,"exclusions":dict(reject),"research_reference_families":len(refs)}
    if len(days)<2:return [],{**status,"state":"INSUFFICIENT_DATED_RESULTS"}
    cutoff=days[len(days)//2]
    train=[p for p in pairs if p["day"]<cutoff]
    test=[p for p in pairs if p["day"]>=cutoff]
    extended,comparison=compare_extension(train,test)
    trained=fit(selected_pairs(train,extended))
    if not trained:return [],{**status,"state":"NO_ELIGIBLE_TRAINING_LABELS"}
    metrics=evaluate(trained,selected_pairs(test,extended))
    source_hash=hashlib.sha256(canonical([[p["key"],p["hashes"]] for p in pairs]).encode()).hexdigest()
    period=days[0].isoformat()+"/"+days[-1].isoformat()
    common={"schema":"ri3.retrospective-nar-logistic-podium.v1","source_sha256":source_hash,
        "source_window":period,"references":refs,"training_window":[train[0]["day"].isoformat(),train[-1]["day"].isoformat()],
        "test_window":[test[0]["day"].isoformat(),test[-1]["day"].isoformat()],"coverage":status,
        "contextual_extension_comparison":comparison,"model_type":"Same L2 logistic podium learner as JRA, 100 batch steps",
        "prediction_authorized":False,"actual_prediction_reuse":False,"fixed_weight_authorized":False,
        "method":"Date-disjoint retrospective learning using only explicitly allowed published race attributes, matching owner receipt when available, otherwise official results. Observation-before-start not required for retrospective learning; not historical forecast evidence. Current finish is target only; outcome, timing, odds, corners, cumulative performance snapshots never inputs. Baseline is uniform on identical scored pool."}
    validation=record({**common,"kind":"chronological_validation",
        "train":{k:v for k,v in trained.items() if k!="weights"},"test":metrics,
        "feature_count":len(trained["weights"])},"NAR AI評価モデル・時系列事後学習検証",observed_at,source_url,period,
        f"学習{len(train)}R／検証{len(test)}R")
    candidate=fit(selected_pairs(pairs,extended))
    rows=[validation]
    if candidate:
        coefficients=list(candidate["weights"].items())
        parts=[];part=[];size=0
        for item in coefficients:
            n=len(canonical(item).encode("utf-16-le"))//2+1
            if part and size+n>18000:parts.append(part);part=[];size=0
            part.append(item);size+=n
        if part:parts.append(part)
        for i,part in enumerate(parts,1):
            detail={**common,"kind":"refitted_candidate","validation_record":validation[0],
                "candidate_training_races":candidate["training_races"],"candidate_training_runners":candidate["training_runners"],
                "candidate_training_podium":candidate["training_podium"],"bias":candidate["bias"],
                "partition":i,"partition_count":len(parts),"total_coefficients":len(coefficients),"coefficients":part,
                "usage":"PRIVATE_RETROSPECTIVE_CANDIDATE_REQUIRES_NEW_VALIDATION"}
            rows.append(record(detail,f"NAR AI評価モデル・学習済み候補 ({i}/{len(parts)})",observed_at,source_url,period,
                f"{candidate['training_races']}R／{candidate['training_runners']}走"))
    return rows,{**status,"state":"TRAINED_AND_REPLAYED","training_races":len(train),
        "training_runners":trained["training_runners"],"test_races":len(test),"test_declared":metrics["declared"],
        "candidate_races":candidate["training_races"] if candidate else 0,
        "candidate_runners":candidate["training_runners"] if candidate else 0,"test_metrics":metrics}


def card_form_ablation(records, context, *, observed_at, source_url):
    """Same observed pool, date-disjoint retrospective incremental value.
    No coefficient is emitted as a live candidate; receipt timing is not assumed.
    """
    from collections import defaultdict
    from full_history_metrics import card_rate_labels
    factors=("card_career_band","card_course_band","card_distance_band")
    grouped=defaultdict(list)
    for r in records.values():
        grouped[(r["domain"],r["race_id"])].append(r)
    available=Counter()
    exclusions=Counter()
    pairs=[]
    for (domain,key),rs in sorted(grouped.items()):
        features={}; ranks={}; hashes=set()
        ranked=sum(r.get("finish") is not None for r in rs)
        for r in rs:
            labels=card_rate_labels(r)
            for f in factors:
                if f in labels: available[domain+"_"+f]+=1
            if r.get("finish") is None or not all(f in labels for f in factors):continue
            n=r["number"]
            features[n]={"observed":1.0,**{f+"="+labels[f]:1.0 for f in factors}}
            ranks[n]=r["finish"]
            link=r.get("received_retrospective") or r.get("jra_card_same_race_retrospective") or r.get("jra_card_retrospective") or {}
            hashes.update(str(x) for x in (r.get("source_hash"),link.get("source_hash")) if x)
        if len(features)<3 or 1 not in ranks.values() or len(features)!=ranked:
            exclusions[domain+"_NO_COMPLETE_RANKED_FIELD"]+=1
            continue
        try: day=date.fromisoformat(rs[0]["date"])
        except (ValueError,TypeError,KeyError):
            exclusions[domain+"_INVALID_DATE"]+=1
            continue
        pairs.append({"key":key,"domain":domain,"day":day,"features":features,"outcomes":ranks,
            "baseline":{n:0.0 for n in features},"hashes":sorted(hashes)})
    pairs.sort(key=lambda p:(p["day"],p["key"]))
    days=sorted({p["day"] for p in pairs})
    coverage={"available":dict(available),"exclusions":dict(exclusions),"eligible_races":len(pairs),
        "eligible_runners":sum(len(p["features"]) for p in pairs),
        "eligible_by_domain":dict(Counter(p["domain"] for p in pairs))}
    if len(days)<2:return [],{**coverage,"state":"INSUFFICIENT_DATES"}
    refs={}
    for f in (*factors,"card_course_distance_band"):
        b=baseline_for(context,f,date.max)
        if b:
            _,digest,groups,count,period=b
            refs[f]={"source_window":period,"source_sha256":digest,
                "record_ids":sorted({rid for rid,_ in groups.values()}),"partitions":count,
                "use":"FEATURE_DEFINITION_ONLY_NO_FULL_WINDOW_OUTCOME_RATES"}
    cutoff=days[len(days)//2]
    train=[p for p in pairs if p["day"]<cutoff]
    test=[p for p in pairs if p["day"]>=cutoff]
    def career(p):
        return {**p,"features":{n:{k:v for k,v in x.items() if k=="observed" or k.startswith(factors[0]+"=")}
                                for n,x in p["features"].items()}}
    base=fit([career(p) for p in train])
    extended=fit(train)
    if not base or not extended:return [],{**coverage,"state":"NO_TRAINING_LABELS"}
    same_test=[{**p,"baseline":scores(base,career(p)["features"])} for p in test]
    # The explicit constant preserves scoreability on unseen categorical levels.
    metrics=evaluate(extended,same_test)
    base_metrics=evaluate(base,[career(p) for p in test])
    period=days[0].isoformat()+"/"+days[-1].isoformat()
    detail={"schema":"ri3.common-card-form-ablation.v1","kind":"retrospective_feature_ablation",
        "source_sha256":hashlib.sha256(canonical([[p["key"],p["hashes"],p["features"],p["outcomes"]] for p in pairs]).encode()).hexdigest(),
        "source_window":period,"training_window":[train[0]["day"].isoformat(),train[-1]["day"].isoformat()],
        "test_window":[test[0]["day"].isoformat(),test[-1]["day"].isoformat()],
        "coverage":coverage,"references":refs,"baseline":"career band only","extended":"career + venue + venue-distance bands",
        "train_races":len(train),"train_runners":sum(len(p["features"]) for p in train),
        "base_test":base_metrics,"extended_test":metrics,"prediction_authorized":False,
        "fixed_weight_authorized":False,"actual_prediction_reuse":False,
        "method":"Date-disjoint held-out retrospective comparison; exact same ranked field; source card bands only, no outcome inputs; no result CSV cumulative fields; outcome is target only. Shared learner; missing factors excluded, no inferred counts. Timing of receipt not proved; no historical forecast claim. Held-out sample uncertainty and condition dependence remain."}
    row=record(detail,"出走情報・通算対競馬場距離適性の時系列増分検証",observed_at,source_url,period,
        f"学習{len(train)}R／検証{len(test)}R")
    return [row],{**coverage,"state":"REPLAYED","training_races":len(train),"test_races":len(test),
        "reference_families":len(refs),"base_test":base_metrics,"extended_test":metrics}

def restore_candidate(rows, validation_id):
    """Restore a saved research candidate, not a live forecast authorization."""
    from math import isfinite
    parts={}
    validation=None
    for row in rows:
        if len(row)<13 or not isinstance(row[5],str): continue
        try: d=json.loads(row[5])
        except (ValueError,TypeError): continue
        if not isinstance(d,dict): continue
        if row[0]!=validation_id and d.get("validation_record")!=validation_id: continue
        expected="RI3-RESEARCH-"+hashlib.sha256(("RI3-learned-card-v1|"+canonical(d)).encode()).hexdigest()
        if row[0]!=expected or row[12]!=expected: raise ValueError("candidate digest mismatch")
        if row[0]==validation_id and d.get("kind")=="chronological_validation":
            validation=d
        elif d.get("kind")=="refitted_candidate":
            i=d["partition"]
            if i in parts and parts[i][1]!=d: raise ValueError("conflicting partition")
            parts[i]=(row[0],d)
    if not validation or not parts: raise ValueError("missing candidate or validation")
    first=parts[min(parts)][1]
    count=first["partition_count"]
    if set(parts)!=set(range(1,count+1)): raise ValueError("incomplete candidate")
    shared={k:v for k,v in first.items() if k not in ("partition","coefficients")}
    for k in ("schema","source_sha256","source_window"):
        if first[k]!=validation[k]: raise ValueError("validation mismatch")
    weights={}
    for _,d in parts.values():
        if {k:v for k,v in d.items() if k not in ("partition","coefficients")}!=shared: raise ValueError("inconsistent candidate")
        for k,v in d["coefficients"]:
            if k in weights or not isinstance(k,str) or not isinstance(v,(int,float)) or not isfinite(v): raise ValueError("invalid coefficient")
            weights[k]=v
    if len(weights)!=first["total_coefficients"] or not isfinite(first["bias"]): raise ValueError("invalid model")
    return {"weights":weights,"bias":first["bias"],"schema":first["schema"],
        "research_ids":[validation_id]+[parts[i][0] for i in sorted(parts)],
        "prediction_authorized":False}

def model_explanation(model,features,score):
    """Exact additive log-odds decomposition, grouped by observed factor.
    These are fitted associations, not causal explanations or calibrated certainty.
    """
    groups={}
    for feature,value in features.items():
        if feature not in model["weights"]:continue
        name=feature.removeprefix("ext:")
        if "|" in name:
            context,factor=name.split("|",1)
            family=context.split("=",1)[0]+"×"+factor.split("=",1)[0]
        else:family=name.split("=",1)[0]
        groups[family]=groups.get(family,0.0)+model["weights"][feature]*value
    return {"schema":"ri3.model-factor-evidence.v1","bias_logit":model["bias"],
            "factor_logit":{k:round(v,10) for k,v in sorted(groups.items())},
            "score":score,"meaning":"FITTED_LOG_ODDS_ASSOCIATION_NOT_CAUSAL"}

def score_saved_card(rows, validation_id, domain, card, observed, target_day):
    """Experimental pre-race feature scoring, with no result input or fixed weights."""
    model=restore_candidate(rows,validation_id)
    validation=next(r for r in rows if r[0]==validation_id)
    detail=json.loads(validation[5])
    if date.fromisoformat(detail["source_window"].split("/")[-1])>=target_day:
        raise ValueError("candidate includes target day or later")
    if stamp(validation[1])>observed:
        raise ValueError("candidate not available at scoring time")
    if domain=="JRA" and model["schema"]==VERSION:
        features,_=feature_rows(card,observed,target_day)
    elif domain=="NAR" and model["schema"]=="ri3.retrospective-nar-logistic-podium.v1":
        features={}
        for h in card["runners"]:
            n=int(h["馬番"])
            if n in features: raise ValueError("duplicate runner")
            # Preserve the declared roster, but never score a known cancelled runner.
            features[n]={} if str(h.get("着差","")).strip()=="出走取消" else nar_features(h,race=card.get("race"))
    else:
        raise ValueError("domain/model mismatch")
    values=scores(model,features)
    return {"scores":values,"evaluation_explanations":{n:model_explanation(model,x,values[n]) for n,x in features.items()},"matched_features":{n:sum(k in model["weights"] for k in x) for n,x in features.items()},
        "research_ids":model["research_ids"],"scored_runners":sum(v is not None for v in values.values()),
        "declared_runners":len(features),"prediction_authorized":False,
        "usage":"EXPERIMENTAL_CARD_SCORE_NOT_FORMAL_FORECAST"}

def score_saved_cards(rows, cards, observed):
    """Select latest eligible saved model per domain/day; isolate local card failures."""
    candidates=[]
    for row in rows:
        try:
            d=json.loads(row[5])
            if d.get("kind")!="chronological_validation": continue
            end=date.fromisoformat(d["source_window"].split("/")[-1])
            saved=stamp(row[1])
            if saved<=observed:
                candidates.append((end,saved,row[0],d["schema"]))
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            continue
    results={}
    for domain,key,day,card in cards:
        schema=VERSION if domain=="JRA" else "ri3.retrospective-nar-logistic-podium.v1"
        eligible=sorted((x for x in candidates if x[0]<day and x[3]==schema),reverse=True)
        if not eligible:
            results[key]={"state":"NO_ELIGIBLE_MODEL"}
            continue
        try:
            results[key]={"state":"SCORED",**score_saved_card(rows,eligible[0][2],domain,card,observed,day)}
        except (ValueError,KeyError,TypeError) as exc:
            results[key]={"state":"CARD_OR_MODEL_INVALID","error_type":type(exc).__name__}
    return results

def prediction_handoff(scored):
    """Private ranked model evidence, not a comprehensive forecast."""
    if scored.get("state")!="SCORED":
        return {"state":"NO_MODEL_EVIDENCE"}
    values=scored["scores"]
    ranked=sorted(((n,v) for n,v in values.items() if v is not None),
                  key=lambda x:(-x[1],x[0]))
    return {"state":"MODEL_EVIDENCE_READY","ranked":ranked,
            "research_ids":scored["research_ids"],
            "matched_features":scored["matched_features"],
            "full_field":len(ranked)==scored["declared_runners"],
            "prediction_authorized":False}

def standard_ticket_candidates(marks):
    """Generate standard combinations from externally determined marks, not model ranks."""
    from itertools import permutations
    if len(marks)<5 or len(set(marks))!=len(marks):
        raise ValueError("five or more distinct marked runners required")
    a,b,*others=marks
    return {"trio":[tuple(sorted((a,b,n))) for n in others],
            "trifecta":[p for n in others[:3] for p in permutations((a,b,n))]}

def self_test():
    synthetic={}
    for day in ("2026-01-01","2026-01-02"):
        for n in range(1,5):
            card={"全成績":"1-1-1-1","当競馬場成績":"1-1-1-0" if n<=3 else "0-0-0-3","うち当距離成績":"1-1-1-0" if n<=3 else "0-0-0-3"}
            synthetic[(day,n)]={"domain":"NAR","race_id":day,"date":day,"number":n,"finish":n,
                "received_retrospective":{"usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY","prediction_authorized":False,"raw":card}}
    form_rows,form_status=card_form_ablation(synthetic,{},observed_at="2026-01-03T00:00:00+09:00",source_url="")
    assert len(form_rows)==1 and form_status["training_races"]==form_status["test_races"]==1
    assert form_status["extended_test"]["common_scored"]==4
    assert not json.loads(form_rows[0][5])["prediction_authorized"]
    tickets=standard_ticket_candidates([1,2,3,4,5,6])
    assert len(set(tickets['trio']))==4 and len(set(tickets['trifecta']))==18
    assert all(1 in t and 2 in t for t in tickets['trifecta'])
    from datetime import datetime
    common_nar={"schema":"ri3.retrospective-nar-logistic-podium.v1","source_sha256":"synthetic","source_window":"2026-01-01/2026-01-02"}
    vn=record({**common_nar,"kind":"chronological_validation"},"test","2026-01-03T00:00:00+09:00","","","")
    cn=record({**common_nar,"kind":"refitted_candidate","validation_record":vn[0],"partition":1,"partition_count":1,"total_coefficients":1,"coefficients":[["sex=牡",1.0]],"bias":0.0},"test","2026-01-03T00:00:00+09:00","","","")
    card={"runners":[{"馬番":"1","性":"牡","着順":"9"},{"馬番":"2","性":"牝"}]}
    result=score_saved_card([vn,cn],vn[0],"NAR",card,datetime.fromisoformat("2026-01-04T00:00:00+09:00"),date(2026,1,4))
    assert result["scores"][1]>0.5 and result["scores"][2] is None
    assert result["scored_runners"]==1 and not result["prediction_authorized"]
    ex=result["evaluation_explanations"][1]
    assert ex["factor_logit"]=={"sex":1.0} and round(sigmoid(ex["bias_logit"]+sum(ex["factor_logit"].values())),10)==result["scores"][1]
    assert result["evaluation_explanations"][2]["factor_logit"]=={}
    cancelled={"runners":[{"馬番":"1","性":"牡","着差":"出走取消"},{"馬番":"2","性":"牡"}]}
    cancelled_result=score_saved_card([vn,cn],vn[0],"NAR",cancelled,datetime.fromisoformat("2026-01-04T00:00:00+09:00"),date(2026,1,4))
    assert cancelled_result["declared_runners"]==2 and cancelled_result["scores"][1] is None and cancelled_result["scores"][2]>0.5
    batch=score_saved_cards([vn,cn],[("NAR","future",date(2026,1,4),card),("NAR","past",date(2026,1,2),card)],datetime.fromisoformat("2026-01-04T00:00:00+09:00"))
    assert batch["future"]["state"]=="SCORED" and batch["past"]["state"]=="NO_ELIGIBLE_MODEL"

    common={"schema":VERSION,"source_sha256":"synthetic","source_window":"2026-01-01/2026-01-02"}
    v=record({**common,"kind":"chronological_validation"},"test","","","","")
    c=record({**common,"kind":"refitted_candidate","validation_record":v[0],"partition":1,"partition_count":1,"total_coefficients":1,"coefficients":[["x",1.0]],"bias":0.0},"test","","","","")
    restored=restore_candidate([v,c],v[0])
    assert scores(restored,{1:{"x":1},2:{"x":0}})[1]>0.5
    assert restored["research_ids"]==[v[0],c[0]]
    try: restore_candidate([v],v[0])
    except ValueError: pass
    else: raise AssertionError("missing candidate accepted")

    assert joint_podium({1:1,2:1,3:1},{1:1,2:2,3:4}) == Fraction(1,3)
    assert joint_podium({1:2,2:1,3:1},{1:1,2:2,3:4}) == Fraction(1,2)
    assert joint_podium({1:2,2:1},{1:1,2:None}) is None
    assert nar_features({"齢":"4","父馬名":"TEST","着順":"1","全成績":"4-0-0-0","人気":"1"},{"齢":"5","性":"牡"})=={"sire=TEST":1.0,"sex=牡":1.0}
    assert "ext:venue=帯広ば|sex=牡" in nar_features({"性":"牡","着順":"1"},race={"競馬場":"帯広ば","距離":"200"})
    ext=jra_card_extension({"jockey_cell_text":"牡4/黒鹿 55.0kg ▲河原田 菜々"},{"track":"中京","course_text":"コース:1,400メートル(芝・左)"},{"frame=1":1.0})
    assert ext["ext:age=4"]==1 and ext["ext:carried_weight=55"]==1 and ext["ext:distance=1400|jockey=河原田菜々"]==1
    p={"features":{1:{"x":1.0},2:{"x":0.0},3:{"new":1.0},4:{}},
       "outcomes":{1:1,2:4,3:2,4:5},"baseline":{1:Fraction(1),2:Fraction(1,4),3:Fraction(1,2),4:None}}
    trained=fit([p])
    assert trained and trained["training_runners"]==3 and scores(trained,p["features"])[4] is None
    assert scores(trained,p["features"])[1]>scores(trained,p["features"])[2]
    assert evaluate(trained,[p])["paired_common_pool"]["3"]["races"]==1
    accepted,comparison=compare_extension([p],[p])
    assert not accepted and comparison["same_pool_runners"]==3
    changed={**p,"outcomes":{1:4,2:1,3:2,4:5}}
    assert scores(trained,p["features"])==scores(trained,changed["features"])

if __name__=="__main__":self_test()
