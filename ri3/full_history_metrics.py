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

# Version only factors whose source definition has changed; earlier research
# remains historical and must not be compared under the new definition.
FACTOR_DEFINITIONS = {
    "sire":"explicit-pedigree-with-jra-result-v2",
    "dam":"explicit-pedigree-with-jra-result-v2",
    "damsire":"explicit-pedigree-with-jra-result-v2",
    "age":"explicit-race-age-v1",
    "sex":"explicit-sex-label-v1",
    "age_sex":"explicit-race-age-and-sex-v1",
    "horse_number":"validated-result-runner-number-v1",
    "age_carried_weight":"explicit-race-age-and-carried-kg-v1",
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

def factor_profiles(records, *, private_details=False):
    """Descriptive conditional counts; never infer identities from names."""
    totals = defaultdict(lambda: [0,0,0,0])
    dates = defaultdict(set)
    missing = defaultdict(int)
    pedigree_conflicts = defaultdict(int)
    numeric_conflicts = defaultdict(int)
    demographic_conflicts = defaultdict(int)
    pedigree_sources = defaultdict(lambda: defaultdict(int))
    for r in records.values():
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
        for factor,legacy_col,received_col,master_col in (
            ("sire",21,"父馬名",4),("dam",22,"母馬名",5),("damsire",23,"母父馬名",6),
            ("breeder_label",None,"生産牧場名",None)):
            supplied={source:norm(value) for source,value in (
                ("result_jra",raw.get({"sire":"父","dam":"母","damsire":"母父"}.get(factor,""))) if r["domain"]=="JRA" else ("result_jra",None),
                ("result_csv",result_csv.get(received_col)),
                ("legacy",old[legacy_col] if legacy_col is not None else ""),
                ("received",received.get(received_col)),
                ("master",master[master_col] if master_col is not None else "")) if norm(value)}
            labels=set(supplied.values())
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
        factors = {**pedigree,**weights,**demographics,
                   "horse_number":str(n) if type(n) is int and n > 0 else "",
                   "age_carried_weight":age+"・"+carried if age and carried else "",
                   "frame":raw.get("枠番") or csv.get("枠番") or old[3] or received.get("枠番") or card.get("frame"),
                   "jockey_label":raw.get("騎手") or csv.get("騎手名") or old[8] or received.get("騎手名"),
                   "trainer_label":raw.get("調教師") or csv.get("調教師") or old[9] or received.get("調教師")}
        for factor,value in factors.items():
            if not value or not r.get("finish"):
                missing[factor]+=1
                continue
            k=(*context,factor,str(value))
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
            "identity_resolution":False}
    if private_details:
        # A comparison is descriptive: identical explicit race conditions,
        # other observed labels only. Missing labels/outcomes are not losses.
        from collections import Counter
        contexts = defaultdict(Counter)
        for k,counts in totals.items():
            contexts[k[:-1]].update(dict(enumerate(counts)))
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
        profile["private_condition_groups"]=details
    return profile

def self_test():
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
if __name__=="__main__": self_test()
