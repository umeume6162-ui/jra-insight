"""Common retrospective descriptive metrics, not prediction weights."""
from collections import defaultdict
import re

def weight(value):
    m = re.fullmatch(r"[☆★△▲◇減]?\s*(\d+(?:\.\d+)?)\s*", str(value or ""))
    return float(m.group(1)) if m and float(m.group(1)) > 0 else None

def analyze(records):
    races = defaultdict(list)
    for row in records.values():
        races[row["race_id"]].append(row)
    groups = defaultdict(lambda: {"races":0,"eligible":0,"excluded":0,"above_n":0,"above_top3":0,"other_n":0,"other_top3":0,"legacy_used":0,"received_used":0})
    for rows in races.values():
        first = rows[0]
        meta = first.get("race_metadata", {})
        track = meta.get("競馬場","unknown")
        surface = meta.get("芝ダート障害","unknown")
        key = "|".join((first["domain"],str(track),str(surface)))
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
    return {"groups":dict(groups),"factor_profiles":factor_profiles(records),"prediction_authorized":False,"adoption":"exploratory_only"}

def factor_profiles(records):
    """Descriptive conditional counts; never infer identities from names."""
    totals = defaultdict(lambda: [0,0])
    missing = defaultdict(int)
    for r in records.values():
        raw = r["raw"]
        csv = raw.get("csv",{})
        old = list(r.get("legacy") or [])
        old += [""] * max(0, 27 - len(old))
        received = (r.get("received_retrospective") or {}).get("raw",{})
        master = r.get("horse_master_retrospective") or {}
        meta = r.get("race_metadata",{})
        context = (r["domain"],str(meta.get("競馬場","unknown")),str(meta.get("芝ダート障害","unknown")))
        factors = {"sire":old[21] or received.get("父馬名"),
                   "dam":old[22] or received.get("母馬名"),
                   "damsire":old[23] or received.get("母父馬名"),
                   "frame":raw.get("枠番") or csv.get("枠番") or old[3] or received.get("枠番"),
                   "jockey_label":raw.get("騎手") or csv.get("騎手名") or old[8] or received.get("騎手名"),
                   "trainer_label":raw.get("調教師") or csv.get("調教師") or old[9] or received.get("調教師"),
                   "breeder_label":received.get("生産牧場名")}
        for factor,value in factors.items():
            if not value or not r.get("finish"):
                missing[factor]+=1
                continue
            k=(*context,factor,str(value))
            totals[k][0]+=1
            totals[k][1]+=int(r["finish"]<=3)
    # Only aggregate coverage in logs; no raw labels or individual records.
    coverage=defaultdict(lambda: {"observations":0,"top3":0,"condition_groups":0})
    for k,(n,t) in totals.items():
        c=coverage[k[3]]
        c["observations"]+=n
        c["top3"]+=t
        c["condition_groups"]+=1
    return {"coverage":dict(coverage),"missing":dict(missing),"identity_resolution":False}

def self_test():
    a={"domain":"JRA","race_id":"r","raw":{"斤量":"55"},"finish":1}
    b={"domain":"JRA","race_id":"r","raw":{},"legacy":[""]*7+["57"],"finish":4}
    g=next(iter(analyze({1:a,2:b})["groups"].values()))
    assert g["legacy_used"]==1 and g["above_n"]==1 and g["other_top3"]==1
if __name__=="__main__": self_test()
