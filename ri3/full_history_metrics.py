"""Common retrospective descriptive metrics, not prediction weights."""
from collections import defaultdict
from full_history_foundation import norm
import re
from decimal import Decimal
from unicodedata import normalize

def weight(value):
    m = re.fullmatch(r"[☆★△▲◇減]?\s*(\d+(?:\.\d+)?)\s*", str(value or ""))
    return float(m.group(1)) if m and float(m.group(1)) > 0 else None

def race_context(record):
    """Common explicit conditions; never infer a missing course from venue."""
    meta=record.get("race_metadata") or {}
    domain=record["domain"]
    track=norm(meta.get("競馬場")) or "unknown"
    surface=norm(meta.get("芝ダート障害") if domain=="JRA" else meta.get("芝ダート区分"))
    if domain=="NAR" and track in ("帯広ば","帯広"):
        surface="ばんえい"
    elif surface not in ("芝","ダート","障害","ばんえい"):
        surface="unknown"
    distance=norm(meta.get("距離m") if domain=="JRA" else meta.get("距離"))
    if not re.fullmatch(r"[1-9][0-9]*",distance):
        distance="unknown"
    going=norm(meta.get("馬場状態") if domain=="JRA" else meta.get("馬場"))
    if going not in ("良","稍重","重","不良"):
        going="unknown"
    return domain,track,surface,distance,going

def analyze(records, *, private_details=False):
    races = defaultdict(list)
    for row in records.values():
        races[row["race_id"]].append(row)
    groups = defaultdict(lambda: {"races":0,"eligible":0,"excluded":0,"above_n":0,"above_top3":0,"other_n":0,"other_top3":0,"legacy_used":0,"received_used":0})
    for rows in races.values():
        first = rows[0]
        key = "|".join(race_context(first)[:3])
        g = groups[key]
        g["races"] += 1
        weighted = []
        for r in rows:
            raw = r["raw"]
            w = weight(raw.get("斤量") or raw.get("csv",{}).get("負担重量"))
            if w is None and r.get("legacy"):
                w = weight(r["legacy"][7])
                if w is not None: g["legacy_used"] += 1
            if w is None and r.get("received_retrospective"):
                w = weight(r["received_retrospective"]["raw"].get("負担重量"))
                if w is not None: g["received_used"] += 1
            if w is not None: weighted.append((r,w))
        mean = sum(w for r,w in weighted)/len(weighted) if weighted else None
        g["excluded"] += len(rows)-sum(bool(r.get("finish")) for r,w in weighted)
        for r,w in weighted:
            if not r.get("finish"): continue
            g["eligible"] += 1
            label = "above" if w > mean else "other"
            g[label+"_n"] += 1
            g[label+"_top3"] += int(r["finish"]<=3)
    return {"groups":dict(groups),"factor_profiles":factor_profiles(records, private_details=private_details),"prediction_authorized":False,"adoption":"exploratory_only"}

def numeric_source(values, *, signed=False, integer=False):
    """Reconcile explicit normalized numbers; do not prefer conflicting sources."""
    found=set()
    for value in values:
        if value is None or value=="": continue
        s=normalize("NFKC",str(value)).strip().replace("−","-")
        if not signed: s=re.sub(r"^[☆★△▲◇減]\s*","",s)
        pattern=r"[+-]?\d+" if signed else (r"\d+" if integer else r"\d+(?:\.\d+)?")
        if not re.fullmatch(pattern,s): continue
        n=Decimal(s)
        if not signed and n<=0: continue
        found.add(n)
    if len(found)>1: return None,True
    return (next(iter(found)),False) if found else (None,False)

def weight_labels(raw, csv, old, received):
    # Current result and independently matched retrospective sources only.
    fields={
        "carried_weight":([raw.get("斤量"),csv.get("負担重量"),old[7],received.get("負担重量")],False,False),
        "body_weight_band":([raw.get("馬体重"),csv.get("馬体重"),old[19],received.get("馬体重")],False,True),
        "body_weight_change":([raw.get("増減"),csv.get("馬体重増減"),old[20],received.get("馬体重増減")],True,True),
    }
    out={}; conflicts=[]
    for name,(values,signed,integer) in fields.items():
        val,conflict=numeric_source(values,signed=signed,integer=integer)
        if conflict: conflicts.append(name)
        if val is None: out[name]=""; continue
        if name=="carried_weight":
            out[name]=format(val.normalize(),"f")+"kg"
        elif name=="body_weight_band":
            low=(int(val)//20)*20
            out[name]=f"{low}-{low+19}kg"
        else:
            out[name]=("10kg以上減" if val<=-10 else "1-9kg減" if val<0 else
                       "増減なし" if val==0 else "1-9kg増" if val<10 else "10kg以上増")
    return out,conflicts

def ordinal_band(first, last, count):
    """Use only an unambiguous relative third, not an inferred individual rank."""
    if not (count >= 3 and 1 <= first <= last <= count):
        return ""
    a, b = (first-1)*3//count, (last-1)*3//count
    return ("前方","中団","後方")[a] if a == b else ""

def nar_corner_groups(meta):
    """Parse only explicit final fourth-corner order; parenthesized order is ambiguous."""
    names = ("第4コーナー","4コーナー","第4角","4角")
    indexes = [i for i in range(1,9) if norm(meta.get(f"コーナー名称{i}")) in names]
    if not indexes:
        return []
    value = norm(meta.get(f"コーナー通過順{indexes[-1]}"))
    # Accept only documented-source-shaped numeric groups and separators.
    # No inferred positions for unknown notations or horses absent from the sequence.
    token = r"(?:[1-9][0-9]*|\([*]?[1-9][0-9]*(?:,[*]?[1-9][0-9]*)*\))"
    if not re.fullmatch(token+r"(?:[,=\-]"+token+r")*", value):
        return []
    return [tuple(int(n) for n in re.findall(r"[1-9][0-9]*",part)) for part in re.findall(token,value)]

def explicit_positive(values):
    found=set()
    for raw in values:
        value=normalize("NFKC",str(raw or "")).strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",value):
            num=Decimal(value)
            if num>0:
                found.add(num)
    return next(iter(found)) if len(found)==1 else None

def race_outcome_labels(records):
    """Two retrospective outcomes per race; neither is a pre-race running style."""
    races=defaultdict(list)
    for key,r in records.items():
        races[(r["domain"],r["race_id"])].append((key,r))
    out={}
    for (domain,_),rows in races.items():
        numbers=[r.get("number") for _,r in rows]
        if any(type(n) is not int or n<=0 for n in numbers) or len(set(numbers))!=len(numbers):
            continue
        finishers={r["number"] for _,r in rows if r.get("finish")}
        if len(finishers)<3:
            continue
        intervals={}
        if domain=="NAR":
            groups=nar_corner_groups(rows[0][1].get("race_metadata") or {})
            seq=[n for group in groups for n in group]
            if len(seq)==len(set(seq)) and set(seq)<=set(numbers) and finishers<=set(seq):
                start=1
                for group in groups:
                    for n in group:
                        intervals[n]=(start,start+len(group)-1)
                    start+=len(group)
        elif domain=="JRA":
            for _,r in rows:
                old=list(r.get("legacy") or [])+[""]*27
                rank,conflict=numeric_source([r["raw"].get("4角"),old[16]],integer=True)
                if conflict:
                    intervals={}
                    break
                if rank is not None:
                    intervals[r["number"]]=(int(rank),int(rank))
            # Incomplete, duplicate or noncontiguous official positions are held,
            # rather than renumbering the known subset.
            if not finishers<=set(intervals) or {a for a,b in intervals.values()}!=set(range(1,len(intervals)+1)):
                intervals={}
        times={}
        for _,r in rows:
            if r["number"] not in finishers:
                continue
            old=list(r.get("legacy") or [])+[""]*27
            raw=r["raw"]
            v=explicit_positive([raw.get("上がり3F"),old[17]] if domain=="JRA" else [raw.get("csv",{}).get("上がり3F")])
            if v is not None:
                times[r["number"]]=v
        # Competition rank preserves ties; do not rank a partial finisher field.
        ranks={n:1+sum(t<v for t in times.values()) for n,v in times.items()} if set(times)==finishers else {}
        for key,r in rows:
            n=r["number"]
            labels={}
            if n in intervals:
                labels["fourth_corner_band"]=ordinal_band(*intervals[n],len(intervals))
            if n in ranks:
                labels["closing_rank"]=str(ranks[n])+"位"
            out[key]=labels
    return out

PRIOR_FACTORS = ("prior_recorded_finish","prior_recorded_gap","prior_recorded_corner")

def two_finish_pattern(older, recent):
    return ("複勝圏" if older<=3 else "圏外")+"→"+("複勝圏" if recent<=3 else "圏外")

TWO_PRIOR_FACTOR = "prior_recorded_two_pattern"

def prior_recorded_labels(records, history, outcomes, *, two=False):
    """Link only an official-ID-and-name matched earlier *recorded* result.
    No assumption of continuous collection or actual previous start.
    Earlier date does not establish availability at forecast time.
    """
    from bisect import bisect_left
    from datetime import date, datetime
    from zoneinfo import ZoneInfo
    def day(r):
        value=str(r.get("date") or "")
        try:
            d=date.fromisoformat(value)
            return d if d.isoformat()==value else None
        except ValueError:
            return None
    def identity(r):
        # Do not normalize IDs numerically or resolve across ID authorities.
        value=r.get("official_id")
        return (r["domain"],str(value).strip()) if value is not None and str(value).strip() else None
    index=defaultdict(lambda:defaultdict(list))
    for key,r in history.items():
        ident,d=identity(r),day(r)
        if ident and d:
            index[ident][d].append((key,r))
    days={k:sorted(v) for k,v in index.items()}
    result={}
    for key,r in records.items():
        ident,d=identity(r),day(r)
        labels={}
        reason="missing_official_id_or_date"
        time_proven=False
        if ident and d and norm(r.get("name")):
            if len(index.get(ident,{}).get(d,[]))!=1:
                reason="ambiguous_current_date"
            else:
                ordered=days.get(ident,[])
                pos=bisect_left(ordered,d)
                if pos==0:
                    reason="no_earlier_recorded_result"
                else:
                    prior_day=ordered[pos-1]
                    candidates=index[ident][prior_day]
                    if len(candidates)!=1:
                        reason="ambiguous_prior_date"
                    else:
                        prior_key,prior=candidates[0]
                        if norm(prior.get("name"))!=norm(r.get("name")):
                            reason="official_id_name_conflict"
                        elif not prior.get("finish"):
                            reason="prior_recorded_result_unranked"
                        else:
                            reason="linked"
                            labels["prior_recorded_finish"]=("1着" if prior["finish"]==1 else "2-3着" if prior["finish"]<=3 else "4着以下")
                            gap=(d-prior_day).days
                            labels["prior_recorded_gap"]=("1-14日" if gap<=14 else "15-28日" if gap<=28 else "29-56日" if gap<=56 else "57-112日" if gap<=112 else "113日以上")
                            corner=outcomes.get(prior_key,{}).get("fourth_corner_band")
                            if corner:
                                labels["prior_recorded_corner"]=corner
                            try:
                                stamp=datetime.fromisoformat(str(prior.get("observed_at") or ""))
                                time_proven=stamp.utcoffset() is not None and prior_day<=stamp.astimezone(ZoneInfo("Asia/Tokyo")).date()<d
                            except (ValueError,TypeError):
                                pass
        if two:
            labels={}
            if reason=="linked":
                if pos<2:
                    reason="no_two_earlier_recorded_results"
                else:
                    older_day=ordered[pos-2]
                    preceding=index[ident][older_day]
                    if len(preceding)!=1:
                        reason="ambiguous_second_prior_date"
                    else:
                        _,older=preceding[0]
                        if norm(older.get("name"))!=norm(r.get("name")):
                            reason="official_id_name_conflict"
                        elif not older.get("finish"):
                            reason="second_prior_result_unranked"
                        else:
                            labels[TWO_PRIOR_FACTOR]=two_finish_pattern(older["finish"],prior["finish"])
                            try:
                                stamp=datetime.fromisoformat(str(older.get("observed_at") or ""))
                                time_proven=bool(time_proven and stamp.utcoffset() is not None and older_day<=stamp.astimezone(ZoneInfo("Asia/Tokyo")).date()<d)
                            except (ValueError,TypeError):
                                time_proven=False
            if not labels:
                time_proven=False
        result[key]=(labels,reason,time_proven)
    return result

DIRECT_FORM_DEFINITIONS = {
    "card_recent_finish": "JRA audited same-race card slot 1, explicit earlier date and numeric finish; no horse ID required. Retrospective research, no forecast authorization.",
    "card_recent_two_pattern": "Two explicit earlier dated ranked card slots 2 then 1; chronological top3/outside transition, no inferred start or finish. Retrospective only.",
    "card_recent_gap": "JRA audited same-race card slot 1, explicit earlier date; calendar days to target race. Retrospective research, no forecast authorization.",
    "reported_career_band": "NAR result CSV published career four-count form; first three counts / total, snapshot timing not proven, may include target result. Descriptive only; never predictive.",
    "reported_course_band": "NAR result CSV published course four-count form; first three counts / total, snapshot timing not proven, may include target result. Descriptive only; never predictive.",
    "reported_distance_band": "NAR result CSV published course-distance four-count form; first three counts / total, snapshot timing not proven, may include target result. Descriptive only; never predictive.",
}

def direct_form_labels(r):
    from datetime import date
    labels = {}
    if r["domain"]=="JRA":
        link = r.get("jra_card_same_race_retrospective") or r.get("jra_card_retrospective") or {}
        runs = link.get("raw",{}).get("past_runs_text") or {}
        past = runs.get("1","") if isinstance(runs,dict) else ""
        value = normalize("NFKC",str(past))
        match = re.match(r"\s*(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日",value)
        if match:
            try:
                previous = date(*map(int,match.groups()))
                gap = (date.fromisoformat(str(r.get("date","")))-previous).days
            except ValueError:
                gap = 0
            if gap > 0:
                labels["card_recent_gap"]=("1-14日" if gap<=14 else "15-28日" if gap<=28 else "29-56日" if gap<=56 else "57-112日" if gap<=112 else "113日以上")
                finish = re.search(r"(?<!\d)([1-9]\d*)着(?!差)",value[match.end():])
                if finish:
                    n=int(finish.group(1))
                    labels["card_recent_finish"]="1着" if n==1 else "2-3着" if n<=3 else "4着以下"
                    older=normalize("NFKC",str(runs.get("2","")))
                    om=re.match(r"\s*(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日",older)
                    if om:
                        try:
                            od=date(*map(int,om.groups()))
                            of=re.search(r"(?<!\d)([1-9]\d*)着(?!差)",older[om.end():])
                            if od<previous and of:
                                labels["card_recent_two_pattern"]=two_finish_pattern(int(of.group(1)),n)
                        except ValueError:
                            pass
    elif r["domain"]=="NAR":
        csv=r["raw"].get("csv",{})
        for factor,field in (("reported_career_band","全成績"),("reported_course_band","当競馬場成績"),("reported_distance_band","うち当距離成績")):
            match=re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)\s*",normalize("NFKC",str(csv.get(field,""))))
            if match:
                counts=list(map(int,match.groups()))
                n=sum(counts)
                t=sum(counts[:3])
                labels[factor]="未出走表記" if not n else "0-25%未満" if 4*t<n else "25-50%未満" if 2*t<n else "50-75%未満" if 4*t<3*n else "75-100%"
    return labels

CARD_RATE_DEFINITIONS = {
    "card_career_band":"Explicit four-count career form in audited same-race card (JRA) or approved same-race receipt (NAR); no final-result fallback. Retrospective, receipt timing unproven.",
    "card_course_band":"Explicit four-count venue form in approved same-race card receipt. Presently NAR source only, no final-result fallback; retrospective.",
    "card_distance_band":"Explicit four-count venue-and-distance form in approved same-race card receipt. Presently NAR source only, no final-result fallback; retrospective.",
}

def rate_band(counts):
    n=sum(counts); t=sum(counts[:3])
    return "未出走表記" if not n else "0-25%未満" if 4*t<n else "25-50%未満" if 2*t<n else "50-75%未満" if 4*t<3*n else "75-100%"

def card_rate_labels(r):
    labels={}
    domain=r["domain"]
    if domain=="JRA":
        link=r.get("jra_card_same_race_retrospective") or r.get("jra_card_retrospective") or {}
        if not str(link.get("usage","")).startswith("PRERACE_") or link.get("prediction_authorized") is not False:
            return labels
        matches=re.findall(r"\((\d+)\.(\d+)\.(\d+)\.(\d+)\)",normalize("NFKC",str(link.get("raw",{}).get("horse_cell_text",""))))
        if len(matches)==1:
            labels["card_career_band"]=rate_band(tuple(map(int,matches[0])))
    elif domain=="NAR":
        link=r.get("received_retrospective") or {}
        if link.get("usage")!="RETROSPECTIVE_OWNER_RECEIPT_ONLY" or link.get("prediction_authorized") is not False:
            return labels
        for factor,field in (("card_career_band","全成績"),("card_course_band","当競馬場成績"),("card_distance_band","うち当距離成績")):
            m=re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)\s*",normalize("NFKC",str(link.get("raw",{}).get(field,""))))
            if m:
                labels[factor]=rate_band(tuple(map(int,m.groups())))
    return labels

def card_pedigree_labels(r):
    """Literal labels from the audited same-race card, not cross-race identities."""
    if r["domain"]!="JRA":
        return {}
    link=r.get("jra_card_same_race_retrospective") or r.get("jra_card_retrospective") or {}
    value=normalize("NFKC",str(link.get("raw",{}).get("horse_cell_text","")))
    # Require the explicit provider label sequence at the end of this horse cell.
    # Sire and maternal sire are different labels; no positional guessing.
    match=re.search(r"(?:^|\s)父\s*:\s*([^:]+?)\s+母\s*:\s*([^:]+?)\s*\(\s*母の父\s*:\s*([^:]+?)\s*\)\s*$",value)
    if not match or len(re.findall(r"(?:^|\s)父\s*:",value))!=1 or len(re.findall(r"\s母\s*:",value))!=1 or len(re.findall(r"母の父\s*:",value))!=1:
        return {}
    labels={}
    for factor,source in zip(("sire","dam","damsire"),match.groups()):
        label=norm(source)
        if label and label not in ("-","―","—","不明","未登録","未掲載","なし","None"):
            labels[factor]=label
    return labels

COMPOUND_FACTORS = {
    "card_recent_finish_gap": ("card_recent_finish","card_recent_gap"),
    "age_weight_change": ("age","body_weight_change"),
    "sex_carried_weight": ("sex","carried_weight"),
    "sire_card_finish": ("sire","card_recent_finish"),
    "damsire_card_finish": ("damsire","card_recent_finish"),
    "card_course_distance_band": ("card_course_band","card_distance_band"),
}
COMPOUND_DEFINITIONS = {
    "card_recent_finish_gap":"Both explicit earlier dated card slot-1 finish and calendar interval; same-race source, no cross-race identity inference.",
    "age_weight_change":"Both explicit reconciled race age and signed body-weight-change band; never impute either.",
    "sex_carried_weight":"Both explicit reconciled sex label and exact carried kg; never impute either.",
    "sire_card_finish":"Explicit sire source label and earlier dated same-race card slot-1 finish; no cross-race identity inference. Pooled distance-band conditions, descriptive only.",
    "damsire_card_finish":"Explicit maternal sire source label and earlier dated same-race card slot-1 finish; no cross-race identity inference. Pooled distance-band conditions, descriptive only.",
    "card_course_distance_band":"Both explicit venue and venue-distance rate bands from the approved same-race card receipt; no final-result fallback or inferred start. Retrospective only.",
}
POOLED_PEDIGREE_FACTORS = {
    "sire_distance_band":"sire",
    "damsire_distance_band":"damsire",
    "sire_card_finish":"sire_card_finish",
    "damsire_card_finish":"damsire_card_finish",
}
POOLED_PEDIGREE_DEFINITION = (
    "Pool known tracks within each domain and surface; distance bands at <=1200, 1201-1600, "
    "1601-2000, 2001-2400, >=2401 metres; banei retains exact distance. "
    "Going remains explicit; unknown conditions remain unknown. No cross-domain pooling, track adjustment, or causal inference."
)

def pedigree_pool_context(context):
    domain,track,surface,distance,going=context
    if track!="unknown":
        track="全場（同競技内）"
    if distance!="unknown" and surface not in ("ばんえい","unknown"):
        d=int(distance)
        distance=("1200m以下" if d<=1200 else "1201-1600m" if d<=1600 else
                  "1601-2000m" if d<=2000 else "2001-2400m" if d<=2400 else "2401m以上")
    return domain,track,surface,distance,going


def compound_labels(labels):
    return {f: labels[a]+"・"+labels[b] if labels.get(a) and labels.get(b) else ""
            for f,(a,b) in COMPOUND_FACTORS.items()}

# Version only factors whose source definition has changed; earlier research
# remains historical and must not be compared under the new definition.
FACTOR_DEFINITIONS = {
    "sire":"explicit-pedigree-with-jra-result-and-card-v3",
    "dam":"explicit-pedigree-with-jra-result-and-card-v3",
    "damsire":"explicit-pedigree-with-jra-result-and-card-v3",
    "age":"explicit-race-age-v1",
    "sex":"explicit-sex-label-v1",
    "age_sex":"explicit-race-age-and-sex-v1",
    "horse_number":"validated-result-runner-number-v1",
    "age_carried_weight":"explicit-race-age-and-carried-kg-v1",
    "fourth_corner_band":"explicit-final-fourth-corner-unambiguous-field-third-v1",
    "closing_rank":"complete-finisher-field-explicit-3f-competition-rank-v1",
    "prior_recorded_finish":"same-authority-id-name-earlier-recorded-finish-v1",
    "prior_recorded_gap":"same-authority-id-name-earlier-recorded-date-gap-v1",
    "prior_recorded_corner":"same-authority-id-name-earlier-recorded-fourth-corner-band-v1",
    TWO_PRIOR_FACTOR:"same-authority-id-name-two-earlier-recorded-ranks-v1",
    **{factor:"direct-source-form-retrospective-v1" for factor in DIRECT_FORM_DEFINITIONS},
    **{factor:"audited-card-rate-retrospective-v1" for factor in CARD_RATE_DEFINITIONS},
    **{factor:"explicit-compound-retrospective-v1" for factor in COMPOUND_FACTORS},
    **{factor:"pooled-pedigree-distance-band-with-card-retrospective-v2" for factor in POOLED_PEDIGREE_FACTORS},
}

def demographic_labels(raw, result_csv, old, received):
    age, age_conflict = numeric_source(
        [raw.get("年齢"),result_csv.get("齢"),old[5],received.get("齢")], integer=True)
    # Normalize explicit sex labels only; never infer sex from a horse name.
    mapping={"牡":"牡","牝":"牝","せん":"せん","セン":"せん","騸":"せん"}
    sexes={mapping[norm(v)] for v in
           (raw.get("性別"),result_csv.get("性"),old[6],received.get("性"))
           if norm(v) in mapping}
    sex=next(iter(sexes)) if len(sexes)==1 else ""
    age_label=str(int(age))+"歳" if age is not None else ""
    return {"age":age_label,"sex":sex,
            "age_sex":age_label+"・"+sex if age_label and sex else ""}, {
                "age":age_conflict,"sex":len(sexes)>1,"age_sex":age_conflict or len(sexes)>1}

def factor_profiles(records, *, private_details=False, history_records=None):
    """Descriptive conditional counts; never infer identities from names."""
    totals = defaultdict(lambda: [0,0,0,0])
    dates = defaultdict(set)
    missing = defaultdict(int)
    pedigree_conflicts = defaultdict(int)
    numeric_conflicts = defaultdict(int)
    demographic_conflicts = defaultdict(int)
    pedigree_sources = defaultdict(lambda: defaultdict(int))
    card_pedigree_coverage = defaultdict(lambda: defaultdict(int))
    history=records if history_records is None else history_records
    outcomes=race_outcome_labels(history)
    previous=prior_recorded_labels(records,history,outcomes)
    previous_two=prior_recorded_labels(records,history,outcomes,two=True)
    prior_coverage=defaultdict(lambda:defaultdict(lambda:defaultdict(int)))
    direct_coverage=defaultdict(lambda:defaultdict(lambda:defaultdict(int)))
    card_rate_coverage=defaultdict(lambda:defaultdict(lambda:defaultdict(int)))
    for key,r in records.items():
        raw = r["raw"]
        csv = raw.get("csv",{})
        old = list(r.get("legacy") or [])
        old += [""] * max(0, 27 - len(old))
        received = (r.get("received_retrospective") or {}).get("raw",{})
        # Only an ID- and name-verified master link supplied by integrate()
        # is eligible; never look up a master by a pedigree or horse name.
        master = list(r.get("horse_master_retrospective") or [])
        master += [""] * max(0, 13-len(master))
        from urllib.parse import urlsplit
        try:
            link=urlsplit(str(master[10]))
            host=link.hostname or ""
            domain_host={"JRA":"jra.go.jp","NAR":"keiba.go.jp"}.get(r["domain"])
            same_domain=bool(domain_host and link.scheme=="https" and
                             (host==domain_host or host.endswith("."+domain_host)))
        except ValueError:
            same_domain=False
        if not (same_domain and r.get("official_id") and
                str(master[0])==str(r["official_id"]) and norm(master[1])==r.get("name")):
            master=[""]*13
        context = race_context(r)
        result_csv = csv if r["domain"]=="NAR" else {}
        # These are explanatory source labels, not reconciled sire IDs.
        # A disagreement is held instead of preferring whichever source
        # happens to appear first. Consistent multiple sources count once.
        pedigree={}
        card_pedigree=card_pedigree_labels(r)
        for factor,legacy_col,received_col,master_col in (
            ("sire",21,"父馬名",4),("dam",22,"母馬名",5),("damsire",23,"母父馬名",6),
            ("breeder_label",None,"生産牧場名",None)):
            supplied={source:norm(value) for source,value in (
                ("result_jra",raw.get({"sire":"父","dam":"母","damsire":"母父"}.get(factor,""))) if r["domain"]=="JRA" else ("result_jra",None),
                ("result_csv",result_csv.get(received_col)),
                ("jra_card",card_pedigree.get(factor)),
                ("legacy",old[legacy_col] if legacy_col is not None else ""),
                ("received",received.get(received_col)),
                ("master",master[master_col] if master_col is not None else "")) if norm(value)}
            labels=set(supplied.values())
            if r["domain"]=="JRA" and factor in ("sire","dam","damsire") and r.get("finish"):
                card_pedigree_coverage[factor]["ranked_records"]+=1
                if "jra_card" in supplied:
                    card_pedigree_coverage[factor]["explicit_card_label"]+=1
                    state="conflict" if len(labels)>1 else "card_only" if len(supplied)==1 else "card_agrees"
                    card_pedigree_coverage[factor][state]+=1
            if len(labels)>1:
                pedigree_conflicts[factor]+=1
                pedigree[factor]=""
            elif labels:
                pedigree[factor]=next(iter(labels))
                if r.get("finish"):
                    source=next(iter(supplied)) if len(supplied)==1 else "multiple_agree"
                    pedigree_sources[factor][source]+=1
            else:
                pedigree[factor]=""
        card = (r.get("jra_card_retrospective") or {}).get("raw",{})
        weights, conflicts = weight_labels(raw, result_csv, old, received)
        for conflict in conflicts: numeric_conflicts[conflict]+=1
        demographics, demo_conflicts = demographic_labels(raw if r['domain']=='JRA' else {}, result_csv, old, received)
        for factor, conflict in demo_conflicts.items():
            if conflict: demographic_conflicts[factor]+=1
        # Use the validated race/horse key and both explicit reconciled values.
        n = r.get("number")
        age, carried = demographics["age"], weights["carried_weight"]
        prior_labels,prior_reason,prior_before_day=previous[key]
        for factor in PRIOR_FACTORS:
            reason=("current_unranked" if not r.get("finish") else prior_reason if prior_reason!="linked" else
                    "prior_factor_missing" if not prior_labels.get(factor) else "eligible_observed_before_race_day" if prior_before_day else "eligible_time_not_proven")
            prior_coverage[factor][r["domain"]][reason]+=1
        two_labels,two_reason,two_before_day=previous_two[key]
        reason=("current_unranked" if not r.get("finish") else two_reason if two_reason!="linked" else
                "prior_factor_missing" if not two_labels.get(TWO_PRIOR_FACTOR) else "eligible_observed_before_race_day" if two_before_day else "eligible_time_not_proven")
        prior_coverage[TWO_PRIOR_FACTOR][r["domain"]][reason]+=1
        direct=direct_form_labels(r)
        for factor in DIRECT_FORM_DEFINITIONS:
            if (factor.startswith("card_")) != (r["domain"]=="JRA"):
                continue
            reason="unranked" if not r.get("finish") else "eligible" if direct.get(factor) else "source_value_missing"
            direct_coverage[factor][r["domain"]][reason]+=1
        rate_labels=card_rate_labels(r)
        applicable=tuple(CARD_RATE_DEFINITIONS) if r["domain"]=="NAR" else ("card_career_band",)
        for factor in applicable:
            reason="unranked" if not r.get("finish") else "eligible" if rate_labels.get(factor) else "card_value_missing"
            card_rate_coverage[factor][r["domain"]][reason]+=1
        factors = {**pedigree,**weights,**demographics,
                   **{f:rate_labels.get(f,"") for f in applicable},
                   **{f:direct.get(f,"") for f in DIRECT_FORM_DEFINITIONS if f.startswith("card_")== (r["domain"]=="JRA")},
                   **{factor:prior_labels.get(factor,"") for factor in PRIOR_FACTORS},
                   TWO_PRIOR_FACTOR:two_labels.get(TWO_PRIOR_FACTOR,""),
                   "horse_number":str(n) if type(n) is int and n > 0 else "",
                   "age_carried_weight":age+"・"+carried if age and carried else "",
                   "fourth_corner_band":outcomes.get(key,{}).get("fourth_corner_band",""),
                   "closing_rank":outcomes.get(key,{}).get("closing_rank",""),
                   "frame":raw.get("枠番") or csv.get("枠番") or old[3] or received.get("枠番") or card.get("frame"),
                   "jockey_label":raw.get("騎手") or csv.get("騎手名") or old[8] or received.get("騎手名"),
                   "trainer_label":raw.get("調教師") or csv.get("調教師") or old[9] or received.get("調教師")}
        factors.update(compound_labels(factors))
        factors.update({f:factors.get(src,"") for f,src in POOLED_PEDIGREE_FACTORS.items()})
        for factor,value in factors.items():
            if not value or not r.get("finish"):
                missing[factor]+=1
                continue
            selected_context=pedigree_pool_context(context) if factor in POOLED_PEDIGREE_FACTORS else context
            k=(*selected_context,factor,str(value))
            totals[k][0]+=1
            totals[k][1]+=int(r["finish"]==1)
            totals[k][2]+=int(r["finish"]<=2)
            totals[k][3]+=int(r["finish"]<=3)
            if private_details and re.fullmatch(r"\d{4}-\d{2}-\d{2}",str(r.get("date",""))):
                dates[k].add(r["date"])
    # Only aggregate coverage in logs; no raw labels or individual records.
    coverage=defaultdict(lambda: {"observations":0,"top3":0,"condition_groups":0})
    for k,(n,w,p,t) in totals.items():
        c=coverage[k[-2]]
        c["observations"]+=n
        c["top3"]+=t
        c["condition_groups"]+=1
    profile = {"coverage":dict(coverage),"missing":dict(missing),
            "pedigree_conflicts":dict(pedigree_conflicts),"numeric_conflicts":dict(numeric_conflicts),"demographic_conflicts":dict(demographic_conflicts),
            "pedigree_sources":{factor:dict(counts) for factor,counts in pedigree_sources.items()},
            "card_pedigree_coverage":{factor:dict(counts) for factor,counts in card_pedigree_coverage.items()},
            "identity_resolution":False,
            "direct_form_coverage":{f:{d:dict(c) for d,c in domains.items()} for f,domains in direct_coverage.items()},
            "card_rate_coverage":{f:{d:dict(c) for d,c in domains.items()} for f,domains in card_rate_coverage.items()},
            "prior_recorded_coverage":{f:{d:dict(c) for d,c in domains.items()} for f,domains in prior_coverage.items()}}
    if private_details:
        # A comparison is descriptive: identical explicit race conditions,
        # other observed labels only. Missing labels/outcomes are not losses.
        from collections import Counter
        contexts = defaultdict(Counter)
        by_component = defaultdict(Counter)
        for k,counts in totals.items():
            contexts[k[:-1]].update(dict(enumerate(counts)))
            if k[-2] in COMPOUND_FACTORS:
                first,second=k[-1].rsplit("・",1)
                by_component[(*k[:-1],0,first)].update(dict(enumerate(counts)))
                by_component[(*k[:-1],1,second)].update(dict(enumerate(counts)))
        def metrics(counts):
            n,w,p,t = counts
            return {"n":n,"wins":w,"top2":p,"top3":t,"outside_top3":n-t,
                    "win_rate":round(w/n,6) if n else None,
                    "top2_rate":round(p/n,6) if n else None,
                    "top3_rate":round(t/n,6) if n else None}
        details=[]
        for k,counts in sorted(totals.items()):
            domain,track,surface,distance,going,factor,label=k
            others=[contexts[k[:-1]][i]-v for i,v in enumerate(counts)]
            good_key=(*k[:4],"良",*k[5:])
            comparable="unknown" not in (track,surface,distance,going)
            good=totals.get(good_key) if comparable and going in ("稍重","重","不良") else None
            days=dates[k]
            details.append({"domain":domain,"track":track,"surface":surface,
                "distance":distance,"going":going,"factor":factor,"label":label,
                "observed":metrics(counts),"other_labels_same_condition":metrics(others) if comparable else None,
                "same_label_good_going":metrics(good) if good else None,
                "first_result_date":min(days) if days else None,
                "last_result_date":max(days) if days else None})
            if factor in COMPOUND_FACTORS:
                first,second=label.rsplit("・",1)
                # Restrict component controls to runners with both fields,
                # identical explicit race conditions, and a different other field.
                ca=[by_component[(*k[:-1],0,first)][i]-v for i,v in enumerate(counts)]
                cb=[by_component[(*k[:-1],1,second)][i]-v for i,v in enumerate(counts)]
                details[-1].update({"component_factors":list(COMPOUND_FACTORS[factor]),
                    "component_labels":[first,second],
                    "same_first_other_second":metrics(ca) if comparable else None,
                    "same_second_other_first":metrics(cb) if comparable else None})
        profile["private_condition_groups"]=details
    return profile

def self_test():
    test_card={"domain":"JRA","date":"2099-02-03","raw":{},"jra_card_same_race_retrospective":{"raw":{"past_runs_text":{"1":"2099年1月20日 TEST 2着 12頭"}}}}
    assert direct_form_labels(test_card)=={"card_recent_finish":"2-3着","card_recent_gap":"1-14日"}
    assert direct_form_labels({**test_card,"date":"2099-01-20"})=={}
    two_card={**test_card,"jra_card_same_race_retrospective":{"raw":{"past_runs_text":{"1":"2099年1月20日 TEST 2着 12頭","2":"2099年1月10日 TEST 8着 12頭"}}}}
    assert direct_form_labels(two_card)["card_recent_two_pattern"]=="圏外→複勝圏"
    two_card["jra_card_same_race_retrospective"]["raw"]["past_runs_text"]["2"]="2099年1月21日 TEST 8着"
    assert "card_recent_two_pattern" not in direct_form_labels(two_card)
    test_csv={"domain":"NAR","raw":{"csv":{"全成績":"2-5-6-22","当競馬場成績":"0-0-0-0","うち当距離成績":"1-0-0-0"}}}
    assert direct_form_labels(test_csv)=={"reported_career_band":"25-50%未満","reported_course_band":"未出走表記","reported_distance_band":"75-100%"}
    assert card_rate_labels(test_csv)=={}
    receipt={**test_csv,"received_retrospective":{"usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY","prediction_authorized":False,
        "raw":{"全成績":"1-0-0-9","当競馬場成績":"0-0-0-0","うち当距離成績":"1-1-0-0"}}}
    assert card_rate_labels(receipt)=={"card_career_band":"0-25%未満","card_course_band":"未出走表記","card_distance_band":"75-100%"}
    jra_rate={"domain":"JRA","jra_card_same_race_retrospective":{"usage":"PRERACE_PRIOR_DAY_ONLY","prediction_authorized":False,"raw":{"horse_cell_text":"TEST (1.1.0.2)"}}}
    assert card_rate_labels(jra_rate)=={"card_career_band":"50-75%未満"}
    assert card_rate_labels({**receipt,"received_retrospective":{}})=={}
    p=factor_profiles({1:{**receipt,"race_id":"synthetic","finish":1}},private_details=True)
    assert p["coverage"]["card_course_distance_band"]["observations"]==1
    card_text="TEST (1.0.0.0) TEST 父:TEST SIRE 母:TEST DAM(母の父:TEST DAMSIRE)"
    card_source={"domain":"JRA","finish":1,"race_id":"synthetic","date":"2099-02-03","raw":{},
        "jra_card_same_race_retrospective":{"raw":{"horse_cell_text":card_text,"past_runs_text":{"1":"2099年1月20日 TEST 2着 12頭"}}}}
    assert card_pedigree_labels(card_source)=={"sire":"TESTSIRE","dam":"TESTDAM","damsire":"TESTDAMSIRE"}
    assert card_pedigree_labels({**card_source,"domain":"NAR"})=={}
    assert card_pedigree_labels({"domain":"JRA","jra_card_same_race_retrospective":{"raw":{"horse_cell_text":"TEST 父:UNKNOWN"}}})=={}
    cp=factor_profiles({1:card_source,2:{**card_source,"raw":{"父":"OTHER"}}},private_details=True)
    assert cp["coverage"]["sire_card_finish"]["observations"]==1
    assert cp["coverage"]["damsire_card_finish"]["observations"]==2
    assert cp["card_pedigree_coverage"]["sire"]=={"ranked_records":2,"explicit_card_label":2,"card_only":1,"conflict":1}
    assert pedigree_pool_context(("JRA","東京","芝","1600","良"))==("JRA","全場（同競技内）","芝","1201-1600m","良")
    assert pedigree_pool_context(("NAR","帯広ば","ばんえい","200","unknown"))==("NAR","全場（同競技内）","ばんえい","200","unknown")
    assert pedigree_pool_context(("NAR","unknown","ダート","1201","重"))==("NAR","unknown","ダート","1201-1600m","重")
    pooled_case={"domain":"JRA","race_id":"synthetic","date":"2099-02-03","finish":1,
        "raw":{"父":"TEST・SIRE","母父":"TEST DAMSIRE"},
        "race_metadata":{"競馬場":"東京","芝ダート障害":"芝","距離m":"1600","馬場状態":"良"},
        "jra_card_same_race_retrospective":test_card["jra_card_same_race_retrospective"]}
    pooled=factor_profiles({1:pooled_case,2:{**pooled_case,"finish":4,"race_metadata":{**pooled_case["race_metadata"],"競馬場":"京都","距離m":"1400"}}},private_details=True)
    pg=next(g for g in pooled["private_condition_groups"] if g["factor"]=="sire_distance_band")
    assert pg["observed"]["n"]==2 and pg["observed"]["top3"]==1 and pg["distance"]=="1201-1600m"
    pcombo=next(g for g in pooled["private_condition_groups"] if g["factor"]=="sire_card_finish")
    assert pcombo["component_labels"]==["TEST・SIRE","2-3着"] and pcombo["observed"]["n"]==2
    assert compound_labels({"age":"4歳","body_weight_change":"増減なし"})["age_weight_change"]=="4歳・増減なし"
    assert compound_labels({"age":"4歳"})["age_weight_change"]==""
    cbase={"domain":"JRA","race_id":"synthetic","date":"2099-01-01","finish":1,
        "race_metadata":{"競馬場":"東京","芝ダート障害":"芝","距離m":"1600","馬場状態":"良"}}
    compound=factor_profiles({1:{**cbase,"raw":{"年齢":"4","増減":"0"}},
        2:{**cbase,"finish":4,"raw":{"年齢":"4","増減":"+5"}},
        3:{**cbase,"finish":2,"raw":{"年齢":"5","増減":"0"}},
        4:{**cbase,"raw":{"年齢":"4"}}},private_details=True)
    group=next(g for g in compound["private_condition_groups"] if g["factor"]=="age_weight_change" and g["label"]=="4歳・増減なし")
    assert compound["coverage"]["age_weight_change"]["observations"]==3
    assert group["same_first_other_second"]["n"]==1 and group["same_first_other_second"]["top3"]==0
    assert group["same_second_other_first"]["n"]==1 and group["same_second_other_first"]["top3"]==1
    assert numeric_source(["55.0","５５"])==(Decimal("55"),False)
    assert numeric_source(["55","56"])==(None,True)
    assert numeric_source(["計不","0"])==(None,False)
    w, conflicts = weight_labels({"斤量":"55","馬体重":"468","増減":"−１０"},{},[""]*27,{})
    assert w=={"carried_weight":"55kg","body_weight_band":"460-479kg","body_weight_change":"10kg以上減"} and not conflicts
    w, conflicts = weight_labels({"斤量":"55"},{"負担重量":"56","馬体重":"1000","馬体重増減":"+0"},[""]*27,{})
    assert w["carried_weight"]=="" and conflicts==["carried_weight"] and w["body_weight_band"]=="1000-1019kg" and w["body_weight_change"]=="増減なし"
    a={"domain":"JRA","race_id":"r","raw":{"斤量":"55"},"finish":1}
    b={"domain":"JRA","race_id":"r","raw":{},"legacy":[""]*7+["57"],"finish":4}
    g=next(iter(analyze({1:a,2:b})["groups"].values()))
    assert g["legacy_used"]==1 and g["above_n"]==1 and g["other_top3"]==1
    # Synthetic source combinations: master-only, agreement, disagreement,
    # and prior received data; no live research.
    base={"domain":"JRA","race_id":"r","raw":{},"finish":1,"official_id":"ID","name":"馬"}
    master=["ID","馬","","","父Ａ","母Ａ","母父Ａ","","","","https://www.jra.go.jp/a","","照合済み"]
    legacy=[""]*27
    legacy[21:24]=["父A","母A","異なる母父"]
    received={"raw":{"父馬名":"父A","母馬名":"母A","母父馬名":"母父A"}}
    profile=factor_profiles({
        1:{**base,"horse_master_retrospective":master},
        2:{**base,"horse_master_retrospective":master,"legacy":legacy},
        3:{**base,"received_retrospective":received},
        4:{**base,"finish":None,"horse_master_retrospective":master}})
    assert profile["coverage"]["sire"]["observations"]==3
    assert profile["coverage"]["sire"]["condition_groups"]==1
    assert profile["pedigree_sources"]["sire"]=={"master":1,"multiple_agree":1,"received":1}
    assert profile["pedigree_conflicts"]=={"damsire":1}
    assert profile["coverage"]["damsire"]["observations"]==2
    assert profile["missing"]["damsire"]==2
    assert not profile["identity_resolution"]
    assert "private_condition_groups" not in profile
    cases={1:{**base,"date":"2026-12-01","horse_master_retrospective":master},
           2:{**base,"date":"2026-12-02","finish":2,"horse_master_retrospective":master},
           3:{**base,"date":"2026-12-03","finish":4,"horse_master_retrospective":master}}
    detail=factor_profiles(cases,private_details=True)["private_condition_groups"]
    sire=next(d for d in detail if d["factor"]=="sire")
    assert sire["observed"]=={"n":3,"wins":1,"top2":2,"top3":2,"outside_top3":1,
        "win_rate":0.333333,"top2_rate":0.666667,"top3_rate":0.666667}
    assert sire["other_labels_same_condition"] is None  # unknown condition is not a matched comparison
    assert sire["first_result_date"]=="2026-12-01" and sire["last_result_date"]=="2026-12-03"
    # NAR official result CSV itself contains pedigree and breeder labels.
    nar={"domain":"NAR","race_id":"n","raw":{"csv":{"父馬名":"父A","母馬名":"母A",
         "母父馬名":"母父A","生産牧場名":"牧場A","負担重量":"55"}},"finish":1,
         "race_metadata":{"競馬場":"佐賀","芝ダート区分":"ダート","距離":"1300","馬場":"稍重"}}
    banei={**nar,"race_id":"b","race_metadata":{"競馬場":"帯広ば","芝ダート区分":"ダート","距離":"200","馬場":""}}
    assert race_context(nar)==("NAR","佐賀","ダート","1300","稍重")
    assert race_context(banei)==("NAR","帯広ば","ばんえい","200","unknown")
    assert race_context({"domain":"JRA","race_metadata":{"競馬場":"中山","芝ダート障害":"芝","距離m":"1600","馬場状態":"良"}})==("JRA","中山","芝","1600","良")
    assert race_context({"domain":"NAR","race_metadata":{"競馬場":"佐賀"}})==("NAR","佐賀","unknown","unknown","unknown")
    nar_profile=factor_profiles({1:nar,2:banei,3:{**nar,"received_retrospective":{"raw":{"父馬名":"別の父"}}}})
    assert nar_profile["coverage"]["sire"]["observations"]==2
    assert nar_profile["coverage"]["sire"]["condition_groups"]==2
    assert nar_profile["pedigree_conflicts"]["sire"]==1
    assert nar_profile["pedigree_sources"]["sire"]["result_csv"]==2
    assert nar_profile["pedigree_sources"]["breeder_label"]["result_csv"]==3
    assert "NAR|帯広ば|ばんえい" in analyze({1:nar,2:banei})["groups"]
    card_only={**base,"jra_card_retrospective":{"raw":{"frame":2},"prediction_authorized":False}}
    assert factor_profiles({1:card_only})["coverage"]["frame"]["observations"] == 1
    # New common result-only and matched retrospective demographic sources.
    jra={**base,"raw":{"父":"父J","母":"母J","母父":"母父J","年齢":"４","性別":"せん"}}
    local={**nar,"raw":{"csv":{"齢":"4","性":"セン"}}}
    clash=[""]*27; clash[5:7]=["5","牝"]; clash[21]="別の父"
    result=factor_profiles({1:jra,2:local,3:{**jra,"legacy":clash},4:{**local,"finish":None}},private_details=True)
    assert result["coverage"]["age"]["observations"]==2
    assert result["coverage"]["sex"]["observations"]==2
    assert result["coverage"]["age_sex"]["observations"]==2
    assert result["demographic_conflicts"]=={"age":1,"sex":1,"age_sex":1}
    assert result["pedigree_conflicts"]=={"sire":1}
    assert result["pedigree_sources"]["sire"]=={"result_jra":1}
    assert {d["label"] for d in result["private_condition_groups"] if d["factor"]=="age_sex"}=={"4歳・せん"}
    assert demographic_labels({"年齢":"不明","性別":"?"},{},[""]*27,{})[0]=={"age":"","sex":"","age_sex":""}
    mismatch=list(master)
    mismatch[10]="https://www.keiba.go.jp/a"
    assert "sire" not in factor_profiles({1:{**base,"horse_master_retrospective":mismatch}})["coverage"]
    assert "sire" not in factor_profiles({1:{**base,"official_id":"other","horse_master_retrospective":master}})["coverage"]
    # Common factors: valid horse keys, both explicit values, and conflicts.
    combined=factor_profiles({
        1:{**jra,"number":1,"raw":{**jra["raw"],"斤量":"55"}},
        2:{**local,"number":1,"raw":{"csv":{"齢":"4","性":"セン","負担重量":"55.0"}}},
        3:{**jra,"number":2,"raw":{**jra["raw"],"斤量":"55"},"legacy":clash},
        4:{**jra,"number":3,"finish":None}},private_details=True)
    assert combined["coverage"]["horse_number"]["observations"]==3
    assert combined["coverage"]["age_carried_weight"]["observations"]==2
    assert combined["missing"]["age_carried_weight"]==2
    assert {g["label"] for g in combined["private_condition_groups"] if g["factor"]=="age_carried_weight"}=={"4歳・55kg"}
    # Explicit groups, repeated fourth corners, no invented position in a group
    # crossing relative thirds; tied closing times have the same rank.
    meta={"コーナー名称1":"第４コーナー","コーナー通過順1":"4,3,2,1,5,6",
          "コーナー名称4":"第４コーナー","コーナー通過順4":"1,(2,3),4-5=6"}
    assert nar_corner_groups(meta)==[(1,),(2,3),(4,),(5,),(6,)]
    assert not nar_corner_groups({**meta,"コーナー通過順4":"1,(2,X),4"})
    field={}
    for i in range(1,7):
        field["N",i]={"domain":"NAR","race_id":"n2","number":i,"finish":i,
                      "race_metadata":meta,"raw":{"csv":{"上がり3F":"34.0" if i<=2 else str(34+i)}}}
        field["J",i]={"domain":"JRA","race_id":"j2","number":i,"finish":i,
                      "raw":{"4角":str(i),"上がり3F":"34.0" if i<=2 else str(34+i)}}
    labels=race_outcome_labels(field)
    assert labels["N",1]["fourth_corner_band"]=="前方"
    assert labels["N",2]["fourth_corner_band"]==labels["N",3]["fourth_corner_band"]==""
    assert labels["N",5]["fourth_corner_band"]==labels["J",5]["fourth_corner_band"]=="後方"
    assert labels["N",1]["closing_rank"]==labels["N",2]["closing_rank"]=="1位"
    assert labels["N",3]["closing_rank"]=="3位"
    profile=factor_profiles(field, private_details=True)
    assert profile["coverage"]["fourth_corner_band"]["observations"]==10
    assert profile["coverage"]["closing_rank"]["observations"]==12
    field["J",2]["raw"]["上がり3F"]=""
    field["J",3]["raw"]["4角"]="2"
    labels=race_outcome_labels(field)
    assert not labels["J",1] and labels["N",1]["closing_rank"]=="1位"
    assert not nar_corner_groups({"コーナー名称1":"第３コーナー","コーナー通過順1":"1,2,3"})
    # The previous recorded race is a dated identity link, not the actual
    # last start. No name-only, cross-league, same-day or future links.
    base={"domain":"JRA","official_id":"123","name":"馬","number":1,"raw":{},"finish":1}
    p1={**base,"race_id":"a","date":"2026-01-01","observed_at":"2026-01-02T00:00:00+09:00"}
    p2={**base,"race_id":"b","date":"2026-01-15","finish":4}
    p3={**base,"race_id":"c","date":"2026-02-01","finish":2}
    nar={**p2,"domain":"NAR"}
    history={1:p1,2:p2,3:p3,4:nar,5:{**p2,"official_id":None}}
    labels=prior_recorded_labels(history,history,{1:{"fourth_corner_band":"前方"}})
    assert labels[2]==({"prior_recorded_finish":"1着","prior_recorded_gap":"1-14日","prior_recorded_corner":"前方"},"linked",True)
    assert labels[3][0]=={"prior_recorded_finish":"4着以下","prior_recorded_gap":"15-28日"} and not labels[3][2]
    assert labels[1][1]==labels[4][1]=="no_earlier_recorded_result"
    two=prior_recorded_labels(history,history,{},two=True)
    assert two[3]==({TWO_PRIOR_FACTOR:"複勝圏→圏外"},"linked",False)
    assert two[2][1]=="no_two_earlier_recorded_results"
    dated={**history,2:{**p2,"observed_at":"2026-01-16T00:00:00+09:00"}}
    assert prior_recorded_labels({3:p3},dated,{},two=True)[3][2]
    assert prior_recorded_labels({3:p3},{**dated,6:{**p1,"race_id":"dup"}},{},two=True)[3][1]=="ambiguous_second_prior_date"
    assert labels[5][1]=="missing_official_id_or_date"
    subset=factor_profiles({2:p2},history_records=history,private_details=True)
    assert subset["coverage"]["prior_recorded_finish"]["observations"]==1
    assert subset["prior_recorded_coverage"]["prior_recorded_finish"]["JRA"]=={"eligible_observed_before_race_day":1}
    conflicted={**history,6:{**p1,"race_id":"dup"}}
    assert prior_recorded_labels({2:p2},conflicted,{})[2][1]=="ambiguous_prior_date"
    assert prior_recorded_labels({2:p2},{1:{**p1,"name":"別馬"},2:p2},{})[2][1]=="official_id_name_conflict"
    assert prior_recorded_labels({3:p3},{1:p1,2:{**p2,"finish":None},3:p3},{})[3][1]=="prior_recorded_result_unranked"
if __name__=="__main__": self_test()
