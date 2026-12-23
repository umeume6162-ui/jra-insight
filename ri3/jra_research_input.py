"""Read-only prerace research adapter and separately labelled historical context."""
import json
import re
from datetime import datetime
from jra_prerace_ledger import audit, HEADER, row_for
from jra_research_baseline import rank_card

def pedigree_context(horse):
    """Extract only explicitly labelled pedigree fields; no identity inference."""
    raw = horse.get("horse_cell_text", "")
    match = re.search(r"父[:：]\s*(.+?)\s+母[:：]\s*(.+?)\s*\(母の父[:：]\s*([^()]+)\)\s*$", raw)
    if not match:
        return None
    values = [v.strip() for v in match.groups()]
    if not all(values):
        return None
    return dict(zip(("sire", "dam", "damsire"), values))

def jockey_weight_context(horse):
    """Preserve allowance marker and declared weight; no inferred jockey ID."""
    raw = horse.get("jockey_cell_text", "")
    match = re.fullmatch(r"(せん|[牡牝せセ騸])([0-9]+)/([^\s]+)\s+([0-9]+(?:\.[0-9]+)?)kg\s+(.+)", raw.strip())
    if not match:
        pending = re.fullmatch(r"(せん|[牡牝せセ騸])([0-9]+)/([^\s]+)\s+--\.-kg\s+未定", raw.strip())
        if pending:
            sex, age, coat = pending.groups()
            return {"sex":sex,"age":int(age),"coat":coat,"declared_weight_kg":None,
                    "jockey_display":"未定"}
        return None
    sex, age, coat, weight, jockey = match.groups()
    return {"sex":sex,"age":int(age),"coat":coat,"declared_weight_kg":weight,
            "jockey_display":jockey.strip()}

def research_inputs(rows, as_of, *, result_rows=None):
    """Optional past-result context is gated by the card observation, not run time."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    verified_results = None
    if result_rows is not None:
        from jra_intake import audit as audit_results
        verified_results = audit_results(result_rows)
    for key, row in sorted(audit(rows).items()):
        obj = json.loads(row[7])
        timing = obj["timing"]
        if datetime.fromisoformat(timing["checked_at"]) > as_of:
            continue
        if as_of >= datetime.fromisoformat(timing["scheduled_post_at"]):
            continue
        item = {"race_id": key, "source_sha256": row[8], "usage": obj["usage"],
               "observed_at": row[6], "ranking": rank_card(obj["card"]),
               "pedigree_context":[{"horse_number":h["horse_number"],"pedigree":pedigree_context(h)} for h in obj["card"]["runners"]],
               "jockey_weight_context":[{"horse_number":h["horse_number"],"context":jockey_weight_context(h)} for h in obj["card"]["runners"]]}
        if verified_results is not None:
            from jra_research_history import _index
            cutoff = datetime.fromisoformat(timing["checked_at"])
            history = _index(verified_results, cutoff, key[:10])
            item["history_context"] = [{"horse_number":h["horse_number"],
                    "history":history.get(h.get("horse_id"), [])} for h in obj["card"]["runners"]]
            item["history_as_of"] = cutoff.isoformat()
        yield item

def retrospective_inputs(rows, result_rows):
    """Research context only, not a saved prediction or a scoring change."""
    from jra_intake import audit as audit_results
    from jra_research_history import _index
    verified_results = audit_results(result_rows)
    for key, row in sorted(audit(rows).items()):
        obj = json.loads(row[7])
        observed = datetime.fromisoformat(obj["timing"]["checked_at"])
        post = datetime.fromisoformat(obj["timing"]["scheduled_post_at"])
        history = _index(verified_results, post, key[:10], retrospective=True)
        runners = obj["card"]["runners"]
        context = [{"horse_number":h["horse_number"],"horse_id":h.get("horse_id"),
                    "history":history.get(h.get("horse_id"), []),
                    "pedigree":pedigree_context(h),"jockey_weight":jockey_weight_context(h)} for h in runners]
        yield {"race_id":key,"source_sha256":row[8],"observed_at":observed.isoformat(),
               "usage":"RETROSPECTIVE_RESEARCH_ONLY","ranking":rank_card(obj["card"]),
               "debut_race":obj["card"].get("race_name","").startswith("メイクデビュー"),
               "history_context":context,"matched_runners":sum(bool(h["history"]) for h in context)}

def retrospective_coverage(rows, result_rows):
    """Aggregate only; no raw horse records or prediction claims."""
    races = runners = matched = matched_races = 0
    form_known = both = history_only = neither = 0
    debut_neither = 0
    pedigree_known = jockey_known = weight_known = pending = 0
    for item in retrospective_inputs(rows, result_rows):
        races += 1
        runners += len(item["history_context"])
        matched += item["matched_runners"]
        matched_races += bool(item["matched_runners"])
        known = {r["horse_number"] for r in item["ranking"] if r["form_score"] is not None}
        for h in item["history_context"]:
            has_form = int(h["horse_number"]) in known
            has_history = bool(h["history"])
            pedigree_known += h.get("pedigree") is not None
            jw = h.get("jockey_weight") or {}
            jockey_known += bool(jw.get("jockey_display") and jw["jockey_display"] != "未定")
            weight_known += jw.get("declared_weight_kg") is not None
            pending += jw.get("jockey_display") == "未定"
            form_known += has_form
            both += has_form and has_history
            history_only += not has_form and has_history
            neither += not has_form and not has_history
            debut_neither += not has_form and not has_history and item["debut_race"]
    return {"usage":"RETROSPECTIVE_RESEARCH_ONLY","races":races,
            "runners":runners,"matched_races":matched_races,
            "matched_runners":matched,"unmatched_runners":runners-matched,
            "form_known_runners":form_known,"both_sources_runners":both,
            "form_only_runners":form_known-both,"history_only_runners":history_only,
            "neither_source_runners":neither,"debut_race_neither_runners":debut_neither,
            "other_neither_runners":neither-debut_neither,
            "pedigree_known_runners":pedigree_known,"jockey_known_runners":jockey_known,
            "weight_known_runners":weight_known,"jockey_pending_runners":pending}

def self_test():
    assert pedigree_context({"horse_cell_text":"TEST 父:シニスターミニスター 母:テスト(母の父:Flatter)"})=={"sire":"シニスターミニスター","dam":"テスト","damsire":"Flatter"}
    assert pedigree_context({"horse_cell_text":"父:TEST"}) is None
    assert jockey_weight_context({"jockey_cell_text":"牝2/鹿 52.0kg ▲遠藤 汰月"})=={"sex":"牝","age":2,"coat":"鹿","declared_weight_kg":"52.0","jockey_display":"▲遠藤 汰月"}
    assert jockey_weight_context({"jockey_cell_text":"せん4/鹿 58.0kg 亀田 温心"})["sex"]=="せん"
    assert jockey_weight_context({"jockey_cell_text":"牝2/栗 --.-kg 未定"})=={"sex":"牝","age":2,"coat":"栗","declared_weight_kg":None,"jockey_display":"未定"}
    assert jockey_weight_context({"jockey_cell_text":"TEST"}) is None
    from datetime import timedelta
    from jra_prerace import SAMPLE, TZ, card_identity, time_gate
    key = card_identity(SAMPLE)
    post = datetime.fromisoformat(key[:10]+"T16:15:00").replace(tzinfo=TZ)
    card = {"race_id":key,"source_url":SAMPLE,"scheduled_post":post.isoformat(),
            "document_sha256":"a"*64,"runners":[{"horse_id":"2024100001",
            "horse_number":1,"horse_name":"TEST","frame":1,"jockey_cell_text":"TEST",
            "past_runs_text":{"1":"2着 12頭"}}]}
    for same_day in (False, True):
        observed = post-timedelta(minutes=10) if same_day else post-timedelta(days=1)
        timing = time_gate(SAMPLE,expected_key=key,started=observed,completed=observed,
                           scheduled_post=post,checked_at=observed)
        row = row_for(card,timing,allow_same_day=same_day)
        rows = [HEADER,row]
        assert not list(research_inputs(rows,observed-timedelta(seconds=1)))
        out = list(research_inputs(rows,observed))
        assert len(out)==1 and out[0]["source_sha256"]==row[8]
        assert out[0]["ranking"][0]["form_score"]==1/2
        assert not list(research_inputs(rows,post))
        from jra_intake import HEADER as RESULT_HEADER
        retro = list(retrospective_inputs(rows,[RESULT_HEADER]))
        assert retro[0]["usage"]=="RETROSPECTIVE_RESEARCH_ONLY"
        assert retro[0]["matched_runners"]==0 and retro[0]["ranking"]==out[0]["ranking"]
        assert retrospective_coverage(rows,[RESULT_HEADER])=={"usage":"RETROSPECTIVE_RESEARCH_ONLY","races":1,"runners":1,"matched_races":0,"matched_runners":0,"unmatched_runners":1,"form_known_runners":1,"both_sources_runners":0,"form_only_runners":1,"history_only_runners":0,"neither_source_runners":0,"debut_race_neither_runners":0,"other_neither_runners":0,"pedigree_known_runners":0,"jockey_known_runners":0,"weight_known_runners":0,"jockey_pending_runners":0}
        from unittest.mock import patch
        with patch("jra_research_history._index", return_value={"2024100001":[{"race_id":"TEST"}]}) as index:
            strict = list(research_inputs(rows,observed+timedelta(seconds=1),result_rows=[RESULT_HEADER]))[0]
            index.assert_called_once_with({},observed,key[:10])
            assert strict["history_context"]==[{"horse_number":1,"history":[{"race_id":"TEST"}]}]
            assert strict["history_as_of"]==observed.isoformat()
            assert strict["ranking"]==out[0]["ranking"]
        with patch("jra_research_history._index", return_value={"2024100001":[{"race_id":"TEST"}]}):
            joined = list(retrospective_inputs(rows,[RESULT_HEADER]))
            assert joined[0]["matched_runners"]==1
            assert retrospective_coverage(rows,[RESULT_HEADER])["matched_runners"]==1
            assert retrospective_coverage(rows,[RESULT_HEADER])["both_sources_runners"]==1
            assert joined[0]["history_context"][0]["history"]==[{"race_id":"TEST"}]
        with patch(__name__+".retrospective_inputs", return_value=[{"ranking":[{"horse_number":1,"form_score":None}],"history_context":[{"horse_number":1,"history":[]}],"matched_runners":0,"debut_race":True}]):
            assert retrospective_coverage([],[])["debut_race_neither_runners"]==1
            assert retrospective_coverage([],[])["other_neither_runners"]==0
        try:
            list(research_inputs([HEADER,row,row],observed))
        except ValueError:
            pass
        else:
            raise AssertionError("duplicate accepted")
    print("RI3_JRA_RESEARCH_INPUT_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
