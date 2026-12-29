"""Join NAR received records for retrospective research only."""
import json
from collections import Counter
from full_history_foundation import norm, number

def nar_receipt_validator():
    """Reuse the existing NAR intake gate without opening new source connections."""
    import sys
    from pathlib import Path
    nar_dir = str(Path(__file__).resolve().parent / "nar")
    sys.path.insert(0, nar_dir)
    try:
        from owner_prerace import check_prerace
    finally:
        sys.path.pop(0)
    return check_prerace

def join_received(records, rows):
    counts = Counter()
    check = nar_receipt_validator()
    frequencies = Counter(row[0] for row in rows if row)
    for row in rows:
        counts["receipt_rows"] += 1
        # Do not choose an arbitrary first copy when the same race occurs twice.
        if not row or frequencies[row[0]] != 1:
            counts["duplicate_or_empty_receipts"] += 1
            continue
        try:
            if not all(isinstance(value, str) for value in row):
                raise ValueError("invalid cell type")
            check(row)
            obj = json.loads(row[7])
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            counts["unusable_races"] += 1
            continue
        payload = obj["capture"]["payload"]
        counts["audited_receipts"] += 1
        for runner in payload["runners"]:
            counts["received_runners"] += 1
            key = (row[0], number(runner.get("馬番")))
            target = records.get(key)
            if target is None:
                counts["no_result"] += 1
                continue
            if target["domain"] != "NAR" or norm(runner.get("馬名")) != target["name"]:
                counts["identity_conflict"] += 1
                continue
            target["received_retrospective"] = {
                "raw":runner,"source":row[5],"observed_at":row[6],
                "source_hash":row[8],"banei":row[2]=="03",
                "usage":"RETROSPECTIVE_OWNER_RECEIPT_ONLY",
                "direct_provider_acquisition_proven":False,
                "prediction_authorized":False}
            counts["joined"] += 1
            if all(runner.get(k) for k in ("父馬名","母馬名","母父馬名")):
                counts["pedigree_complete"] += 1
    return dict(counts)

def join_jra_prerace(records, rows):
    """Retrospective links only; reuse the official ledger integrity/time gate."""
    from jra_prerace_ledger import HEADER, audit
    counts = Counter()
    frequencies = Counter(row[0] for row in rows if row)
    for row in rows:
        counts["card_rows"] += 1
        if not row or frequencies[row[0]] != 1:
            counts["duplicate_or_empty_cards"] += 1
            continue
        try:
            audit([HEADER, row])
            obj = json.loads(row[7])
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            counts["invalid_cards"] += 1
            continue
        card = obj["card"]
        counts["audited_cards"] += 1
        for runner in card["runners"]:
            counts["card_runners"] += 1
            key = (row[0], runner["horse_number"])
            target = records.get(key)
            if target is None:
                counts["no_result"] += 1
                continue
            if target["domain"] != "JRA" or norm(runner["horse_name"]) != target["name"]:
                counts["identity_conflict"] += 1
                continue
            if target.get("official_id") and str(target["official_id"]) != runner["horse_id"]:
                counts["identity_conflict"] += 1
                continue
            link = {
                "raw": runner, "source": row[5], "observed_at": row[6],
                "source_hash": row[8], "timing": obj["timing"],
                "usage": obj["usage"], "prediction_authorized": False}
            # Same race, number and explicit name identify the runner on this
            # card; no cross-race identity inference or ID backfill.
            target["jra_card_same_race_retrospective"] = link
            if not target.get("official_id"):
                counts["result_id_missing"] += 1
                counts["joined_without_result_id"] += 1
            else:
                target["jra_card_retrospective"] = link
                counts["joined"] += 1
    return dict(counts)

def self_test():
    # Offline synthetic approved-receipt-shaped row; no actual provider archive.
    import hashlib
    check = nar_receipt_validator()
    import owner_prerace as gate
    from csv_intake import HEADERS
    from unittest.mock import patch
    approval = "SYNTHETIC_TEST_ONLY"
    day = "2099-01-02"
    name, sha, observed, source, receipt = ("209901_1234567890_race.zip",
        "a"*64,"2099-01-01T12:00:00+09:00","https://www.keiba.go.jp/test","TEST")
    with patch.dict(gate.APPROVAL_IDENTITIES,{approval:(name,sha,observed,source,receipt)},clear=True), \
         patch.dict(gate.NAR_PRERACE_SCOPES,{approval:{day:(1,1)}},clear=True):
        key = f"NAR|{day}|20|01"
        compact_day = day.replace("-", "")
        race = [""]*66
        race[:3] = ["大井",compact_day,"1"]
        race[26] = "1"
        horse = [""]*36
        horse[:3] = ["大井",compact_day,"1"]
        horse[5:7] = ["1","TEST NAR"]
        runner = dict(zip(HEADERS["horselist"],horse))
        runner.update({"父馬名":"父","母馬名":"母","母父馬名":"母父"})
        payload = {"race_id":key,"archive_filename":name,"archive_sha256":sha,
            "received_at":observed,"provenance":"local_archive_receipt",
            "race":dict(zip(HEADERS["racelist"],race)),"runners":[runner],
            "paybacks":[],"result_fields_present":False,"roster_complete":True,
            "banei":False,"official_finality_proven":False,"prerace_observation_proven":False}
        def encoded(data):
            return json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        def digest(value):
            return hashlib.sha256(value.encode()).hexdigest()
        obj = {"race_id":key,"owner_receipt":receipt,"acceptance_approval":approval,
            "direct_provider_acquisition_proven":False,"research_eligible":False,
            "provenance":"owner_attested_prior_day_receipt",
            "capture":{"payload":payload,"sha256":digest(encoded(payload))},
            "runners":[{"horse_number":1,"horse_name":"TEST NAR"}]}
        payload_text = encoded(obj)
        row = [key,day,"20","1","1",source,observed,payload_text,digest(payload_text)]
        assert check(row) == key
        target = {"domain":"NAR","name":"TESTNAR"}
        records = {(key,1):dict(target)}
        assert join_received(records,[row])["pedigree_complete"] == 1
        link = records[(key,1)]["received_retrospective"]
        assert link["source_hash"] == row[8] and not link["prediction_authorized"]
        assert not link["direct_provider_acquisition_proven"]
        assert link["usage"] == "RETROSPECTIVE_OWNER_RECEIPT_ONLY"
        for changed, reason in (({"name":"OTHER"},"identity_conflict"),
                                ({"domain":"JRA"},"identity_conflict")):
            records = {(key,1):{**target,**changed}}
            assert join_received(records,[row])[reason] == 1
            assert "received_retrospective" not in records[(key,1)]
        records = {(key,1):dict(target)}
        assert join_received(records,[row,row])["duplicate_or_empty_receipts"] == 2
        bad = row.copy(); bad[8] = "0"*64
        assert join_received(records,[bad])["unusable_races"] == 1
        from copy import deepcopy
        for update in ({"research_eligible":True},{"acceptance_approval":"unknown"},
                       {"direct_provider_acquisition_proven":True}):
            invalid_obj = {**obj,**update}
            bad = row.copy(); bad[7] = encoded(invalid_obj); bad[8] = digest(bad[7])
            assert join_received(records,[bad])["unusable_races"] == 1
        invalid_obj = deepcopy(obj)
        invalid_obj["capture"]["payload"]["runners"][0]["馬名"] = "ALTERED"
        bad = row.copy(); bad[7] = encoded(invalid_obj); bad[8] = digest(bad[7])
        assert join_received(records,[bad])["unusable_races"] == 1
        assert join_received({},[row])["no_result"] == 1
        assert "received_retrospective" not in records[(key,1)]
    from datetime import datetime
    from jra_prerace import SAMPLE, TZ, card_identity, time_gate
    from jra_prerace_ledger import row_for
    key = card_identity(SAMPLE)
    start = datetime(2026,12,11,12,0,tzinfo=TZ)
    post = datetime(2026,12,12,16,15,tzinfo=TZ)
    timing = time_gate(SAMPLE,expected_key=key,started=start,completed=start,scheduled_post=post,checked_at=start)
    card = {"race_id":key,"source_url":SAMPLE,"scheduled_post":post.isoformat(),
            "document_sha256":"a"*64,"runners":[{"horse_id":"2024100001",
            "horse_number":1,"horse_name":"TEST","frame":1,"jockey_cell_text":"TEST"}]}
    row = row_for(card,timing)
    target = {"domain":"JRA","name":"TEST","official_id":"2024100001"}
    matches = {(key,1):dict(target)}
    assert join_jra_prerace(matches,[row])["joined"] == 1
    link = matches[(key,1)]["jra_card_retrospective"]
    assert link["source_hash"] == row[8] and not link["prediction_authorized"]
    for changed, reason in (({"official_id":""},"result_id_missing"),
                            ({"official_id":"2024100002"},"identity_conflict"),
                            ({"name":"OTHER"},"identity_conflict"),
                            ({"domain":"NAR"},"identity_conflict")):
        matches = {(key,1):{**target,**changed}}
        assert join_jra_prerace(matches,[row])[reason] == 1
        assert "jra_card_retrospective" not in matches[(key,1)]
        assert ("jra_card_same_race_retrospective" in matches[(key,1)]) == (reason=="result_id_missing")
    matches = {(key,1):dict(target)}
    assert join_jra_prerace(matches,[row,row])["duplicate_or_empty_cards"] == 2
    bad = list(row); bad[8] = "0"*64
    assert join_jra_prerace(matches,[bad])["invalid_cards"] == 1
    assert join_jra_prerace({},[row])["no_result"] == 1
    assert "jra_card_retrospective" not in matches[(key,1)]
if __name__ == "__main__":
    self_test()
