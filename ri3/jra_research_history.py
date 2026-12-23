"""Read-only exact horse-ID history; no post-as-of or same-day results."""
import json
from datetime import datetime, date
from jra_intake import audit

def _index(verified, as_of, target_day):
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    target = date.fromisoformat(target_day)
    found = {}
    for key, row in verified.items():
        if date.fromisoformat(row[1]) >= target:
            continue
        observed = datetime.fromisoformat(row[6])
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("observation must be timezone-aware")
        if observed > as_of:
            continue
        obj = json.loads(row[7])
        # Legacy or later ID enrichment lacks independent as-of identity proof.
        if obj["race"].get("RI3_origin") != "official_result" or obj["race"].get("RI3_horse_id_enrichment"):
            continue
        for runner in obj["runners"]:
            horse_id = runner.get("馬ID")
            if not isinstance(horse_id, str) or not horse_id:
                continue
            found.setdefault(horse_id, []).append({"race_id":key,"race_date":row[1],
                "observed_at":row[6],"source_sha256":row[8],"runner":runner})
    return {k:sorted(v,key=lambda x:(x["race_date"],x["race_id"]),reverse=True) for k,v in found.items()}

def history_index(rows, as_of, target_day):
    return _index(audit(rows), as_of, target_day)

def self_test():
    def row(day, observed, origin="official_result", enriched=False):
        race = {"RI3_origin":origin}
        if enriched:
            race["RI3_horse_id_enrichment"] = {"later":True}
        return [day+"-TEST-01",day,"TEST","1","1","url",observed,
                json.dumps({"race":race,"runners":[{"馬ID":"2024100001"},{"馬ID":""}]}),"a"*64]
    rows = [row("2026-12-10","2026-12-10T18:00:00+09:00"),
            row("2026-12-11","2026-12-13T18:00:00+09:00"),
            row("2026-12-12","2026-12-12T08:00:00+09:00"),
            row("2026-12-09","2026-12-09T18:00:00+09:00","legacy_recorded"),
            row("2026-12-08","2026-12-08T18:00:00+09:00",enriched=True)]
    out = _index({r[0]:r for r in rows},datetime.fromisoformat("2026-12-12T09:00:00+09:00"),"2026-12-12")
    assert list(out)==["2024100001"] and len(out["2024100001"])==1
    assert out["2024100001"][0]["race_date"]=="2026-12-10"
    print("RI3_JRA_RESEARCH_HISTORY_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
