"""Retrospective master/history links; never authorize prediction features."""
from collections import Counter, defaultdict
from urllib.parse import urlsplit
from full_history_foundation import norm

def official(url):
    try:
        host = urlsplit(str(url)).hostname or ""
        return any(host == d or host.endswith("." + d) for d in ("jra.go.jp","keiba.go.jp"))
    except ValueError:
        return False

def integrate(records, masters, histories):
    index, duplicate = {}, set()
    for row in masters:
        if not row[0] or not official(row[10]) or "照合済み" not in str(row[12]):
            continue
        if row[0] in index:
            duplicate.add(row[0])
        index[row[0]] = row
    prior = defaultdict(list)
    for row in histories:
        if row[0] and row[2] and row[4] and row[3] and str(row[4]) < str(row[3]) and any(official(u) for u in str(row[15]).splitlines()):
            prior[(str(row[0]),row[2])].append(row)
    counts = Counter()
    for record in records.values():
        hid = str(record["official_id"] or "")
        if not hid:
            counts["missing_id"] += 1
            continue
        row = index.get(hid)
        if row and hid not in duplicate and norm(row[1]) == record["name"]:
            record["horse_master_retrospective"] = row
            counts["master_joined"] += 1
            if all(row[i] for i in (4,5,6)):
                counts["pedigree_complete"] += 1
        rows = [r for r in prior.get((hid,record["race_id"]),[]) if norm(r[1]) == record["name"] and str(r[3]) == str(record["date"])]
        if rows:
            record["history_retrospective"] = rows
            counts["history_joined"] += 1
            counts["history_rows"] += len(rows)
    return dict(counts)

def self_test():
    records = {("r",1):{"official_id":"1","name":"馬","race_id":"r","date":"2026-12-27"}}
    master = ["1","馬","","","父","母","母父","","","","https://www.jra.go.jp/a","","照合済み"]
    history = ["1","馬","r","2026-12-27","2026-12-01"]+[""]*10+["https://www.jra.go.jp/a",""]
    assert integrate(records,[master],[history]) == {"master_joined":1,"pedigree_complete":1,"history_joined":1,"history_rows":1}
    assert "master_joined" not in integrate(records,[master,master],[])
if __name__ == "__main__":
    self_test()
