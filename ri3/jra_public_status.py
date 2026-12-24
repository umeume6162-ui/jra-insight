"""Publish only counts from audited RI3 ledgers, never private race rows."""
import argparse
import json
import os
import sys
import unicodedata
from urllib.parse import quote
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import jra_intake as result
import jra_prerace_ledger as prerace

# Existing NAR validator is also used by its private writer; do not duplicate it.
sys.path.append(str(Path(__file__).with_name("nar")))
import result_store as nar_result
import prerace_store as nar_prerace
from owner_prerace import APPROVAL, NAR_PRERACE_SCOPES, matches_scope

TZ = ZoneInfo("Asia/Tokyo")
DEST = Path(__file__).with_name("public-status.json")


def counts(rows):
    return {"verified_races":len(rows),
            "verified_runners":sum(int(row[4]) for row in rows.values())}


def result_quality(rows):
    counts = {"legacy_recorded_races":0,"official_capture_races":0,"prior_unclassified_races":0,
              "missing_horse_ids":0,"source_linkage_pending_runners":0}
    for row in rows.values():
        data = json.loads(row[7])
        origin = data["race"].get("RI3_origin")
        key = {"legacy_recorded":"legacy_recorded_races","official_result":"official_capture_races"}.get(origin,"prior_unclassified_races")
        counts[key] += 1
        counts["missing_horse_ids"] += sum(not r.get("馬ID") for r in data["runners"])
        counts["source_linkage_pending_runners"] += sum(r.get("RI3_source_linkage_pending") is True for r in data["runners"])
    return counts

def join_quality(results, cards):
    """Aggregate-only identity audit; never infer identity from a name alone."""
    out = dict(card_races=len(cards), matched_races=0, card_runners=0,
               matched_runners=0, missing_result_races=0, identity_holds=0)
    def name(value):
        return unicodedata.normalize("NFKC", str(value or "")).strip()
    for key, row in cards.items():
        runners = json.loads(row[7])["card"]["runners"]
        out["card_runners"] += len(runners)
        if key not in results:
            out["missing_result_races"] += 1
            continue
        final = json.loads(results[key][7])["runners"]
        by_number = {str(x["馬番"]): x for x in final}
        numbers = {str(x["horse_number"]) for x in runners}
        if len(by_number) != len(final) or len(numbers) != len(runners):
            out["identity_holds"] += 1
            continue
        matched = 0
        for x in runners:
            y = by_number.get(str(x["horse_number"]), {})
            if (x.get("horse_id") and str(x["horse_id"]) == str(y.get("馬ID"))
                    and name(x.get("horse_name")) and name(x["horse_name"]) == name(y.get("馬名"))):
                matched += 1
        out["matched_runners"] += matched
        if matched == len(runners) == len(final):
            out["matched_races"] += 1
        else:
            out["identity_holds"] += 1
    return out


# Fixed numeric allowlists. These are research diagnostics, not collection or
# prediction eligibility gates. Never publish input features or horse identifiers.
JOIN_FIELDS = ("card_races", "matched_races", "card_runners", "matched_runners",
               "missing_result_races", "identity_holds")
FEATURE_FIELDS = ("races", "runners", "matched_races", "matched_runners", "unmatched_runners",
                  "form_known_runners", "both_sources_runners", "form_only_runners",
                  "history_only_runners", "neither_source_runners", "debut_race_neither_runners",
                  "other_neither_runners", "pedigree_known_runners", "jockey_known_runners",
                  "weight_known_runners", "jockey_pending_runners")


def numeric_counts(source, fields):
    values = {k:source[k] for k in fields}
    if any(type(v) is not int or v < 0 for v in values.values()):
        raise ValueError("invalid research aggregate")
    return values


# Fixed replay counters: aggregate-only retrospective outcomes, never saved forecasts.
REPLAY_MODEL_KEYS = ("reciprocal_rank", "distance_25pct", "field_size_25pct")
REPLAY_SURFACES = ("TURF", "DIRT", "OBSTACLE", "UNKNOWN")
REPLAY_STATE_KEYS = ("MISSING_RESULT", "IDENTITY_MISMATCH", "INVALID_TIME",
                     "NO_KNOWN_FORM", "NO_RANKED_WINNER", "EVALUATED")
REPLAY_METRIC_KEYS = ("evaluated_races", "known_form_runners", "declared_runners",
                      "top1_winner_hits", "top3_winner_hits", "top3_podium_members",
                      "top3_selection_count", "actual_podium_members", "top3_nonfinish_selections")


REPLAY_PAIR_METRICS = ("top1_winner_hits","top3_winner_hits","top3_podium_members")
REPLAY_PAIR_FIELDS = ("better","tied","worse","gain","loss")


def replay_coverage(raw, total_races, total_runners):
    """Allowlist and reconcile only the publication counters, not intake quality."""
    if raw.get("usage") != "RETROSPECTIVE_CARD_REPLAY_ONLY" or type(raw["card_races"]) is not int or raw["card_races"] != total_races:
        raise ValueError("invalid replay scope")
    states = numeric_counts(raw["race_states"], REPLAY_STATE_KEYS)
    if sum(states.values()) != total_races:
        raise ValueError("invalid replay race states")
    forms = numeric_counts(raw, ("dated_form_entries","excluded_form_entries"))
    def metrics(source):
        q = numeric_counts(source, REPLAY_METRIC_KEYS)
        n, h, s = q["evaluated_races"], q["declared_runners"], q["top3_selection_count"]
        if (n > total_races or h > total_runners or q["known_form_runners"] > h
                or q["known_form_runners"] < n or not n <= s <= min(3*n,h)
                or q["top1_winner_hits"] > q["top3_winner_hits"] or q["top3_winner_hits"] > n
                or q["actual_podium_members"] > h
                or q["top3_podium_members"] > min(s,q["actual_podium_members"])
                or q["top3_nonfinish_selections"] + q["top3_podium_members"] > s):
            raise ValueError("invalid replay model counters")
        return q
    overall = {k:metrics(raw["models"][k]) for k in REPLAY_MODEL_KEYS}
    surfaces = {s:{k:metrics(raw["surfaces"][s][k]) for k in REPLAY_MODEL_KEYS}
                for s in REPLAY_SURFACES}
    for k, q in overall.items():
        if (q["evaluated_races"] != states["EVALUATED"]
                or any(sum(surfaces[s][k][f] for s in REPLAY_SURFACES) != q[f] for f in REPLAY_METRIC_KEYS)):
            raise ValueError("replay surface totals differ")
        # All candidates evaluate the same cohort and outcomes.
        for f in ("evaluated_races","known_form_runners","declared_runners","actual_podium_members","top3_selection_count"):
            if q[f] != overall["reciprocal_rank"][f] or any(
                    surfaces[s][k][f] != surfaces[s]["reciprocal_rank"][f] for s in REPLAY_SURFACES):
                raise ValueError("replay cohort differs")
    def pairs(source, models):
        n = models["reciprocal_rank"]["evaluated_races"]
        out = {}
        for k in REPLAY_MODEL_KEYS[1:]:
            out[k] = {}
            for m in REPLAY_PAIR_METRICS:
                q = numeric_counts(source[k][m], REPLAY_PAIR_FIELDS)
                cap = 3 if m == "top3_podium_members" else 1
                if (q["better"] + q["tied"] + q["worse"] != n
                        or not q["better"] <= q["gain"] <= cap*q["better"]
                        or not q["worse"] <= q["loss"] <= cap*q["worse"]
                        or q["gain"] - q["loss"] != models[k][m] - models["reciprocal_rank"][m]):
                    raise ValueError("invalid paired replay counts")
                out[k][m] = q
        return out
    paired = pairs(raw["paired"], overall)
    paired_surfaces = {s:pairs(raw["paired_surfaces"][s], surfaces[s]) for s in REPLAY_SURFACES}
    for k in REPLAY_MODEL_KEYS[1:]:
        for m in REPLAY_PAIR_METRICS:
            for f in REPLAY_PAIR_FIELDS:
                if sum(paired_surfaces[s][k][m][f] for s in REPLAY_SURFACES) != paired[k][m][f]:
                    raise ValueError("paired replay surface totals differ")
    return {"usage":"RETROSPECTIVE_CARD_REPLAY_ONLY","card_races":total_races,
            "card_runners":total_runners,"race_states":states,**forms,
            "models":overall,"surfaces":surfaces,
            "paired":paired,"paired_surfaces":paired_surfaces}


def empty_jra_research():
    return {"same_race_join":{"audit_state":"UNVERIFIED","coverage":None},
            "retrospective_features":{"audit_state":"UNVERIFIED","coverage":None},
            "retrospective_replay":{"audit_state":"UNVERIFIED","coverage":None}}


def jra_research_summary(results, cards):
    out = empty_jra_research()
    total_races = len(cards)
    total_runners = sum(int(row[4]) for row in cards.values())
    try:
        q = numeric_counts(join_quality(results,cards), JOIN_FIELDS)
        if (q["card_races"] != total_races or q["card_runners"] != total_runners
                or q["matched_races"] + q["missing_result_races"] + q["identity_holds"] != total_races
                or q["matched_runners"] > total_runners):
            raise ValueError("JRA join coverage count mismatch")
        # Strict ID agreement is a diagnostic, not a universal research gate.
        q["usage"] = "STRICT_SAME_RACE_IDENTITY_DIAGNOSTIC"
        out["same_race_join"] = {"audit_state":"VERIFIED","coverage":q}
        print(result.canonical({"status":"RI3_JRA_JOIN_AUDIT",**q}),flush=True)
    except Exception:
        print("RI3_JRA_JOIN_AUDIT_UNVERIFIED",flush=True)
    try:
        from jra_research_input import retrospective_coverage
        raw = retrospective_coverage([prerace.HEADER, *cards.values()],
                                     [result.HEADER, *results.values()])
        q = numeric_counts(raw, FEATURE_FIELDS)
        if (raw.get("usage") != "RETROSPECTIVE_RESEARCH_ONLY"
                or q["races"] != total_races or q["runners"] != total_runners
                or q["matched_races"] > total_races
                or any(q[k] > total_runners for k in FEATURE_FIELDS if k not in ("races","matched_races"))
                or q["matched_runners"] + q["unmatched_runners"] != total_runners
                or q["both_sources_runners"] + q["form_only_runners"] != q["form_known_runners"]
                or q["both_sources_runners"] + q["history_only_runners"] != q["matched_runners"]
                or q["form_known_runners"] + q["history_only_runners"] + q["neither_source_runners"] != total_runners
                or q["debut_race_neither_runners"] + q["other_neither_runners"] != q["neither_source_runners"]
                or q["jockey_known_runners"] + q["jockey_pending_runners"] > total_runners):
            raise ValueError("JRA research feature count mismatch")
        q["usage"] = "RETROSPECTIVE_RESEARCH_ONLY"
        out["retrospective_features"] = {"audit_state":"VERIFIED","coverage":q}
        print(result.canonical({"status":"RI3_JRA_RESEARCH_COVERAGE",**q}),flush=True)
    except Exception:
        print("RI3_JRA_RESEARCH_COVERAGE_UNVERIFIED",flush=True)
    try:
        from jra_research_replay import replay_audited
        q = replay_coverage(replay_audited(cards,results),total_races,total_runners)
        out["retrospective_replay"] = {"audit_state":"VERIFIED","coverage":q}
        print("RI3_JRA_RETROSPECTIVE_REPLAY_READY",flush=True)
    except Exception:
        print("RI3_JRA_RETROSPECTIVE_REPLAY_UNVERIFIED",flush=True)
    return out


def status(results, cards, observed, nar, jra_research=None):
    if observed.utcoffset() is None:
        raise ValueError("timezone required")
    return {"schema":"ri3.jra.audit-status.v1",
            "audited_at":observed.astimezone(TZ).isoformat(timespec="seconds"),
            "results":counts(results),
            "result_quality":result_quality(results),
            "prerace":counts(cards),
            "nar":nar,
            "jra_research":jra_research if jra_research is not None else empty_jra_research(),
            "scope":"RI3_VERIFIED_LEDGER_COUNTS_ONLY"}


def require_tab(ledger, name, tab_id):
    props = [x["properties"] for x in ledger.metadata()]
    matches = [p for p in props if p["title"] == name or p["sheetId"] == tab_id]
    if len(matches)!=1 or matches[0]["title"]!=name or matches[0]["sheetId"]!=tab_id:
        raise RuntimeError("RI3 ledger identity mismatch")


class ReadOnlyLedger(result.Ledger):
    def __init__(self):
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        credentials = service_account.Credentials.from_service_account_info(
            json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        self.session = AuthorizedSession(credentials)
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + os.environ["JRA_SHEET_ID"]

    def request(self, method, suffix="", **kwargs):
        if method != "GET":
            raise ValueError("public audit is read only")
        return super().request(method, suffix, **kwargs)


def approved_prerace_scopes(rows):
    # Called only after the existing private ledger validator succeeds.
    groups = {}
    for row in rows:
        approval = json.loads(row[7]).get("acceptance_approval")
        if approval not in NAR_PRERACE_SCOPES:
            return False
        groups.setdefault(approval, []).append(row)
    return bool(groups) and all(matches_scope(group, key)
                                for key, group in groups.items())


def nar_summary(reader):
    result_counts = {"audit_state":"UNVERIFIED", "counts":None}
    prerace_counts = {"audit_state":"UNVERIFIED", "counts":None}
    result_rows = receipt_rows = None
    cancelled_counts = None
    retrospective = {"audit_state":"UNVERIFIED","coverage":None}
    try:
        rows = nar_result.read(reader)
        result_rows = rows
        cancelled = {row[0]:row for row in rows[1:] if json.loads(row[7]).get("race_disposition") == "CANCELLED"}
        result_counts = {"audit_state":"VERIFIED",
                         "counts":counts({row[0]:row for row in rows[1:] if row[0] not in cancelled})}
        cancelled_counts = {"scheduled_races":len(cancelled),
                            "declared_runners":sum(int(row[4]) for row in cancelled.values())}
    except Exception:
        # No source content or exception detail is emitted. JRA can still publish.
        print("RI3_NAR_RESULT_AUDIT_UNVERIFIED", flush=True)
    try:
        rows = nar_prerace.read(reader)
        receipt_rows = rows
        if len(rows) == 1:
            prerace_counts = {"audit_state":"HEADER_ONLY",
                              "counts":{"verified_races":0,"verified_runners":0}}
        else:
            c = counts({row[0]:row for row in rows[1:]})
            if approved_prerace_scopes(rows[1:]):
                prerace_counts = {"audit_state":"LIMITED_RECEIPT_VERIFIED","counts":c}
    except Exception:
        print("RI3_NAR_PRERACE_AUDIT_UNVERIFIED", flush=True)
    if (result_rows is not None and receipt_rows is not None
            and result_counts["audit_state"] == "VERIFIED"
            and prerace_counts["audit_state"] in ("HEADER_ONLY","LIMITED_RECEIPT_VERIFIED")):
        try:
            from research_eligibility import public_join_coverage
            coverage = public_join_coverage(receipt_rows, result_rows, prerace_counts["counts"])
            retrospective = {"audit_state":"VERIFIED","coverage":coverage}
            print(result.canonical({"status":"RI3_NAR_RETROSPECTIVE_JOIN",**coverage}),flush=True)
        except Exception:
            print("RI3_NAR_RETROSPECTIVE_JOIN_UNVERIFIED",flush=True)
    return {"results":result_counts, "prerace":prerace_counts, "cancelled":cancelled_counts,
            "retrospective_join":retrospective}


def publish():
    reader = ReadOnlyLedger()
    require_tab(reader,result.TAB,result.TAB_ID)
    require_tab(reader,prerace.TAB,prerace.TAB_ID)
    results = result.Ledger.read(reader)
    cards = prerace.PreraceLedger.read(reader)
    # Reuse the existing read-only audited snapshot; no extra provider reads.
    research = jra_research_summary(results,cards)
    obj = status(results,cards,datetime.now(TZ),nar_summary(reader),research)
    # Fixed allowlisted fields, no arbitrary source payload, URLs, IDs or secrets.
    text = json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2)+"\n"
    tmp=DEST.with_suffix(".tmp")
    tmp.write_text(text,encoding="utf-8")
    tmp.replace(DEST)
    assert json.loads(DEST.read_text(encoding="utf-8")) == obj
    print(result.canonical({"status":"RI3_PUBLIC_AUDIT_STATUS_READY",**obj}),flush=True)


def self_test():
    r={"PRIVATE_RACE_ID":["","","","","8","PRIVATE_SOURCE","PRIVATE_TIME",json.dumps({"race":{"RI3_origin":"legacy_recorded","private":"PRIVATE_PAYLOAD"},"runners":[{"馬ID":""}]+[{"馬ID":"PRIVATE_ID"}]*7}),"PRIVATE_HASH"]}
    from unittest.mock import patch
    class Fake:
        def metadata(self):
            return [{"properties":{"title":"RI3_NAR_PRERACE","sheetId":73150005}}]
        def request(self, method, path, **kwargs):
            assert method == "GET"
            return {"values":[list(nar_result.HEADER)]}
    with patch.object(nar_result,"read",return_value=[list(nar_result.HEADER),r["PRIVATE_RACE_ID"]]):
        n = nar_summary(Fake())
    assert n["results"] == {"audit_state":"VERIFIED","counts":{"verified_races":1,"verified_runners":8}}
    assert n["prerace"]["audit_state"] == "HEADER_ONLY"
    assert n["retrospective_join"]["audit_state"] == "VERIFIED"
    cancelled = r["PRIVATE_RACE_ID"][:]
    cancelled[0] = "CANCELLED_FIXTURE"
    cancelled[7] = json.dumps({"race_disposition":"CANCELLED"})
    with patch.object(nar_result,"read",return_value=[list(nar_result.HEADER),cancelled]):
        c = nar_summary(Fake())
    assert c["results"]["counts"] == {"verified_races":0,"verified_runners":0}
    assert c["cancelled"] == {"scheduled_races":1,"declared_runners":8}
    with patch.object(nar_result,"read",side_effect=ValueError("PRIVATE_ERROR")):
        assert nar_summary(Fake())["results"] == {"audit_state":"UNVERIFIED","counts":None}
    class Nonempty(Fake):
        def request(self, method, path, **kwargs):
            return {"values":[list(nar_result.HEADER),["PRIVATE_UNVERIFIED"]]}
    with patch.object(nar_result,"read",return_value=[list(nar_result.HEADER)]):
        assert nar_summary(Nonempty())["prerace"] == {"audit_state":"UNVERIFIED","counts":None}
    fixture = [list(nar_result.HEADER)]
    for day, total, heads in [("2026-12-21",60,628),("2026-12-22",36,398)]:
        quotient, rem = divmod(heads,total)
        for i in range(total):
            count = quotient + (i < rem)
            payload = {"acceptance_approval":APPROVAL,"capture":{"payload":{"runners":[
                {"馬番":str(j+1),"馬名":"PRIVATE_HORSE"} for j in range(count)]}}}
            fixture.append([day+"-"+str(i),day,"03" if i==0 else "10","1",str(count),"","",json.dumps(payload),"private_hash"])
    with patch.object(nar_result,"read",return_value=[list(nar_result.HEADER)]), patch.object(nar_prerace,"read",return_value=fixture):
        summary = nar_summary(Fake())
        assert summary["prerace"] == {"audit_state":"LIMITED_RECEIPT_VERIFIED","counts":{"verified_races":96,"verified_runners":1026}}
        join = summary["retrospective_join"]
        assert join["audit_state"] == "VERIFIED"
        assert sum(d["missing_result_races"] for d in join["coverage"]["disciplines"].values()) == 96
        assert sum(d["runners"] for d in join["coverage"]["disciplines"].values()) == 1026
        assert "PRIVATE" not in json.dumps(join) and "private_hash" not in json.dumps(join)
    with patch.object(nar_result,"read",return_value=[list(nar_result.HEADER)]), patch.object(nar_prerace,"read",return_value=fixture[:-1]):
        summary = nar_summary(Fake())
        assert summary["prerace"] == {"audit_state":"UNVERIFIED","counts":None}
        assert summary["retrospective_join"] == {"audit_state":"UNVERIFIED","coverage":None}
    unknown = [row[:] for row in fixture[1:]]
    unknown[0][7] = json.dumps({"acceptance_approval":"UNKNOWN"})
    assert not approved_prerace_scopes(unknown)
    with patch.dict(NAR_PRERACE_SCOPES, {"SYNTHETIC": {"2026-12-23": (1, 2)}}):
        extra = ["synthetic","2026-12-23","","","2","","",json.dumps({"acceptance_approval":"SYNTHETIC"})]
        assert approved_prerace_scopes(fixture[1:] + [extra])
        assert not approved_prerace_scopes(fixture[1:] + [extra, extra])
    obj=status(r,{},datetime(2026,12,15,23,0,tzinfo=TZ),n)
    assert obj["results"]=={"verified_races":1,"verified_runners":8}
    assert obj["prerace"]=={"verified_races":0,"verified_runners":0}
    assert obj["result_quality"]=={"legacy_recorded_races":1,"official_capture_races":0,"prior_unclassified_races":0,"missing_horse_ids":1,"source_linkage_pending_runners":0}
    assert "PRIVATE" not in json.dumps(obj)
    assert set(obj)=={"schema","audited_at","results","prerace","scope","result_quality","nar","jra_research"}
    assert obj["jra_research"] == empty_jra_research()
    def row(payload):
        return [""] * 7 + [json.dumps(payload)]
    card = row({"card":{"runners":[{"horse_number":1,"horse_id":"ID","horse_name":"Ａ"}]}})
    final = row({"runners":[{"馬番":"1","馬ID":"ID","馬名":"A"}]})
    assert join_quality({"r":final},{"r":card})["matched_races"] == 1
    assert join_quality({},{"r":card})["missing_result_races"] == 1
    wrong = row({"runners":[{"馬番":"1","馬ID":"","馬名":"A"}]})
    assert join_quality({"r":wrong},{"r":card})["identity_holds"] == 1
    duplicate = row({"runners":[{"馬番":"1","馬ID":"ID","馬名":"A"}]*2})
    assert join_quality({"r":duplicate},{"r":card})["matched_runners"] == 0
    # Public diagnostics keep strict same-race identity separate from prior-history
    # feature coverage, strip every unexpected field, and isolate failures.
    card[4] = final[4] = "1"
    features = dict.fromkeys(FEATURE_FIELDS,0)
    features.update({"usage":"RETROSPECTIVE_RESEARCH_ONLY","races":1,"runners":1,
                     "unmatched_runners":1,"form_known_runners":1,"form_only_runners":1,
                     "pedigree_known_runners":1,"PRIVATE_EXTRA":"PRIVATE_PAYLOAD"})
    with patch("jra_research_input.retrospective_coverage",return_value=features):
        q = jra_research_summary({"r":final},{"r":card})
        assert q["same_race_join"]["coverage"]["matched_runners"] == 1
        assert q["retrospective_features"]["coverage"]["matched_runners"] == 0
        assert q["retrospective_features"]["coverage"]["form_known_runners"] == 1
        assert "PRIVATE" not in json.dumps(q)
    with patch("jra_research_input.retrospective_coverage",side_effect=ValueError("PRIVATE_ERROR")):
        q = jra_research_summary({"r":final},{"r":card})
        assert q["same_race_join"]["audit_state"] == "VERIFIED"
        assert q["retrospective_features"] == empty_jra_research()["retrospective_features"]
    with patch("jra_research_input.retrospective_coverage",return_value={**features,"runners":2}):
        assert jra_research_summary({"r":final},{"r":card})["retrospective_features"]["coverage"] is None
    with patch(__name__+".join_quality",side_effect=ValueError("PRIVATE_ERROR")), patch("jra_research_input.retrospective_coverage",return_value=features):
        q = jra_research_summary({"r":final},{"r":card})
        assert q["same_race_join"]["coverage"] is None
        assert q["retrospective_features"]["audit_state"] == "VERIFIED"
    assert "PRIVATE" not in json.dumps(q)
    # Replay publication works on the existing audited snapshot and isolates any
    # failure. Strip arbitrary fields even when the upstream result contains them.
    from jra_research_replay import replay_audited, empty_metrics
    replay = replay_audited({}, {})
    replay["PRIVATE_EXTRA"] = "PRIVATE_PAYLOAD"
    replay["models"]["reciprocal_rank"]["PRIVATE_EXTRA"] = "PRIVATE_PAYLOAD"
    replay["paired"]["distance_25pct"]["top1_winner_hits"]["PRIVATE_EXTRA"] = "PRIVATE_PAYLOAD"
    assert "PRIVATE" not in json.dumps(replay_coverage(replay,0,0))
    fixture = replay_audited({}, {})
    fixture["card_races"] = 1
    fixture["race_states"]["EVALUATED"] = 1
    for k in REPLAY_MODEL_KEYS:
        m = dict(empty_metrics(), evaluated_races=1, known_form_runners=2, declared_runners=3,
                 top1_winner_hits=1, top3_winner_hits=1, top3_podium_members=2,
                 top3_selection_count=3, actual_podium_members=2)
        fixture["models"][k] = m
        fixture["surfaces"]["TURF"][k] = dict(m)
    for k in REPLAY_MODEL_KEYS[1:]:
        for m in REPLAY_PAIR_METRICS:
            fixture["paired"][k][m]["tied"] = 1
            fixture["paired_surfaces"]["TURF"][k][m]["tied"] = 1
    assert replay_coverage(fixture,1,3)["paired"]["distance_25pct"]["top1_winner_hits"]["tied"] == 1
    fixture["paired"]["distance_25pct"]["top1_winner_hits"]["gain"] = 1
    try:
        replay_coverage(fixture,1,3)
    except ValueError:
        pass
    else:
        raise AssertionError("inconsistent paired totals accepted")
    fixture["paired"]["distance_25pct"]["top1_winner_hits"]["gain"] = 0
    with patch("jra_research_replay.replay_audited",return_value=fixture), patch("jra_research_input.retrospective_coverage",return_value={**features,"runners":3,"unmatched_runners":3,"form_known_runners":3,"form_only_runners":3}):
        sample = card[:]; sample[4] = "3"
        q = jra_research_summary({"r":final},{"r":sample})
        assert q["retrospective_replay"]["coverage"]["models"]["reciprocal_rank"]["top1_winner_hits"] == 1
        assert q["retrospective_replay"]["coverage"]["card_runners"] == 3
        assert "PRIVATE" not in json.dumps(q)
    fixture["surfaces"]["TURF"]["distance_25pct"]["top1_winner_hits"] = 0
    try:
        replay_coverage(fixture,1,3)
    except ValueError:
        pass
    else:
        raise AssertionError("inconsistent replay surface accepted")
    with patch("jra_research_replay.replay_audited",return_value=fixture), patch("jra_research_input.retrospective_coverage",return_value=features):
        q = jra_research_summary({"r":final},{"r":card})
        assert q["retrospective_replay"]["coverage"] is None
        assert q["same_race_join"]["audit_state"] == "VERIFIED"
        assert q["retrospective_features"]["audit_state"] == "VERIFIED"
    with patch("jra_research_replay.replay_audited",side_effect=ValueError("PRIVATE_ERROR")), patch("jra_research_input.retrospective_coverage",return_value=features):
        q = jra_research_summary({"r":final},{"r":card})
        assert q["retrospective_replay"] == empty_jra_research()["retrospective_replay"]
        assert q["same_race_join"]["audit_state"] == "VERIFIED"
        assert "PRIVATE" not in json.dumps(q)
    print("RI3_PUBLIC_STATUS_SELF_TEST_OK")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["self-test","publish"])
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        # Failed audit never overwrites the last verified snapshot.
        publish()
