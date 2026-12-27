"""Common retrospective descriptive metrics, not prediction weights."""
from collections import defaultdict
from full_history_foundation import norm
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
    pedigree_conflicts = defaultdict(int)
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
        meta = r.get("race_metadata",{})
        context = (r["domain"],str(meta.get("競馬場","unknown")),str(meta.get("芝ダート障害","unknown")))
        # These are explanatory source labels, not reconciled sire IDs.
        # A disagreement is held instead of preferring whichever source
        # happens to appear first. Consistent multiple sources count once.
        pedigree={}
        for factor,legacy_col,received_col,master_col in (
            ("sire",21,"父馬名",4),("dam",22,"母馬名",5),("damsire",23,"母父馬名",6)):
            supplied={source:norm(value) for source,value in (
                ("legacy",old[legacy_col]),("received",received.get(received_col)),
                ("master",master[master_col])) if norm(value)}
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
        factors = {**pedigree,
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
    return {"coverage":dict(coverage),"missing":dict(missing),
            "pedigree_conflicts":dict(pedigree_conflicts),
            "pedigree_sources":{factor:dict(counts) for factor,counts in pedigree_sources.items()},
            "identity_resolution":False}

def self_test():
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
    mismatch=list(master)
    mismatch[10]="https://www.keiba.go.jp/a"
    assert "sire" not in factor_profiles({1:{**base,"horse_master_retrospective":mismatch}})["coverage"]
    assert "sire" not in factor_profiles({1:{**base,"official_id":"other","horse_master_retrospective":master}})["coverage"]
if __name__=="__main__": self_test()
