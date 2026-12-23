"""Exact horse-ID history; strict live and separately labelled retrospective modes."""
import json
from datetime import datetime, date
from jra_intake import audit

def original_schema_source(key, row, race):
    from jra_source import result_race_token, TRACKS
    if "RI3_origin" in race or "RI3_quality_schema" in race:
        return False
    if not str(race.get("検証状態", "")).startswith("JRA公式結果・掲載全頭候補"):
        return False
    day, track, number = key.rsplit("-", 2)
    try:
        token = result_race_token(row[5])
        return (track in TRACKS.values() and
                token[:2] == f"{tuple(TRACKS.values()).index(track)+1:02d}" and
                token[2:6] == day[:4] and token[10:12] == number and
                token[-8:] == day.replace("-", ""))
    except ValueError:
        return False

def _index(verified, as_of, target_day, *, retrospective=False):
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    target = date.fromisoformat(target_day)
    if target > as_of.date():
        raise ValueError("target day after as_of")
    found = {}
    for key, row in verified.items():
        if date.fromisoformat(row[1]) >= target:
            continue
        observed = datetime.fromisoformat(row[6])
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("observation must be timezone-aware")
        if observed > as_of and not retrospective:
            continue
        obj = json.loads(row[7])
        # audit() verifies reversible official ID enrichment before indexing.
        origin = obj["race"].get("RI3_origin")
        original = retrospective and origin is None and original_schema_source(key, row, obj["race"])
        if origin != "official_result" and not (retrospective and origin == "legacy_recorded") and not original:
            continue
        enrichment = obj["race"].get("RI3_horse_id_enrichment")
        if enrichment and not retrospective:
            continue
        for runner in obj["runners"]:
            if runner.get("RI3_source_linkage_pending") is True:
                continue
            horse_id = runner.get("馬ID")
            if not isinstance(horse_id, str) or not horse_id:
                continue
            found.setdefault(horse_id, []).append({"race_id":key,"race_date":row[1],
                "observed_at":row[6],"source_sha256":row[8],
                "usage":("RETROSPECTIVE_ORIGINAL_SCHEMA" if original else
                         "RETROSPECTIVE_LEGACY_RESULT" if origin == "legacy_recorded" else
                         "RETROSPECTIVE_OFFICIAL_RESULT") if retrospective else "AS_OF_OBSERVED",
                "identity_enriched":bool(enrichment),"runner":runner})
    return {k:sorted(v,key=lambda x:(x["race_date"],x["race_id"]),reverse=True) for k,v in found.items()}

def history_index(rows, as_of, target_day):
    return _index(audit(rows), as_of, target_day)

def retrospective_history_index(rows, as_of, target_day):
    """Historical research only; never evidence of an actual pre-race prediction."""
    return _index(audit(rows), as_of, target_day, retrospective=True)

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
    retro = _index({r[0]:r for r in rows},datetime.fromisoformat("2026-12-12T09:00:00+09:00"),"2026-12-12",retrospective=True)
    assert len(retro["2024100001"])==4
    assert sum(x["identity_enriched"] for x in retro["2024100001"])==1
    assert sum(x["usage"]=="RETROSPECTIVE_LEGACY_RESULT" for x in retro["2024100001"])==1
    assert sum(x["usage"]=="RETROSPECTIVE_OFFICIAL_RESULT" for x in retro["2024100001"])==3
    pending = json.loads(rows[3][7])
    pending["runners"][0]["RI3_source_linkage_pending"] = True
    rows[3][7] = json.dumps(pending)
    assert len(_index({r[0]:r for r in rows},datetime.fromisoformat("2026-12-12T09:00:00+09:00"),"2026-12-12",retrospective=True)["2024100001"])==3
    assert out["2024100001"][0]["usage"]=="AS_OF_OBSERVED"
    from unittest.mock import patch
    original_row = row("2026-12-07","2026-12-07T18:00:00+09:00")
    original_obj = json.loads(original_row[7])
    original_obj["race"] = {"検証状態":"JRA公式結果・掲載全頭候補"}
    original_row[7] = json.dumps(original_obj)
    with patch(__name__+".original_schema_source", return_value=True):
        original_index = _index({original_row[0]:original_row},datetime.fromisoformat("2026-12-12T09:00:00+09:00"),"2026-12-12",retrospective=True)
        assert original_index["2024100001"][0]["usage"]=="RETROSPECTIVE_ORIGINAL_SCHEMA"
        assert not _index({original_row[0]:original_row},datetime.fromisoformat("2026-12-12T09:00:00+09:00"),"2026-12-12")
    assert not original_schema_source(original_row[0], original_row, original_obj["race"])
    print("RI3_JRA_RESEARCH_HISTORY_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
