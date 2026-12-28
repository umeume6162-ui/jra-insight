"""Evaluate pre-registered JRA research rankings without reranking or writing data.

Input: frozen JSON from the private research ledger, current official card and
result row arrays including headers. Output: aggregate metrics only.
This is a research experiment, not a total-model forecast or betting record.
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from jra_research_replay import (
    MODELS, stamp, outcome, empty_metrics, add_metrics, empty_pairs, add_pairs,
)

SCHEMA = "RI3_JRA_PROSPECTIVE_RESEARCH_V1"
USAGE = "PROSPECTIVE_BASELINE_EXPERIMENT_ONLY"
SURFACES = ("TURF", "DIRT", "OBSTACLE", "UNKNOWN")


def index_rows(rows):
    out = {}
    for row in rows:
        if not row or row[0] == "race_id":
            continue
        if len(row) != 9 or row[0] in out:
            raise ValueError("invalid or duplicate ledger row")
        out[row[0]] = row
    return out


def checked_payload(row):
    if not isinstance(row[7], str) or hashlib.sha256(row[7].encode()).hexdigest() != row[8]:
        raise ValueError("payload hash mismatch")
    return json.loads(row[7])


def evaluate(frozen, card_rows, result_rows):
    if frozen.get("schema") != SCHEMA or frozen.get("usage") != USAGE or frozen.get("outcome_accessed") is not False:
        raise ValueError("invalid prospective experiment schema")
    if set(frozen.get("methods", [])) != set(MODELS) or frozen.get("candidate_weight") != "1/4":
        raise ValueError("unexpected model specification")
    frozen_at = stamp(frozen["frozen_at"])
    cards, results = index_rows(card_rows), index_rows(result_rows)
    states = Counter(dict.fromkeys(("NO_KNOWN_FORM", "MISSING_CARD", "CARD_CHANGED",
                                    "MISSING_RESULT", "INVALID_TIME", "IDENTITY_MISMATCH",
                                    "NO_RANKED_WINNER", "EVALUATED"), 0))
    metrics = {name:empty_metrics() for name in MODELS}
    surfaces = {s:{name:empty_metrics() for name in MODELS} for s in SURFACES}
    pairs, surface_pairs = empty_pairs(), {s:empty_pairs() for s in SURFACES}
    seen = set()
    for record in frozen["races"]:
        key, count = record["race_id"], record["declared"]
        if key in seen or not isinstance(count,int) or isinstance(count,bool) or not 1 <= count <= 24:
            raise ValueError("duplicate race or invalid field size")
        seen.add(key)
        if key[:10] != frozen["date"] or record["surface"] not in SURFACES:
            raise ValueError("race period or surface mismatch")
        observed, post = stamp(record["observed"]), stamp(record["post"])
        if not observed <= frozen_at < post:
            raise ValueError("ranking was not frozen before post")
        known = record["known_form"]
        unknown = record["unknown_form_numbers"]
        numbers = set(range(1,count+1))
        if not isinstance(known,int) or len(set(unknown)) != len(unknown) or not set(unknown)<=numbers or known != count-len(unknown):
            raise ValueError("invalid known/missing form accounting")
        if record["state"] == "NO_KNOWN_FORM":
            if known or record.get("rankings"):
                raise ValueError("invalid no-form record")
            states["NO_KNOWN_FORM"] += 1
            continue
        if record["state"] != "FROZEN" or not known or set(record["rankings"]) != set(MODELS):
            raise ValueError("incomplete frozen rankings")
        for ranking in record["rankings"].values():
            if len(ranking)!=count or set(ranking)!=numbers:
                raise ValueError("ranking is not a complete permutation")
        if key not in cards:
            states["MISSING_CARD"] += 1
            continue
        card_row = cards[key]
        try:
            raw = checked_payload(card_row)
            card, timing = raw["card"], raw["timing"]
            if (card_row[8]!=record["payload_sha256"] or stamp(card_row[6])!=observed
                    or card["race_id"]!=key or timing["race_id"]!=key
                    or timing["time_gate"]!="PASS_SCHEDULED_POST_ONLY"
                    or not raw["usage"].startswith("PRERACE_")
                    or stamp(timing["observed_completed_at"])!=observed
                    or stamp(timing["scheduled_post_at"])!=post):
                raise ValueError("card identity")
        except (ValueError,KeyError,TypeError):
            states["CARD_CHANGED"] += 1
            continue
        if key not in results:
            states["MISSING_RESULT"] += 1
            continue
        final_row=results[key]
        try:
            if stamp(final_row[6])<=post:
                states["INVALID_TIME"]+=1
                continue
            final=checked_payload(final_row)
            if final["race"]["レースID"]!=key or final["race"]["開催日"]!=frozen["date"]:
                raise ValueError("result identity")
            ranks=outcome(card,final)
        except (ValueError,KeyError,TypeError):
            ranks=None
        if ranks is None or set(ranks)!=numbers:
            states["IDENTITY_MISMATCH"]+=1
            continue
        if 1 not in ranks.values():
            states["NO_RANKED_WINNER"]+=1
            continue
        states["EVALUATED"]+=1
        one={}
        surface=record["surface"]
        for name, order in record["rankings"].items():
            # Only the frozen order is read; current model functions are never called.
            ranking=[{"horse_number":n,"form_score":None if n in unknown else True} for n in order]
            m=empty_metrics()
            add_metrics(m,ranking,ranks)
            one[name]=m
            for target in (metrics[name],surfaces[surface][name]):
                for k,v in m.items():
                    target[k]+=v
        add_pairs(pairs,one)
        add_pairs(surface_pairs[surface],one)
    if len(seen)!=frozen["totals"]["target_races"]:
        raise ValueError("frozen target count mismatch")
    return {"usage":"PROSPECTIVE_FROZEN_RESEARCH_EVALUATION_ONLY",
            "frozen_at":frozen["frozen_at"],"date":frozen["date"],
            "race_states":dict(states),"models":metrics,"surfaces":surfaces,
            "paired":pairs,"paired_surfaces":surface_pairs}


# Canonical current private Sheets layouts, separate from frozen research JSON.
PREDICTION_HEADER = ["レースID","開催日","競馬場","レース番号","レース名","距離","馬場","分析日時",
    "馬番","馬名","印","展開仮説","評価根拠","不安材料","買い目","点数","判断","情報源URL","検証状態"]
VALIDATION_HEADER = ["レースID","開催日","レース名","馬番","馬名","事前印","着順","通過順位","上がり3F",
    "実際の展開","一致した点","読み違えた点","敗因仮説","改善点","結果出典URL","検証日時"]
NAR_LEDGER_HEADER = ["race_id","race_date","track_code","race_number","runner_count",
                 "source_url","observed_at","payload_json","sha256"]
JRA_LEDGER_HEADER = [*NAR_LEDGER_HEADER[:2],"track",*NAR_LEDGER_HEADER[3:]]

def build_verification_queue(predictions, validations, results, *, snapshot_at):
    """Private common JRA/NAR handoff; never decide an outcome or write a row.

    All inputs are complete current-snapshot rows with headers. Results are
    separated by domain (JRA/NAR). A fingerprint distinguishes row versions
    without inventing a stored or independently proven pre-race prediction ID.
    A:S column Q may carry an explicit stored prediction ID. It is evidence
    of a current label only, not independent proof of a frozen forecast.
    A:P validation rows may lack the prior prediction version. Existing validations require review,
    not automatic replay, overwrite, or a claim of a verified forecast.
    """
    from collections import defaultdict
    from datetime import date
    import re
    from unicodedata import normalize
    snapshot=stamp(snapshot_at)
    def canonical(obj):
        return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    def read(rows,header):
        if not rows or list(rows[0])!=header:
            raise ValueError("unexpected source header")
        for no,row in enumerate(rows[1:],2):
            if not row or not any(row):
                continue
            if len(row)>len(header) or any(v is not None and not isinstance(v,str) for v in row):
                raise ValueError("invalid source row width or cell type")
            yield no,["" if v is None else v for v in row]+[""]*(len(header)-len(row))
    def horse(n,name):
        v=normalize("NFKC",n).strip()
        label=normalize("NFKC",name).strip()
        return (int(v),label) if v.isascii() and v.isdecimal() and 1<=int(v)<=24 and label else None
    def domain_of(key,day):
        if re.fullmatch("NAR\\|"+re.escape(day)+r"\|[0-9]{2}\|[0-9]{2}",key):
            return "NAR"
        if re.fullmatch(re.escape(day)+r"-[A-Z]+-[0-9]{2}",key):
            return "JRA"
        return None
    def day_valid(value):
        try:
            return date.fromisoformat(value).isoformat()==value
        except ValueError:
            return False
    existing=defaultdict(list)
    bad_validation=0
    for no,row in read(validations,VALIDATION_HEADER):
        h=horse(row[3],row[4])
        if not row[0] or not day_valid(row[1]) or not h:
            bad_validation+=1
            continue
        existing[(row[0],row[1],h[0])].append((no,h[1]))
    indexes=defaultdict(list)
    if set(results)!={"JRA","NAR"}:
        raise ValueError("both result domains required")
    for domain,rows in results.items():
        for no,row in read(rows,JRA_LEDGER_HEADER if domain=="JRA" else NAR_LEDGER_HEADER):
            indexes[(domain,row[0])].append((no,row))
    groups=defaultdict(list)
    counts=Counter()
    held=[]
    for no,row in read(predictions,PREDICTION_HEADER):
        counts["prediction_rows"]+=1
        h=horse(row[8],row[9])
        domain=domain_of(row[0],row[1]) if day_valid(row[1]) else None
        try:
            reviewed_at=stamp(row[7])
        except (ValueError,TypeError):
            reviewed_at=None
        if not domain or not h or reviewed_at is None or reviewed_at>snapshot:
            held.append({"source_row":no,"state":"HOLD_IDENTITY_OR_ANALYSIS_TIME"})
            counts["unassigned_prediction_rows"]+=1
            continue
        groups[(domain,row[0],row[1],row[7])].append((no,row,h))
    races=Counter(k[:3] for k in groups)

    def stored_label(row, domain, key, day):
        # Q (判断) starts with the version ID for the current formal task.
        # Recognize the exact race-qualified format, not references embedded
        # later in prose. Absence is allowed for historical rows.
        value=row[16].strip()
        if not value.startswith("RI3-PRED-"):
            return None, "MISSING"
        token=re.split(r"[／/\s]",value,maxsplit=1)[0]
        race_part=("-".join(key.split("|")[2:]) if domain=="NAR"
                   else key[len(day)+1:])
        prefix="RI3-PRED-"+day.replace("-","")+"-"+("NAR-" if domain=="NAR" else "")+race_part+"-"
        if (not token.startswith(prefix) or
                not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*",token[len(prefix):])):
            return None, "MISMATCH"
        return token, "PRESENT"

    labels={}
    uses=defaultdict(set)
    for k,items in groups.items():
        domain,key,day,_=k
        observed=[stored_label(row,domain,key,day) for _,row,_ in items]
        distinct={token for token,state in observed if token}
        if any(state=="MISMATCH" for _,state in observed):
            labels[k]=(None,"HOLD_LABEL_MISMATCH")
        elif not distinct:
            labels[k]=(None,"NO_STORED_LABEL")
        elif len(distinct)!=1 or any(state!="PRESENT" for _,state in observed):
            labels[k]=(None,"HOLD_INCOMPLETE_OR_CONFLICTING_LABEL")
        else:
            labels[k]=(next(iter(distinct)),"CONSISTENT_STORED_LABEL")
        for token in distinct:
            uses[token].add(k)
    entries=[]
    for (domain,key,day,at),items in sorted(groups.items()):
        # Same horse number twice, even identical, is an ambiguous version.
        numbers=Counter(h[0] for _,_,h in items)
        # Include all cells in the snapshot fingerprint, but ignore source row
        # positions for stability under inserted blank rows. Never re-save it
        # as a historical prediction ID.
        ordered=sorted((row for _,row,_ in items),key=canonical)
        fingerprint=hashlib.sha256(canonical(ordered).encode()).hexdigest()
        matching=0
        conflicting=0
        for _,_,h in items:
            matches=existing[(key,day,h[0])]
            if matches:
                if len(matches)==1 and matches[0][1]==h[1]:
                    matching+=1
                else:
                    conflicting+=1
        finals=indexes[(domain,key)]
        final_digest=None
        final_row_number=None
        result_state="MISSING_RESULT"
        matched_result_horses=0
        result_roster_size=None
        if len(finals)>1:
            result_state="DUPLICATE_RESULT"
        elif len(finals)==1:
            no,row=finals[0]
            try:
                payload=checked_payload(row)
                actual_key=(payload.get("race",{}).get("レースID") if domain=="JRA"
                            else payload.get("race_id"))
                if actual_key!=key or row[1]!=day or stamp(row[6])<=stamp(at) or stamp(row[6])>snapshot:
                    raise ValueError("result identity or time")
                final_digest=row[8]
                final_row_number=no
                if payload.get("race_disposition")=="CANCELLED":
                    result_state="CANCELLED_RESULT_REVIEW"
                else:
                    roster={}
                    runners=payload["runners"]
                    if not isinstance(runners,list) or len(runners)!=int(row[4]) or not runners:
                        raise ValueError("result roster size")
                    for runner in runners:
                        h=horse(str(runner.get("馬番") if domain=="JRA" else runner.get("horse_number")),
                                str((runner.get("馬名") if domain=="JRA" else runner.get("horse_name")) or ""))
                        if not h or h[0] in roster:
                            raise ValueError("result roster identity")
                        roster[h[0]]=h[1]
                    result_roster_size=len(roster)
                    matched_result_horses=sum(roster.get(h[0])==h[1] for _,_,h in items)
                    result_state=("RESULT_REFERENCE_AVAILABLE" if matched_result_horses==len(items)
                        else "HOLD_RESULT_RUNNER_IDENTITY")
            except (ValueError,KeyError,TypeError,AttributeError):
                result_state="INVALID_RESULT_REFERENCE"
                final_digest=None
                final_row_number=None
        tentative=any("暫定" in row[18] for _,row,_ in items)
        if any(n>1 for n in numbers.values()):
            state="HOLD_DUPLICATE_PREDICTION_HORSE"
        elif races[(domain,key,day)]>1:
            state="HOLD_MULTIPLE_PREDICTION_VERSIONS"
        elif matching or conflicting:
            state="REVIEW_EXISTING_VALIDATION_VERSION"
        elif result_state!="RESULT_REFERENCE_AVAILABLE":
            state=result_state
        elif tentative:
            state="REVIEW_TENTATIVE_NOT_FIXED"
        else:
            state="REVIEW_FROZEN_PROVENANCE"
        label,label_state=labels[(domain,key,day,at)]
        if label and len(uses[label])!=1:
            label,label_state=None,"HOLD_REUSED_LABEL"
        if label_state.startswith("HOLD_"):
            state="HOLD_PREDICTION_ID_LABEL"
        counts[label_state]+=1
        counts[state]+=1
        entries.append({"domain":domain,"race_id":key,"race_date":day,"analysis_timestamp":at,
            "candidate_fingerprint":fingerprint,"prediction_source_rows":[no for no,_,_ in items],
            "prediction_runner_rows":len(items),"existing_matching_validation_rows":matching,
            "existing_conflicting_validation_rows":conflicting,"result_reference_state":result_state,
            "result_source_row":final_row_number,"result_payload_sha256":final_digest,
            "result_roster_size":result_roster_size,"matched_result_runner_rows":matched_result_horses,
            "tentative_label_present":tentative,"state":state,
            "stored_prediction_id":label,"stored_prediction_id_state":label_state,"independent_frozen_proof":False,
            "verification_authorized":False})
    counts["prediction_versions"]=len(entries)
    counts["invalid_validation_rows"]=bad_validation
    if sum(e["prediction_runner_rows"] for e in entries)+len(held)!=counts["prediction_rows"]:
        raise RuntimeError("prediction row coverage mismatch")
    return {"usage":"PRIVATE_VERIFICATION_HANDOFF_ONLY","snapshot_at":snapshot_at,
            "counts":dict(counts),"entries":entries,"held_prediction_rows":held,
            "writes":0,"verification_authorized":False,"prediction_authorized":False}

def self_test():
    day="2026-12-26";key=day+"-TEST-01"
    observed=day+"T07:00:00+09:00";post=day+"T12:00:00+09:00";now=day+"T08:00:00+09:00"
    runners=[{"horse_number":n,"horse_name":str(n),"horse_id":str(n)} for n in range(1,5)]
    card={"usage":"PRERACE_FIXTURE","card":{"race_id":key,"runners":runners},"timing":{"race_id":key,"time_gate":"PASS_SCHEDULED_POST_ONLY","observed_completed_at":observed,"scheduled_post_at":post}}
    def row(payload,at):
        s=json.dumps(payload)
        return [key,day,"TEST","01","4","",at,s,hashlib.sha256(s.encode()).hexdigest()]
    before=row(card,observed)
    result={"race":{"レースID":key,"開催日":day},"runners":[{"馬番":n,"馬名":str(n),"馬ID":str(n),"着順":str(n)} for n in range(1,5)]}
    after=row(result,day+"T13:00:00+09:00")
    rec={"race_id":key,"state":"FROZEN","declared":4,"known_form":3,"unknown_form_numbers":[4],"surface":"TURF","post":post,"observed":observed,"payload_sha256":before[8],"rankings":{"reciprocal_rank":[1,2,3,4],"distance_25pct":[2,1,3,4],"field_size_25pct":[1,4,2,3]}}
    frozen={"schema":SCHEMA,"usage":USAGE,"outcome_accessed":False,"candidate_weight":"1/4","methods":list(MODELS),"frozen_at":now,"date":day,"totals":{"target_races":1},"races":[rec]}
    r=evaluate(frozen,[before],[after])
    assert r["race_states"]["EVALUATED"]==1
    assert r["models"]["reciprocal_rank"]["top1_winner_hits"]==1
    assert r["models"]["distance_25pct"]["top1_winner_hits"]==0
    assert r["models"]["field_size_25pct"]["top3_podium_members"]==2
    assert r["paired"]["distance_25pct"]["top1_winner_hits"]["worse"]==1
    assert evaluate(frozen,[before],[])["race_states"]["MISSING_RESULT"]==1
    assert evaluate(frozen,[],[after])["race_states"]["MISSING_CARD"]==1
    assert evaluate(frozen,[before],[row(result,observed)])["race_states"]["INVALID_TIME"]==1
    changed=before.copy();changed[8]="wrong"
    assert evaluate(frozen,[changed],[after])["race_states"]["CARD_CHANGED"]==1
    result["runners"][0]["馬ID"]="wrong"
    assert evaluate(frozen,[before],[row(result,day+"T13:00:00+09:00")])["race_states"]["IDENTITY_MISMATCH"]==1
    for invalid in (dict(frozen,frozen_at=post),dict(frozen,races=[dict(rec,rankings={**rec["rankings"],"reciprocal_rank":[1,1,2,3]})])):
        try:
            evaluate(invalid,[before],[after])
            raise AssertionError("invalid prospective record accepted")
        except ValueError:
            pass
    # Synthetic current A:S and A:P sheets; no actual forecast or results.
    before=day+"T08:00:00+09:00"; now=day+"T18:00:00+09:00"
    jkey=day+"-TEST-01"; nkey="NAR|"+day+"|32|01"
    def forecast(key,n,name,when=before,status="発走前・結果未照合"):
        r=[""]*19; r[0]=key; r[1]=day; r[7]=when; r[8]=str(n); r[9]=name; r[18]=status
        return r
    def final(key,nar=False,observed=day+"T13:00:00+09:00"):
        obj={"race_id":key,"runners":[{"horse_number":1,"horse_name":"TEST B"}]} if nar else {"race":{"レースID":key},"runners":[{"馬番":"1","馬名":"TEST A"}]}
        p=json.dumps(obj)
        return [key,day,"TEST","1","1","https://example.invalid",observed,p,hashlib.sha256(p.encode()).hexdigest()]
    def queue(pred,ver=(),j=(final(jkey),),n=(final(nkey,True),)):
        return build_verification_queue([PREDICTION_HEADER,*pred],[VALIDATION_HEADER,*ver],
            {"JRA":[JRA_LEDGER_HEADER,*j],"NAR":[NAR_LEDGER_HEADER,*n]},snapshot_at=now)
    a=forecast(jkey,1,"TEST A")
    b=forecast(nkey,1,"TEST B",status="発走前・暫定・結果未照合")
    q=queue([a,b])
    by={e["domain"]:e for e in q["entries"]}
    assert by["JRA"]["state"]=="REVIEW_FROZEN_PROVENANCE"
    assert by["NAR"]["state"]=="REVIEW_TENTATIVE_NOT_FIXED"
    assert by["NAR"]["matched_result_runner_rows"]==1
    assert queue([forecast(jkey,1,"OTHER")])["entries"][0]["state"]=="HOLD_RESULT_RUNNER_IDENTITY"
    assert all(not e["verification_authorized"] and e["stored_prediction_id"] is None for e in q["entries"])
    assert queue([a,a])["entries"][0]["state"]=="HOLD_DUPLICATE_PREDICTION_HORSE"
    assert queue([a,forecast(jkey,1,"TEST A",when=day+"T09:00:00+09:00")])["counts"]["HOLD_MULTIPLE_PREDICTION_VERSIONS"]==2
    v=[""]*16; v[0]=jkey; v[1]=day; v[3]="1"; v[4]="TEST A"
    assert queue([a],[v])["entries"][0]["state"]=="REVIEW_EXISTING_VALIDATION_VERSION"
    assert queue([a],j=())["entries"][0]["state"]=="MISSING_RESULT"
    broken=final(jkey); broken[8]="wrong"
    assert queue([a],j=[broken])["entries"][0]["state"]=="INVALID_RESULT_REFERENCE"
    assert queue([a],j=[final(jkey,observed=before)])["entries"][0]["state"]=="INVALID_RESULT_REFERENCE"
    assert queue([forecast(jkey,1,"TEST A",when=day)])["counts"]["unassigned_prediction_rows"]==1
    assert queue([a])["entries"][0]["candidate_fingerprint"]==queue([[],a])["entries"][0]["candidate_fingerprint"]
    # Explicit Q IDs are current stored labels, not frozen-proof or permission.
    tagged=a.copy()
    tagged[16]="RI3-PRED-"+day.replace("-","")+"-"+jkey[len(day)+1:]+"-WEEKEND-V1／信頼度中"
    nar_tag=b.copy()
    nar_tag[16]="RI3-PRED-"+day.replace("-","")+"-NAR-"+"-".join(nkey.split("|")[2:])+"-WEEKEND-V1／信頼度中"
    labels=queue([tagged,nar_tag])["entries"]
    assert all(x["stored_prediction_id_state"]=="CONSISTENT_STORED_LABEL" for x in labels)
    assert all(x["stored_prediction_id"] and not x["independent_frozen_proof"] and not x["verification_authorized"] for x in labels)
    wrong=tagged.copy(); wrong[16]=nar_tag[16]
    assert queue([wrong])["entries"][0]["state"]=="HOLD_PREDICTION_ID_LABEL"
    missing=forecast(jkey,2,"TEST C")
    assert queue([tagged,missing])["entries"][0]["stored_prediction_id_state"]=="HOLD_INCOMPLETE_OR_CONFLICTING_LABEL"
    another=tagged.copy(); another[7]=day+"T09:00:00+09:00"
    assert all(x["stored_prediction_id_state"]=="HOLD_REUSED_LABEL" for x in queue([tagged,another])["entries"])
    distinct=another.copy(); distinct[16]=tagged[16].replace("V1","V2")
    assert all(x["state"]=="HOLD_MULTIPLE_PREDICTION_VERSIONS" for x in queue([tagged,distinct])["entries"])
    assert q["writes"]==0
    print("RI3_JRA_PROSPECTIVE_EVALUATION_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ("frozen","cards","results"):
        p.add_argument("--"+flag,type=Path)
    a=p.parse_args()
    if not any((a.frozen,a.cards,a.results)):
        self_test()
    elif not all((a.frozen,a.cards,a.results)):
        p.error("frozen, cards and results files are all required")
    else:
        print(json.dumps(evaluate(*(json.loads(x.read_text()) for x in (a.frozen,a.cards,a.results))),ensure_ascii=False,sort_keys=True))

