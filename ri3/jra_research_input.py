"""Read-only research adapter for audited JRA prerace rows; no result inputs."""
import json
from datetime import datetime
from jra_prerace_ledger import audit, HEADER, row_for
from jra_research_baseline import rank_card

def research_inputs(rows, as_of):
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    for key, row in sorted(audit(rows).items()):
        obj = json.loads(row[7])
        timing = obj["timing"]
        if datetime.fromisoformat(timing["checked_at"]) > as_of:
            continue
        if as_of >= datetime.fromisoformat(timing["scheduled_post_at"]):
            continue
        yield {"race_id": key, "source_sha256": row[8], "usage": obj["usage"],
               "observed_at": row[6], "ranking": rank_card(obj["card"])}

def self_test():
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
        try:
            list(research_inputs([HEADER,row,row],observed))
        except ValueError:
            pass
        else:
            raise AssertionError("duplicate accepted")
    print("RI3_JRA_RESEARCH_INPUT_SELF_TEST_OK")

if __name__ == "__main__":
    self_test()
