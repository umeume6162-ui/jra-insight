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
    return {"groups":dict(groups),"prediction_authorized":False,"adoption":"exploratory_only"}

def self_test():
    a={"domain":"JRA","race_id":"r","raw":{"斤量":"55"},"finish":1}
    b={"domain":"JRA","race_id":"r","raw":{},"legacy":[""]*7+["57"],"finish":4}
    g=next(iter(analyze({1:a,2:b})["groups"].values()))
    assert g["legacy_used"]==1 and g["above_n"]==1 and g["other_top3"]==1
if __name__=="__main__": self_test()
